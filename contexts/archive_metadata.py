"""Portable Codex labels, spawn edges and turn ownership for archived journals."""

from collections import Counter
from contextlib import closing, contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import sqlite3
import stat

from .rollout_decode import display_text, is_injected, safe_text
from .store import _DIRECTORY, _encode, open_journal, replace_text


_FILE = ".codex-metadata.json"
_MAX_BYTES = 32 * 1024 * 1024
_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z")
_TURN = re.compile(r"[a-zA-Z0-9_.:-]{1,128}\Z")
HOST_WRAPPER = re.compile(r"^(this is an app-generated request|prior conversation supplied as)\b", re.I)


def archive_title(value):
    if not isinstance(value, str) or not value.strip() or is_injected(value):
        return ""
    return " ".join(safe_text(value[:384], Counter()).split())[:100]


def short_title(text):
    if isinstance(text, str) and HOST_WRAPPER.match(text.lstrip()):
        return ""
    value = display_text(archive_title(text))
    return value[:71].rstrip() + "…" if len(value) > 72 else value


def _regular(info):
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def _read(directory):
    try:
        fd = os.open(_FILE, _FLAGS, dir_fd=directory)
    except FileNotFoundError:
        return {}
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not _regular(info) or info.st_size > _MAX_BYTES:
            raise ValueError("invalid Codex metadata file")
        raw = stream.read(_MAX_BYTES + 1)
    return validate(raw)


def validate(raw):
    """Validate a complete snapshot before replacing local thread metadata."""
    if len(raw) > _MAX_BYTES:
        raise ValueError("Codex metadata too large")
    doc = json.loads(raw)
    if (not isinstance(doc, dict) or doc.keys() != {"version", "threads"}
            or type(doc["version"]) is not int or doc["version"] != 1 or not isinstance(doc["threads"], dict)):
        raise ValueError("invalid Codex metadata")
    threads = doc["threads"]
    for sid, row in threads.items():
        if (not _UUID.fullmatch(sid) or not isinstance(row, dict)
                or row.keys() - {"parent", "title", "name", "createdAtMs", "turns"}):
            raise ValueError("invalid Codex thread metadata")
        if "parent" in row and (not isinstance(row["parent"], str) or row["parent"] not in threads):
            raise ValueError("invalid Codex thread parent")
        if "createdAtMs" in row and not _valid_time(row["createdAtMs"]):
            raise ValueError("invalid Codex thread timestamp")
        turns = row.get("turns", [])
        if not isinstance(turns, list) or any(not isinstance(t, str) or not _TURN.fullmatch(t) for t in turns):
            raise ValueError("invalid Codex turn identifiers")
        for field in ("name", "title"):
            if field in row:
                if not isinstance(row[field], str) or len(row[field]) > 1024:
                    raise ValueError("invalid Codex thread label")
                row[field].encode("utf-8")  # Reject invalid Unicode before rendering an entire catalog.
                row[field] = display_text(row[field])
    return threads


def _valid_time(value):
    return type(value) is int and 0 <= value < 253402300800000


@contextmanager
def _database(home, name):
    path = home / name
    if (not path.exists() or not _regular(path.lstat())
            or any((home / (name + suffix)).is_symlink() for suffix in ("-wal", "-shm"))):
        yield None
        return
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.2)) as db:
        db.execute("BEGIN")
        yield db


def _index(home, allowed):
    result = {}
    path = home / "session_index.jsonl"
    if not path.exists() or not _regular(path.lstat()):
        return result
    with os.fdopen(os.open(path, _FLAGS), "rb") as stream:
        for line in stream:
            try:
                row = json.loads(line)
                if isinstance(row, dict) and allowed(row.get("id")):
                    label = short_title(row.get("thread_name"))
                    if label:
                        label.encode("utf-8")
                        result[row["id"]] = label
            except (ValueError, RecursionError):
                continue
    return result


