"""Project a bounded Codex rollout snapshot to its externally visible events."""

import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime


# Recognize both the current and legacy archive markers on repeated display.
_SECRET = re.compile(r"""(?ix)(\b(?:Bearer\s+|(?:password|passwd|api[_-]?key|access[_-]?token|secret[_-]?key)
                     ["']?\s*[:=]\s*["']?))(?:\[(?:redacted|\u5df2\u9690\u85cf)\]|[^\s"',;\]}]+)
                     |\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,})""")
_MAX_LINE = 16 * 1024 * 1024
_INJECTED = re.compile(
    r"^(?:# AGENTS\.md instructions for |<(?:environment_context|INSTRUCTIONS|"
    r"subagent_notification|turn_aborted|user_shell_command|task-notification|"
    r"permissions instructions|app-context|system-reminder|skills_instructions|"
    r"codex_apps_client_time_context|collaboration_mode|multi_agent_role|"
    r"tool_result|local-command-caveat|local-command-stdout|command-name)(?:\s|>)|"
    r"Message Type:\s*(?:MESSAGE|NEW_TASK|FINAL_ANSWER)\b)", re.I)
_EMBEDDED = re.compile(
    r"""(?:["'](?:role|channel)["']\s*:\s*["'](?:system|developer|analysis|summary|assistant)["']|"""
    r"""["']audience["']\s*:\s*\[\s*["']assistant["']\s*\]|"""
    r"""["']type["']\s*:\s*["'](?:response_item|event_msg|session_meta|world_state|turn_context|"""
    r"""redacted_thinking|reasoning|thinking|compacted|compaction)["']|"""
    r"""["'](?:replacement_history|encrypted_content|reasoning_content)["']\s*:|"""
    r"<\|(?:im_start|im_sep|start_header_id|channel|start|endoftext)\|>|"
    r"</?(?:system-reminder|private_reasoning|developer_message|system_message|analysis|thinking)(?:\s|>)|"
    r"(?:^|\n)\s*(?:system|developer|assistant)\s+to=)", re.I)
_BASE64 = re.compile(r"data:[\w.+/-]+;base64,[A-Za-z0-9+/=_-]+|"
                     r"(?<![A-Za-z0-9+/_-])[A-Za-z0-9+/_-]{192,}={0,2}")
_HISTORY = re.compile(r"(?:(?:[/\\]|\b)\.codex[/\\](?:archived_sessions|sessions|state[^/\\]*\.sqlite|threads)"
                      r"|\.codex.{0,150}(?:[/\\]|['\"])(?:archived_sessions|sessions|thread_history)"
                      r"|\.claude.{0,80}projects|rollout-[^\s/]*\.jsonl|\bthread_history[^/\\\s]*\.sqlite|"
                      r"\b(?:thread_read|read_thread|read_rollout|get_conversation|"
                      r"conversation_history|get_thread|session_history|replacement_history)\b)", re.I)
_PRIVATE_KEYS = {"analysis", "thinking", "signature", "encryptedcontent", "environment",
                 "env", "metadata", "meta", "internalchatmessagemetadatapassthrough",
                 "systemprompt", "instructions", "developerinstructions", "worldstate",
                 "replacementhistory", "transcript", "messages", "history", "baseinstructions"}
_OMITTED = "[embedded history or private content omitted]"


def is_injected(text):
    return bool(isinstance(text, str) and _INJECTED.match(text.lstrip()))


def is_history_access(value, _depth=0):
    if _depth > 50:
        return True
    if isinstance(value, str):
        return bool(_HISTORY.search(value))
    if isinstance(value, list):
        return any(is_history_access(item, _depth + 1) for item in value)
    if isinstance(value, dict):
        return any(is_history_access(key, _depth + 1) or is_history_access(item, _depth + 1)
                   for key, item in value.items())
    return False


