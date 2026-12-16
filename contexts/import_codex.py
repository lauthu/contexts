"""Import bounded local Codex histories without touching the source store."""

from collections import Counter
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat

from .archive_metadata import archive_title, snapshot_metadata
from .import_index import write_index
from .import_store import write_import
from .rollout_decode import iter_rollout
from .store import SessionStore
from .thread_db import open_history
from .views import render


_UUID = r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
_NATIVE_NAME = re.compile(r"(?:^|[-_])(" + _UUID + r")\.jsonl$")


@dataclass(frozen=True)
class Source:
    path: Path
    origin: str
    size: int
    device: int
    inode: int

    def records(self, stats):
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(self.path, flags), "rb") as stream:
            info = os.fstat(stream.fileno())
            if ((info.st_dev, info.st_ino) != (self.device, self.inode)
                    or not stat.S_ISREG(info.st_mode) or info.st_size < self.size):
                raise ValueError("native rollout changed identity or shrank during import")
            yield from iter_rollout(stream, self.size, stats)


def inventory(home):
    sources = {}
    for origin in ("sessions", "archived_sessions"):
        directory = home / origin
        if directory.is_symlink():
            raise ValueError(f"unexpected symbolic link at {origin}")
        if not directory.is_dir():
            continue
        for parent, _, files in os.walk(directory):
            for name in sorted(files):
                if not name.endswith(".jsonl"):
                    continue
                match = _NATIVE_NAME.search(name)
                if not match:
                    raise ValueError(f"unrecognized JSONL filename in {origin}")
                # Fork filenames can carry both the parent and the child UUID.
                sid = match[1].lower()
                path = Path(parent, name)
                info = path.lstat()
                if not stat.S_ISREG(info.st_mode):
                    raise ValueError("rollout path is not a regular file")
                if sid in sources:
                    raise ValueError(f"two native files claim the same session {sid}")
                sources[sid] = Source(path, origin, info.st_size, info.st_dev, info.st_ino)
    return sources


def _titles(home):
    result = {}
    state = home / "state_5.sqlite"
    if state.is_file() and not state.is_symlink():
        db = sqlite3.connect(state.as_uri() + "?mode=ro", uri=True)
        try:
            fields = {r[1] for r in db.execute("PRAGMA table_info(threads)")}
            if {"title", "id"} <= fields:
                name = "coalesce(nullif(name,''),title)" if "name" in fields else "title"
                for sid, value in db.execute("SELECT id, substr(" + name + ",1,384) FROM threads"):
                    result[sid] = archive_title(value)
        finally:
            db.close()
    index = home / "session_index.jsonl"
    if index.is_file() and not index.is_symlink():
        with index.open("rb") as stream:
            for line in stream:
                try:
                    header = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
                if isinstance(header, dict) and isinstance(header.get("id"), str):
                    title = archive_title(header.get("thread_name"))
                    if title:
                        result[header["id"]] = title
    return result


def _record_hash(digest, key, ts, kind, payload):
    data = json.dumps([key, ts, kind, payload], ensure_ascii=True, sort_keys=True,
                      separators=(",", ":")).encode("ascii")
    digest.update(data)
    digest.update(b"\n")


def _capture(records, row, digest):
    for key, ts, kind, payload in records:
        row["events"] += 1
        row["last_ts"] = ts
        if kind not in ("session.started", "turn.started", "turn.completed"):
            row["metadata_only"] = False
        item = payload.get("item") or {}
        if kind == "user.message":
            row["users"] += 1
            if not row["title"]:
                row["title"] = archive_title(payload.get("text"))
        elif kind == "item.completed" and item.get("type") == "agentMessage":
            row["assistants"] += 1
        elif kind.startswith("item.") and item.get("type") not in ("agentMessage", "plan", "contextCompaction"):
            row["tool_events"] += 1
        if digest is not None:
            _record_hash(digest, key, ts, kind, payload)
        yield key, ts, kind, payload


