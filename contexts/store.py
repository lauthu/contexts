"""A process-safe, append-only event log for one context session on POSIX."""

import copy
import fcntl
import json
import os
import re
import stat
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path


_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_EVENTS = "events.jsonl"


class CorruptLogError(ValueError):
    """A complete, newline-terminated record violates the journal format."""


class SourceIdConflict(ValueError):
    """A producer reused an idempotency key for different event content."""


def _encode(obj):
    return json.dumps(
        obj, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    ).encode("utf-8")


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _reject_constant(value):
    raise ValueError(f"invalid JSON number: {value}")


def _check_id(value, name):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError(f"invalid {name}: expected a single alphanumeric-leading identifier")


def open_journal(records_root, context_id, physical_sid):
    """Open a regular single-link journal, traversing only validated directory entries."""
    _check_id(context_id, "context_id")
    _check_id(physical_sid, "session_id")
    parts = (context_id, "sessions", physical_sid)
    directory = os.open(records_root, _DIRECTORY)
    try:
        for part in parts:
            child = os.open(part, _DIRECTORY, dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open("events.jsonl", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    finally:
        os.close(directory)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        os.close(fd)
        raise ValueError("invalid evidence journal")
    return fd


def replace_text(directory, name, text):
    temporary = "." + name + "." + uuid.uuid4().hex
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    fd = os.open(temporary, flags, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
    finally:
        try:
            os.unlink(temporary, dir_fd=directory)
        except FileNotFoundError:
            pass


def _valid_record(event, seq):
    return (
        isinstance(event, dict)
        and type(event.get("seq")) is int
        and event["seq"] == seq
        and _text(event.get("event_id"))
        and _text(event.get("ts"))
        and _text(event.get("kind"))
        and "payload" in event
        and ("source_id" not in event or _text(event["source_id"]))
    )


def _read_journal(stream):
    records = []
    sources = {}
    seen_ids = set()
    committed = 0
    stream.seek(0)
    for line in stream:
        if not line.endswith(b"\n"):
            # A killed writer may leave even a complete JSON value without its
            # commit marker. Never guess how much of that write was intended.
            break
        seq = len(records) + 1
        try:
            event = json.loads(line.decode("utf-8"), parse_constant=_reject_constant)
            if not _valid_record(event, seq):
                raise ValueError("invalid event or sequence number")
            if event["event_id"] in seen_ids:
                raise ValueError("duplicate event_id")
            seen_ids.add(event["event_id"])
            if "source_id" in event:
                source = event["source_id"]
                if source in sources:
                    raise ValueError("duplicate source_id")
                sources[source] = event
        except (UnicodeError, ValueError) as exc:
            raise CorruptLogError(f"invalid {_EVENTS} record at line {seq}: {exc}") from exc
        records.append(event)
        committed += len(line)
    return records, sources, committed


def _fingerprint(stream):
    st = os.fstat(stream.fileno())
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _prepare_root(root):
    # Persist the directory entries we create as well as the journal itself.
    missing = []
    parent = root
    while not parent.exists():
        missing.append(parent)
        parent = parent.parent
    for child in reversed(missing):
        child.mkdir(mode=0o700, exist_ok=True)
        parent_fd = os.open(child.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(parent_fd)
        finally:
            os.close(parent_fd)


class SessionStore:
    def __init__(self, root, context_id, session_id):
        _check_id(context_id, "context_id")
        _check_id(session_id, "session_id")
        self.root = Path(root).expanduser().absolute()
        self.context_id = context_id
        self.session_id = session_id
        self.path = self.root / context_id / "sessions" / session_id
        self._last_write = None
        _prepare_root(self.root)
        with self._session_dir(create=True):
            pass

    @contextmanager
    def _session_dir(self, create=False):
        # Use directory descriptors so opening the log never follows a symlink
        # substituted for a context, sessions directory, or session.
        fd = os.open(self.root, _DIRECTORY)
        try:
            for part in (self.context_id, "sessions", self.session_id):
                if create:
                    try:
                        os.mkdir(part, mode=0o700, dir_fd=fd)
                    except FileExistsError:
                        pass
                    else:
                        os.fsync(fd)
                next_fd = os.open(part, _DIRECTORY, dir_fd=fd)
                os.close(fd)
                fd = next_fd
            yield fd
        finally:
            os.close(fd)

    @contextmanager
    def _journal(self, directory, write):
        # The session directory already exists, so concurrent first appends
        # serialize creation of events.jsonl as well as subsequent writes.
        fcntl.flock(directory, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
        flags = (os.O_RDWR | os.O_CREAT) if write else os.O_RDONLY
        fd = os.open(
            _EVENTS, flags | os.O_NOFOLLOW | os.O_NONBLOCK, mode=0o600, dir_fd=directory
        )
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError(f"{_EVENTS} must be a regular file with a single link")
            with os.fdopen(fd, "r+b" if write else "rb", closefd=False) as stream:
                yield stream
        finally:
            os.close(fd)

    def directory(self):
        """Open the existing session directory for safe directory-relative operations."""
        return self._session_dir()

    def events(self):
        """Read a consistent snapshot of all committed events in sequence order."""
        with self._session_dir() as directory:
            try:
                with self._journal(directory, write=False) as stream:
                    return _read_journal(stream)[0]
            except FileNotFoundError:
                return []

    def append(self, kind, payload, source_id=None):
        """Durably append a JSON event, or return the original on an exact retry."""
        if not _text(kind) or (source_id is not None and not _text(source_id)):
            raise ValueError("kind and any supplied source_id must be nonempty strings")
        # Detach caller-owned containers and validate JSON before touching the log.
        payload_bytes = _encode(payload)
        payload = json.loads(payload_bytes)
        with self._session_dir() as directory, self._journal(directory, write=True) as stream:
            # The stream adapter normally owns consecutive appends. Re-reading
            # the entire history on every text fragment would be quadratic.
            # Another writer, a rotation or a partial write invalidates the cache.
            fingerprint = _fingerprint(stream)
            if self._last_write is not None and self._last_write[0] == fingerprint:
                _, count, sources, end = self._last_write
            else:
                records, sources, end = _read_journal(stream)
                count = len(records)
            previous = sources.get(source_id)
            if previous is not None and (
                previous["kind"] != kind or _encode(previous["payload"]) != payload_bytes
            ):
                raise SourceIdConflict(f"source_id {source_id!r} already identifies another event")
            if stream.seek(0, os.SEEK_END) != end:
                stream.truncate(end)
            if previous is None:
                previous = {
                    "seq": count + 1,
                    "event_id": str(uuid.uuid4()),
                    "ts": datetime.now(timezone.utc).isoformat(),
                    "kind": kind,
                    "payload": payload,
                }
                if source_id is not None:
                    previous["source_id"] = source_id
                stream.seek(end)
                stream.write(_encode(previous) + b"\n")
                stream.flush()
            # An earlier writer may have died after writing a complete record
            # but before syncing it. A successful retry makes that record durable.
            os.fsync(stream.fileno())
            os.fsync(directory)
            if source_id is not None:
                sources[source_id] = previous
            fingerprint = _fingerprint(stream)
            self._last_write = (fingerprint, max(count, previous["seq"]), sources, fingerprint[2])
            return copy.deepcopy(previous) if source_id is not None else previous
