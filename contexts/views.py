"""Rebuild local, evidence-linked reading views from committed events."""

import fcntl
import html
import json
import os
import re
import stat
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .archive_text import ENGLISH, for_archive
from .store import SessionStore, replace_text as _replace


_LABELS = {
    "user.message": "User request", "context.loaded": "Context loaded", "note": "Manual note",
    "session.started": "Session started", "session.resumed": "Session resumed",
    "session.bound": "Thread linked", "session.ended": "Session ended",
    "turn.started": "Turn started", "turn.completed": "Turn completed",
    "session.error": "Session or capture error", "request.declined": "Request declined",
    "capture.gap": "Capture gap",
}
_ITEM_LABELS = {
    "agentMessage": "Assistant message", "commandExecution": "Command", "mcpToolCall": "MCP tool",
    "hookToolCall": "Tool", "rolloutToolCall": "Tool", "fileChange": "File change",
    "subAgentActivity": "Subagent activity", "plan": "Plan", "webSearch": "Web search",
}
_STAGE = {"item.started": "Started", "item.completed": "Completed", "item.details": "Details"}
_DELTAS = {"assistant.delta", "command.delta"}
_HOOK_SCOPE = "Hooks record only the fields the client sends."


def _count(number, noun, tr=ENGLISH):
    return f"{number} " + tr(noun if number == 1 else noun + "s")


def _json(value):
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True)


def _data(event):
    value = event["payload"]
    return value if isinstance(value, dict) else {}


def _item(event):
    value = _data(event).get("item")
    return value if isinstance(value, dict) else {}


def _key(event):
    data = _data(event)
    item_id = data.get("item_id") or _item(event).get("id")
    return str(item_id or "")


def _stream_key(event):
    if event["kind"] in _DELTAS:
        return event["kind"], _key(event)
    item_type = _item(event).get("type")
    channel = {"agentMessage": "assistant.delta", "commandExecution": "command.delta"}
    return channel.get(item_type, ""), _key(event)


def _excerpt(text, limit=300):
    line = " ".join(text.split())
    return line if len(line) <= limit else line[:limit - 1] + "…"


def _block(text):
    # Indented code keeps source Markdown, HTML and embedded fences inert.
    return "\n".join("    " + line for line in text.split("\n"))


@dataclass
class Row:
    event: dict
    label: str
    text: str
    seqs: list


def _prompt_label(event):
    if _data(event).get("origin") == "submitted_prompt_unverified":
        return "Submitted input (source unverified)"
    return _LABELS["user.message"]


def _note_label(event, *, latest=False):
    if _data(event).get("source") in ("claude_informational", "claude_model_refusal_no_fallback"):
        return "Latest Claude Code status" if latest else "Claude Code status"
    return "Latest manual note" if latest else _LABELS["note"]


def _local_stdout(event):
    return (event["kind"] == "item.details"
            and _data(event).get("source_variant") == "claude.local_command_stdout")


def _hook_only(events):
    return any(_data(e).get("visibility") == "hook_payload_only" for e in events)


def _rows(events, tr=ENGLISH):
    """Coalesce captured deltas into their final item or its last captured prefix."""
    rows = []
    streams = {}

    def add(event, label, text, seqs=None):
        rows.append(Row(event, label, text, seqs or [event["seq"]]))

    def partial(buffer):
        last = buffer[-1]
        label = "Streaming assistant text" if last["kind"] == "assistant.delta" else "Streaming command output"
        add(last, tr(label), "".join(_data(e)["text"] for e in buffer),
            [e["seq"] for e in buffer])

    for event in events:
        kind = event["kind"]
        data = _data(event)
        item = _item(event)
        key = _stream_key(event)
        if kind in _DELTAS and isinstance(data.get("text"), str) and key[1]:
            streams.setdefault(key, []).append(event)
            continue
        seqs = [event["seq"]]
        if kind == "item.completed":
            buffer = streams.pop(key, [])
            if buffer:
                text_field = "text" if key[0] == "assistant.delta" else "aggregatedOutput"
                streamed = "".join(_data(e)["text"] for e in buffer)
                final = item.get(text_field)
                if isinstance(final, str) and final.startswith(streamed):
                    seqs = [e["seq"] for e in buffer] + seqs
                else:
                    # A different final value does not supersede observed bytes.
                    partial(buffer)
        label = tr(_LABELS[kind]) if kind in _LABELS else kind
        if kind in {"item.started", "item.completed"} and item:
            content = dict(item)
            field = {"agentMessage": "text", "commandExecution": "aggregatedOutput"}.get(item.get("type"))
            body = content.pop(field, None) if field and isinstance(content.get(field), str) else None
            extra = {k: v for k, v in data.items() if k != "item"}
            metadata = _json({"item": content, **extra} if extra else content)
            text = metadata if body is None else metadata + "\n\n" + body
        elif "text" in data and isinstance(data["text"], str):
            extra = {k: v for k, v in data.items() if k != "text"}
            text = (_json(extra) + "\n\n" if extra else "") + data["text"]
        else:
            text = _json(event["payload"])
        if kind == "user.message":
            label = tr(_prompt_label(event))
        elif kind == "note":
            label = tr(_note_label(event))
        elif _local_stdout(event):
            label = tr("Local command output")
        elif kind in _STAGE and item:
            name = str(item.get("type", "Item"))
            title = tr(_ITEM_LABELS[name]) if name in _ITEM_LABELS else name
            label = f"{title} · {tr(_STAGE[kind])}"
        add(event, label, text, seqs)
    for buffer in streams.values():
        partial(buffer)
    return sorted(rows, key=lambda row: row.event["seq"])


