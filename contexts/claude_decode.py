"""Project a frozen Claude Code project transcript into public canonical events."""

from datetime import datetime
import json
import re

from .codex import _public_value
from .rollout_decode import is_history_access, is_injected, safe_text, safe_tool


_MAX_LINE = 128 * 1024 * 1024
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}\Z")
_PRIVATE = {"analysis", "thinking", "redacted_thinking", "reasoning", "private", "system", "developer", "summary"}
_AUX = {"progress", "attachment", "file-history-snapshot", "queue-operation", "summary",
        "last-prompt", "custom-title", "agent-name", "agent-color", "agent-setting", "ai-title",
        "pr-link", "file-snapshot", "file-history-delta", "saved_hook_context", "permission-mode",
        "api-request", "api-request-blob", "api-request-shape", "atis-latch", "mode"}
_REMINDER = re.compile(r"<(system-reminder|task-notification|teammate-message|local-command-caveat)\b[^>]*>"
                       r".*?(?:</\1\s*>|\Z)", re.I | re.S)
_COMPACTION = re.compile(r"^This session is being continued from a previous conversation that ran out of context\b", re.I)
_SECRET_KEYS = re.compile(r"(?:password|passwd|secret(?:access)?key|secret|accesskey(?:id)?|token|credentials?|apikey|authorization|cookie|privatekey)$", re.I)
_SECRET_TEXT = re.compile(
    r"""(?ix)(\b(?:Bearer|Basic)\s+)[^\s,"';]+|"""
    r"""(\b[\w.-]*(?:password|passwd|token|secret(?:[_-]?(?:access[_-]?)?key)?|access[_-]?key(?:[_-]?id)?|"""
    r"""api[_-]?key|credentials?|authorization|cookie)["']?\s*[:=]\s*)"""
    r"""(?:"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|(?:Bearer\s+|Basic\s+)?[^\s"'&,;\]}]+)|"""
    r"""\b(?:sk-(?:ant-)?[a-z0-9_-]{16,}|gh[pousr]_[a-z0-9]{20,}|github_pat_[a-z0-9_]{20,}|"""
    r"""AKIA[A-Z0-9]{16}|xox[baprs]-[a-z0-9-]{15,}|hf_[a-z0-9]{20,})"""
)
_PEM = re.compile(r"-----BEGIN ([A-Z0-9 ]*PRIVATE KEY)-----.*?(?:-----END \1-----|\Z)", re.S)
_URL_AUTH = re.compile(r"(\b(?:https?|ssh)://[^\s:/@]+:)[^\s/@]+(@)", re.I)
_EMBEDDED = re.compile(r"""["'](?:thinking|signature|systemPrompt|developerInstructions|encrypted_content)["']\s*:""",
                       re.I)
_PROTECTED = re.compile(
    r"""(?:^|[/\\\s])(?:\.env(?:\.[\w.-]+)?|\.credentials(?:\.json)?|credentials\.json|"""
    r"""id_(?:rsa|ed25519|ecdsa)|\.claude\.json|agent-[\w.-]+\.jsonl|[a-f0-9-]{36}\.jsonl)"""
    r"""(?=$|[\s/'"\\])""", re.I)
_OMIT = "[private content omitted]"
_UNPAIRED = "[tool result without a visible matching call]"


def _hidden(obj):
    annotations = obj.get("annotations")
    audience = annotations.get("audience") if isinstance(annotations, dict) else None
    return (any(isinstance(obj.get(k), str) and obj[k].lower() in _PRIVATE
                for k in ("role", "phase", "channel", "visibility"))
            or audience == "assistant" or isinstance(audience, list) and bool(audience) and "user" not in audience)


def _text(value, stats):
    if not isinstance(value, str):
        return ""
    value, removed = _REMINDER.subn("", value)
    if removed:
        stats["injected_blocks_skipped"] += removed
    if _EMBEDDED.search(value) or ("\\" in value and _EMBEDDED.search(value.replace("\\", ""))):
        stats["embedded_history_omitted"] += 1
        return _OMIT
    value = safe_text(value, stats)
    value, n = _PEM.subn("[private key omitted]", value)
    value, m = _URL_AUTH.subn(r"\1[redacted]\2", value)
    value, count = _SECRET_TEXT.subn(lambda hit: (hit[1] or hit[2] or "") + "[redacted]", value)
    if n + m + count:
        stats["credentials_redacted"] += n + m + count
    # Some historical JSON exports contain unpaired UTF-16 surrogates.
    return value.encode("utf-8", "replace").decode("utf-8")


