"""Read one local canonical journal and derive an evidence-linked session view."""

from collections import Counter, defaultdict
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
import re
import shlex

from .codex import _ITEM_FIELDS, _public_value
from .rollout_decode import _TOOL_FIELDS, is_history_access, is_injected, safe_tool
from .rollout_decode import display_text as _clean, redact_text
from .session_review import automatic_story
from .store import _ID, open_journal as open_detail_journal
from .views import _ITEM_LABELS, _LABELS, _STAGE, _data, _excerpt, _item, _note_label, _prompt_label


_EVENTS = {**_LABELS, "assistant.delta": "Assistant message fragment", "command.delta": "Command output fragment"}
_ITEMS = {**_ITEM_FIELDS, "rolloutToolCall": ("name", "arguments", "output"),
          "hookToolCall": ("tool", "arguments", "result"), "extension": tuple(_TOOL_FIELDS.values()),
          "commandExecution": _ITEM_FIELDS["commandExecution"] + ("stdout", "stderr")}
_PRIVATE = {"analysis", "summary", "system", "developer", "reasoning", "thinking", "private"}
_TOKEN = re.compile(r"[A-Za-z0-9_./:-]{1,80}\Z")
_STATUS = {"completed": "Completed", "interrupted": "Interrupted", "aborted": "Aborted", "failed": "Failed",
           "stop_observed": "Stop callback received", "end_observed": "End callback received",
           "unknown": "Unknown outcome", "cancelled": "Canceled"}


def _id(value):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError("invalid journal identifier")
    return value


class JournalIndex(Mapping):
    """Map seq to byte range and bind each visible record to its captured bytes."""

    def __init__(self):
        self._entries = {}

    def __getitem__(self, seq):
        return self._entries[seq][:2]

    def __iter__(self):
        return iter(self._entries)

    def __len__(self):
        return len(self._entries)

    def add(self, seq, offset, length, digest):
        if seq in self._entries:
            raise ValueError("duplicate canonical journal sequence")
        self._entries[seq] = (offset, length, digest)

    def digest(self, seq):
        """SHA-256 of the exact visible journal entry at capture time."""
        return self._entries[seq][2]

    def read(self, fd, seq):
        # Importers can replace the entire file with a longer snapshot.
        # Permit a matching prefix while refusing same-size rewritten events.
        offset, length, digest = self._entries[seq]
        raw = os.pread(fd, length, offset)
        if len(raw) != length:
            raise ValueError("incomplete evidence record")
        if sha256(raw).digest() != digest:
            raise ValueError("frozen evidence changed")
        return json.loads(raw)


def _hidden(obj):
    annotations = obj.get("annotations")
    audience = annotations.get("audience") if isinstance(annotations, dict) else None
    return (any(isinstance(obj.get(k), str) and obj[k] in _PRIVATE for k in ("role", "channel", "visibility", "phase"))
            or audience == "assistant" or isinstance(audience, list) and bool(audience) and "user" not in audience)


def _projection(record):
    if not isinstance(record, dict) or not isinstance(record.get("payload"), dict):
        return None
    kind = record.get("kind")
    if not isinstance(kind, str):
        return None
    p = _data(record)
    item = _item(record)
    if _hidden(record) or _hidden(p) or _hidden(item):
        return None
    if kind in _STAGE:
        name = item.get("type")
        if not isinstance(name, str) or name not in _ITEMS or name == "contextCompaction":
            return None
        if name == "agentMessage":
            if item.get("phase") not in (None, "commentary", "partial_answer", "final_answer"):
                return None
            return "assistant"
        return {"plan": "other", "subAgentActivity": "lifecycle"}.get(name, "tool")
    if kind not in _EVENTS:
        return None
    if kind == "user.message" and (p.get("role") not in (None, "user") or
                                   not isinstance(p.get("text"), str) or is_injected(p["text"])):
        return None
    return {"user.message": "user", "assistant.delta": "assistant", "command.delta": "tool",
            "context.loaded": "other", "note": "other", "capture.gap": "other"}.get(kind, "lifecycle")