def safe_text(text, stats):
    """Filter nested message envelopes and binary data, including quoted JSON."""
    if not isinstance(text, str):
        return ""
    if _EMBEDDED.search(text) or ('\\' in text and _EMBEDDED.search(text.replace('\\', ''))):
        stats["embedded_history_omitted"] += 1
        return _OMITTED
    if 'base64' in text.lower() or re.search(r"[A-Za-z0-9+/_-]{192}", text):
        text, count = _BASE64.subn("[binary data omitted]", text)
        stats["binary_omitted"] += count
    return text


def redact_text(text):
    return _SECRET.sub(lambda m: (m[1] or "") + "[redacted]", text)


def display_text(text):
    return redact_text(safe_text(text, Counter()))


def safe_tool(value, stats, _depth=0):
    """Project JSON tool values without copying internal envelopes or binary blocks."""
    if _depth > 50:
        stats["deep_value_omitted"] += 1
        return "[deeply nested value omitted]"
    if isinstance(value, dict):
        kind = str(value.get("type", "")).lower()
        role = str(value.get("role", "")).lower()
        annotations = value.get("annotations")
        audience = annotations.get("audience") if isinstance(annotations, dict) else None
        if audience == "assistant" or (isinstance(audience, list) and audience and "user" not in audience):
            stats["private_fields_skipped"] += 1
            return "[audience-restricted tool content omitted]"
        if (kind in ("reasoning", "redacted_thinking", "thinking", "compacted", "compaction",
                     "response_item", "event_msg", "session_meta", "turn_context", "world_state")
                or role in ("assistant", "system", "developer") or value.get("channel") in ("analysis", "summary")):
            stats["embedded_history_omitted"] += 1
            return _OMITTED
        if "image" in kind or kind in ("blob", "audio", "input_audio"):
            stats["binary_omitted"] += 1
            return "[binary data omitted]"
        out = {}
        for key, child in value.items():
            normalized = re.sub(r"[^a-z0-9]", "", str(key).lower())
            if normalized in _PRIVATE_KEYS or normalized.startswith(("reasoning", "redactedthinking")):
                stats["private_fields_skipped"] += 1
            elif normalized in ("base64", "blob", "imageurl"):
                stats["binary_omitted"] += 1
            else:
                out[safe_text(key, stats)] = safe_tool(child, stats, _depth + 1)
        return out
    if isinstance(value, list):
        return [safe_tool(child, stats, _depth + 1) for child in value]
    return safe_text(value, stats) if isinstance(value, str) else value


_TOOL_TYPES = {
    "CommandExecution": "commandExecution", "McpToolCall": "mcpToolCall",
    "DynamicToolCall": "dynamicToolCall", "FileChange": "fileChange",
    "ImageView": "imageView", "ImageGeneration": "imageGeneration", "WebSearch": "webSearch",
    "CollabAgentToolCall": "collabAgentToolCall", "Extension": "extension",
    "SubAgentActivity": "subAgentActivity",
}
_TOOL_FIELDS = {
    "command": "command", "cwd": "cwd", "status": "status", "exit_code": "exitCode",
    "aggregated_output": "aggregatedOutput", "stdout": "stdout", "stderr": "stderr",
    "server": "server", "tool": "tool", "name": "name", "arguments": "arguments",
    "changes": "changes", "result": "result", "query": "query", "path": "path",
    "success": "success", "action": "action", "receiver_thread_ids": "receiverThreadIds",
    "content_items": "contentItems", "error": "error",
    "kind": "kind", "results": "results", "agent_thread_id": "agentThreadId",
    "agent_path": "agentPath", "model": "model", "sender_thread_id": "senderThreadId",
}
_RESULT_FIELDS = {"aggregated_output", "stdout", "stderr", "changes", "result", "results", "content_items", "error"}
_PRIVATE = {"reasoning", "agent_reasoning", "agent_reasoning_raw_content", "world_state",
            "compacted", "compaction", "configuration_update", "additional_tools",
            "agent_message_internal", "Reasoning", "ContextCompaction"}
