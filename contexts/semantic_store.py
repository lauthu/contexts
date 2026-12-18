"""Private, replaceable Codex reviews bound to an exact, public event projection."""

from bisect import bisect_right
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import stat

from .session_tree import _UUID, _date, _iso
from .store import _DIRECTORY, _encode
from .viewer_detail import _clean
from .views import _replace


_MAX_BYTES = 2 * 1024 * 1024
_INVALID = (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError)


def _filename(sid, *, subagents=False):
    if not isinstance(sid, str) or not _UUID.fullmatch(sid):
        raise ValueError("invalid semantic review session")
    return sid + (".subagents.json" if subagents else ".json")


@contextmanager
def _directory(root, create=False):
    base = os.open(root, _DIRECTORY)
    try:
        if create:
            try:
                os.mkdir(".semantic", mode=0o700, dir_fd=base)
            except FileExistsError:
                pass
            else:
                os.fsync(base)
        folder = os.open(".semantic", _DIRECTORY, dir_fd=base)
    finally:
        os.close(base)
    try:
        yield folder
    finally:
        os.close(folder)


def _check_file(info):
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("review must be a regular file with a single link")


def review_stamp(root, sid, *, subagents=False):
    """Notice newly generated or removed artifacts without invalidating pinned views."""
    try:
        with _directory(root) as folder:
            info = os.stat(_filename(sid, subagents=subagents), dir_fd=folder, follow_symlinks=False)
            _check_file(info)
            return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns
    except _INVALID:
        return None


def _selection(sid):
    return dict(context="codex-" + sid, session=sid, source="native", edition="latest")


def _read_json(folder, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    with os.fdopen(fd, "rb") as stream:
        _check_file(os.fstat(fd))
        raw = stream.read(_MAX_BYTES + 1)
    if len(raw) > _MAX_BYTES:
        raise ValueError("review too large")
    return json.loads(raw)


def _write_json(folder, name, doc):
    data = _encode(doc) + b"\n"
    if len(data) > _MAX_BYTES:
        raise ValueError("review too large")
    try:
        _check_file(os.stat(name, dir_fd=folder, follow_symlinks=False))
    except FileNotFoundError:
        pass
    _replace(folder, name, data.decode("utf-8"))
    os.fsync(folder)


def _read(root, sid):
    with _directory(root) as folder:
        doc = _read_json(folder, _filename(sid))
    if (not isinstance(doc, dict) or doc["version"] != 1 or doc["selection"] != _selection(sid)
            or doc["generator"] != "Codex" or not isinstance(doc["generatedAt"], str)):
        raise ValueError("invalid review metadata")
    _date(doc["generatedAt"])
    return doc


def review_available(root, sid):
    """Only a navigation hint on the older, curated edition. Never use its events here."""
    try:
        _read(root, sid)
        return True
    except _INVALID:
        return False


def _text(value, limit=200):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError("invalid review text")
    return _clean(value.strip())


def projection_digest(model, index):
    """Identify a review's input independently of the generation and request times."""
    starts = [phase["start"] for phase in model["story"]["phases"]]
    # Leave capture time and cache tokens out. Bind even uncited entries, including
    # ownership, normalized time and the original bytes of each visible event.
    fingerprint = sha256(_encode([model["selection"], starts]))
    for agent in sorted(model["agents"], key=lambda a: a["id"]):
        thread = agent["id"]
        fingerprint.update(_encode([thread, agent["parent"], agent["name"]]))
        for event in agent["events"]:
            seq = event["seq"]
            fingerprint.update(_encode([seq, event["at"], event["kind"]]))
            fingerprint.update(index[thread].digest(seq))
    return fingerprint.hexdigest()


def _validated(model, index, review, *, loading=False):
    sid = model["root"]
    if model["selection"] != _selection(sid):
        raise ValueError("semantic reviews require native/latest")
    starts = [phase["start"] for phase in model["story"]["phases"]]
    if (not starts or not isinstance(review, dict) or not isinstance(review.get("phases"), list)
            or len(review["phases"]) != len(starts)):
        raise ValueError("review does not cover the current phases")
    boundaries = [_date(start) for start in starts]
    digest = projection_digest(model, index)
    times = {(agent["id"], event["seq"]): event["at"]
             for agent in model["agents"] for event in agent["events"]}
    if len(times) != model["eventCount"] or (loading and review["fingerprint"] != digest):
        raise ValueError("review no longer matches journal content")

    def claim(item, phase=None):
        if not isinstance(item, dict):
            raise ValueError("invalid review claim")
        refs = item.get("refs")
        if not isinstance(refs, list) or not 1 <= len(refs) <= 24:
            raise ValueError("expected 1 to 24 references")
        validated = []
        for ref in refs:
            if not isinstance(ref, dict):
                raise ValueError("invalid review reference")
            thread, seq = ref.get("session"), ref.get("seq")
            if (not isinstance(thread, str) or type(seq) is not int or seq < 1
                    or (thread, seq) not in times):
                raise ValueError("review cites an event outside this view")
            if phase is not None and bisect_right(boundaries, _date(times[thread, seq])) - 1 != phase:
                raise ValueError("review cites an event outside this phase")
            checksum = index[thread].digest(seq).hex()
            if (loading or "sha256" in ref) and ref.get("sha256") != checksum:
                raise ValueError("review citation digest mismatch")
            address = dict(session=thread, seq=seq, sha256=checksum)
            if address in validated:
                raise ValueError("duplicate review citation")
            validated.append(address)
        return dict(text=_text(item.get("text"), 4000), refs=validated)

    phases = []
    for i, entry in enumerate(review["phases"]):
        if not isinstance(entry, dict) or entry.get("start") != starts[i]:
            raise ValueError("review phase boundary mismatch")
        stage = dict(start=starts[i], title=_text(entry.get("title")), goal=claim(entry.get("goal"), i))
        for field in ("decision", "failure", "conclusion"):
            stage[field] = claim(entry[field], i) if entry.get(field) is not None else None
        phases.append(stage)
    result = dict(title=_text(review.get("title")), overview=claim(review.get("overview")), phases=phases)
    return result, digest


def save_review(records_root, model, index, review):
    """Only replace the previous artifact after all claims and their sources validate."""
    name = _filename(model["root"])
    body, digest = _validated(model, index, review)
    doc = dict(body, version=1, selection=model["selection"], fingerprint=digest,
               generator="Codex", generatedAt=_iso(datetime.now(timezone.utc)), eventCount=model["eventCount"])
    with _directory(records_root, create=True) as folder:
        fcntl.flock(folder, fcntl.LOCK_EX)
        _write_json(folder, name, doc)
    return Path(records_root) / ".semantic" / name


def load_review(records_root, model, index):
    """An absent, malformed or stale optional review leaves the automatic story intact."""
    try:
        doc = _read(records_root, model["root"])
        if type(doc["eventCount"]) is not int or doc["eventCount"] != model["eventCount"]:
            return None
        body, _ = _validated(model, index, doc, loading=True)
        result = dict(body, generatedAt=doc["generatedAt"], generator=doc["generator"], eventCount=doc["eventCount"])
        _encode(result)  # Reject invalid Unicode before the viewer serializes its whole response.
        return result
    except _INVALID:
        return None
