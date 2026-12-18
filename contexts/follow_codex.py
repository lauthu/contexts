"""Follow local Codex rollouts into their native journals as new events arrive."""

import argparse
from collections import Counter, deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
import time

from .archive import initialize, resolve_archive
from .archive_metadata import snapshot_metadata
from .import_codex import _NATIVE_NAME
from .import_store import JournalConflict, _staging_lock, _write_candidate, import_snapshot
from .rollout_decode import RolloutCursor, iter_rollout
from .store import SessionStore
from .views import render


_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z")


def _fingerprint(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _anchor(stream, offset):
    start = max(offset - 4096, 0)
    stream.seek(start)
    return hashlib.blake2s(stream.read(offset - start)).digest()


def _observe_view_updates(records, stats):
    for event in records:
        # A user can redirect a running turn or close the client before its
        # completion. Publish the new goal in the same poll as its event.
        if event[2] in ("user.message", "turn.completed"):
            stats["refresh_views"] = True
        yield event


def _discover(home, selected=None):
    """One directory walk per origin. A bad or ambiguous UUID cannot hide its peers."""
    sources, errors = {}, {}

    def scan_error(exc):
        if not isinstance(exc, FileNotFoundError):
            errors[str(exc.filename)] = str(exc)

    for origin in ("sessions", "archived_sessions"):
        folder = home / origin
        if folder.is_symlink():
            errors[origin] = "native sessions directory is a symbolic link"
            continue
        for base, _, names in os.walk(folder, onerror=scan_error):
            for name in names:
                match = _NATIVE_NAME.search(name)
                if not match:
                    continue
                sid = match[1].lower()
                if (selected is not None and sid not in selected) or sid in errors:
                    continue
                path = Path(base, name)
                try:
                    info = path.lstat()
                    if not stat.S_ISREG(info.st_mode):
                        raise ValueError("expected a regular native rollout")
                    if sid in sources:
                        raise ValueError("two native files claim the same session")
                    sources[sid] = path, _fingerprint(info)
                except FileNotFoundError:
                    continue  # Session archived while enumerating this directory.
                except (OSError, ValueError) as exc:
                    sources.pop(sid, None)
                    errors[sid] = str(exc)
    if selected is not None:
        for sid in selected - sources.keys() - errors.keys():
            errors[sid] = "native rollout not currently found"
    return sources, errors


def _find(home, sid):
    sources, errors = _discover(home, {sid})
    if sid not in sources:
        raise ValueError(errors.get(sid, "native rollout not currently found"))
    return sources[sid][0]


def _open_source(home, path):
    # Resolve every directory without following symlinks, even if another
    # process moves/replaces an ancestor after discovery.
    parts = path.relative_to(home).parts
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
    directory = os.open(home, flags)
    try:
        for part in parts[:-1]:
            subdir = os.open(part, flags, dir_fd=directory)
            os.close(directory)
            directory = subdir
        return os.fdopen(os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                                 dir_fd=directory), "rb")
    finally:
        os.close(directory)


def _roots(home, root):
    home = Path(home).expanduser().resolve(strict=True)
    root = Path(root).expanduser().resolve()
    if not home.is_dir() or root == home or home in root.parents:
        raise ValueError("use a native Codex directory and a destination outside its tree")
    return home, root