_AUXILIARY = {"turn_context", "token_usage_record", "inter_agent_communication_metadata",
              "token_count", "thread_settings_applied"}
_RAW_CALLS = {"function_call", "function_call_output", "custom_tool_call", "custom_tool_call_output"}


@dataclass
class RolloutCursor:
    """In-memory decoder checkpoint at a complete JSONL line boundary."""
    offset: int = 0
    turn: str = ""
    protected_calls: set = field(default_factory=set)
    messages: dict = field(default_factory=dict)
    tool_records: dict = field(default_factory=dict)


def _lines(stream, limit, stats, cursor):
    stream.seek(cursor.offset)
    while stream.tell() < limit:
        pos = stream.tell()
        line = stream.readline(min(limit - pos, _MAX_LINE + 1))
        if not line:
            break
        too_big = len(line) > _MAX_LINE
        if too_big:
            while line and not line.endswith(b"\n") and stream.tell() < limit:
                line = stream.readline(min(limit - stream.tell(), 1024 * 1024))
            stats["oversized_lines"] += 1
        if not line.endswith(b"\n"):
            stats["partial_tail"] += 1
            break
        cursor.offset = stream.tell()
        stats["complete_lines"] += 1
        if too_big:
            continue
        try:
            row = json.loads(line)
            if not isinstance(row, dict) or not isinstance(row.get("payload"), dict):
                raise ValueError
        except (ValueError, UnicodeError, RecursionError):
            stats["bad_lines"] += 1
            continue
        yield pos, row


def _describe(row):
    outer, p = row.get("type"), row["payload"]
    kind = p.get("type")
    outer = outer if isinstance(outer, str) else ""
    kind = kind if isinstance(kind, str) else ""
    if outer == "event_msg" and kind == "item_completed":
        item = p.get("item")
        if isinstance(item, dict):
            name = item.get("type")
            return "item", name if isinstance(name, str) else "", item
    return outer, kind, p


def _turn(row, prior, pos):
    p = row["payload"]
    if row.get("type") in ("turn_context", "event_msg"):
        native = p.get("turn_id")
    elif row.get("type") == "response_item":
        meta = p.get("internal_chat_message_metadata_passthrough")
        native = meta.get("turn_id") if isinstance(meta, dict) else None
    else:
        native = None
    if isinstance(native, str) and native:
        return native
    if row.get("type") == "event_msg" and p.get("type") == "task_started":
        return f"@{pos}"
    return prior


def _rank(outer, kind, p):
    if outer == "item":
        if kind == "UserMessage":
            return "user", 2
        if kind == "AgentMessage":
            return "assistant", 3
        if kind in _TOOL_TYPES:
            return "tools", 3
    if outer == "event_msg":
        if kind == "user_message":
            return "user", 3
        if kind == "agent_message":
            return "assistant", 2
        if kind in ("exec_command_begin", "exec_command_end"):
            return "tools", 2
    if outer == "response_item":
        if kind == "message" and p.get("role") in ("user", "assistant"):
            return p["role"], 1
        if kind in _RAW_CALLS:
            return "tools", 1
    return "", 0


def _block_text(blocks, stats, user=False, meta=None):
    if not isinstance(blocks, list):
        return ""
    parts = []
    kinds = (meta or {}).get("content_item_kinds") or []
    origins = (meta or {}).get("content_item_metadata") or []
    for i, block in enumerate(blocks):
        if not isinstance(block, dict):
            continue
        if user and meta:
            if kinds and (i >= len(kinds) or kinds[i] != "user.text"):
                stats["injected_inputs_skipped"] += 1
                continue
            entry = origins[i] if i < len(origins) and isinstance(origins[i], dict) else {}
            origin = entry.get("provenance") or {}
            if isinstance(origin, dict) and origin.get("type") not in (None, "user"):
                stats["injected_inputs_skipped"] += 1
                continue
        form = block.get("type")
        if form in ("input_image", "image", "local_image", "Image", "LocalImage"):
            stats["binary_omitted"] += 1
            parts.append("[image attachment omitted]")
        elif form in ("text", "Text", "input_text", "output_text") and isinstance(block.get("text"), str):
            value = block["text"]
            if user and is_injected(value):
                stats["injected_inputs_skipped"] += 1
            elif value:
                parts.append(safe_text(value, stats))
    return "\n".join(parts)