def recall_text(display, stats):
    """Public part of a Claude history picker entry, excluding host wrappers."""
    text = _text(display, stats)
    if not text.strip() or is_injected(text) or _COMPACTION.match(text.lstrip()):
        if text.strip():
            stats["injected_inputs_skipped"] += 1
        return ""
    return text


def _arguments(value, stats):
    def clean(item):
        if isinstance(item, dict):
            out = {}
            for k, v in item.items():
                if _SECRET_KEYS.search(re.sub(r"[^a-zA-Z0-9]", "", k)):
                    stats["credentials_redacted"] += 1
                    continue
                out[_text(k, stats)] = clean(v)
            return out
        if isinstance(item, list):
            return [clean(x) for x in item]
        return _text(item, stats) if isinstance(item, str) else item
    return clean(_public_value(safe_tool(value, stats)))


def _protected(value):
    if is_history_access(value):
        return True
    def sensitive(item, depth):
        if depth > 50:
            return True
        if isinstance(item, str):
            return bool(_PROTECTED.search(item))
        if isinstance(item, dict):
            return any(sensitive(k, depth + 1) or sensitive(v, depth + 1) for k, v in item.items())
        if isinstance(item, list):
            return any(sensitive(v, depth + 1) for v in item)
        return False
    return sensitive(value, 0)


def _blocks(content):
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return content if isinstance(content, list) else []


_ARTIFACT = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,160}\.txt\Z")
_SAVED_AS = re.compile(r"\bFull output saved to:[ \t]*([^\r\n]+)", re.I)


def _external_text(text, call, session_id, tool_output, stats):
    if not text.lstrip().startswith("<persisted-output>"):
        return text
    stats["persisted_results"] += 1
    header = text.lstrip().split("\n\n", 1)[0][:4096]
    match = _SAVED_AS.search(header)
    if match and session_id and call and tool_output is not None:
        # The transcript string is for identity checking only. The importer
        # supplies the text from its own frozen, vetted per-session inventory.
        parts = match[1].strip().replace("\\", "/").split("/")
        if (len(parts) >= 3 and not any(p in (".", "..") for p in parts)
                and parts[-3:-1] == [session_id, "tool-results"] and _ARTIFACT.fullmatch(parts[-1])):
            result = tool_output(call, parts[-1])
            if isinstance(result, str):
                stats["persisted_resolved"] += 1
                return result
    stats["persisted_unresolved"] += 1
    return text


def _result(content, call, session_id, tool_output, stats):
    parts = []
    for block in _blocks(content):
        if not isinstance(block, dict) or _hidden(block):
            continue
        if block.get("type") == "text" and isinstance(block.get("text"), str):
            parts.append(_text(_external_text(block["text"], call, session_id, tool_output, stats), stats))
        elif block.get("type") in ("image", "document", "audio"):
            parts.append("[attachment omitted]")
            stats["attachments_omitted"] += 1
        else:
            stats["result_blocks_skipped"] += 1
    return "\n".join(part for part in parts if part)


def _token(value):
    return value if isinstance(value, str) and _ID.fullmatch(value) else None


_COMMAND = re.compile(
    r"<command-name>(/[a-zA-Z][a-zA-Z0-9_.:-]{0,79})</command-name>\s*"
    r"<command-message>[^<>]*</command-message>\s*<command-args>([^<>]*)</command-args>")
_STDOUT = re.compile(r"<local-command-stdout>(.*?)</local-command-stdout>", re.S)
_PUBLIC_SWITCH = {"low", "medium", "high", "xhigh", "max", "auto", "default"}
_STATUS_NOTES = {"model_refusal_no_fallback": "The model refused the request. Claude Code did not use a fallback model.",
                 "informational": "Claude Code reported a status update."}
