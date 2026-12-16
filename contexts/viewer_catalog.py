"""Read the local context/session directory without loading transcript bodies into the catalog."""

from collections import OrderedDict
from contextlib import contextmanager
from datetime import datetime, timezone
import errno
import json
import os
from pathlib import Path
import re
import stat
from threading import Lock

from .archive_metadata import HOST_WRAPPER, read_metadata, short_title
from .import_index import _utc
from .store import _DIRECTORY, _ID
from .viewer_detail import _projection, event_excerpt


_UUID = r"([0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})\Z"
_NATIVE = re.compile("codex-" + _UUID)
_CLAUDE = re.compile("claude-" + _UUID)
_PLACEHOLDERS = {"Imported Codex session", "Local Codex session", "Imported Claude Code session"}
# Skip section headings from older context.md files when reading the objective.
_LEGACY_HEADINGS = {"\u4e0a\u4e0b\u6587", "\u76ee\u6807"}
_LABELS = {"context", "objective", "goal"} | _LEGACY_HEADINGS
_TAIL_TS = re.compile(rb'"ts"\s*:\s*"([0-9Tt:.Zz+ -]+)"\s*}\s*$')
_CACHE, _LOCK = OrderedDict(), Lock()
_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
_TITLE_SCAN_BYTES = 4 * 1024 * 1024
_TITLE_LINE_BYTES = 128 * 1024


def _cached(key, read):
    with _LOCK:
        if key in _CACHE:
            _CACHE.move_to_end(key)
            return _CACHE[key]
    result = read()
    with _LOCK:
        _CACHE[key] = result
        if len(_CACHE) > 8192:
            _CACHE.popitem(last=False)
    return result


@contextmanager
def _directory(parent, name):
    try:
        fd = os.open(name, _DIRECTORY, dir_fd=parent)
    except OSError as exc:
        if exc.errno not in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP, errno.EACCES):
            raise
        yield None
        return
    try:
        yield fd
    finally:
        os.close(fd)


def _dirs(fd):
    with os.scandir(fd) as entries:
        return [entry.name for entry in entries
                if _ID.fullmatch(entry.name) and entry.is_dir(follow_symlinks=False)]


def _info(fd, name):
    try:
        data = os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    return data if stat.S_ISREG(data.st_mode) and data.st_nlink == 1 else None


def _read_cached(directory, name, mode, reader):
    info = _info(directory, name)
    if info is None:
        return None
    def read():
        with os.fdopen(os.open(name, _FLAGS, dir_fd=directory), "rb") as stream:
            live = os.fstat(stream.fileno())
            if (not stat.S_ISREG(live.st_mode) or live.st_nlink != 1
                    or (live.st_dev, live.st_ino) != (info.st_dev, info.st_ino)):
                return None
            return reader(stream, live)
    key = (mode, info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size)
    try:
        return _cached(key, read)
    except (FileNotFoundError, PermissionError, IsADirectoryError):
        return None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return None
        raise


def _objective(stream, info):
    raw = stream.read(8192).decode("utf-8", errors="replace")
    lines = raw.splitlines()
    if lines and lines[0].strip() == "---":
        lines = lines[next((n + 1 for n, v in enumerate(lines[1:], 1) if v.strip() == "---"), len(lines)):]
    for line in lines:
        line = line.strip().lstrip("#").strip()
        if line and line not in _PLACEHOLDERS and line.casefold().rstrip(":\uff1a") not in _LABELS:
            return short_title(line)
    return ""


def _last_time(stream, info):
    # Canonical JSON has sorted keys, with ts at the end even for huge tools.
    start = max(0, info.st_size - 16 * 1024)
    stream.seek(start)
    data = stream.read(16 * 1024)
    end = data.rfind(b"\n")
    if end < 0:
        return None
    row = data[data.rfind(b"\n", 0, end) + 1:end]
    match = _TAIL_TS.search(row)
    if match:
        return _utc(match[1].decode("ascii"))
    try:
        event = json.loads(row)
        return _utc(event.get("ts")) if isinstance(event, dict) else None
    except (ValueError, TypeError, UnicodeError, RecursionError):
        return None


def _first_prompt(stream):
    # Prompt previews are optional. Bound both I/O and temporary allocations
    # and skip the entire oversized row, including its last (short) fragment.
    stream.seek(0)
    remaining, continuation, automatic = _TITLE_SCAN_BYTES, False, False
    while remaining:
        line = stream.readline(min(_TITLE_LINE_BYTES, remaining))
        if not line:
            break
        remaining -= len(line)
        complete = line.endswith(b"\n")
        candidate = complete and not continuation
        continuation = not complete
        if not candidate or b'"user.message"' not in line:
            continue
        try:
            event = json.loads(line)
            if (isinstance(event, dict) and isinstance(event.get("payload"), dict)
                    and event.get("kind") == "user.message" and _projection(event) == "user"):
                wrapper = HOST_WRAPPER.match(event["payload"]["text"].lstrip())
                if wrapper:
                    automatic = automatic or wrapper[1].lower() == "this is an app-generated request"
                    continue
                _, preview = event_excerpt(event)
                value = short_title(preview)
                if value:
                    return value, automatic
        except (ValueError, UnicodeError, RecursionError):
            continue
    return "", automatic


