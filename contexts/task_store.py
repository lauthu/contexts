"""Cited task summaries tied to the reviewed prefix of each native thread."""

from datetime import datetime, timezone
import fcntl
from hashlib import sha256
import os
from pathlib import Path

from . import semantic_store as store
from .session_tree import _UUID, _date, _iso
from .store import _encode


def _filename(sid, *, stages=False):
    if not isinstance(sid, str) or not _UUID.fullmatch(sid):
        raise ValueError("invalid task review session")
    return sid + (".stages.json" if stages else ".tasks.json")


def _stamp(folder, name):
    try:
        info = os.stat(name, dir_fd=folder, follow_symlinks=False)
    except FileNotFoundError:
        return None
    store._check_file(info)
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def review_stamp(root, sid, *, stages=False):
    try:
        with store._directory(root) as folder:
            return _stamp(folder, _filename(sid, stages=stages))
    except store._INVALID:
        return None


def coverage(model):
    """Sequence numbers, not timestamps, delimit each thread's journal prefix."""
    return {a["id"]: max(e["seq"] for e in a["events"]) for a in model["agents"] if a["events"]}


def _sources(model, index, limits):
    root = model["root"]
    if model["selection"] != store._selection(root):
        raise ValueError("task reviews require native/latest")
    agents = {a["id"]: a for a in model["agents"]}
    if not isinstance(limits, dict) or root not in limits or limits.keys() - agents.keys():
        raise ValueError("missing reviewed thread")
    fingerprint = sha256(_encode([model["selection"], limits]))
    sources, requests, latest = {}, set(), None
    for sid, last in sorted(limits.items()):
        if not _UUID.fullmatch(sid) or type(last) is not int or last < 1:
            raise ValueError("invalid thread coverage")
        agent = agents[sid]
        # The main session title may change as new turns arrive.
        fingerprint.update(_encode([sid, agent["parent"], agent["name"] if sid != root else None]))
        rows = {e["seq"]: e for e in agent["events"] if e["seq"] <= last}
        if last not in rows or rows.keys() != {seq for seq in index[sid] if seq <= last}:
            raise ValueError("incomplete task review prefix")
        for seq, event in sorted(rows.items()):
            digest = index[sid].digest(seq)
            fingerprint.update(_encode([seq, event["at"], event["kind"]]))
            fingerprint.update(digest)
            sources[sid, seq] = digest
            if sid == root and event["kind"] == "user":
                requests.add(seq)
            at = _date(event["at"])
            if latest is None or at > latest:
                latest = at
    return fingerprint.hexdigest(), sources, requests, _iso(latest)


def prefix_digest(model, index, limits):
    """Compare the same reviewed inputs before and after a model call."""
    return _sources(model, index, limits)[0]


def validated_claim(item, sources, *, loading=False, max_refs=24):
    refs = item.get("refs") if isinstance(item, dict) else None
    if not isinstance(refs, list) or not 1 <= len(refs) <= max_refs:
        raise ValueError(f"expected 1 to {max_refs} references")
    checked, seen = [], set()
    for ref in refs:
        if not isinstance(ref, dict):
            raise ValueError("invalid task review citation")
        sid, seq = ref.get("session"), ref.get("seq")
        if not isinstance(sid, str) or type(seq) is not int or (sid, seq) not in sources:
            raise ValueError("citation outside reviewed events")
        checksum = sources[sid, seq].hex()
        if (loading or "sha256" in ref) and ref.get("sha256") != checksum:
            raise ValueError("task citation digest mismatch")
        if (sid, seq) in seen:
            raise ValueError("duplicate task review citation")
        seen.add((sid, seq))
        checked.append(dict(session=sid, seq=seq, sha256=checksum))
    return dict(text=store._text(item.get("text"), 4000), refs=checked)