def _message(record):
    item = _item(record)
    if item.get("type") == "agentMessage":
        return item.get("text", "")
    return _data(record).get("text", "")


def _tool_name(item):
    tool = item.get("tool") or item.get("name")
    if isinstance(tool, str) and _TOKEN.fullmatch(tool):
        if tool in ("exec", "functions.exec", "exec_command", "Bash", "bash"):
            args = item.get("arguments")
            if isinstance(args, str):
                try:
                    args = json.loads(args[:4096])
                except ValueError:
                    pass
            if isinstance(args, dict):
                command = _command_name(args.get("cmd") or args.get("command"))
                if command:
                    return tool + " · " + command
                args = args.get("code") or args.get("input")
            if isinstance(args, str):
                nested = re.search(r"\btools\.([A-Za-z_][A-Za-z0-9_]{0,63})\(", args[:4096])
                if nested:
                    return tool + " · " + _clean(nested[1])
        return _clean(tool)
    return ""


def _command_name(command):
    # Show executable names and common public subcommands, never raw arguments.
    try:
        words = shlex.split(command[:2048]) if isinstance(command, str) else command
        if not isinstance(words, list) or not words:
            return ""
        name = os.path.basename(words[0])
        if name in ("bash", "zsh", "sh") and len(words) >= 3 and words[1] in ("-c", "-lc") and isinstance(words[2], str):
            words = shlex.split(words[2][:2048])
            name = os.path.basename(words[0])
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.+-]{0,39}", name):
            return ""
        if name == "git" and len(words) > 1 and words[1] in ("show", "diff", "status", "log", "switch", "branch", "add", "commit", "push", "fetch"):
            name += " " + words[1]
        return name
    except (TypeError, ValueError, IndexError):
        return ""


def event_excerpt(record):
    """Return the public row label and a compact preview for one selected event."""
    category = _projection(record)
    if category is None:
        raise ValueError("event has no public projection")
    kind = record["kind"]
    item = _item(record)
    if kind in _STAGE:
        name = item["type"]
        label = _ITEM_LABELS.get(name, name) + " · " + _STAGE[kind]
        if name == "agentMessage" and item.get("phase") == "final_answer":
            label = "Assistant reply"
        if category in ("tool", "lifecycle"):
            return label, _tool_name(item) or _command_name(item.get("command"))
    elif kind == "user.message":
        label = _prompt_label(record)
    elif kind == "note":
        label = _note_label(record)
    else:
        label = _EVENTS[kind]
    if category in ("user", "assistant") or kind == "note":
        return label, _excerpt(_clean(_message(record)), 88)
    if kind == "command.delta":
        return label, ""
    return label, _STATUS.get(_data(record).get("status"), "")


def public_evidence_text(record):
    """Expose only visible text or selected public item fields on expansion."""
    if _projection(record) is None:
        raise ValueError("event has no public projection")
    kind, item, payload = record["kind"], _item(record), _data(record)
    if kind in ("user.message", "assistant.delta", "command.delta", "note") or item.get("type") == "agentMessage":
        return _clean(_message(record))
    if kind == "context.loaded":
        return "Loaded earlier context for reference."
    if item:
        fields = ("id", "type") + _ITEMS[item["type"]]
        selected = {key: item[key] for key in fields if key in item}
        if any(is_history_access(item.get(field)) for field in ("arguments", "command", "name", "tool")):
            selected = {key: item[key] for key in ("id", "type", "status") if key in item}
            selected["content_omitted"] = "native history access"
    else:
        fields = ("status", "message", "reason", "trigger", "method", "turn_id", "thread_id", "source")
        selected = {key: payload[key] for key in fields if key in payload}
    safe = _public_value(safe_tool(selected, Counter()))
    pieces = []
    if isinstance(safe, dict):
        outputs = ("aggregatedOutput", "stdout", "stderr", "output", "result")
        for key in outputs:
            if isinstance(safe.get(key), str) and safe[key]:
                pieces.append(key + "\n" + safe.pop(key))
    pieces.insert(0, json.dumps(safe, ensure_ascii=False, indent=2))
    return redact_text("\n\n".join(pieces))