def _project_tool(p, name, stats):
    item = {"type": name}
    identity = p.get("id") or p.get("call_id")
    if isinstance(identity, str):
        item["id"] = identity
    protected = any(is_history_access(p.get(field)) for field in ("command", "arguments", "name", "tool"))
    for field, dest in _TOOL_FIELDS.items():
        if p.get(field) is None:
            continue
        if protected and field in _RESULT_FIELDS:
            item[dest] = _OMITTED
            stats["embedded_history_omitted"] += 1
        else:
            item[dest] = safe_tool(p[field], stats)
    return item


def _events(row, outer, kind, p, group, turn, protected_calls, stats):
    if group in ("user", "assistant"):
        user = group == "user"
        if not user and (p.get("phase") not in (None, "commentary", "final_answer")
                         or p.get("channel") not in (None, "commentary", "final")):
            stats["private_records_skipped"] += 1
            return
        if outer == "event_msg":
            msg = p.get("message")
            if not isinstance(msg, str) or (user and is_injected(msg)):
                stats["injected_inputs_skipped"] += 1
                return
            text = safe_text(msg, stats)
        else:
            meta = p.get("internal_chat_message_metadata_passthrough") if outer == "response_item" else None
            if user and outer == "response_item" and not (
                isinstance(meta, dict) and ("user.text" in (meta.get("content_item_kinds") or [])
                                             or any(isinstance(m, dict) and m.get("provenance") == {"type": "user"}
                                                    for m in (meta.get("content_item_metadata") or [])))
            ):
                stats["unverified_user_wrappers_skipped"] += 1
                return
            text = _block_text(p.get("content"), stats, user, meta if isinstance(meta, dict) else None)
        if not text:
            return
        if user:
            yield "user", "user.message", {"text": text}
        else:
            item = {"type": "agentMessage", "text": text}
            if p.get("phase"):
                item["phase"] = p["phase"]
            if isinstance(p.get("id"), str):
                item["id"] = p["id"]
            yield "assistant", "item.completed", {"item": item}
    elif group == "tools":
        if outer == "response_item":
            call = p.get("call_id") if isinstance(p.get("call_id"), str) else None
            item = {"type": "rolloutToolCall"}
            if isinstance(call, str):
                item["id"] = call
            if kind.endswith("_output"):
                if call in protected_calls:
                    stats["embedded_history_omitted"] += 1
                    item["output"] = _OMITTED
                else:
                    item["output"] = safe_tool(p.get("output"), stats)
                yield "tool", "item.completed", {"item": item}
            else:
                args = p.get("arguments") if kind == "function_call" else p.get("input")
                item["name"] = safe_text(p.get("name"), stats)
                item["arguments"] = safe_tool(args, stats)
                if call and (is_history_access(args) or is_history_access(item["name"])):
                    protected_calls.add(call)
                yield "tool", "item.started", {"item": item}
        else:
            name = _TOOL_TYPES.get(kind, "commandExecution")
            item_kind = "item.started" if kind == "exec_command_begin" else "item.completed"
            yield "tool", item_kind, {"item": _project_tool(p, name, stats)}
    elif outer == "session_meta":
        yield "start", "session.started", {"source": "codex_rollout"}
    elif outer == "event_msg" and kind == "task_started":
        yield "turn", "turn.started", {"turn_id": p["turn_id"]} if isinstance(p.get("turn_id"), str) else {}
    elif outer == "event_msg" and kind in ("task_complete", "turn_aborted"):
        data = {"status": "aborted" if kind == "turn_aborted" else "completed"}
        if isinstance(p.get("turn_id"), str):
            data["turn_id"] = p["turn_id"]
        yield "turn", "turn.completed", data
    elif outer in _PRIVATE or kind in _PRIVATE or (kind == "message" and p.get("role") in ("system", "developer")):
        stats["private_records_skipped"] += 1
    elif outer in _AUXILIARY or kind in _AUXILIARY or (outer == "response_item" and kind == "agent_message"):
        stats["auxiliary_skipped"] += 1
    else:
        stats["unknown_types"] += 1