def _enrich(threads, home, ids=None):
    """Only overlay facts present in this source. Older sessions may have been purged."""
    if home is None:
        return
    home = Path(home).expanduser().absolute()
    if home.is_symlink() or not home.is_dir():
        return

    def allowed(sid):
        return isinstance(sid, str) and (_UUID.fullmatch(sid) if ids is None else sid in ids)

    labels = _index(home, allowed)
    for sid, title in labels.items():
        threads.setdefault(sid, {})["title"] = title
    with _database(home, "state_5.sqlite") as db:
        if db is None:
            return
        fields = {row[1] for row in db.execute("PRAGMA table_info(threads)")}
        if "id" in fields:
            columns = ["substr(" + c + ",1,384)" if c in fields else "NULL"
                       for c in ("name", "agent_path", "title")]
            columns.append("created_at_ms" if "created_at_ms" in fields else "NULL")
            for sid, name, path, title, created in db.execute("SELECT id," + ",".join(columns) + " FROM threads"):
                if not allowed(sid):
                    continue
                row = threads.setdefault(sid, {})
                leaf = path.rsplit("/", 1)[-1] if isinstance(path, str) else ""
                label = short_title(name) or row.get("title") or short_title(leaf) or short_title(title)
                if label:
                    row["title"] = label
                if leaf or name:
                    row["name"] = display_text(leaf or name)[:1024]
                if _valid_time(created):
                    row["createdAtMs"] = created
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='thread_spawn_edges'").fetchone():
            for parent, child in db.execute("SELECT parent_thread_id,child_thread_id FROM thread_spawn_edges"):
                if allowed(parent) and allowed(child) and parent != child:
                    threads.setdefault(child, {})["parent"] = parent
                    threads.setdefault(parent, {})


def turn_owners(threads, ids, home=None):
    owners = {sid: set(threads.get(sid, {}).get("turns", [])) for sid in ids}
    if home is None:
        return owners
    home = Path(home).expanduser().absolute()
    if home.is_symlink():
        return owners
    with _database(home, "thread_history_1.sqlite") as db:
        if db is None or not {"thread_id", "turn_id"} <= {r[1] for r in db.execute("PRAGMA table_info(thread_turns)")}:
            return owners
        for sid in ids:
            turns = db.execute("SELECT turn_id FROM thread_turns WHERE thread_id=?", (sid,))
            owners[sid].update(t for t, in turns if isinstance(t, str) and _TURN.fullmatch(t))
    return owners


def read_metadata(root, home=None):
    """Use the archive alone by default. Optional live labels can lag or be unavailable."""
    try:
        directory = os.open(root, _DIRECTORY)
        try:
            threads = _read(directory)
        finally:
            os.close(directory)
    except (OSError, ValueError, RecursionError):
        threads = {}
    try:
        _enrich(threads, home)
    except (OSError, sqlite3.Error):
        pass
    return threads


def _recorded(root, directory):
    for cid in os.listdir(directory):
        if not cid.startswith("codex-") or not _UUID.fullmatch(cid[6:]):
            continue
        sid = cid[6:]
        for physical in (sid, "hook-" + sid):
            try:
                os.close(open_journal(root, cid, physical))
            except (FileNotFoundError, NotADirectoryError):
                continue
            yield sid
            break


def snapshot_metadata(root: Path, codex_home: Path) -> dict:
    """Atomically merge local metadata, scoped to recorded native and callback sessions."""
    directory = os.open(root, _DIRECTORY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        old = _read(directory)
        ids = set(_recorded(root, directory))
        threads = {sid: dict(old.get(sid, {})) for sid in ids}
        for row in threads.values():
            if row.get("parent") not in ids:
                row.pop("parent", None)
        if ids:
            _enrich(threads, codex_home, ids)
        owners = turn_owners(threads, ids, codex_home) if ids else {}
        for sid, turns in owners.items():
            if turns:
                threads[sid]["turns"] = sorted(turns)
        changed = threads != old
        if changed:
            raw = _encode(dict(version=1, threads=threads)) + b"\n"
            if len(raw) > _MAX_BYTES:
                raise ValueError("Codex metadata too large")
            replace_text(directory, _FILE, raw.decode("utf-8"))
            os.fsync(directory)
        return dict(threads=len(threads), edges=sum("parent" in row for row in threads.values()),
                    turns=sum(map(len, owners.values())), changed=changed)
    except (sqlite3.Error, RecursionError) as exc:
        raise ValueError("could not snapshot Codex metadata") from exc
    finally:
        os.close(directory)