def _review_text(value):
    """Keep visible prose and line breaks for extraction, without embedded host material."""
    if not isinstance(value, str) or is_injected(value):
        return ""
    value = value.strip()
    if value.casefold().startswith(("this is an app-generated request", "prior conversation supplied as")):
        return ""
    value = value.split("<oai-mem-citation>", 1)[0]
    value = _clean(value)
    for omitted in ("[embedded history or private content omitted]", "[binary data omitted]",
                    "[audience-restricted tool content omitted]"):
        value = value.replace(omitted, "")
    return value[:3000].strip()


def _delegation(item):
    fields = _ITEMS.get(item.get("type"), ())
    name = next((item[k] for k in ("tool", "name") if k in fields and item.get(k)), None)
    if not isinstance(name, str) or name.rsplit(".", 1)[-1] not in ("spawn_agent", "followup_task", "spawnAgent"):
        return None
    args = item.get("arguments") if "arguments" in fields else None
    if is_history_access(args):
        return None
    if isinstance(args, str) and len(args) <= 65536:
        try:
            args = json.loads(args)
        except ValueError:
            return None
    if isinstance(args, dict) and not _hidden(args):
        task, message = args.get("task_name") or args.get("target"), args.get("message")
    elif item.get("type") in ("collabAgentToolCall", "collabToolCall"):
        task, message = "", item.get("prompt")
    else:
        return None
    if is_history_access(message):
        return None
    return (task if isinstance(task, str) and _TOKEN.fullmatch(task) else ""), _review_text(message)


def _observation(record, sid, category, at, preview):
    """Pass only typed, evidence-addressable content to the automatic review."""
    kind, item, payload = record["kind"], _item(record), _data(record)
    status = item.get("status") or payload.get("status")
    status = status if isinstance(status, str) and status in _STATUS else ""
    phase = item.get("phase")
    phase = phase if phase in ("commentary", "partial_answer", "final_answer") else ""
    result = {"session": sid, "seq": record["seq"], "at": at, "kind": category, "type": kind,
              "phase": phase, "status": status, "text": ""}
    if category in ("user", "assistant") or kind == "note":
        message = _message(record)
        result["text"] = _review_text(message)
        if category == "user" and payload.get("origin") == "submitted_prompt_unverified":
            result["origin"] = "submitted_prompt_unverified"
        if kind == "assistant.delta" and isinstance(payload.get("item_id"), str):
            result["itemId"] = payload["item_id"][:128]
            if isinstance(message, str):
                result["spaceBefore"] = message[:1].isspace()
                result["spaceAfter"] = message[-1:].isspace()
    elif item.get("type") == "plan":
        result["text"] = _review_text(item.get("text"))
    elif item:
        # Tool outputs can contain arbitrary code, raw transcripts or credentials.
        # Use the public tool identifier and, for explicit delegation, its short task.
        result["text"] = preview or _ITEM_LABELS.get(item["type"], item["type"])
        task = _delegation(item)
        if task and any(task):
            result.update(delegation=True, taskName=task[0], text=task[1])
    return result