_RESULT_COMMANDS = {"/model", "/effort"}


def _local_command(content, row, pos, commands, stats):
    """Recognize a single native local-command envelope and join via parentUuid."""
    if isinstance(content, list) and len(content) == 1:
        b = content[0]
        if isinstance(b, dict) and not _hidden(b) and b.get("type") == "text":
            content = b.get("text")
    if not isinstance(content, str):
        return None
    command = _COMMAND.fullmatch(content.strip())
    if command:
        name, args = command[1], command[2].strip()
        item = {"type": "rolloutToolCall", "name": name, "id": f"claude-local:{pos}"}
        if args:
            if name == "/effort" and args.lower() in _PUBLIC_SWITCH:
                item["arguments"] = args
            elif name == "/model" and re.fullmatch(r"(?:default|auto|inherit|opus|sonnet|haiku|claude[-a-z0-9.]{1,90})(?:\[1m\])?", args, re.I):
                item["arguments"] = args
            elif name == "/goal" and not _protected(args):
                visible = recall_text(args, stats)
                if visible:
                    item["arguments"] = visible
            if "arguments" not in item:
                stats["command_args_omitted"] += 1
        uid = _token(row.get("uuid"))
        if uid:
            commands[uid] = (name, item["id"]) if uid not in commands else None
        stats["local_command_starts"] += 1
        return "local-command", "item.started", {"item": item}
    stdout = _STDOUT.fullmatch(content.strip())
    if stdout:
        parent = commands.get(_token(row.get("parentUuid")))
        item = {"type": "rolloutToolCall", "name": "local-command-stdout"}
        if parent:
            item["name"], item["id"] = parent
        if parent and parent[0] in _RESULT_COMMANDS:
            item["output"] = _text(stdout[1], stats)
        else:
            stats["local_stdout_content_omitted"] += 1
        stats["local_command_outputs"] += 1
        return "local-stdout", "item.details", {"item": item, "source_variant": "claude.local_command_stdout"}
    return None


def _events(row, pos, calls, commands, stats, tool_output):
    role = row.get("type")
    if _hidden(row) or row.get("isMeta") or row.get("isCompactSummary"):
        stats["private_records_skipped"] += 1
        return
    if role == "system":
        subtype = row.get("subtype")
        if subtype == "turn_duration":
            yield "duration", "turn.completed", {"source": "claude_turn_duration"}
            return
        if subtype == "local_command" and row.get("isMeta") is False:
            event = _local_command(row.get("content"), row, pos, commands, stats)
            if event:
                yield event
                return
        if isinstance(subtype, str) and subtype in _STATUS_NOTES and row.get("isMeta") is False:
            stats["system_" + subtype] += 1
            yield "status", "note", {"text": _STATUS_NOTES[subtype], "source": "claude_" + subtype}
            return
    if role not in ("assistant", "user"):
        stats["auxiliary_skipped" if role == "system" or isinstance(role, str) and role in _AUX else "unknown_types"] += 1
        return
    message = row.get("message")
    if not isinstance(message, dict) or message.get("role") != role or _hidden(message):
        stats["unverified_wrappers_skipped"] += 1
        return
    if role == "user":
        event = _local_command(message.get("content"), row, pos, commands, stats)
        if event:
            yield event
            return
    blocks = _blocks(message.get("content"))
    has_call = any(isinstance(b, dict) and b.get("type") == "tool_use" for b in blocks)
    for i, b in enumerate(blocks):
        if not isinstance(b, dict) or _hidden(b):
            stats["private_blocks_skipped"] += 1
            continue
        kind = b.get("type")
        if kind == "text":
            text = recall_text(b.get("text"), stats) if role == "user" else _text(b.get("text"), stats)
            if not text.strip():
                continue
            if role == "user":
                yield i, "user.message", {"text": text}
            else:
                item = {"type": "agentMessage", "text": text}
                if message.get("stop_reason") == "end_turn":
                    item["phase"] = "final_answer"
                elif has_call or message.get("stop_reason") == "tool_use":
                    item["phase"] = "commentary"
                yield i, "item.completed", {"item": item}
        elif kind == "tool_use" and role == "assistant":
            name, call = _token(b.get("name")), _token(b.get("id"))
            if not name or not call:
                stats["invalid_tool_identity"] += 1
                continue
            protected = _protected(b.get("input")) or _protected(name)
            calls[call] = (name, protected)
            item = {"type": "rolloutToolCall", "id": call, "name": name,
                    "arguments": _OMIT if protected else _arguments(b.get("input"), stats)}
            yield i, "item.started", {"item": item}
        elif kind == "tool_result" and role == "user":
            call = _token(b.get("tool_use_id"))
            name, protected = calls.get(call, (None, True))
            if name is None:
                stats["unpaired_tool_results"] += 1
                output = _UNPAIRED
            elif protected:
                stats["protected_tool_results"] += 1
                output = _OMIT
            else:
                output = _result(b.get("content"), call, _token(row.get("sessionId")), tool_output, stats)
            if protected:
                for part in _blocks(b.get("content")):
                    if isinstance(part, dict) and isinstance(part.get("text"), str) and part["text"].lstrip().startswith("<persisted-output>"):
                        stats["persisted_results"] += 1
                        stats["persisted_filtered"] += 1
            item = {"type": "rolloutToolCall", "output": output}
            if call:
                item["id"] = call
            if name:
                item["name"] = name
            if isinstance(b.get("is_error"), bool):
                item["status"] = "failed" if b["is_error"] else "completed"
            yield i, "item.completed", {"item": item}
        elif kind in ("image", "document", "audio") and role == "user":
            stats["attachments_omitted"] += 1
            yield i, "user.message", {"text": "[attachment omitted]"}
        else:
            stats["private_blocks_skipped" if isinstance(kind, str) and kind in _PRIVATE else "other_blocks_skipped"] += 1


