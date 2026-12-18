"""Atomically import one complete, ordered snapshot of normalized native events."""

import fcntl
import os
import re
import stat
import uuid
from contextlib import contextmanager
from datetime import datetime

from .store import SessionStore, _DIRECTORY, _EVENTS, _encode


class JournalConflict(ValueError):
    """The native snapshot cannot extend the recorded history."""

    def __init__(self, message, journal):
        super().__init__(message)
        self.journal = journal


@contextmanager
def _temporary(directory):
    name = ".import-" + uuid.uuid4().hex
    fd = os.open(name, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "w+b") as stream:
            yield name, stream
    finally:
        try:
            os.unlink(name, dir_fd=directory)
        except FileNotFoundError:
            pass


@contextmanager
def _staging_lock(directory):
    # Ordinary readers take a separate lock on the session directory.
    # A killed importer releases this lock and leaves at most one candidate.
    fd = os.open(".native-import.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                 0o600, dir_fd=directory)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("invalid native import lock")
        fcntl.flock(fd, fcntl.LOCK_EX)
        for name in os.listdir(directory):
            if re.fullmatch(r"\.import-[0-9a-f]{32}", name):
                os.unlink(name, dir_fd=directory)
        yield
    finally:
        os.close(fd)


def _index_exists(context):
    try:
        entry = os.stat("context.md", dir_fd=context, follow_symlinks=False)
    except FileNotFoundError:
        return False
    # Existing titles are never opened for writing. A killed index publisher
    # can leave its temporary name linked to this complete immutable file.
    if not stat.S_ISREG(entry.st_mode):
        raise ValueError("context.md must be a regular file")
    return True


def _ensure_index(context):
    if not _index_exists(context):
        # Publish the complete title only if no one has written their own.
        with _temporary(context) as (name, stream):
            stream.write(b"Imported Codex session\n")
            stream.flush()
            os.fsync(stream.fileno())
            try:
                os.link(name, "context.md", src_dir_fd=context, dst_dir_fd=context)
            except FileExistsError:
                _index_exists(context)
    os.fsync(context)


def _write_candidate(stream, context_id, session_id, records, first_seq=1):
    namespace = uuid.uuid5(uuid.NAMESPACE_URL, f"urn:contexts:native:{context_id}:{session_id}")
    count = first_seq - 1
    seen = set()
    for count, (key, timestamp, kind, payload) in enumerate(records, first_seq):
        if not isinstance(key, str) or not key.strip() or key in seen:
            raise ValueError(f"missing or duplicate native source key at record {count}")
        if not isinstance(kind, str) or not kind.strip():
            raise ValueError(f"missing native event type at record {count}")
        if not isinstance(timestamp, str):
            raise ValueError(f"missing native timestamp at record {count}")
        try:
            # Python 3.9 accepts exactly 3 or 6 fractional digits. The source
            # may use nanoseconds; normalize only the validation copy.
            parsed = re.sub(r"([T ]\d\d:\d\d:\d\d)[.,](\d+)",
                            lambda m: m[1] + "." + m[2][:6].ljust(6, "0"), timestamp)
            datetime.fromisoformat(parsed[:-1] + "+00:00" if parsed.endswith("Z") else parsed)
        except ValueError:
            raise ValueError(f"invalid native ISO timestamp at record {count}") from None
        seen.add(key)
        event = {"seq": count, "event_id": str(uuid.uuid5(namespace, key)),
                 "ts": timestamp, "kind": kind, "payload": payload,
                 "source_id": "native-import:" + key}
        stream.write(_encode(event) + b"\n")
    stream.flush()
    return count


def _should_publish(directory, candidate, *, recover_partial=False):
    try:
        fd = os.open(_EVENTS, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except FileNotFoundError:
        return True
    with os.fdopen(fd, "rb") as existing:
        info = os.fstat(existing.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("existing journal must be a regular file with a single link")
        size = os.fstat(candidate.fileno()).st_size
        if info.st_size > size:
            raise JournalConflict("source is shorter than the existing imported journal", info)
        candidate.seek(0)
        previous = b""
        while True:
            chunk = existing.read(1024 * 1024)
            if not chunk:
                break
            if candidate.read(len(chunk)) != chunk:
                raise JournalConflict("existing journal conflicts with the imported source", info)
            previous = chunk[-1:]
        if previous not in (b"", b"\n") and not recover_partial:
            raise ValueError("existing journal ends in a partial record")
        return info.st_size != size


def write_import(root, context_id, session_id, records):
    """Write a complete snapshot or exact prefix extension; return (changed, count).

    Each input is (source_key, original_iso_timestamp, event_kind, payload).
    Conflicting histories, including a shortened source, raise ValueError.
    """
    changed, count, _ = import_snapshot(SessionStore(root, context_id, session_id), records)
    return changed, count


def import_snapshot(store, records, *, recover_partial=False, on_conflict=None):
    """Publish under the native import lock and return the locked journal stat.

    Tail recovery accepts an unfinished line only if all its existing bytes
    exactly match the incoming canonical snapshot.
    """
    context_id, session_id = store.context_id, store.session_id
    root_fd = os.open(store.root, _DIRECTORY)
    try:
        context = os.open(context_id, _DIRECTORY, dir_fd=root_fd)
    finally:
        os.close(root_fd)
    try:
        _index_exists(context)
        with store.directory() as directory, _staging_lock(directory), _temporary(directory) as (name, candidate):
            count = _write_candidate(candidate, context_id, session_id, records)
            # Read or normalize the potentially large source before blocking
            # ordinary journal readers and writers. The lock also protects our
            # prefix check against an append between comparison and rename.
            fcntl.flock(directory, fcntl.LOCK_EX)
            try:
                changed = _should_publish(directory, candidate, recover_partial=recover_partial)
            except JournalConflict:
                if on_conflict is not None:
                    candidate.seek(0)
                    on_conflict(store, candidate)
                raise
            if changed:
                os.fsync(candidate.fileno())
                os.replace(name, _EVENTS, src_dir_fd=directory, dst_dir_fd=directory)
            os.fsync(directory)
            # Separate sessions in the same context may publish the index at
            # the same time. Serialize its create-only hard-link and cleanup.
            fcntl.flock(context, fcntl.LOCK_EX)
            _ensure_index(context)
            journal_stat = os.stat(_EVENTS, dir_fd=directory, follow_symlinks=False)
            return changed, count, journal_stat
    finally:
        os.close(context)
