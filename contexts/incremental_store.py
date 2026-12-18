"""Publish a task review and its changed stages for one frozen session."""

import fcntl
import os

from . import semantic_store as store, stage_store, task_store
from .store import _encode


def _check_size(document):
    if len(_encode(document)) + 1 > store._MAX_BYTES:
        raise ValueError("review too large")


def prepare(model, index, raw_review, language):
    """Return both the file contents and the reader's projection for stage generation."""
    document = task_store._document(model, index, raw_review, language)
    _check_size(document)
    return document, task_store._checked(model, index, document)


def _previous(folder, name):
    # Keep the exact bytes for rollback, including formatting from older versions.
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    with os.fdopen(fd, "rb") as stream:
        store._check_file(os.fstat(fd))
        raw = stream.read(store._MAX_BYTES + 1)
    if len(raw) > store._MAX_BYTES:
        raise ValueError("review too large")
    return raw.decode("utf-8")


def _commit(folder, writes):
    """Write stages first. Restore replaced files if a rename or fsync fails."""
    prior = {}
    for name, stamp, doc in writes:
        _check_size(doc)
        prior[name] = _previous(folder, name) if stamp else None
    attempted = []
    try:
        for name, stamp, doc in writes:
            attempted.append((name, stamp))
            store._write_json(folder, name, doc)
    except BaseException:
        for name, stamp in reversed(attempted):
            if task_store._stamp(folder, name) != stamp:
                if prior[name] is None:
                    os.unlink(name, dir_fd=folder)
                else:
                    store._replace(folder, name, prior[name])
        os.fsync(folder)
        raise


def publish(root, model, index, document, updates, expected_stamps):
    """Validate all changed stages, then merge under the task and stage writers' lock."""
    sid = model["root"]
    name = task_store._filename(sid)
    stages_name = task_store._filename(sid, stages=True)
    review = task_store._checked(model, index, document)
    if review["newEventCount"]:
        raise ValueError("Incomplete incremental task review")
    tasks = {str(t["requests"][0]): t for t in review["tasks"]}
    changes = {}
    for task, rows, stages in updates:
        key = str(task["requests"][0])
        if key in changes or task != tasks.get(key) or rows != stage_store.task_rows(model, task):
            raise ValueError("Duplicate or mismatched incremental stage update")
        changes[key] = None if stages == [] else stage_store._entry(sid, task, rows, index, stages)

    with store._directory(root) as folder:
        fcntl.flock(folder, fcntl.LOCK_EX)
        stamps = task_store._stamp(folder, name), task_store._stamp(folder, stages_name)
        if stamps != expected_stamps or stamps[0] is None:
            raise ValueError("Task or stage review changed during generation, previous reviews unchanged")
        stages_doc = stage_store._read_or_new(folder, stages_name, sid)
        entries = stages_doc["tasks"]
        writes = []
        if any(entry is not None or key in entries for key, entry in changes.items()):
            for key, entry in changes.items():
                if entry is None:
                    entries.pop(key, None)
                else:
                    entries[key] = entry
            writes.append((stages_name, stamps[1], stages_doc))
        writes.append((name, stamps[0], document))
        _commit(folder, writes)
