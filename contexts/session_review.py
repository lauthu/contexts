"""Derive a review from public, thread-owned observations in one frozen view."""

from bisect import bisect_right
from collections import defaultdict
import re

_MAX_PHASES = 14
_TEST = re.compile(r"\b(?:pytest|unittest|ctest|jest|vitest|cargo test|go test|npm test)\b", re.I)
_EDIT = re.compile(r"\b(?:apply_patch|Edit|Write|git commit)\b", re.I)
_BOUNDARIES = {
    "session.started": "Session started", "session.resumed": "Session resumed", "turn.started": "Turn started",
    "turn.completed": "Turn ended", "session.ended": "Session ended", "session.error": "Error recorded",
    "capture.gap": "Capture gap",
}
_STATUS = {
    "interrupted": "interrupted", "aborted": "aborted", "cancelled": "canceled", "failed": "failed",
    "stop_observed": "stop callback received", "end_observed": "end callback received", "unknown": "unknown outcome",
}
_MARKDOWN_LINK = re.compile(r"!?\[([^\]\n]{1,256})\]\((?:[^()\n]|\([^()\n]*\))*\)")

# Accept Chinese prompts and replies in existing and newly imported histories.
# Full-width punctuation can end a sentence without a following space.
_SENTENCE_END = re.compile(r"[!?](?=\s|$)|(?<=\w)\.(?=\s|$)|[\u3002\uff01\uff1f]")
_REQUEST_PREFIX = re.compile(
    r"^(?:(?:please(?: help me)?|i want to know|i'd like to know)\s+|"
    r"(?:\u6211\u60f3\u95ee\u4e00\u4e0b|\u6211\u60f3\u77e5\u9053|\u9ebb\u70e6\u4f60|"
    r"\u8bf7\u4f60|\u8bf7\u5e2e\u6211|\u8bf7\u95ee|\u8bf7)\s*)+", re.I)
_QUESTION = re.compile(r"[?\uff1f]|^(?:how|what|why|when|where|which|who|whether)\b|"
                       r"\u600e\u4e48|\u662f\u5426|\u80fd\u4e0d\u80fd", re.I)
_ANSWER_PREFIX = re.compile(r"^(?:yes|sure|of course|\u6709\u7684|\u53ef\u4ee5|\u662f\u7684|\u5bf9|"
                            r"\u6ca1\u95ee\u9898)[,\uff0c]\s*", re.I)


def _plain(text):
    # Preserve the values after Markdown lead-ins such as "Added remote" and
    # line breaks in lists/code blocks while removing markup and link targets.
    text = _MARKDOWN_LINK.sub(r"\1", text[:3200])
    lines = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(('```', '~~~')):
            continue
        line = re.sub(r"^(?:#{1,6}\s+|[-*•]\s+|\d+[.)]\s+)", "", line)
        line = re.sub(r"\*\*([^*]+)\*\*", r"\1", line).replace("`", "")
        lines.append(" ".join(line.split()))
    return " ".join(lines)


def _clip(text, limit):
    if len(text) <= limit:
        return text
    part = text[:limit]
    stop = list(re.finditer(r"[.!?;](?=\s)|[\u3002\uff01\uff1f\uff1b]", part))
    if stop and stop[-1].end() >= limit // 2:
        return part[:stop[-1].end()]
    if len(text) > limit and text[limit].isascii() and text[limit].isalnum():
        space = part.rfind(" ")
        if space > limit * .7:
            part = part[:space]
    return part.rstrip(" ,:;\uff0c\uff1a\uff1b") + "…"


