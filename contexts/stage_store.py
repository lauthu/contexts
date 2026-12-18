"""Publish a task's stage review separately from its parent and original journal."""

from datetime import datetime, timezone
import fcntl
from hashlib import sha256
from pathlib import Path

from . import semantic_store as store, task_store
from .session_tree import _date, _iso
from .store import _encode


def task_rows(model, task):
    """Select only the owning task's rows, in the same order as the viewer."""
    root = model["root"]
    requests = set(task["requests"])
    order = {a["id"]: i for i, a in enumerate(model["agents"], 1)}
    order[root] = 0
    rows = [(a["id"], e) for a in model["agents"] for e in a["events"]
            if e.get("taskRequest") in requests]
    rows.sort(key=lambda row: (_date(row[1]["at"]), order[row[0]], row[1]["seq"]))
    return rows


def fingerprint(task, rows, index):
    """Bind the review to the task, its membership and even uncited events."""
    digest = sha256(_encode(task))
    for sid, e in rows:
        digest.update(_encode([sid, e["seq"], e["taskRequest"]]))
        digest.update(index[sid].digest(e["seq"]))
    return digest.hexdigest()


def _validated(stages, root, rows, index, *, loading=False):
    if not isinstance(stages, list) or len(stages) < 2:
        raise ValueError("Expected at least two stages")
    positions = {e["seq"]: pos for pos, (sid, e) in enumerate(rows) if sid == root}
    starts = [stage.get("start") if isinstance(stage, dict) else None for stage in stages]
    if any(type(n) is not int or n not in positions for n in starts) or starts[0] != next(iter(positions)):
        raise ValueError("Invalid stage boundary")
    # A child lane can have metadata before the first main event.
    cuts = [0] + [positions[n] for n in starts[1:]] + [len(rows)]
    if any(left >= right for left, right in zip(cuts, cuts[1:])):
        raise ValueError("Overlapping or unordered stages")
    checked = []
    for stage, left, right in zip(stages, cuts, cuts[1:]):
        sources = {(sid, e["seq"]): index[sid].digest(e["seq"]) for sid, e in rows[left:right]}
        summary = task_store.validated_claim(stage.get("summary"), sources, loading=loading)
        checked.append(dict(start=stage["start"], title=store._text(stage.get("title")), summary=summary))
    return checked, cuts


def _read(folder, name, sid):
    doc = store._read_json(folder, name)
    if (not isinstance(doc, dict) or type(doc.get("version")) is not int or doc["version"] != 1
            or doc.get("selection") != store._selection(sid) or not isinstance(doc.get("tasks"), dict)):
        raise ValueError("Invalid stage review document")
    return doc


def _read_or_new(folder, name, sid):
    try:
        return _read(folder, name, sid)
    except FileNotFoundError:
        return dict(version=1, selection=store._selection(sid), tasks={})


def _entry(sid, task, rows, index, stages):
    checked, _ = _validated(stages, sid, rows, index)
    return dict(fingerprint=fingerprint(task, rows, index), stages=checked,
                generatedAt=_iso(datetime.now(timezone.utc)), generator="Codex")


def save_stages(root, sid, task, rows, index, stages):
    return save_batch(root, sid, index, [(task, rows, stages)])


def _current(entry, digest, sid, rows, index):
    """A damaged entry must not block regeneration of a task shown as flat."""
    if (not isinstance(entry, dict) or entry.get("generator") != "Codex"
            or entry.get("fingerprint") != digest):
        return None
    try:
        _date(entry["generatedAt"])
        checked = _validated(entry["stages"], sid, rows, index, loading=True)
        _encode(checked[0])
        return checked
    except store._INVALID:
        return None


def save_batch(root, sid, index, reviews, *, preserve_current=False):
    """Check all new reviews before replacing a single archive file."""
    name = task_store._filename(sid, stages=True)
    updates, sources = {}, {}
    for task, rows, stages in reviews:
        key = str(task["requests"][0])
        sources[key] = rows
        updates[key] = _entry(sid, task, rows, index, stages)
    with store._directory(root) as folder:
        fcntl.flock(folder, fcntl.LOCK_EX)
        doc = _read_or_new(folder, name, sid)
        for key, entry in updates.items():
            prior = doc["tasks"].get(key)
            if preserve_current and _current(prior, entry["fingerprint"], sid, sources[key], index):
                raise ValueError("Stage review already exists for this task, previous reviews unchanged")
        doc["tasks"].update(updates)
        store._write_json(folder, name, doc)
    return Path(root) / ".semantic" / name


def bind_stages(root, model, index, review):
    """Only annotate the in-memory projection after validating the entire task."""
    sid = model["root"]
    try:
        name = task_store._filename(sid, stages=True)
        with store._directory(root) as folder:
            doc = _read(folder, name, sid)
    except store._INVALID:
        return
    for task in review["tasks"]:
        entry = doc["tasks"].get(str(task["requests"][0]))
        if entry is None:
            continue
        rows = task_rows(model, task)
        checked = _current(entry, fingerprint(task, rows, index), sid, rows, index)
        if not checked:
            continue
        stages, cuts = checked
        task["stages"] = stages
        for stage, left, right in zip(stages, cuts, cuts[1:]):
            for _, e in rows[left:right]:
                e["stageStart"] = stage["start"]