def _journal(fd, need_title):
    def read(stream, info):
        title, automatic = _first_prompt(stream) if need_title else ("", False)
        return title, automatic, _last_time(stream, info) or datetime.fromtimestamp(info.st_mtime, timezone.utc)
    return _read_cached(fd, "events.jsonl", ("journal", need_title), read)


def _iso(dt):
    return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _claude_sessions(context, root_id):
    """Read explicit membership from the importer, scoped to this context."""
    def read(stream, info):
        if info.st_size > 16 * 1024 * 1024:
            return {}
        try:
            doc = json.load(stream)
        except (ValueError, RecursionError):
            return {}
        if (not isinstance(doc, dict) or doc.get("version") != 1 or doc.get("root") != root_id
                or not isinstance(doc.get("sessions"), dict)):
            return {}
        members = {}
        for sid, entry in doc["sessions"].items():
            if not _ID.fullmatch(sid) or not isinstance(entry, dict):
                continue
            role, parent = entry.get("role"), entry.get("parent")
            if sid == root_id and role == "main" and parent is None:
                members[sid] = ("main", None)
            elif sid != root_id and role == "subagent" and parent == root_id:
                members[sid] = ("subagent", parent)
            elif sid == "recall-" + root_id and role == "recall" and parent is None:
                members[sid] = ("recall", None)
        return members
    return _read_cached(context, ".claude-tree.json", ("claude members", root_id), read) or {}


def _sessions(fd, native, native_name, claude_members):
    result, dates, empty_dates, automatic = {}, {}, {}, set()
    with _directory(fd, "sessions") as sessions:
        if sessions is None:
            return []
        for physical in sorted(_dirs(sessions)):
            logical, source = physical, "recorded"
            if native and physical == native:
                source = "native"
            elif native and physical == "hook-" + native:
                logical, source = native, "hook"
            elif physical in claude_members:
                source = "claude"
                if claude_members[physical][0] == "recall":
                    logical, source = physical[len("recall-"):], "claude-recall"
            with _directory(sessions, physical) as session:
                if session is None:
                    continue
                row = result.setdefault(logical, {"id": logical, "title": "", "sources": [], "recordings": {}})
                if source == "claude":
                    row["role"], row["parentSession"] = claude_members[physical]
                elif source == "claude-recall":
                    row.update(role="main", parentSession=None)
                if logical == native and native_name:
                    row["title"] = native_name
                data = _journal(session, not bool(row["title"]))
                if data is None:
                    empty_dates[logical] = datetime.fromtimestamp(os.fstat(session).st_mtime, timezone.utc)
                    continue
                prompt, is_automatic, date = data
                if is_automatic:
                    automatic.add(logical)
                if not row["title"] and prompt:
                    row["title"] = prompt
                row["recordings"][source] = physical
                dates[logical] = max(dates.get(logical, date), date)
    for logical, row in result.items():
        if not row["title"]:
            if logical == native:
                label = "Automated task" if logical in automatic else "Codex session"
                row["title"] = label + " · " + logical[-8:]
            else:
                row["title"] = logical
        row["updatedAt"] = _iso(dates.get(logical) or empty_dates[logical])
        row["sources"] = [s for s in ("native", "hook", "claude", "claude-recall", "recorded") if s in row["recordings"]]
    return sorted(result.values(), key=lambda r: (r["updatedAt"], r["id"]), reverse=True)


def catalog(records_root, codex_home=None):
    """List all existing contexts with their logical sessions and physical source IDs."""
    rows = []
    with _directory(None, Path(records_root).expanduser().absolute()) as root:
        if root is None:
            return {"contexts": []}
        threads = read_metadata(Path(records_root).expanduser(), codex_home)
        for cid in _dirs(root):
            with _directory(root, cid) as context:
                if context is None:
                    continue
                match = _NATIVE.fullmatch(cid)
                sid = match[1] if match else None
                metadata = threads.get(sid, {})
                native_name = metadata.get("title")
                claude = _CLAUDE.fullmatch(cid)
                members = _claude_sessions(context, claude[1]) if claude else {}
                sessions = _sessions(context, sid, native_name, members)
                title = _read_cached(context, "context.md", "objective", _objective)
                fallback = next((s["title"] for s in sessions if s["title"] != s["id"]), "")
                if members:
                    main = next((s for s in sessions if s.get("role") == "main"), None)
                    fallback = main["title"] if main and main["title"] != main["id"] else "Claude Code · " + claude[1][-8:]
                updated = (sessions[0]["updatedAt"] if sessions
                           else _iso(datetime.fromtimestamp(os.fstat(context).st_mtime, timezone.utc)))
                parent = metadata.get("parent")
                rows.append({"id": cid, "title": title or native_name or fallback or cid, "updatedAt": updated,
                             "parentContext": "codex-" + parent if isinstance(parent, str) else None,
                             "sessions": sessions})
    ids = {row["id"] for row in rows}
    for row in rows:
        if row["parentContext"] not in ids or row["parentContext"] == row["id"]:
            row["parentContext"] = None
    return {"contexts": sorted(rows, key=lambda r: (r["updatedAt"], r["id"]), reverse=True)}