class RolloutFollower:
    def __init__(self, home, root, sid, *, path=None, on_conflict=None):
        if not _UUID.fullmatch(sid):
            raise ValueError("expected a lowercase native session UUID")
        self.home, root = _roots(home, root)
        self.managed = path is not None
        self.path = path if self.managed else _find(self.home, sid)
        self.store = SessionStore(root, "codex-" + sid, sid)
        self.cursor = None
        self.count = 0
        self.source = None
        self.journal = None
        self.anchor = None
        self.on_conflict = on_conflict

    def _bootstrap(self, source, limit, stats):
        cursor = RolloutCursor()
        events = iter_rollout(source, limit, stats, cursor=cursor)
        changed, count, output = import_snapshot(self.store, events, recover_partial=True,
                                                on_conflict=self.on_conflict)
        self.cursor, self.count, self.journal = cursor, count, _fingerprint(output)
        return changed

    def _append(self, source, limit, stats):
        with tempfile.SpooledTemporaryFile(max_size=1024 * 1024) as delta:
            events = _observe_view_updates(iter_rollout(source, limit, stats, cursor=self.cursor), stats)
            count = _write_candidate(delta, self.store.context_id, self.store.session_id, events,
                                     first_seq=self.count + 1)
            if count == self.count:
                return False
            with self.store.directory() as directory, _staging_lock(directory):
                fcntl.flock(directory, fcntl.LOCK_EX)
                flags = os.O_WRONLY | os.O_APPEND | os.O_NONBLOCK | os.O_NOFOLLOW
                fd = os.open("events.jsonl", flags, dir_fd=directory)
                with os.fdopen(fd, "ab") as output:
                    info = os.fstat(fd)
                    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                            or self.journal != _fingerprint(info)):
                        raise ValueError("destination changed while following; recheck canonical prefix")
                    delta.seek(0)
                    shutil.copyfileobj(delta, output, length=256 * 1024)
                    output.flush()
                    os.fsync(fd)
                    self.journal = _fingerprint(os.fstat(fd))
            self.count = count
            return True

    def poll(self):
        """Ingest a fixed byte snapshot. Discard in-memory progress after any error."""
        try:
            if not self.managed and not self.path.exists():
                self.path = _find(self.home, self.store.session_id)
            with _open_source(self.home, self.path) as source:
                info = os.fstat(source.fileno())
                if not stat.S_ISREG(info.st_mode):
                    raise ValueError("expected a regular native rollout")
                mark = _fingerprint(info)
                previous_count = self.count if self.cursor is not None else None
                journal_path = self.store.path / "events.jsonl"
                try:
                    destination = _fingerprint(journal_path.lstat())
                except FileNotFoundError:
                    destination = None
                if self.cursor is not None and mark == self.source and destination == self.journal:
                    return None
                stats = Counter()
                # Rotations, truncations, same-size rewrites and outside journal
                # writers must pass the full prefix comparison again.
                incremental = (self.cursor is not None and destination == self.journal
                               and self.source[:2] == mark[:2] and mark[2] > self.source[2]
                               and self.anchor == _anchor(source, self.cursor.offset))
                if incremental:
                    changed = self._append(source, info.st_size, stats)
                else:
                    try:
                        changed = self._bootstrap(source, info.st_size, stats)
                    except JournalConflict as exc:
                        if self.on_conflict is None:
                            raise
                        # The callback saved this exact snapshot. Recheck the entire
                        # prefix whenever either version changes, without busy retries.
                        self.cursor = None
                        self.source, self.journal = mark, _fingerprint(exc.journal)
                        return dict(session=self.store.session_id, changed=False, added=0,
                                    quarantined=True)
                if os.fstat(source.fileno()).st_size < info.st_size:
                    raise ValueError("native rollout shrank during polling")
                self.source = mark
                self.anchor = _anchor(source, self.cursor.offset)
                refresh = bool(stats["refresh_views"])
                if not incremental:
                    views = (self.store.path / (name + ".md") for name in ("history", "summary", "handoff"))
                    refresh = any(not view.is_file() or view.stat().st_mtime_ns < self.journal[3] for view in views)
                if refresh:
                    render(self.store)
                return {"session": self.store.session_id, "source_bytes": info.st_size,
                        "complete_bytes": self.cursor.offset, "events": self.count, "changed": changed,
                        "added": None if previous_count is None else self.count - previous_count}
        except BaseException:
            # The process may have died after a partial or complete append. A
            # canonical rebuild validates every existing byte before extending.
            self.cursor = None
            raise


# Keep decoder state for recently written sessions. All other verified
# sources retain only their filesystem fingerprints until they change.
_HOT_SECONDS = 300
_MAX_CURSORS = 24


