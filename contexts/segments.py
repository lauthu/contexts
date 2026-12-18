"""Lossless transport of append-only event journals in bounded Git blobs."""

from contextlib import ExitStack, contextmanager
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import stat

from .import_store import _staging_lock, _temporary
from .store import (_DIRECTORY, _EVENTS, _encode, _fingerprint, _prepare_root,
                    _reject_constant, _valid_record, replace_text)


_TARGET = 4 * 1024 * 1024
# A single large event occupies a segment on its own. Never split a JSON value.
_LIMIT = 64 * 1024 * 1024
_MANIFEST = "manifest.json"


def _directory(stack, path, create):
    if create:
        _prepare_root(path)
    try:
        fd = os.open(path, _DIRECTORY)
    except FileNotFoundError:
        if not create:
            return None
        raise
    except NotADirectoryError as exc:
        raise ValueError("session and segment directories must be real directories") from exc
    stack.callback(os.close, fd)
    return fd


def _open(directory, name):
    info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(f"expected a single-link regular file: {name}")
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    stream = os.fdopen(fd, "rb")
    if not os.path.samestat(info, os.fstat(fd)):
        stream.close()
        raise ValueError(f"file changed while opening: {name}")
    return stream


def _read(directory, name):
    with _open(directory, name) as stream:
        size = os.fstat(stream.fileno()).st_size
        raw = stream.read(min(size, _LIMIT) + 1)
    if len(raw) > _LIMIT or len(raw) != size:
        raise ValueError(f"oversized or changing segment or manifest: {name}")
    return raw


@contextmanager
def _lock(directory, kind):
    fcntl.flock(directory, kind)
    try:
        yield
    finally:
        fcntl.flock(directory, fcntl.LOCK_UN)


def _snapshot(stack, directory):
    # Pin the file and byte boundary under the same lock as SessionStore.
    # Reading that immutable prefix out of lock lets the follower keep appending.
    with _lock(directory, fcntl.LOCK_SH):
        try:
            stream = stack.enter_context(_open(directory, _EVENTS))
        except FileNotFoundError:
            return io.BytesIO(), None
        mark = _fingerprint(stream)
        if mark[2] and os.pread(stream.fileno(), 1, mark[2] - 1) != b"\n":
            raise ValueError("incomplete local event, retry after recovery")
        return stream, mark


def _name(index):
    return f"{index:06d}.jsonl"


def _split(stream, remaining):
    block = bytearray()
    while remaining:
        line = stream.readline(min(_LIMIT + 1, remaining))
        if len(line) > _LIMIT or not line.endswith(b"\n"):
            raise ValueError("oversized or incomplete local event")
        if block and len(block) + len(line) > _TARGET:
            yield block
            block = bytearray()
        block.extend(line)
        remaining -= len(line)
    if block:
        yield block


def _describe(blocks):
    """Validate the entire logical stream, including IDs shared across segments."""
    digest = hashlib.sha256()
    ids, sources, segments = set(), set(), []
    size = seq = 0
    for block in blocks:
        if not block.endswith(b"\n"):
            raise ValueError("incomplete or empty segment")
        if segments and segments[-1]["bytes"] + block.index(b"\n") + 1 <= _TARGET:
            raise ValueError("noncanonical segment boundary")
        first = seq + 1
        for line in io.BytesIO(block):
            seq += 1
            try:
                event = json.loads(line.decode("utf-8"), parse_constant=_reject_constant)
            except (ValueError, RecursionError) as exc:
                raise ValueError(f"invalid JSON at event {seq}") from exc
            if not _valid_record(event, seq):
                raise ValueError(f"invalid event or sequence number at {seq}")
            if event["event_id"] in ids or event.get("source_id") in sources:
                raise ValueError(f"duplicate event or source ID at {seq}")
            ids.add(event["event_id"])
            if "source_id" in event:
                sources.add(event["source_id"])
        if len(block) > _TARGET and first != seq:
            raise ValueError("oversized multi-event segment")
        size += len(block)
        digest.update(block)
        segments.append(dict(first=first, last=seq, bytes=len(block),
                             sha256=hashlib.sha256(block).hexdigest()))
    return dict(version=1, count=seq, bytes=size, sha256=digest.hexdigest(), segments=segments)