def iter_rollout(stream, limit, stats, *, cursor=None):
    """Yield (offset-derived key, original ISO time, visible kind, selected payload).

    The seekable binary stream is read only up to the caller's captured byte
    limit. Keep the first observed public representation. A later alternate
    wrapper never changes previously emitted keys, payloads, order or times.
    """
    if not isinstance(limit, int) or limit < 0:
        raise ValueError("limit must be a nonnegative byte count")
    cursor = cursor if cursor is not None else RolloutCursor()
    protected_calls, messages, tool_records = cursor.protected_calls, cursor.messages, cursor.tool_records
    for pos, row in _lines(stream, limit, stats, cursor):
        turn = cursor.turn = _turn(row, cursor.turn, pos)
        outer, kind, payload = _describe(row)
        group, _ = _rank(outer, kind, payload)
        ts = row.get("timestamp")
        try:
            if not isinstance(ts, str) or "T" not in ts:
                raise ValueError
            datetime.fromisoformat(ts.replace("Z", "+00:00"))
        except ValueError:
            stats["missing_timestamp"] += 1
            continue
        if outer == "event_msg" and kind == "task_complete" and isinstance(payload.get("last_agent_message"), str):
            final = safe_text(payload["last_agent_message"], stats)
            key = (turn, "assistant", _digest(final))
            if final and key not in messages:
                messages[key] = Counter({("task_complete", "final"): 1})
                yield f"byte:{pos}:final", ts, "item.completed", {
                    "item": {"type": "agentMessage", "phase": "final_answer", "text": final}}
        for suffix, event_kind, data in _events(row, outer, kind, payload, group, turn, protected_calls, stats):
            if group in ("user", "assistant"):
                text = data.get("text") if group == "user" else data["item"]["text"]
                key = (turn, group, _digest(text))
                counts = messages.setdefault(key, Counter())
                max_seen = max(counts.values(), default=0)
                representation = (outer, kind)
                counts[representation] += 1
                if counts[representation] <= max_seen:
                    stats["duplicate_wrappers"] += 1
                    continue
            elif group == "tools":
                item = data["item"]
                item_id = item.get("id")
                identity = (turn, event_kind, item_id)
                if item_id:
                    previous = tool_records.get(identity)
                    if previous is None:
                        previous = tool_records[identity] = set()
                        first = True
                    else:
                        first = False
                    new_fields = {}
                    for field, value in item.items():
                        if field == "id":
                            continue
                        common = "output" if field == "aggregatedOutput" else field
                        field_value = (common, _digest(json.dumps(value, sort_keys=True)))
                        if field_value not in previous:
                            new_fields[field] = value
                            previous.add(field_value)
                    if not first:
                        if not new_fields or new_fields == {"type": "rolloutToolCall"}:
                            stats["duplicate_wrappers"] += 1
                            continue
                        # Preserve later status, command, distinct results or a
                        # reused activity ID, with no second completion in views.
                        data = {"item": {"id": item_id, "type": item["type"], **new_fields},
                                "related_stage": event_kind, "source_variant": f"{outer}.{kind}"}
                        event_kind = "item.details"
                        stats["complementary_tool_records"] += 1
            yield f"byte:{pos}:{suffix}", ts, event_kind, data


def _digest(text):
    return hashlib.blake2b(text.encode("utf-8", errors="surrogatepass"), digest_size=16).digest()
