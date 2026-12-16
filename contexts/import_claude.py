"""Import bounded Claude Code project transcripts and their on-disk agent relationships."""

from collections import Counter, defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat

from .claude_decode import decode_claude, recall_text
from .import_codex import _record_hash, _verify_disk
from .import_store import _temporary, write_import
from .import_index import _utc
from .store import SessionStore, _DIRECTORY, _ID, open_journal
from .views import render


_UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\Z")
_TREE = ".claude-tree.json"
_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
_BLOCK = 1024 * 1024

# SHA-256 of the two localized status messages emitted before the English UI.
# The text is part of the immutable journal, including the verification digest.
_LEGACY_STATUS = {
    "claude_model_refusal_no_fallback": "f5af4cbbf26cc9b2d4c8ba6c3b21d7e8af636bc6828760958daa6f92566f80a0",
    "claude_informational": "e224fab8807e27a9ea21c5a0901c289dafde6f89b123cc1205af13d188be8230",
}


def _legacy_status_notes(root, owner, sid):
    """Reuse only known generated messages at their original source addresses."""
    try:
        fd = open_journal(root, "claude-" + owner, sid)
    except FileNotFoundError:
        return {}
    notes = {}
    with os.fdopen(fd, "rb") as stream:
        for line in stream:
            if b'"kind":"note"' not in line:
                continue
            event = json.loads(line)
            if not isinstance(event, dict) or event.get("kind") != "note":
                continue
            payload, key = event.get("payload"), event.get("source_id")
            if not isinstance(payload, dict) or not isinstance(key, str):
                continue
            source, text = payload.get("source"), payload.get("text")
            if (isinstance(source, str) and source in _LEGACY_STATUS and isinstance(text, str)
                    and hashlib.sha256(text.encode()).hexdigest() == _LEGACY_STATUS[source]):
                notes[key, source] = text
    return notes


@dataclass(frozen=True)
class Source:
    root: Path
    path: str
    size: int
    dev: int
    ino: int
    mtime: int

    @contextmanager
    def open(self):
        parts = Path(self.path).parts
        directory = os.open(self.root, _DIRECTORY)
        try:
            for name in parts[:-1]:
                child = os.open(name, _DIRECTORY, dir_fd=directory)
                os.close(directory)
                directory = child
            fd = os.open(parts[-1], _FLAGS, dir_fd=directory)
        finally:
            os.close(directory)
        with os.fdopen(fd, "rb") as stream:
            self._check(os.fstat(fd))
            yield stream
            self._check(os.fstat(fd))

    def _check(self, info):
        if (not stat.S_ISREG(info.st_mode) or (info.st_dev, info.st_ino) != (self.dev, self.ino)
                or info.st_size < self.size or (info.st_size == self.size and info.st_mtime_ns != self.mtime)):
            raise ValueError("Claude snapshot changed during import")

    def sha256(self, size=None):
        remaining = self.size if size is None else size
        digest = hashlib.sha256()
        with self.open() as stream:
            while remaining:
                chunk = stream.read(min(_BLOCK, remaining))
                if not chunk:
                    raise ValueError("truncated Claude snapshot")
                digest.update(chunk)
                remaining -= len(chunk)
        return digest.hexdigest()

    @classmethod
    def capture(cls, root, path):
        info = (root / path).lstat()
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("Claude source is not a regular file")
        return cls(root, str(path), info.st_size, info.st_dev, info.st_ino, info.st_mtime_ns)

    def records(self, stats, resolver=None):
        with self.open() as stream:
            yield from decode_claude(stream, self.size, stats, tool_output=resolver)


class _Outputs:
    def __init__(self, source, owner):
        self.source = source
        parent = Path(source.path).parent
        self.directory = parent.parent if parent.name == "subagents" else parent / owner
        self.files = {}
        self.missing = set()
        self.manifest = {}

    def __call__(self, call_id, basename):
        if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,240}\.txt", basename)
                or basename in self.missing):
            return None
        relative = self.directory / "tool-results" / basename
        if basename not in self.files:
            try:
                self.files[basename] = Source.capture(self.source.root, relative)
            except FileNotFoundError:
                self.missing.add(basename)
                return None
        sidecar = self.files[basename]
        with sidecar.open() as f:
            raw = f.read(sidecar.size)
        fingerprint = {"source_bytes": len(raw), "source_sha256": hashlib.sha256(raw).hexdigest()}
        if len(raw) != sidecar.size or self.manifest.setdefault(str(relative), fingerprint) != fingerprint:
            raise ValueError("referenced Claude tool output changed")
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return None