def _sample(items, limit):
    if len(items) <= limit:
        return items
    return [items[(len(items) - 1) * i // (limit - 1)] for i in range(limit)]


def _refs(rows):
    result, seen = [], set()
    for row in rows:
        for seq in row.get("seqs", [row["seq"]]):
            key = row["session"], seq
            if key not in seen:
                seen.add(key)
                result.append({"session": key[0], "seq": key[1]})
    return result


def _requests(rows):
    requests = []
    previous = None
    for r in rows:
        if r["kind"] == "user" and r["text"]:
            # A repeated instruction after an answer or a turn boundary is a
            # new request. Only collapse adjacent echoes in the same turn.
            if r["text"] != previous:
                requests.append(r)
            previous = r["text"]
        elif r["kind"] in ("assistant", "tool") or r["type"] in _BOUNDARIES:
            previous = None
    return requests


def _messages(rows):
    """Keep completed public messages; assemble only identified adjacent deltas."""
    from .viewer_detail import _review_text

    messages = []
    for r in rows:
        delta = r["type"] == "assistant.delta"
        if r["kind"] != "assistant" or r["type"] == "item.started":
            continue
        if not r["text"] and not (delta and (r.get("spaceBefore") or r.get("spaceAfter"))):
            continue
        if delta and r.get("itemId") and messages:
            p = messages[-1]
            if (p["type"] == r["type"] and p.get("itemId") == r["itemId"] and
                    r["seq"] == p["lastSeq"] + 1):
                p["lastSeq"] = r["seq"]
                if len(p["seqs"]) < 12 and len(p["text"]) < 420:
                    gap = " " if p.get("spaceAfter") or r.get("spaceBefore") else ""
                    p["text"] += gap + r["text"]
                    p["seqs"].append(r["seq"])
                    p["spaceAfter"] = r.get("spaceAfter")
                else:
                    p["clipped"] = True
                continue
        messages.append(dict(r, seqs=[r["seq"]], lastSeq=r["seq"]))
    for p in messages:
        if p["type"] == "assistant.delta":
            # A private envelope or credential may become recognizable only
            # when several individually public fragments are reassembled.
            p["text"] = _review_text(p["text"])
            if p["text"] and p.get("clipped"):
                p["text"] += "…"
    return [p for p in messages if p["text"]]


def _reply(rows):
    messages = _messages(rows)
    if not messages:
        return None
    latest = messages[-1]
    if any(r["kind"] == "user" and r["text"] and r["seq"] > latest["lastSeq"] for r in rows):
        return None
    return latest


def _request_label(row, uncertain):
    if uncertain:
        return "Archived input"
    if row.get("origin") == "submitted_prompt_unverified":
        return "Submitted input"
    return "Request"


def _activity(row):
    if row["type"] in _BOUNDARIES:
        label = _BOUNDARIES[row["type"]]
        status = _STATUS.get(row.get("status"))
        return label + (f" ({status})" if status else "")
    if row["type"] == "command.delta":
        return "Recorded a command output fragment"
    if row["type"] == "assistant.delta":
        return "Recorded an assistant reply fragment"
    if row["kind"] == "user" and not row["text"]:
        return "Input recorded without a preview"
    if row["kind"] == "tool":
        return "Tool activity" + (" · " + row["text"] if row["text"] else "")
    return row["text"] or row["type"]


def _tools(rows, *, include_generic):
    tools = {}
    for r in rows:
        if r["kind"] == "tool" and r["text"] and not r.get("delegation") and r["type"] != "command.delta":
            tools.setdefault(r["text"], r)
    wrappers = {"exec", "exec_command", "write_stdin", "wait", "wait_agent", "send_message",
                "spawn_agent", "list_agents", "list_tools", "tool", "extension", "cat", "pwd", "ls",
                "python", "python3", "node", "git", "Tool", "Command", "File change", "MCP tool"}
    specific = [r for name, r in tools.items() if
                any(part.strip().rsplit(".", 1)[-1] not in wrappers for part in name.split(" · "))]
    return _sample(specific or (list(tools.values()) if include_generic else []), 2)


def _work(rows, uncertain=False, *, root_card=False):
    """Select a task, observable action and report, with their individual sources."""
    parts, cited = [], []
    requests = _requests(rows)
    report = _reply(rows)
    tasks = [r for r in rows if r.get("delegation") and (r.get("taskName") or r["text"])]
    actions = _tools(rows, include_generic=not (report or tasks))
    if requests and not (root_card and (report or tasks or actions)):
        r = requests[-1]
        parts.append(_request_label(r, uncertain) + " “" + _clip(r["text"], 88) + "”")
        cited.append(r)
    if tasks:
        r = tasks[0]
        label = "Assigned to " + r["taskName"] if r.get("taskName") else "Task assigned"
        parts.append(label + (" “" + _clip(r["text"], 88) + "”" if r["text"] else ""))
        cited.append(r)
    if actions:
        parts.append("Tools used · " + ", ".join(_clip(r["text"], 46) for r in actions))
        cited.extend(actions)
    if root_card and report:
        # The stage already quotes the root's outcome. Report a different
        # observable contribution here, e.g. its dispatch or an interim update.
        previous = [m for m in _messages(rows) if m["seq"] < report["seq"] and m["text"] != report["text"]]
        if tasks or actions:
            report = None
        elif previous:
            report = previous[-1]
    if report:
        label = ("Reply" if report.get("phase") == "final_answer" else
                 "Partial reply" if report["type"] == "assistant.delta" else "Progress update")
        parts.append(label + " “" + _clip(report["text"], 176) + "”")
        cited.append(report)
    elif any(r["type"] == "note" and r["text"] for r in rows):
        note = next(r for r in reversed(rows) if r["type"] == "note" and r["text"])
        parts.append("Note “" + _clip(note["text"], 132) + "”")
        cited.append(note)
    if not parts:
        parts = [_activity(rows[-1])]
        cited = [rows[-1]]
    return "\n".join(parts), cited


def _phase_cuts(rows, root):
    """Use explicit changes of request first, subdividing long work at observed milestones."""
    requests = _requests([r for r in rows if r["session"] == root])
    times = [rows[0]["ms"]]
    times.extend(r["ms"] for r in requests[1:])
    times = sorted(set(times))
    if len(times) >= _MAX_PHASES:
        return {t: "goal" for t in _sample(times, _MAX_PHASES)}
    cuts = {t: "goal" for t in times}
    epochs = defaultdict(list)
    for r in rows:
        epochs[times[bisect_right(times, r["ms"]) - 1]].append(r)
    candidates = []
    for start, segment in epochs.items():
        duration = segment[-1]["ms"] - start
        if len(segment) < 5 or (duration < 360_000 and len(segment) < 110 and len(times) > 1):
            continue
        work = [r for r in segment if r["kind"] in ("user", "assistant", "tool") and r["text"]]
        if len(work) < 5:
            continue
        seen = set()
        for i, r in enumerate(work):
            if i < 2 or r["ms"] == start:
                continue
            reason, score = None, 0
            if r["session"] != root or r.get("delegation"):
                reason, score = "collaboration", 5
            elif r["kind"] == "tool" and _TEST.search(r["text"]):
                reason, score = "verification", 4
            elif r["kind"] == "tool" and _EDIT.search(r["text"]):
                reason, score = "edit", 3
            elif r.get("phase") == "final_answer":
                # A final answer closes the work it describes, even after a
                # long tool call; it is not a new phase on its own.
                continue
            if reason in seen:
                reason = None
            if reason:
                seen.add(reason)
            elif r["ms"] - work[i - 1]["ms"] >= 30 * 60_000:
                reason, score = "resumed", 4
            elif (r["session"] == root and r["kind"] == "assistant" and
                  r["type"] == "item.completed" and r.get("phase") == "commentary" and i >= 5):
                reason, score = "progress", 2
            if reason:
                candidates.append((score, r["ms"], start, segment[-1]["ms"], reason))
    for _, when, start, end, reason in sorted(candidates, key=lambda c: (-c[0], c[1])):
        if len(cuts) >= _MAX_PHASES:
            break
        # Cluster nearby handoffs/tool transitions rather than splitting one burst.
        gap = min(120_000, max(5_000, (end - start) // 18))
        if all(abs(when - other) >= gap for other in cuts) and end - when >= gap:
            cuts[when] = reason
    return cuts


def _topic(request, report):
    # For a question, a complete short answer often describes the stage better
    # than a question cut in half. Keep imperatives as requests, including
    # their object, rather than turning a requested outcome into a claim.
    request = _REQUEST_PREFIX.sub("", request) or request
    if report and report.get("phase") == "final_answer" and _QUESTION.search(request):
        sentence = _SENTENCE_END.split(report["text"], maxsplit=1)[0]
        sentence = _ANSWER_PREFIX.sub("", sentence)
        if 9 <= len(sentence) <= 66 and not sentence.endswith((":", "\uff1a")) and "://" not in sentence:
            return sentence
    sentence = _SENTENCE_END.split(request, maxsplit=1)[0].strip()
    if 5 <= len(sentence) <= 72:
        return sentence
    clauses = [c.strip() for c in re.split(r"[;\uff0c\uff1b]|,\s+", sentence) if c.strip()]
    for clause in clauses:
        if 7 <= len(clause) <= 64:
            return clause
    return _clip(sentence or request, 66)


def _activity_title(rows, report, uncertain):
    """A child often starts with tools and reports, without a visible user request."""
    if report and report["type"] != "assistant.delta":
        text = _SENTENCE_END.split(report["text"], maxsplit=1)[0].strip()
        if text and "://" not in text and not text.endswith((":", "\uff1a")):
            return _clip(text, 52)
    subject = next((r.get("taskName") for r in rows if r.get("delegation") and r.get("taskName")), None)
    if subject:
        return "Task assignment · " + _clip(subject, 42)
    actions = _tools(rows, include_generic=True)
    if actions:
        return "Tool activity · " + _clip(", ".join(r["text"] for r in actions), 42)
    boundary = next((r for r in reversed(rows) if r["type"] in _BOUNDARIES), None)
    if boundary:
        return _activity(boundary)
    return "Archived history" if uncertain else "Session history"


def _roles(grouped, root, names, uncertain):
    agents = []
    for sid in sorted(grouped, key=lambda s: (s != root, grouped[s][0]["ms"], s)):
        text, cited = _work(grouped[sid], uncertain, root_card=(sid == root))
        agents.append({"session": sid, "name": names[sid], "text": text, "refs": _refs(cited)})
    return agents


def _phase(rows, root, names, reason, uncertain):
    grouped = defaultdict(list)
    for row in rows:
        grouped[row["session"]].append(row)
    root_rows = grouped.get(root, [])
    requests = _requests(root_rows)
    report = _reply(root_rows)
    clue = next((r for r in rows if r["ms"] == rows[0]["ms"] and r["text"]), rows[0])
    title_label = None
    if reason == "goal" and requests:
        title = _topic(requests[0]["text"], report if len(requests) == 1 else None)
    else:
        title = {"collaboration": "Subagent collaboration", "verification": "Verification", "edit": "Edits",
                 "resumed": "Work resumed", "progress": "Progress update"}.get(reason, "")
        if not title:
            title = _activity_title(root_rows or rows, report, uncertain)
        if reason == "collaboration":
            workers = [names[sid] for sid in grouped if sid != root]
            if workers:
                title += " · " + _clip(", ".join(workers[:2]), 42)
        if (reason in ("progress", "resumed") and clue["kind"] in ("assistant", "user")
                and clue["type"] != "assistant.delta" and clue["text"]):
            # Keep generated labels out of navigation and preserve literal title text.
            title_label, title = title, _clip(clue["text"], 34)
    agents = _roles(grouped, root, names, uncertain)
    parts, cited = [], []
    for request in _sample(requests, 2):
        parts.append(_request_label(request, uncertain) + " “" + _clip(request["text"], 128) + "”")
        cited.append(request)
    if report:
        label = "Archived message" if uncertain else (
            "Main agent reply" if report.get("phase") == "final_answer" else "Main agent update")
        parts.append(label + " “" + _clip(report["text"], 196) + "”")
        cited.append(report)
    if not parts:
        by = root if root_rows else rows[0]["session"]
        desc, cited = _work(grouped[by], uncertain)
        parts = [names[by] + " · " + desc]
    phase = {"title": title, "start": rows[0]["at"], "text": "\n".join(parts),
             "refs": _refs(cited), "agents": agents}
    if title_label:
        phase["titleLabel"] = title_label
    return phase


def _ms(dt):
    return int(dt.replace(microsecond=0).timestamp()) * 1000 + dt.microsecond // 1000


def _prepare(model, observations):
    from .session_tree import _date

    root = model["root"]
    uncertain = bool(model.get("ownershipUncertain"))
    names = {a["id"]: a.get("name") or a["id"] for a in model["agents"]}
    names[root] = "Archived history" if uncertain else "Main agent"
    rows = []
    for observation in observations:
        dt = _date(observation["at"])
        raw = observation.get("text") or ""
        entry = dict(observation, dt=dt, ms=_ms(dt), text=_plain(raw))
        if observation["type"] == "assistant.delta":
            entry["spaceBefore"] = observation.get("spaceBefore") or raw[:1].isspace()
            entry["spaceAfter"] = observation.get("spaceAfter") or raw[-1:].isspace()
        rows.append(entry)
    rows.sort(key=lambda r: (r["dt"], r["session"] != root, r["session"], r["seq"]))
    return rows, root, names, uncertain


def phase_agents(model, observations, starts):
    """Return work by thread for each supplied timeline interval, including empty ones."""
    from .session_tree import _date

    rows, root, names, uncertain = _prepare(model, observations)
    boundaries = [_date(start) for start in starts]
    if boundaries != sorted(boundaries):
        raise ValueError("phase starts must be ordered")
    segments = [defaultdict(list) for _ in boundaries]
    for row in rows:
        index = bisect_right(boundaries, row["dt"]) - 1
        if index >= 0:
            segments[index][row["session"]].append(row)
    return [_roles(grouped, root, names, uncertain) for grouped in segments]


def automatic_story(model, observations, *, title=""):
    """Summarize exactly the observations supplied for the selected recording."""
    rows, root, names, uncertain = _prepare(model, observations)
    summary, phases = [], []
    subtitle = ("The log contains multiple native session headers. "
                "Some messages may have been inherited from the parent thread." if uncertain else "")
    story = {"title": title or root, "subtitle": subtitle, "mode": "automatic",
             "summary": summary, "phases": phases}
    if not rows:
        summary.append({"heading": "Coverage", "text": "This version has no public events to review.", "refs": []})
        return story
    cuts = _phase_cuts(rows, root)
    starts = sorted(cuts)
    segments = [[] for _ in starts]
    grouped = defaultdict(list)
    for r in rows:
        segments[bisect_right(starts, r["ms"]) - 1].append(r)
        grouped[r["session"]].append(r)
    for start, segment in zip(starts, segments):
        phases.append(_phase(segment, root, names, cuts[start], uncertain))

    def add(heading, pieces):
        if pieces:
            summary.append({"heading": heading, "text": "\n".join(text for text, _ in pieces),
                            "refs": _refs([r for _, r in pieces])})

    own = grouped.get(root, [])
    requests = _sample(_requests(own), 3)
    unverified = requests and all(r.get("origin") == "submitted_prompt_unverified" for r in requests)
    heading = "Submitted input" if unverified else "Session goals"
    add("Archived input" if uncertain else heading, [
        (_request_label(r, uncertain) + " “" + _clip(r["text"], 170) + "”", r) for r in requests])
    messages = _messages(own)
    reports = [r for r in messages if r.get("phase") == "final_answer"]
    if messages and (not reports or messages[-1]["seq"] != reports[-1]["seq"]):
        reports.append(messages[-1])
    add("Archived replies and updates" if uncertain else "Main agent results and progress",
        [(_clip(r["text"], 245), r) for r in _sample(reports, 4)])
    contributions = []
    for sid, items in grouped.items():
        if sid == root:
            continue
        r = _reply(items)
        if r:
            text = "Reply" if r.get("phase") == "final_answer" else "Progress update"
            contributions.append((names[sid] + " · " + text + " “" + _clip(r["text"], 142) + "”", r))
        else:
            # A child with only a task or tool record has no reported result.
            task = _requests(items)
            r = task[-1] if task else next((row for row in reversed(items) if row["kind"] == "tool"), items[-1])
            text = "Task received “" + _clip(r["text"], 105) + "”" if task else _activity(r)
            contributions.append((names[sid] + " · " + text, r))
    add("Subagent activity" if len(contributions) <= 5 else "Selected subagent activity", _sample(contributions, 5))
    if not reports and not contributions:
        text, cited = _work(own or rows, uncertain)
        if not requests or any(r["kind"] != "user" for r in cited):
            summary.append({"heading": "Recorded activity", "text": text, "refs": _refs(cited)})
    latest = next((r for r in reversed(own) if r["type"] in _BOUNDARIES or
                   r["kind"] in ("user", "assistant", "tool")), None)
    if latest and latest["type"] in _BOUNDARIES and latest["type"] != "session.started":
        add("Last recorded status", [(names[root] + " · " + _activity(latest), latest)])
    elif latest and model.get("source") != "claude-recall":
        start = next((r for r in reversed(own) if r["type"] in _BOUNDARIES), None)
        if requests and (not messages or requests[-1]["seq"] > messages[-1]["lastSeq"]):
            add("Last recorded status", [("No assistant reply has been recorded since the latest input.", requests[-1])])
        elif start and start["type"] == "turn.started":
            add("Last recorded status", [("The turn started, but no turn end was recorded.", start)])
    return story
