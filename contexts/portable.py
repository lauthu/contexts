"""Reconcile live journals and sidecars with an isolated Git overlay."""

from collections import Counter
from contextlib import contextmanager
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import stat

from . import archive_metadata, segments
from .store import _DIRECTORY, _ID, _encode, _prepare_root, replace_text, SessionStore
from .views import render

FORMAT = {"format": "contexts", "version": 2}
_NAME = _ID.pattern[:-2]
_SID = archive_metadata._UUID.pattern[:-2]
_REVIEW = re.compile(rf"({_SID})(\.(?:tasks|stages|subagents|workflow))?\.json\Z")
_FILES = re.compile(
    rf"(?:format\.json|featured\.json|contexts/{_NAME}/(?:context\.md|claude-tree\.json)"
    rf"|sessions/{_NAME}/{_NAME}/events/(?:manifest\.json|[0-9]{{6}}\.jsonl)"
    rf"|threads/{_SID}/(?:metadata\.json|review/(?:summary|tasks|stages|subagents|workflow)\.json))\Z"
)


def allowed(name):
    return bool(_FILES.fullmatch(name))


def _regular(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(f"Expected a single-link regular file: {path.name}")
    return info


def _bytes(path):
    try:
        info = _regular(path)
    except FileNotFoundError:
        return None
    if info.st_size > 32 * 1024 * 1024:
        raise ValueError(f"Oversized sidecar: {path.name}")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            raise ValueError("File changed during sync")
        return stream.read()


def _put(path, data):
    _prepare_root(path.parent)
    fd = os.open(path.parent, _DIRECTORY)
    try:
        replace_text(fd, path.name, data.decode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def locked(folder):
    if folder.is_symlink():
        raise ValueError("Unsafe archive directory")
    _prepare_root(folder)
    fd = os.open(folder, _DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield fd
    finally:
        os.close(fd)


def _dirs(folder):
    if folder.is_symlink():
        raise ValueError(f"Unsafe directory: {folder.name}")
    if folder.is_dir():
        for p in folder.iterdir():
            if not _ID.fullmatch(p.name):
                continue
            if p.is_symlink():
                raise ValueError(f"Unexpected symlink: {p.name}")
            if p.is_dir():
                yield p


def _reviews(root):
    stamps = {}
    for path in (root / ".semantic").iterdir():
        if not path.name.endswith(".json"):
            continue
        if not _REVIEW.fullmatch(path.name):
            raise ValueError(f"Unsupported review name: {path.name}")
        stamps[path] = _stamp(path)
    return stamps


def _scan_error(exc):
    raise exc


def _inventory(root, tree):
    live, remote, files, threads = set(), set(), {}, set()
    # An outbound review may cite events in any descendant. Snapshot reviews
    # before enumerating journals and reject a change under the writer lock.
    with locked(root / ".semantic"):
        reviews = _reviews(root)
    with locked(root) as fd:
        known = set(archive_metadata._read(fd))
    for context in _dirs(root):
        if context.name == "portable":
            continue
        for view in ("context.md", ".claude-tree.json"):
            if (context / view).is_symlink() or (context / view).exists():
                files[f"contexts/{context.name}/{view.lstrip('.')}"] = context / view
        for session in _dirs(context / "sessions"):
            journal = session / "events.jsonl"
            if journal.is_symlink() or journal.exists():
                _regular(journal)
                live.add((context.name, session.name))
    for path in reviews:
        sid, suffix = _REVIEW.fullmatch(path.name).groups()
        files[f"threads/{sid}/review/{(suffix or '.summary')[1:]}.json"] = path
    files["featured.json"] = root / ".featured.json"
    if tree.is_symlink():
        raise ValueError("Unsafe portable archive")
    for folder, dirs, names in os.walk(tree, onerror=_scan_error) if tree.exists() else ():
        parent = Path(folder)
        if any((parent / name).is_symlink() for name in dirs):
            raise ValueError("Unexpected symlink in portable archive")
        for name in names:
            path = parent / name
            _regular(path)
            key = path.relative_to(tree).as_posix()
            if not allowed(key):
                raise ValueError(f"Unexpected portable path: {key}")
            parts = key.split("/")
            if parts[0] == "sessions":
                remote.add((parts[1], parts[2]))
            elif parts[0] == "contexts":
                if parts[1] == "portable":
                    raise ValueError("Reserved context name")
                files[key] = root / parts[1] / (name if name == "context.md" else ".claude-tree.json")
            elif parts[0] == "threads":
                if name == "metadata.json":
                    threads.add(parts[1])
                else:
                    suffix = "" if name == "summary.json" else "." + name[:-5]
                    files[key] = root / ".semantic" / (parts[1] + suffix + ".json")
    known.update(cid[6:] for cid, sid in live | remote
                 if cid.startswith("codex-") and sid in (cid[6:], "hook-" + cid[6:]))
    return live, remote, files, threads, known, reviews


def _stamp(path):
    info = _regular(path)
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def _fingerprint(live, events):
    return [_stamp(live / "events.jsonl"),
            [[p.name, *_stamp(p)] for p in sorted(events.iterdir())]]


def _sha(raw):
    return None if raw is None else sha256(raw).hexdigest()


def _choose(key, local, remote, base):
    if local == remote or remote is None:
        return local
    if local is None or _sha(local) == base:
        return remote
    if _sha(remote) == base:
        return local
    raise ValueError(f"Concurrent changes in {key}. Both versions are preserved.")


def _metadata(root, tree, output, threads, old, new, known, received):
    with locked(root) as fd:
        rows = archive_metadata._read(fd)
        if rows.keys() - known - threads:
            raise ValueError("New native threads appeared during sync. Retry with a fresh inventory.")
        merged = {}
        for sid in sorted(set(rows) | threads):
            key = f"threads/{sid}/metadata.json"
            local = _encode(rows[sid]) if sid in rows else None
            remote = _bytes(tree / key)
            if local == b"{}" and remote is not None and key not in old:
                # Discovery can observe a just-restored journal before its metadata.
                local = None
            data = _choose(key, local, remote, old.get(key))
            merged[sid] = json.loads(data)
            if data != remote and output is not None:
                _put(output / key, data)
            new[key] = _sha(data) if output is not None else _sha(remote)
            if data == remote:
                received[key] = new[key]
        if rows != merged:
            raw = _encode({"version": 1, "threads": merged}) + b"\n"
            archive_metadata.validate(raw)
            replace_text(fd, ".codex-metadata.json", raw.decode())
            os.fsync(fd)


def _sidecars(root, tree, output, files, old, new, reviews, received):
    with locked(root / ".semantic"):
        if _reviews(root) != reviews:
            raise ValueError("Reviews changed during sync. Retry with a fresh inventory.")
        changes = []
        for key, path in sorted(files.items()):
            local, remote = _bytes(path), _bytes(tree / key)
            data = _choose(key, local, remote, old.get(key))
            if data is None:
                continue
            if key.endswith(".json"):
                json.loads(data)
            new[key] = _sha(data) if output is not None else _sha(remote)
            if data == remote:
                received[key] = new[key]
            if data != remote and output is not None:
                _put(output / key, data)
            if data != local:
                changes.append((path, data, local))
        for path, data, prior in changes:
            if _bytes(path) != prior:
                raise ValueError(f"File changed during sync: {path.name}")
            _put(path, data)


def reconcile(root, output=None, *, verify=False, migrate=False):
    """Materialize verified incoming changes and stage outbound additions."""
    tree = root / "portable"
    if migrate:
        if tree.exists() or tree.is_symlink():
            raise ValueError("The reserved portable directory already exists")
        _put(output / "format.json", _encode(FORMAT) + b"\n")
    elif _bytes(tree / "format.json") != _encode(FORMAT) + b"\n":
        raise ValueError("Missing or unsupported portable archive. Run 'ctx archive migrate' on its source.")
    state = root / ".contexts-local" / "checkpoint.json"
    previous = json.loads(_bytes(state) or b"{}")
    live, remote, files, threads, known, reviews = _inventory(root, tree)
    current = {"files": {}, "sessions": {}}
    counts = Counter()
    if not migrate and previous and not remote.issuperset(tuple(k.split("/")) for k in previous["sessions"]):
        raise ValueError("Remote session deletion requires manual reconciliation")
    for cid, sid in sorted(live | remote):
        if cid == "portable":
            raise ValueError("Reserved context name")
        name = f"{cid}/{sid}"
        local = root / cid / "sessions" / sid
        rel = Path("sessions") / cid / sid / "events"
        events = tree / rel
        both = (cid, sid) in live and (cid, sid) in remote
        if both and not verify:
            stamp = _fingerprint(local, events)
            if stamp == previous.get("sessions", {}).get(name):
                current["sessions"][name] = stamp
                counts["cached"] += 1
                continue
        target = events
        if output is not None and (cid, sid) in live:
            target = output / rel
            if both:
                shutil.copytree(events, target)
        try:
            result = segments.reconcile(local, target, export=output is not None, verify=verify)
        except ValueError as exc:
            raise ValueError(f"{name}: {exc}") from exc
        action = result["direction"]
        counts[action] += 1
        if action == "import" or not (local / "history.md").is_file():
            render(SessionStore(root, cid, sid))
        if action in ("import", "equal"):
            stamp = _fingerprint(local, events)
            if stamp[0][2] == json.loads(_bytes(events / "manifest.json"))["bytes"]:
                current["sessions"][name] = stamp
    priors = previous.get("files", {})
    received = {}
    _metadata(root, tree, output, threads, priors, current["files"], known, received)
    _sidecars(root, tree, output, files, priors, current["files"], reviews, received)
    # On a racing push the next fetch may advance a file we just downloaded.
    # Acknowledge only imported bytes until our own commit reaches the remote.
    if output is not None and not migrate and any(priors.get(k) != v for k, v in received.items()):
        save_checkpoint(root, dict(files={**priors, **received}, sessions=previous.get("sessions", {})))
    return dict(sessions=len(live | remote), files=len(current["files"]), **counts), current


def save_checkpoint(root, current):
    _put(root / ".contexts-local" / "checkpoint.json", _encode(current) + b"\n")