def _legacy_root(source):
    # Old project-level agent journals encode the owning root in sessionId.
    # Use every well-formed ID; a file crossing session boundaries is ambiguous.
    ids = set()
    with source.open() as stream:
        while stream.tell() < source.size:
            offset = stream.tell()
            line = stream.readline(min(128 * _BLOCK + 1, source.size - offset))
            if not line.endswith(b"\n"):
                if stream.tell() < source.size:
                    raise ValueError(f"oversized Claude ownership record at byte {offset}")
                break
            try:
                row = json.loads(line)
            except (ValueError, UnicodeError):
                raise ValueError(f"invalid Claude ownership record at byte {offset}") from None
            value = row.get("sessionId") if isinstance(row, dict) else None
            if value is not None:
                if not isinstance(value, str) or not _UUID.fullmatch(value):
                    raise ValueError(f"invalid Claude sessionId at byte {offset}")
                ids.add(value.lower())
                if len(ids) > 1:
                    raise ValueError("legacy agent transcript has multiple sessionId values")
    if not ids:
        raise ValueError("legacy agent transcript has no parent sessionId")
    return ids.pop()


def _identity(source):
    path = Path(source.path)
    name = path.stem
    if _UUID.fullmatch(name):
        return name.lower(), name.lower()
    if not (name.startswith("agent-") and len(name) > 6 and _ID.fullmatch(name)):
        raise ValueError("unrecognized Claude transcript filename")
    if path.parent.name == "subagents" and _UUID.fullmatch(path.parent.parent.name):
        owner = path.parent.parent.name.lower()
    else:
        owner = _legacy_root(source)
    return owner, name


def _inventory(projects, rows, errors):
    groups = defaultdict(list)

    def scan_error(exc):
        raise exc

    for directory, subdirs, names in os.walk(projects, onerror=scan_error, followlinks=False):
        subdirs.sort()
        for name in subdirs[:]:
            path = Path(directory, name)
            if path.is_symlink():
                errors.append({"source": str(path.relative_to(projects)), "error": "skipped linked directory"})
                subdirs.remove(name)
        for name in sorted(names):
            if not name.endswith(".jsonl"):
                continue
            path = Path(directory, name)
            relative = str(path.relative_to(projects))
            row = rows[relative] = {"status": "error"}
            try:
                source = Source.capture(projects, relative)
                row.update(source_bytes=source.size, source_sha256=source.sha256())
                owner, sid = _identity(source)
                row.update(context_id="claude-" + owner, session_id=sid)
                groups[owner, sid].append(source)
            except (ValueError, OSError) as exc:
                errors.append({"source": relative, "error": str(exc)})
    return groups


def _capture(records, row, digest, expected_prefixes=None):
    count = 0
    for key, ts, kind, payload in records:
        _record_hash(digest, key, ts, kind, payload)
        count += 1
        if expected_prefixes and count in expected_prefixes and digest.hexdigest() != expected_prefixes[count]:
            raise ValueError("duplicate Claude source has divergent visible events or referenced output")
        yield key, ts, kind, payload
    if expected_prefixes and max(expected_prefixes) > count:
        raise ValueError("duplicate Claude source has more visible events than the complete snapshot")
    row.update(events=count, normalized_sha256=digest.hexdigest())


def _journal(root, owner, sid, read_records, row, verify, *, prefixes=None):
    ctx = "claude-" + owner
    digest, stats = hashlib.sha256(), Counter()
    changed, count = write_import(root, ctx, sid, _capture(read_records(stats), row, digest, prefixes))
    store = SessionStore(root, ctx, sid)
    if verify:
        _verify_disk(store, count, digest)
        again, size = write_import(root, ctx, sid, read_records(Counter()))
        if again or size != count:
            raise ValueError("Claude snapshot replay changed the journal")
    _ensure_views(store, changed)
    row.update(verified=verify, changed=changed, decode=dict(stats))
    return stats


def _existing(directory, name):
    try:
        fd = os.open(name, _FLAGS, dir_fd=directory)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("unsafe Claude metadata file")
        return stream.read()


def _replace(directory, name, data):
    with _temporary(directory) as (temp, stream):
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
        os.replace(temp, name, src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)