def decode_claude(stream, limit, stats, *, tool_output=None):
    """Yield stable (byte/block key, source timestamp, kind, payload) tuples.

    A non-newline-terminated tail is deferred. Invalid complete lines raise an
    offset-only diagnostic so truncated or malformed snapshots cannot look verified.
    """
    if type(limit) is not int or limit < 0:
        raise ValueError("invalid Claude snapshot byte limit")
    stream.seek(0)
    calls, commands = {}, {}
    while stream.tell() < limit:
        pos = stream.tell()
        line = stream.readline(min(limit - pos, _MAX_LINE + 1))
        if not line:
            raise ValueError(f"Claude source ended before snapshot limit at byte {pos}")
        oversized = len(line) > _MAX_LINE
        if oversized:
            while line and not line.endswith(b"\n") and stream.tell() < limit:
                line = stream.readline(min(limit - stream.tell(), 1024 * 1024))
        if not line.endswith(b"\n"):
            if stream.tell() < limit:
                raise ValueError(f"Claude source ended before snapshot limit at byte {pos}")
            stats["partial_tail"] += 1
            stats["partial_tail_bytes"] += limit - pos
            break
        if oversized:
            stats["oversized_lines"] += 1
            raise ValueError(f"oversized Claude JSONL at byte {pos}")
        stats["complete_lines"] += 1
        try:
            row = json.loads(line)
            if not isinstance(row, dict):
                raise ValueError
        except (ValueError, UnicodeError, RecursionError):
            stats["invalid_lines"] += 1
            raise ValueError(f"invalid Claude JSONL at byte {pos}") from None
        ts = row.get("timestamp")
        for part, kind, payload in _events(row, pos, calls, commands, stats, tool_output):
            try:
                if not isinstance(ts, str):
                    raise ValueError
                normalized = re.sub(r"(\.\d+)(?=Z|[+-]\d\d:\d\d$)", lambda m: (m[1] + "000000")[:7], ts)
                if datetime.fromisoformat(normalized.replace("Z", "+00:00")).tzinfo is None:
                    raise ValueError
            except ValueError:
                stats["missing_timestamp"] += 1
                raise ValueError(f"invalid Claude timestamp at byte {pos}") from None
            yield f"byte:{pos}:{part}", ts, kind, payload