def _validated(review, sources, requests, workers, *, loading=False):
    def claim(item):
        return validated_claim(item, sources, loading=loading)

    if not isinstance(review, dict) or not isinstance(review.get("tasks"), list) or not review["tasks"]:
        raise ValueError("expected task summaries")
    tasks, assigned, covered = [], set(), set()
    for task in review["tasks"]:
        if not isinstance(task, dict) or not isinstance(task.get("workers"), list):
            raise ValueError("invalid task summary")
        group = task.get("requests")
        if not isinstance(group, list) or not group:
            raise ValueError("each task needs a main user request")
        for seq in group:
            if type(seq) is not int or seq not in requests or seq in assigned:
                raise ValueError("unknown or repeated main user request")
            assigned.add(seq)
        entries = {}
        for worker in task["workers"]:
            sid = worker.get("worker") if isinstance(worker, dict) else None
            if not isinstance(sid, str) or sid not in workers or sid in entries:
                raise ValueError("unknown or repeated task worker")
            # Worker citations are assembled locally from every reported turn.
            # A long-running worker can legitimately have more than 24 reports.
            summary = validated_claim(worker.get("summary"), sources, loading=loading, max_refs=len(sources))
            if not any(ref["session"] == sid for ref in summary["refs"]):
                raise ValueError("worker summary needs evidence from that worker")
            entries[sid] = dict(worker=sid, summary=summary)
        covered.update(entries)
        tasks.append(dict(title=store._text(task.get("title")), requests=sorted(group),
                          summary=claim(task.get("summary")), workers=list(entries.values())))
    if assigned != requests or covered != workers:
        raise ValueError("missing main user requests or worker summaries")
    tasks.sort(key=lambda task: task["requests"][0])
    return dict(title=store._text(review.get("title")), overview=claim(review.get("overview")), tasks=tasks)


def _document(model, index, review, language):
    sid = model["root"]
    limits = coverage(model)
    digest, sources, requests, latest = _sources(model, index, limits)
    body = _validated(review, sources, requests, limits.keys() - {sid})
    doc = dict(body, version=1, selection=model["selection"], fingerprint=digest, coverage=limits,
               generatedAt=_iso(datetime.now(timezone.utc)), generator="Codex",
               coveredAt=latest, eventCount=len(sources))
    if language:
        doc["language"] = language
    return doc


def save_review(root, model, index, review, *, language=None):
    """Publish only after checking the complete frozen projection and all citations."""
    name = _filename(model["root"])
    doc = _document(model, index, review, language)
    with store._directory(root, create=True) as folder:
        fcntl.flock(folder, fcntl.LOCK_EX)
        store._write_json(folder, name, doc)
    return Path(root) / ".semantic" / name


def _checked(model, index, doc):
    if (not isinstance(doc, dict) or type(doc["version"]) is not int or doc["version"] != 1
            or doc["selection"] != model["selection"] or doc["generator"] != "Codex"):
        raise ValueError("Invalid task review metadata")
    _date(doc["generatedAt"])
    limits = doc["coverage"]
    digest, sources, requests, latest = _sources(model, index, limits)
    if (doc["fingerprint"] != digest or doc["coveredAt"] != latest
            or type(doc["eventCount"]) is not int or doc["eventCount"] != len(sources)):
        raise ValueError("Task review no longer matches journal content")
    body = _validated(doc, sources, requests, limits.keys() - {model["root"]}, loading=True)
    total = sum(len(a["events"]) for a in model["agents"])
    result = dict(body, generator="Codex", generatedAt=doc["generatedAt"], coverage=limits,
                  coveredAt=latest, eventCount=len(sources), newEventCount=total - len(sources))
    if "language" in doc:
        result["language"] = store._text(doc["language"])
        # Stage fingerprints include the owning task. A language change
        # invalidates old stages even if the task is all technical names.
        for task in result["tasks"]:
            task["language"] = result["language"]
    _encode(result)
    return result


def load_review(root, model, index):
    """Keep a review visible across appends and flag events beyond its coverage."""
    try:
        with store._directory(root) as folder:
            doc = store._read_json(folder, _filename(model["root"]))
        return _checked(model, index, doc)
    except store._INVALID:
        return None