def _verify_disk(store, count, expected):
    digest = hashlib.sha256()
    events = store.events()  # validates complete records, IDs and sequence numbers
    for event in events:
        source = event.get("source_id", "")
        if not source.startswith("native-import:"):
            raise ValueError("imported journal has a foreign source ID")
        _record_hash(digest, source[len("native-import:"):], event["ts"], event["kind"], event["payload"])
    if len(events) != count or digest.digest() != expected.digest():
        raise ValueError("reopened journal differs from the normalized source")


def import_codex(home, root, *, verify=False, progress=None):
    home, root = Path(home).expanduser().resolve(strict=True), Path(root).expanduser().resolve()
    if root == home or home in root.parents:
        raise ValueError("choose a destination outside the native Codex home")
    if not home.is_dir():
        raise ValueError("Codex home is not a directory")
    sources = inventory(home)
    titles = _titles(home)
    rows, failures, snapshots = [], [], {}
    totals, decode_stats = Counter(), Counter()
    with open_history(home) as db:
        db_ids = set(db.threads())
        all_ids = sorted(set(sources) | db_ids)
        if not all_ids:
            raise ValueError("no local Codex session histories found")
        for n, sid in enumerate(all_ids, 1):
            try:
                if not re.fullmatch(_UUID, sid):
                    raise ValueError("invalid native session ID")
                source = sources.get(sid)
                ctx = "codex-" + sid
                stats = Counter()
                def read_source(counter):
                    return source.records(counter) if source else db.events(sid, counter)

                row = {"session_id": sid, "context_id": ctx, "title": titles.get(sid, ""),
                       "origin": source.origin if source else "sqlite", "events": 0, "users": 0,
                       "assistants": 0, "tool_events": 0, "last_ts": None,
                       "history": True, "metadata_only": True}
                expected = hashlib.sha256() if verify else None
                changed, count = write_import(root, ctx, sid, _capture(read_source(stats), row, expected))
                store = SessionStore(root, ctx, sid)
                if verify:
                    _verify_disk(store, count, expected)
                    again, second_count = write_import(root, ctx, sid, read_source(Counter()))
                    if again or second_count != count:
                        raise ValueError("snapshot replay changed the imported journal")
                views = [store.path / (v + ".md") for v in ("history", "summary", "handoff")]
                if changed or any(not v.is_file() or v.stat().st_mtime_ns <
                                  (store.path / "events.jsonl").stat().st_mtime_ns for v in views):
                    render(store)
                rows.append(row)
                snapshots[sid] = {"origin": row["origin"], "events": count,
                                  "source_bytes": source.size if source else None}
                if verify:
                    snapshots[sid]["normalized_sha256"] = expected.hexdigest()
                totals["changed" if changed else "unchanged"] += 1
                totals[row["origin"]] += 1
                for k in ("events", "users", "assistants", "tool_events"):
                    totals[k] += row[k]
                if row["users"] + row["assistants"] == 0:
                    totals["without_dialogue"] += 1
                if row["metadata_only"]:
                    totals["metadata_only"] += 1
                if source and sid in db_ids:
                    projection = db.projection(sid)
                    if projection and projection[0] == source.size:
                        totals["db_projection_at_snapshot_size"] += 1
                decode_stats.update(stats)
            except (ValueError, OSError, sqlite3.Error, RuntimeError) as exc:
                failures.append({"session": sid, "error": str(exc)})
            if progress and (n % 100 == 0 or n == len(all_ids)):
                progress(n, len(all_ids))
    idx = write_index(root, rows) if rows and not failures else None
    metadata = None
    if rows:
        try:
            metadata = snapshot_metadata(root, home)
        except (OSError, ValueError) as exc:
            failures.append({"metadata_error": str(exc)})
    return {"metadata": metadata, "discovered": len(all_ids), "rollout_files": len(sources),
            "sqlite_threads": len(db_ids), "rollout_bytes": sum(s.size for s in sources.values()),
            "imported": len(rows), "verified_and_replayed": len(rows) if verify else 0,
            "counts": dict(totals), "decode": dict(decode_stats), "errors": failures,
            "index": str(idx) if idx else None, "snapshots": snapshots}