def _recorded_lane(records_root, context_id, logical_sid, physical_sid, parent, title, observations):
    from .session_tree import _KINDS, _date, _iso

    sid = _id(logical_sid)
    native_headers = 0
    trace, index, minutes = [], JournalIndex(), defaultdict(Counter)
    excluded = 0
    try:
        fd = open_detail_journal(records_root, context_id, physical_sid)
    except FileNotFoundError:
        fd = None
    if fd is not None:
        with os.fdopen(fd, "rb") as stream:
            limit = os.fstat(fd).st_size
            last = 0
            while stream.tell() < limit:
                offset = stream.tell()
                line = stream.readline(limit - offset)
                if not line.endswith(b"\n"):
                    break
                record = json.loads(line)
                seq = record["seq"]
                if type(seq) is not int or seq <= last:
                    raise ValueError("journal sequence must increase")
                last = seq
                category = _projection(record)
                if category is None:
                    excluded += 1
                    continue
                at = _date(record["ts"])
                label, preview = event_excerpt(record)
                entry = {"seq": seq, "at": _iso(at), "kind": category, "type": record["kind"], "label": label}
                if preview:
                    entry["preview"] = preview
                trace.append(entry)
                minutes[at.replace(second=0, microsecond=0)][category] += 1
                index.add(seq, offset, len(line), sha256(line).digest())
                observations.append(_observation(record, sid, category, entry["at"], preview))
                if record["kind"] == "session.started" and str(record.get("source_id", "")).startswith("native-import:"):
                    native_headers += 1
    trace.sort(key=lambda e: (_date(e["at"]), e["seq"]))
    bins = [{"start": _iso(start), "end": _iso(start + timedelta(minutes=1)),
             "count": sum(counts.values()), "kinds": {k: counts[k] for k in _KINDS}}
            for start, counts in sorted(minutes.items())]
    begin, end = (trace[0]["at"], trace[-1]["at"]) if trace else (None, None)
    title = _excerpt(_clean(title), 150)
    agent = {"id": sid, "parent": parent, "name": title or sid, "count": len(trace),
             "first": begin, "last": end, "events": trace, "bins": bins, "excludedCount": excluded}
    return agent, index, native_headers > 1


def build_detail(records_root, context_id, logical_sid, physical_sid, source, *, title="", children=()):
    """Freeze the selected journals, retaining distinct offsets for every participating thread."""
    from .session_tree import _date, _iso

    captured = _iso(datetime.now(timezone.utc))
    agents, indexes, observations = [], {}, []
    uncertain = False
    recordings = [(context_id, logical_sid, physical_sid, None, title), *children]
    for cid, sid, physical, parent, name in recordings:
        agent, indexes[sid], copied = _recorded_lane(records_root, cid, sid, physical, parent, name, observations)
        agents.append(agent)
        uncertain = uncertain or copied
    starts = [a["first"] for a in agents if a["first"]]
    ends = [a["last"] for a in agents if a["last"]]
    model = {"root": logical_sid, "capturedAt": captured, "start": min(starts, key=_date, default=None),
             "end": max(ends, key=_date, default=None), "agents": agents,
             "eventCount": sum(a["count"] for a in agents), "source": source}
    if uncertain:
        model["ownershipUncertain"] = True
    model["story"] = automatic_story(model, observations, title=_excerpt(_clean(title), 150))
    return model, indexes


def describe_tree(records_root, model, index, *, title="", curated=None):
    """Restrict automatic reviews to the exact owned records backing the timeline."""
    def observations():
        for agent in model["agents"]:
            sid = agent["id"]
            entries = index[sid]
            if not entries:
                continue
            with os.fdopen(open_detail_journal(records_root, "codex-" + sid, sid), "rb") as stream:
                for event in agent["events"]:
                    # The digest binds the reread bytes to this already filtered
                    # event, including its category and normalized timestamp.
                    record = entries.read(stream.fileno(), event["seq"])
                    category = event["kind"]
                    preview = event_excerpt(record)[1] if category in ("tool", "lifecycle") else ""
                    yield _observation(record, sid, category, event["at"], preview)

    if curated is None:
        return automatic_story(model, observations(), title=_excerpt(_clean(title), 150))
    from .session_review import phase_agents
    phases = curated["phases"]
    activities = phase_agents(model, observations(), [phase["start"] for phase in phases])
    return {**curated, "agentWorkMode": "automatic",
            "phases": [{**phase, "agents": agents} for phase, agents in zip(phases, activities)]}