def _publish_tree(root, owner, entries):
    # Multiple imports can cover disjoint subsets of this project tree. Merge
    # committed journal identities under lock, preserving previously captured lanes.
    directory = os.open(root, _DIRECTORY)
    try:
        context = os.open("claude-" + owner, _DIRECTORY, dir_fd=directory)
    finally:
        os.close(directory)
    try:
        fcntl.flock(context, fcntl.LOCK_EX)
        previous = _existing(context, _TREE)
        tree = {"version": 1, "root": owner, "sessions": {}}
        if previous is not None:
            old = json.loads(previous)
            if (not isinstance(old, dict) or old.get("version") != 1 or old.get("root") != owner
                    or not isinstance(old.get("sessions"), dict)):
                raise ValueError("existing Claude tree index has an incompatible format")
            tree["sessions"].update(old["sessions"])
        for sid, descriptor in entries.items():
            old = tree["sessions"].get(sid)
            if old is not None and old != descriptor:
                raise ValueError("Claude session has conflicting parentage")
            tree["sessions"][sid] = descriptor
        encoded = (json.dumps(tree, sort_keys=True, ensure_ascii=True, indent=2) + "\n").encode()
        if encoded != previous:
            _replace(context, _TREE, encoded)
        if _existing(context, "context.md") == b"Imported Codex session\n":
            _replace(context, "context.md", b"Imported Claude Code session\n")
    finally:
        os.close(context)


def _ensure_views(store, changed):
    with store.directory() as directory:
        latest = os.stat("events.jsonl", dir_fd=directory, follow_symlinks=False).st_mtime_ns
        stale = changed
        for name in ("history.md", "handoff.md", "summary.md"):
            try:
                info = os.stat(name, dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                stale = True
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("unsafe Claude Markdown view")
            stale = stale or info.st_mtime_ns < latest
    if stale:
        render(store)


def _timestamp(value):
    if type(value) is int:
        try:
            dt = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=value)
        except OverflowError:
            dt = None
    else:
        dt = _utc(value) if isinstance(value, str) else None
    if dt is None:
        raise ValueError("invalid Claude input timestamp")
    return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _inputs(history_file, project_root, root, verify, trees, counts, errors):
    if not isinstance(project_root, (str, os.PathLike)) or not PurePosixPath(project_root).is_absolute():
        raise ValueError("Claude input history needs an absolute original project root")
    scope = PurePosixPath(project_root)
    if ".." in scope.parts:
        raise ValueError("invalid original Claude project root")
    file = Path(history_file).expanduser().absolute()
    if root.resolve() in file.resolve().parents:
        raise ValueError("Claude input history must be outside the archive")
    source = Source.capture(file.parent, file.name)
    grouped = defaultdict(list)
    stats = Counter()
    report = {"source_bytes": source.size, "source_sha256": source.sha256(), "project_root": str(scope),
              "sessions": {}, "counts": {}}
    with source.open() as stream:
        while stream.tell() < source.size:
            at = stream.tell()
            line = stream.readline(min(128 * _BLOCK + 1, source.size - at))
            if not line.endswith(b"\n"):
                if stream.tell() != source.size:
                    raise ValueError(f"oversized Claude input history line at byte {at}")
                stats["partial_tail_bytes"] += len(line)
                break
            stats["lines"] += 1
            try:
                entry = json.loads(line)
                if not isinstance(entry, dict):
                    raise ValueError("input is not an object")
                project = entry.get("project")
                if not isinstance(project, str):
                    stats["missing_project"] += 1
                    continue
                path = PurePosixPath(project)
                if ".." in path.parts or not (path == scope or scope in path.parents):
                    stats["outside_scope"] += 1
                    continue
                stats["in_scope"] += 1
                owner = entry.get("sessionId")
                if not isinstance(owner, str) or not _UUID.fullmatch(owner):
                    raise ValueError("input has no valid Claude sessionId")
                text = recall_text(entry.get("display"), stats)
                if not text:
                    stats["without_public_input"] += 1
                    continue
                timestamp = _timestamp(entry.get("timestamp"))
                grouped[owner.lower()].append((f"recall:byte:{at}", timestamp, "user.message",
                                               {"text": text, "origin": "submitted_prompt_unverified",
                                                "visibility": "input_history_only"}))
            except (ValueError, UnicodeError) as exc:
                stats["invalid_lines"] += 1
                # Avoid echoing source bytes in JSON or Unicode decoder diagnostics.
                reason = "invalid JSON" if isinstance(exc, (json.JSONDecodeError, UnicodeError)) else str(exc)
                errors.append({"source": "input history", "offset": at, "error": reason})
    for owner, records in grouped.items():
        sid = "recall-" + owner
        row = report["sessions"][owner] = {"session_id": sid, "context_id": "claude-" + owner}
        try:
            _journal(root, owner, sid, lambda counter: iter(records), row, verify)
            trees[owner][sid] = {"role": "recall", "parent": None}
            counts["changed" if row["changed"] else "unchanged"] += 1
            counts["recall"] += 1
            counts["recall_inputs"] += row["events"]
            row["status"] = "imported"
        except (OSError, ValueError) as exc:
            row["status"] = "error"
            errors.append({"source": "input history", "session": sid, "error": str(exc)})
    if verify and source.sha256() != report["source_sha256"]:
        raise ValueError("Claude input history changed during verification")
    report["counts"] = dict(stats)
    return report