def _link(event, tr):
    return f"[{tr('Event')} {event['seq']}](history.md#event-{event['seq']})"


def _history(rows, hooks, tr):
    lines = ["# " + tr("Session history"), "",
             tr("The final text includes matching streamed fragments. See `events.jsonl` for the original event order."), ""]
    if hooks:
        lines.extend([tr(_HOOK_SCOPE) + " " + tr("This history cannot reconstruct activity the client omitted."), ""])
    for row in rows:
        event = row.event
        lines.extend(f'<a id="event-{seq}"></a>' for seq in row.seqs)
        lines.extend([f"## {event['seq']} · {html.escape(' '.join(row.label.split()))}", "", _block(
            f"{event['ts']} · {event['kind']} · {event['event_id']}"
        ), "", _block(row.text), ""])
    return "\n".join(lines)


def _facts(events):
    user = answer = note = ended = last_tool = None
    active = {}
    phases = []
    issues = []
    for event in events:
        kind = event["kind"]
        item = _item(event)
        key = _key(event)
        if kind == "turn.started":
            phases.append([event, 0, 0])
        if kind in {"session.started", "session.resumed"}:
            ended = None
        if kind == "user.message":
            user = event
        elif kind == "session.ended":
            ended = event
        elif kind == "note":
            note = event
        elif kind == "session.error" or "gap" in kind or kind == "request.declined":
            issues.append(event)
        if kind == "item.started" or kind in _DELTAS:
            if key:
                active.setdefault(key, event)
        # A paired Claude slash command produces an output detail, without
        # an item.completed or a success status. Other tool details can be
        # intermediate records and must not close their call.
        if _local_stdout(event) and key.startswith("claude-local:"):
            active.pop(key, None)
            last_tool = event
        if kind == "item.completed":
            active.pop(key, None)
            if item.get("type") == "agentMessage":
                if phases:
                    phases[-1][1] += 1
                if item.get("phase") in (None, "final_answer") and item.get("text"):
                    answer = event
            elif item:
                last_tool = event
                if phases:
                    phases[-1][2] += 1
    return user, answer, note, ended, last_tool, active, phases, issues


