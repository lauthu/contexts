"""Resolve a single owned worker turn and its parent assignments."""

from .session_tree import _date


def _worker(model, key):
    workers = [a for a in model["agents"] if a["id"] != model["root"]]
    matches = [a for a in workers if a["id"] == key] or [a for a in workers if a["name"] == key]
    if len(matches) != 1:
        raise ValueError("Select a unique subagent in this session by thread ID or name")
    return matches[0]


def select_turn(model, key, seq):
    """Allow the caller to identify the turn by an event, e.g. its final reply."""
    agent = _worker(model, key)
    previous = None
    for event in sorted(agent["events"], key=lambda e: e["seq"]):
        if event["type"] == "turn.started":
            previous = event["seq"]
        if event["seq"] == seq and previous is not None:
            return turn_scope(model, agent["id"], previous)
        if event["type"] == "turn.completed":
            previous = None
    raise ValueError("Select a visible event inside the subagent turn")


def turn_scope(model, worker, start_seq):
    """Return a stable scope independent of the session's automatic phases."""
    if type(start_seq) is not int or start_seq < 1:
        raise ValueError("Invalid worker turn start")
    agent = _worker(model, worker)
    if agent["id"] != worker or not agent.get("parent"):
        raise ValueError("Expected a worker thread ID")
    parent = next((a for a in model["agents"] if a["id"] == agent["parent"]), None)
    if not parent:
        raise ValueError("Missing parent thread")
    rows = sorted(agent["events"], key=lambda e: e["seq"])
    start = next((i for i, e in enumerate(rows) if e["seq"] == start_seq), None)
    if start is None or rows[start]["type"] != "turn.started":
        raise ValueError("Missing original turn start")
    end = next((i for i in range(start+1, len(rows))
                if rows[i]["type"] in ("turn.started", "turn.completed")), None)
    if end is None or rows[end]["type"] != "turn.completed":
        raise ValueError("A subagent review needs a recorded turn end")
    prior = next((_date(e["at"]) for e in reversed(rows[:start])
                  if e["type"] in ("turn.started", "turn.completed")), None)
    replies = [e for e in rows[start+1:end] if e["kind"] == "assistant" and e.get("message")
               and e["type"] != "assistant.delta" and e.get("phase") in ("final_answer", None)]
    reply = replies[-1] if replies else None
    first, last = _date(rows[start]["at"]), _date((reply or rows[end])["at"])
    # Keep the latest dispatch before this turn and any follow-ups within it.
    # Names are a fallback only when a call lacks a recorded peer.
    assignments = []
    unique = sum(a["name"] == agent["name"] for a in model["agents"] if a["id"] != model["root"]) == 1
    for event in parent["events"]:
        if event.get("unsentSeq") or not (event.get("taskName") or event.get("taskText")
                                           or event.get("transfer") == "assign"):
            continue
        peer = event.get("peerId")
        if not peer and (event.get("taskName") == worker or unique and event.get("taskName") == agent["name"]):
            peer = worker
        if peer != worker:
            continue
        at = _date(event["at"])
        if (prior and at <= prior) or at > last:
            continue
        if at <= first:
            assignments.clear()
        assignments.append({"session": parent["id"], "seq": event["seq"]})
    if not assignments and not reply:
        raise ValueError("No visible assignment or reply for this turn")
    return dict(worker=worker, startSeq=start_seq, endSeq=rows[end]["seq"],
                replySeq=reply["seq"] if reply else None, assignments=assignments)