def import_claude(projects_path, records_root, *, verify=False, progress=None, history_file=None, project_root=None):
    """Import visible transcripts; per-source statuses account for duplicates and rejected files."""
    projects = Path(projects_path).expanduser().absolute()
    root = Path(records_root).expanduser().absolute()
    if projects.is_symlink() or not projects.is_dir():
        raise ValueError("Claude projects path must be a real directory")
    if (projects.resolve() == root.resolve() or projects.resolve() in root.resolve().parents
            or root.resolve() in projects.resolve().parents):
        raise ValueError("use disjoint Claude source and destination directories")
    rows, errors = {}, []
    groups = _inventory(projects, rows, errors)
    if not rows and not errors and history_file is None:
        raise ValueError("no Claude transcripts found")
    counts, decode_stats = Counter(), Counter()
    trees = defaultdict(dict)
    for n, ((owner, sid), candidates) in enumerate(sorted(groups.items()), 1):
        # A moved project can retain identical and shorter, prefix-equivalent
        # copies. Preserve one journal; divergent copies must not overwrite it.
        copies = sorted(candidates, key=lambda c: (-c.size, c.path))
        source, *aliases = copies
        row = rows[source.path]
        try:
            legacy = None

            def records(snapshot, stats, outputs):
                nonlocal legacy
                for key, ts, kind, payload in snapshot.records(stats, outputs):
                    if kind == "note" and payload.get("source") in _LEGACY_STATUS:
                        if legacy is None:
                            legacy = _legacy_status_notes(root, owner, sid)
                        old = legacy.get(("native-import:" + key, payload["source"]))
                        if old is not None:
                            payload = dict(payload, text=old)
                    yield key, ts, kind, payload

            prefixes = {}
            for alias in aliases:
                other = rows[alias.path]
                if source.sha256(alias.size) != other["source_sha256"]:
                    raise ValueError("divergent transcripts claim the same Claude session")
                alias_stats, outputs = Counter(), _Outputs(alias, owner)
                for _ in _capture(records(alias, alias_stats, outputs), other, hashlib.sha256()):
                    pass
                other.update(decode=dict(alias_stats), tool_outputs=outputs.manifest)
                if outputs.missing:
                    other["missing_tool_outputs"] = sorted(outputs.missing)
                expected = other["normalized_sha256"]
                if prefixes.setdefault(other["events"], expected) != expected:
                    raise ValueError("duplicate Claude sources have divergent referenced output")
                if verify and alias.sha256() != other["source_sha256"]:
                    raise ValueError("duplicate Claude snapshot changed")
            resolver = _Outputs(source, owner)
            stats = _journal(root, owner, sid, lambda st: records(source, st, resolver), row, verify, prefixes=prefixes)
            if verify and source.sha256() != row["source_sha256"]:
                raise ValueError("Claude source prefix changed during verification")
            row["tool_outputs"] = resolver.manifest
            if resolver.missing:
                row["missing_tool_outputs"] = sorted(resolver.missing)
            changed = row["changed"]
            role = "main" if owner == sid else "subagent"
            trees[owner][sid] = {"role": role, "parent": None if role == "main" else owner}
            row.update(status="imported", verified=verify, changed=changed)
            counts["changed" if changed else "unchanged"] += 1
            counts[role] += 1
            counts["events"] += row["events"]
            decode_stats.update(stats)
            for alias in aliases:
                other = rows[alias.path]
                other.update(status="duplicate" if alias.size == source.size else "prefix",
                             canonical_source=source.path, verified=verify)
                counts[other["status"]] += 1
        except (ValueError, OSError, RuntimeError) as exc:
            for candidate in candidates:
                errors.append({"source": candidate.path, "session": sid, "error": str(exc)})
        if progress and (n % 100 == 0 or n == len(groups)):
            progress(n, len(groups))
    history = None
    if history_file is not None:
        try:
            history = _inputs(history_file, project_root, root, verify, trees, counts, errors)
        except (ValueError, OSError) as exc:
            errors.append({"source": "input history", "error": str(exc)})
    for owner, entries in trees.items():
        try:
            _publish_tree(root, owner, entries)
        except (ValueError, OSError) as exc:
            errors.append({"context": "claude-" + owner, "error": str(exc)})
    imported = counts["main"] + counts["subagent"] + counts["recall"]
    return {"discovered_files": len(rows), "source_bytes": sum(r.get("source_bytes", 0) for r in rows.values()),
            "contexts": len(trees), "imported": imported, "history": history,
            "verified_and_replayed": imported if verify else 0,
            "counts": dict(counts), "decode": dict(decode_stats), "sources": rows, "errors": errors}