def _digest(store, events, handoff, tr):
    user, answer, note, ended, last_tool, active, phases, issues = _facts(events)
    lines = ["# " + tr("Handoff" if handoff else "Session summary"), "",
             f"{tr('Context')} `{store.context_id}` · {tr('Session')} `{store.session_id}`", ""]
    if not events:
        return "\n".join(lines + [tr("No events recorded yet."), ""])
    coverage = tr("Covers {count} through {link}. The last `event_id` is `{event_id}`.",
                  count=_count(len(events), "event", tr), link=_link(events[-1], tr), event_id=events[-1]["event_id"])
    lines.extend([coverage, ""])

    def quote(title, event, value, *, heading="##"):
        lines.extend([f"{heading} {tr(title)}", "", _link(event, tr), "",
                      _block(_excerpt(value, 640 if handoff else 320)), ""])

    if _hook_only(events):
        lines.extend([tr(_HOOK_SCOPE), ""])
    if user:
        quote("Latest " + _prompt_label(user).lower(), user, str(_data(user).get("text", "")))
    if answer:
        title = "Latest completed assistant reply"
        if user and user["seq"] > answer["seq"]:
            title += " (before the latest input)"
        quote(title, answer, str(_item(answer)["text"]))
    if last_tool:
        item = _item(last_tool)
        fields = {k: item[k] for k in ("type", "id", "name", "tool", "command", "status", "exitCode") if k in item}
        title = "Latest local command output" if _local_stdout(last_tool) else "Latest completed action"
        quote(title, last_tool, _json(fields))
    if note:
        quote(_note_label(note, latest=True), note, str(_data(note).get("text", "")))
    lines.extend(["## " + tr("Session status and pending work"), ""])
    if ended:
        quote("Recorded end status", ended, str(_data(ended).get("status", tr("Unspecified"))), heading="###")
    elif events[-1].get("source_id", "").startswith("native-import:"):
        boundary = next((event for event in reversed(events)
                         if event["kind"] in ("turn.started", "turn.completed")), None)
        if boundary:
            started = boundary["kind"] == "turn.started"
            status = _data(boundary).get("status") or (
                tr("started" if started else "Turn ended without a recorded outcome"))
            title = "Latest turn status in the imported snapshot"
            if not started and user and user["seq"] > boundary["seq"]:
                title += " (before the latest input)"
            quote(title, boundary, str(status), heading="###")
        else:
            lines.extend([tr("The source contains no turn status."), ""])
    else:
        lines.extend([tr("No session end event was recorded. The outcome is unverified."), ""])
    for event in active.values():
        item_type = _item(event).get("type") or event["kind"]
        quote("No completion event", event, f"{item_type} · {_key(event)}", heading="###")
    for event in issues:
        quote("Recorded issue", event, str(_data(event).get("message") or _json(event["payload"])), heading="###")
    if phases and not handoff:
        lines.extend(["## " + tr("Turns"), ""])
        for index, (event, messages, actions) in enumerate(phases, 1):
            lines.append("- " + tr("Turn {index} · {link} · Completed {messages} and {actions}",
                                   index=index, link=_link(event, tr), messages=_count(messages, "assistant message", tr),
                                   actions=_count(actions, "other item", tr)))
        lines.append("")
    return "\n".join(lines)


@contextmanager
def _view_directory(store):
    """Serialize view rebuilds before taking a snapshot of committed events."""
    with store.directory() as directory:
        flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
        lock = os.open(".views.lock", flags, 0o600, dir_fd=directory)
        try:
            info = os.fstat(lock)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("invalid view lock")
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield directory
        finally:
            os.close(lock)


def render(store):
    """Atomically replace each reading view, serializing concurrent rebuilds."""
    with _view_directory(store) as directory:
        events = store.events()
        tr = for_archive(store.root)
        views = {"history": _history(_rows(events, tr), _hook_only(events), tr),
                 "summary": _digest(store, events, False, tr), "handoff": _digest(store, events, True, tr)}
        for name, text in views.items():
            _replace(directory, name + ".md", text)
        os.fsync(directory)
    return {name: store.path / (name + ".md") for name in views}


def search(root, query, context_id=None):
    """Return a literal, case-insensitive hit per matching visible record."""
    if not query or not query.strip():
        raise ValueError("query must contain non-whitespace text")
    root = Path(root).expanduser().absolute()
    if not root.exists():
        return []
    pattern = re.compile(re.escape(query), re.IGNORECASE)
    hits = []
    for context in sorted(root.iterdir()):
        if context_id is not None and context.name != context_id:
            continue
        sessions = context / "sessions"
        if context.is_symlink() or sessions.is_symlink() or not sessions.is_dir():
            continue
        for session in sorted(sessions.iterdir()):
            if session.is_symlink() or not session.is_dir() or not (session / "events.jsonl").exists():
                continue
            store = SessionStore(root, context.name, session.name)
            for row in _rows(store.events()):
                match = pattern.search(row.text)
                if match:
                    text = row.text
                    start = max(0, match.start() - 48)
                    end = min(len(text), match.start() + max(96, min(len(query), 192)))
                    excerpt = ("…" if start else "") + " ".join(text[start:end].split()) + ("…" if end < len(text) else "")
                    event = row.event
                    hits.append({"context_id": context.name, "session_id": session.name,
                                 "seq": event["seq"], "event_id": event["event_id"],
                                 "kind": event["kind"], "snippet": excerpt,
                                 "path": str(session / "history.md"), "anchor": f"event-{event['seq']}"})
    return hits