def _manifest(directory):
    names = set(os.listdir(directory)) if directory is not None else set()
    if not names:
        return None
    if _MANIFEST not in names:
        raise ValueError("missing segment manifest")
    try:
        value = json.loads(_read(directory, _MANIFEST).decode("utf-8"), parse_constant=_reject_constant)
    except (ValueError, RecursionError) as exc:
        raise ValueError("invalid segment manifest") from exc
    if (not isinstance(value, dict) or type(value.get("bytes")) is not int
            or not isinstance(value.get("segments"), list)
            or names != {_MANIFEST, *(_name(i) for i in range(1, len(value["segments"]) + 1))}):
        raise ValueError("missing or unexpected segment files")
    return value


def _check(directory, manifest, local, remaining, candidate=None):
    def blocks():
        nonlocal remaining
        for index in range(1, len(manifest["segments"]) + 1):
            block = _read(directory, _name(index))
            common = min(remaining, len(block))
            if local.read(common) != block[:common]:
                raise ValueError("divergent session histories, neither copy was replaced")
            remaining -= common
            if candidate is not None:
                candidate.write(block)
            yield block

    if _encode(_describe(blocks())) != _encode(manifest):
        raise ValueError("segment manifest or checksum mismatch")


def _restore(live, directory, manifest, stream, mark):
    with _staging_lock(live), _temporary(live) as (name, candidate):
        _check(directory, manifest, stream, mark[2] if mark else 0, candidate)
        candidate.flush()
        os.fsync(candidate.fileno())
        with _lock(live, fcntl.LOCK_EX):
            try:
                with _open(live, _EVENTS) as current:
                    observed = _fingerprint(current)
            except FileNotFoundError:
                observed = None
            if observed != mark:
                raise ValueError("local journal changed during sync, retry")
            os.replace(name, _EVENTS, src_dir_fd=live, dst_dir_fd=live)
            os.fsync(live)


def _publish(directory, stream, old, new):
    # The sync workspace is private to the caller. Do not rewrite sealed files.
    previous = old["segments"] if old else []
    stream.seek(0)
    for index, part in enumerate(new["segments"], 1):
        if index <= len(previous) and previous[index - 1] == part:
            stream.seek(part["bytes"], os.SEEK_CUR)
            continue
        raw = stream.read(part["bytes"])
        if hashlib.sha256(raw).hexdigest() != part["sha256"]:
            raise ValueError("local journal changed during export")
        replace_text(directory, _name(index), raw.decode("utf-8"))
    replace_text(directory, _MANIFEST, _encode(new).decode("utf-8") + "\n")
    os.fsync(directory)


def reconcile(live: Path, portable: Path, *, export=True, verify=False, stage=None) -> dict:
    """Extend the shorter exact prefix, preserving every original journal byte.

    The caller validates ancestors and serializes access to the private Git
    workspace. Portable holds manifest.json and 000001.jsonl, 000002.jsonl, ...
    Only the final segment can grow. With export=False, a newer local snapshot
    is reported as 'ahead' without touching portable. Count and SHA-256 always
    refer to the selected local snapshot. Verify also reads back new writes.
    """
    with ExitStack() as stack:
        directory = _directory(stack, Path(portable), False)
        old = _manifest(directory)
        local = _directory(stack, Path(live), old is not None)
        stream, mark = _snapshot(stack, local) if local is not None else (io.BytesIO(), None)
        size = mark[2] if mark else 0
        if old is not None and (mark is None or size < old["bytes"]):
            _restore(local, directory, old, stream, mark)
            result, direction = old, "import"
            if verify:
                with _open(local, _EVENTS) as restored:
                    _check(directory, old, restored, old["bytes"])
        else:
            if old is not None:
                _check(directory, old, stream, size)
            if old is not None and size == old["bytes"]:
                result, direction = old, "equal"
            else:
                stream.seek(0)
                result = _describe(_split(stream, size))
                if mark is None:
                    direction = "equal"
                elif not export:
                    direction = "ahead"
                else:
                    # A cache miss (for example, a different NFS device number)
                    # requires verification. Only outbound changes need staging.
                    if stage is not None:
                        if old is not None:
                            shutil.copytree(portable, stage)
                        directory = _directory(stack, Path(stage), True)
                    elif directory is None:
                        directory = _directory(stack, Path(portable), True)
                    _publish(directory, stream, old, result)
                    direction = "export"
                    if verify:
                        stream.seek(0)
                        if _manifest(directory) != result:
                            raise ValueError("segment manifest changed during verification")
                        _check(directory, result, stream, size)
        return dict(direction=direction, count=result["count"], sha256=result["sha256"])