class FollowService:
    on_conflict = None

    def __init__(self, home, root, selected=None):
        self.home, self.root = _roots(home, root)
        self.selected = selected
        self.checked = {}
        self.quarantined = set()
        self.cursors = {}
        self.running = {}
        self.failures = {}
        self.retry = {}
        self.queues = [deque(), deque()]
        self.sources = {}
        self.metadata_due = 0
        self.metadata_error = None

    def report(self, key, reason):
        if self.failures.get(key) != reason:
            print(json.dumps({"session": key, "error": reason}), file=sys.stderr, flush=True)
        self.failures[key] = reason

    def discover(self):
        self.sources, discovery_errors = _discover(self.home, self.selected)
        now = time.time_ns()
        busy = {sid for sid, _ in self.running.values()}
        jobs = [[], []]
        for key in list(self.failures):
            if key not in discovery_errors and key not in self.retry:
                del self.failures[key]
        for key, reason in discovery_errors.items():
            self.report(key, reason)
        for sid, (path, source) in self.sources.items():
            if sid in busy or time.monotonic() < self.retry.get(sid, (0, 0))[0]:
                continue
            if sid in self.checked:
                journal = self.root / ("codex-" + sid) / "sessions" / sid / "events.jsonl"
                try:
                    dest = _fingerprint(journal.lstat())
                except FileNotFoundError:
                    dest = None
                except OSError as exc:
                    self.report(sid, str(exc))
                    continue
                if (source, dest) == self.checked[sid] and sid not in self.retry:
                    continue
            # New work (including forks) takes the hot lane immediately.
            # One separate worker makes steady progress through cold history.
            hot = now - source[3] < _HOT_SECONDS * 10**9
            jobs[0 if hot else 1].append((-source[3], sid))
        self.queues = [deque(sid for _, sid in sorted(group)) for group in jobs]
        for sid in list(self.cursors):
            if sid not in busy and (sid not in self.sources or
                    now - self.sources[sid][1][3] >= _HOT_SECONDS * 10**9):
                del self.cursors[sid]

    def _sync(self, sid, path, follower):
        if follower is None:
            follower = RolloutFollower(self.home, self.root, sid, path=path, on_conflict=self.on_conflict)
        follower.path = path
        return follower, follower.poll()

    def start(self, pool):
        lanes = {lane for _, lane in self.running.values()}
        for lane in (0, 1):
            if lane in lanes:
                continue
            # Both workers can service hot arrivals. Never occupy the hot
            # worker with a cold bootstrap (a historical replay can be large).
            queue = self.queues[0] if self.queues[0] else self.queues[lane]
            if not queue:
                continue
            sid = queue.popleft()
            path, _ = self.sources[sid]
            future = pool.submit(self._sync, sid, path, self.cursors.pop(sid, None))
            self.running[future] = sid, lane

    def finish(self, completed):
        for future in completed:
            sid, _ = self.running.pop(future)
            try:
                follower, result = future.result()
            except Exception as exc:
                self.report(sid, str(exc))
                delay = min(60, max(1, self.retry.get(sid, (0, 0))[1] * 2))
                self.retry[sid] = time.monotonic() + delay, delay
                continue
            self.failures.pop(sid, None)
            self.retry.pop(sid, None)
            self.checked[sid] = follower.source, follower.journal
            if result and result.get("quarantined"):
                self.quarantined.add(sid)
            else:
                self.quarantined.discard(sid)
            if result is not None and result["changed"]:
                self.metadata_due = min(self.metadata_due, time.monotonic() + 10)
            if time.time_ns() - follower.source[3] < _HOT_SECONDS * 10**9:
                self.cursors[sid] = follower
                if len(self.cursors) > _MAX_CURSORS:
                    del self.cursors[next(iter(self.cursors))]
            if result is not None and (result["changed"] or result["added"] is None):
                print(json.dumps(result), flush=True)

    def _snapshot(self):
        try:
            if self.root.is_dir():
                snapshot_metadata(self.root, self.home)
            self.metadata_error = None
        except (OSError, ValueError) as exc:
            if self.metadata_error != str(exc):
                print(json.dumps({"metadata_error": str(exc)}), file=sys.stderr, flush=True)
            self.metadata_error = str(exc)

    def run(self, interval, once, *, archive=None):
        # Keep slower metadata scans independent of the live and backfill workers.
        metadata = None
        with ThreadPoolExecutor(max_workers=3) as pool:
            while True:
                if archive is not None:
                    archive.check_identity()
                self.discover()
                if metadata is not None and metadata.done():
                    metadata.result()
                    metadata = None
                if not once and metadata is None and time.monotonic() >= self.metadata_due:
                    self.metadata_due = time.monotonic() + 60
                    metadata = pool.submit(self._snapshot)
                deadline = time.monotonic() + interval
                while once or time.monotonic() < deadline:
                    self.start(pool)
                    remaining = max(0, deadline - time.monotonic())
                    if not self.running:
                        if once:
                            self._snapshot()
                            return int(bool(self.failures or self.metadata_error))
                        time.sleep(remaining)
                        break
                    completed, _ = wait(self.running, timeout=None if once else remaining,
                                        return_when=FIRST_COMPLETED)
                    self.finish(completed)


def add_options(parser):
    parser.add_argument("--home", "--codex-home", type=Path,
                        default=Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex"),
                        help="native Codex home (read-only)")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--all", action="store_true", help="discover and follow every local native rollout")
    mode.add_argument("--session", action="append", help="explicit native UUID; repeat per session")
    parser.add_argument("--interval", default=2.0, type=float, help="seconds between discovery polls")
    parser.add_argument("--once", action="store_true", help="synchronize current sources once and exit")


def follow(args):
    sessions = set(args.session or ())
    if (not 0.1 <= args.interval <= 3600 or len(sessions) != len(args.session or ()) or
            any(not _UUID.fullmatch(sid) for sid in sessions)):
        raise ValueError("choose an interval of 0.1–3600 seconds and unique lowercase session UUIDs")
    archive = resolve_archive(args.root)
    service = FollowService(args.home, archive.root, None if args.all else sessions)
    if archive.needs_initialization():
        initialize(archive.root)
        archive = resolve_archive(archive.root)
    return service.run(args.interval, args.once, archive=archive)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", "--root", dest="root", type=Path, help="Contexts archive directory")
    add_options(parser)
    try:
        return follow(parser.parse_args(argv))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    sys.exit(main())
