"""Private Codex reviews of individual worker turns in a native session tree."""

from datetime import datetime, timezone
import fcntl
from hashlib import sha256
from pathlib import Path

from . import semantic_store as store
from .session_tree import _UUID, _date, _iso
from .store import _encode
from .subagent_scope import turn_scope


_SECTIONS = ("goal", "approach", "issues", "outcome")


def review_stamp(root, root_sid):
    return store.review_stamp(root, root_sid, subagents=True)


def _key(scope):
    return f'{scope["worker"]}/{scope["startSeq"]}'


def _sources(model, index, scope):
    """Bind assignment records and every visible worker row, including uncited ones."""
    root = model["root"]
    if not isinstance(root, str) or not _UUID.fullmatch(root) or model["selection"] != store._selection(root):
        raise ValueError("subagent reviews require native/latest")
    if not isinstance(scope, dict):
        raise ValueError("invalid turn scope")
    worker, start = scope.get("worker"), scope.get("startSeq")
    if (not isinstance(worker, str) or not _UUID.fullmatch(worker) or worker == root
            or type(start) is not int or start < 1):
        raise ValueError("invalid worker or start sequence")
    # Canonical JSON comparison also rejects boolean and float sequence numbers.
    if _encode(scope) != _encode(turn_scope(model, worker, start)):
        raise ValueError("worker turn no longer matches the recording")

    assignments = {(r["session"], r["seq"]) for r in scope["assignments"]}
    if any(not isinstance(sid, str) or not _UUID.fullmatch(sid) or type(seq) is not int or seq < 1
           for sid, seq in assignments):
        raise ValueError("invalid assignment address")
    relevant = {worker} | {sid for sid, _ in assignments}
    fingerprint = sha256(_encode([model["selection"], scope]))
    sources = {}
    for agent in sorted(model["agents"], key=lambda a: a["id"]):
        sid = agent["id"]
        if sid not in relevant:
            continue
        fingerprint.update(_encode([sid, agent["parent"]]))
        for row in agent["events"]:
            seq = row["seq"]
            if (sid, seq) not in assignments and not (sid == worker and start <= seq <= scope["endSeq"]):
                continue
            digest = index[sid].digest(seq)
            fingerprint.update(_encode([seq, row["at"], row["kind"], row["type"]]))
            fingerprint.update(digest)
            sources[sid, seq] = digest.hex()
    if not assignments.issubset(sources) or (worker, start) not in sources or (worker, scope["endSeq"]) not in sources:
        raise ValueError("incomplete turn evidence")
    return fingerprint.hexdigest(), sources


def scope_digest(model, index, scope):
    """Compare the same turn before and after generation, allowing later work."""
    return _sources(model, index, scope)[0]


def _validated(review, sources, *, loading=False):
    def claim(item):
        if not isinstance(item, dict):
            raise ValueError("invalid review claim")
        refs = item.get("refs")
        if not isinstance(refs, list) or not 1 <= len(refs) <= 24:
            raise ValueError("expected 1 to 24 references")
        verified = []
        for ref in refs:
            if not isinstance(ref, dict):
                raise ValueError("invalid review reference")
            sid, seq = ref.get("session"), ref.get("seq")
            if not isinstance(sid, str) or type(seq) is not int or seq < 1 or (sid, seq) not in sources:
                raise ValueError("review cites an event outside this worker turn")
            digest = sources[sid, seq]
            if (loading or "sha256" in ref) and ref.get("sha256") != digest:
                raise ValueError("review citation digest mismatch")
            address = dict(session=sid, seq=seq, sha256=digest)
            if address in verified:
                raise ValueError("duplicate review citation")
            verified.append(address)
        return {"text": store._text(item.get("text"), 4000), "refs": verified}

    if not isinstance(review, dict) or not review.get("goal"):
        raise ValueError("worker review requires a goal")
    result = {}
    for section in _SECTIONS:
        items = review.get(section)
        if not isinstance(items, list):
            raise ValueError("invalid worker review section")
        result[section] = [claim(item) for item in items]
    return result


def _read(folder, name, sid):
    doc = store._read_json(folder, name)
    if (not isinstance(doc, dict) or type(doc.get("version")) is not int or doc["version"] != 1
            or doc.get("selection") != store._selection(sid) or not isinstance(doc.get("turns"), dict)):
        raise ValueError("invalid subagent review document")
    return doc


def save_review(root, model, index, scope, review):
    """Atomically update a single turn while preserving other workers' reviews."""
    name = store._filename(model["root"], subagents=True)
    fingerprint, sources = _sources(model, index, scope)
    entry = dict(scope=scope, fingerprint=fingerprint, review=_validated(review, sources),
                 generatedAt=_iso(datetime.now(timezone.utc)), generator="Codex")
    with store._directory(root, create=True) as folder:
        # Parallel reviews of different turns must not overwrite one another.
        fcntl.flock(folder, fcntl.LOCK_EX)
        try:
            doc = _read(folder, name, model["root"])
        except FileNotFoundError:
            doc = dict(version=1, selection=model["selection"], turns={})
        doc["turns"][_key(scope)] = entry
        store._write_json(folder, name, doc)
    return Path(root) / ".semantic" / name


def load_reviews(root, model, index):
    """Exclude invalid or stale entries independently of the remaining turns."""
    try:
        name = store._filename(model["root"], subagents=True)
        with store._directory(root) as folder:
            doc = _read(folder, name, model["root"])
    except store._INVALID:
        return []
    result = []
    for key, entry in doc["turns"].items():
        try:
            if not isinstance(entry, dict) or entry.get("generator") != "Codex":
                continue
            _date(entry["generatedAt"])
            scope = entry["scope"]
            if key != _key(scope):
                continue
            fingerprint, sources = _sources(model, index, scope)
            if entry["fingerprint"] != fingerprint:
                continue
            claims = _validated(entry["review"], sources, loading=True)
            view = dict(scope, **claims, generator="Codex", generatedAt=entry["generatedAt"])
            _encode(view)  # Reject malformed Unicode before serializing the whole session.
            result.append(view)
        except store._INVALID:
            continue
    return result
