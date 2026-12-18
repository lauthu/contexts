"""Run a local native follower and schedule independent, noninteractive Git syncs."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import plistlib
import signal
import socket
import subprocess
import sys
import time

from .archive import _process_lock, _read, _write, _xdg, resolve_archive
from .follow_codex import FollowService, _roots
from .import_store import _temporary
from .portable import locked
from .store import _DIRECTORY


def add_options(parser):
    commands = parser.add_subparsers(dest="operation", required=True)
    for command, help_text in (
            ("run", "follow local Codex sessions and sync in the foreground"),
            ("once", "finish one capture pass, then sync once"),
            ("install", "install and start a per-user launchd or systemd service")):
        p = commands.add_parser(command, help=help_text)
        p.add_argument("--codex-home", type=Path, default=Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex"))
        p.add_argument("--interval", type=float, default=2, help="seconds between native scans (default: 2)")
        p.add_argument("--sync-interval", type=float, default=300, help="seconds between Git syncs (default: 300)")
        p.add_argument("--no-sync", action="store_true", help="capture only, without Git")
        if command == "run":
            p.add_argument("--archive-id", help="require this exact archive ID on startup")
    commands.add_parser("status", help="inspect local daemon and sync status")
    commands.add_parser("uninstall", help="stop and remove the per-user service")


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _local(archive):
    return archive.root / ".contexts-local" / "daemon"


@contextmanager
def _instance(archive, *, create):
    """A directory lock is released even on abrupt exit. Never trust a stale PID."""
    local = _local(archive)
    for path in (local.parent, local):
        if create:
            path.mkdir(mode=0o700, exist_ok=True)
        if path.is_symlink():
            raise ValueError("Daemon state cannot be a symbolic link")
    directory = os.open(local, _DIRECTORY)
    lock = None
    try:
        try:
            lock = _process_lock(directory, create=create)
        except BlockingIOError:
            if create:
                raise ValueError("A daemon is already running for this archive") from None
            yield None
        else:
            yield directory
    finally:
        if lock is not None:
            os.close(lock)
        os.close(directory)


def _status(archive):
    local = _local(archive)
    try:
        with _instance(archive, create=False) as directory:
            report = _read(local / "status.json") or {}
            running = directory is None
    except FileNotFoundError:
        report, running = {}, False
    if not running:
        report.pop("pid", None)
    service = _service(archive)
    return dict(report, archive_id=archive.identifier, running=running,
                installed=bool(service and service.is_file()))


def _sync(root):
    from .git_sync import sync
    return sync(root)


class _Stop(Exception):
    """Exit at a scan boundary, allowing in-flight writes to finish."""


class _Capture(FollowService):
    """Reuse the native follower's hot and cold queues, including error recovery."""

    @staticmethod
    def on_conflict(store, candidate):
        """Keep a divergent normalized snapshot on this machine, outside Git."""
        folder = store.root / ".contexts-local" / "conflicts"
        with locked(folder), locked(folder / store.session_id) as fd:
            digest = sha256()
            with _temporary(fd) as (name, output):
                for chunk in iter(lambda: candidate.read(1024 * 1024), b""):
                    digest.update(chunk)
                    output.write(chunk)
                output.flush()
                os.fsync(output.fileno())
                os.replace(name, digest.hexdigest() + ".jsonl", src_dir_fd=fd, dst_dir_fd=fd)
                os.fsync(fd)

    def __init__(self, archive, args, directory):
        super().__init__(args.codex_home, archive.root)
        self.archive = archive
        self.args = args
        self.directory = directory
        self.stop = False
        self.pending = None
        self.next_sync = 0
        self.next_report = 0
        self.sync_status = {"state": "disabled" if args.no_sync else "waiting", "failures": 0}
        self.report_data = dict(pid=os.getpid(), host=socket.gethostname(), started_at=_now(), interval=args.interval,
                                sync_interval=args.sync_interval, sync=self.sync_status)

    def publish(self):
        checked = self.checked.keys() & self.sources.keys()
        conflicts = self.quarantined & checked
        self.report_data.update(updated_at=_now(), capture=dict(
            discovered=len(self.sources), checked=len(checked - conflicts - self.failures.keys()),
            quarantined=len(conflicts), failures=len(self.failures),
            metadata_error=bool(self.metadata_error)))
        _write(self.directory, "status.json", self.report_data)
        self.next_report = time.monotonic() + 30

    def _complete(self):
        try:
            report = self.pending.result()
        except Exception as exc:
            # Exception messages may contain private remote URLs, paths or Git output.
            failures = self.sync_status["failures"] + 1
            delay = min(self.args.sync_interval, 15 * 2 ** min(failures - 1, 5))
            self.sync_status.update(state="error", failures=failures, error=type(exc).__name__,
                                    retry_seconds=delay, failed_at=_now())
        else:
            delay = self.args.sync_interval
            self.sync_status.update(state="ok", failures=0, succeeded_at=_now())
            if report:
                for key in ("commit", "published", "retries", "sessions"):
                    if key in report:
                        self.sync_status[key] = report[key]
            self.sync_status.pop("error", None)
            self.sync_status.pop("retry_seconds", None)
        self.next_sync = time.monotonic() + delay
        self.pending = None
        self.publish()

    def _schedule(self):
        self.archive.check_identity()
        self.sync_status.update(state="syncing", attempted_at=_now())
        self.pending = self.worker.submit(_sync, self.root)
        self.publish()

    def discover(self):
        if self.stop:
            raise _Stop()
        super().discover()
        if self.pending and self.pending.done():
            self._complete()
        if not self.args.no_sync and self.args.operation == "run" and self.pending is None:
            if time.monotonic() >= self.next_sync:
                self._schedule()
        if time.monotonic() >= self.next_report:
            self.publish()

    def shutdown(self, signum, frame):
        self.stop = True

    def serve(self):
        once = self.args.operation == "once"
        signals = (signal.SIGTERM, signal.SIGINT)
        previous = {s: signal.signal(s, self.shutdown) for s in signals}
        try:
            # The normal follower emits per-session JSON. Keep the service output
            # bounded and avoid collecting paths or diagnostic text in system logs.
            with open(os.devnull, "w") as sink, redirect_stdout(sink), redirect_stderr(sink), \
                    ThreadPoolExecutor(max_workers=1) as self.worker:
                try:
                    result = self.run(self.args.interval, once, archive=self.archive)
                    if once and not self.args.no_sync and not self.stop:
                        self._schedule()
                except _Stop:
                    result = 0
                finally:
                    if self.pending:
                        self._complete()
                    self.report_data["stopped_at"] = _now()
                    self.publish()
            return int(bool(result or (once and (self.quarantined or self.sync_status["state"] == "error"))))
        finally:
            for s, handler in previous.items():
                signal.signal(s, handler)


def _service(archive):
    label = "local.contexts.daemon." + archive.identifier
    if sys.platform == "darwin":
        return Path.home() / "Library" / "LaunchAgents" / (label + ".plist")
    if sys.platform.startswith("linux"):
        return _xdg("XDG_CONFIG_HOME", ".config") / "systemd" / "user" / (label + ".service")
    return None


def _unit_arg(value):
    if any(ord(ch) < 32 for ch in value):
        raise ValueError("Service paths cannot contain control characters")
    return json.dumps(value.replace("%", "%%").replace("$", "$$"), ensure_ascii=False)


def _definition(archive, args, path):
    # Use this exact interpreter and package root, including virtual environments
    # and source checkouts where there is no globally installed ctx executable.
    cwd = str(Path(__file__).resolve().parents[1])
    command = [sys.executable, "-B", "-c", "from contexts.cli import main; raise SystemExit(main())",
               "--archive", str(archive.root), "daemon", "run", "--archive-id", archive.identifier,
               "--codex-home", str(args.codex_home), "--interval", str(args.interval),
               "--sync-interval", str(args.sync_interval)]
    if args.no_sync:
        command.append("--no-sync")
    if path.suffix == ".plist":
        return plistlib.dumps(dict(Label=path.stem, ProgramArguments=command, WorkingDirectory=cwd,
                                   EnvironmentVariables={"GIT_TERMINAL_PROMPT": "0"},
                                   RunAtLoad=True, KeepAlive=True, ThrottleInterval=15, Umask=0o077))
    if any(ord(ch) < 32 for ch in cwd):
        raise ValueError("Service paths cannot contain control characters")
    return ("[Unit]\nDescription=Contexts " + archive.identifier +
            "\n[Service]\nType=simple\nUMask=0077\nEnvironment=GIT_TERMINAL_PROMPT=0\n"
            "WorkingDirectory=" + cwd.replace("%", "%%") + "\nExecStart=" +
            " ".join(map(_unit_arg, command)) +
            "\nRestart=on-failure\nRestartSec=15\n[Install]\nWantedBy=default.target\n").encode()


def _manager(*cmd):
    result = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    if result.returncode:
        raise RuntimeError(f"{cmd[0]} failed ({result.returncode}). Check the user service manager.")


def _register(path, installing):
    if path.suffix == ".plist":
        target = f"gui/{os.getuid()}"
        if installing:
            _manager("launchctl", "bootstrap", target, str(path))
        else:
            _manager("launchctl", "bootout", target + "/" + path.stem)
    else:
        if installing:
            _manager("systemctl", "--user", "daemon-reload")
        _manager("systemctl", "--user", "enable" if installing else "disable", "--now", path.name)


def _configure(archive, args):
    path = _service(archive)
    if not path:
        raise ValueError("Run the foreground daemon on this platform")
    if path.is_symlink():
        raise ValueError("Refusing a symbolic link for a daemon service")
    if args.operation == "install":
        if _status(archive)["running"]:
            raise ValueError("Stop the current daemon before installing a service")
        data = _definition(archive, args, path)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            raise ValueError("Service already installed. Uninstall before changing its settings.") from None
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
            _register(path, installing=True)
        except (OSError, RuntimeError):
            # A failed registration must not block the next installation attempt.
            path.unlink(missing_ok=True)
            raise
    else:
        if not path.is_file():
            raise ValueError("Daemon service is not installed")
        if archive.identifier.encode() not in path.read_bytes():
            raise ValueError("Refusing to remove an unrelated service")

        _register(path, installing=False)
        path.unlink()
        if path.suffix == ".service":
            _manager("systemctl", "--user", "daemon-reload")


def daemon(args):
    archive = resolve_archive(args.root)
    if not archive.identifier:
        raise ValueError("Use 'ctx archive init PATH' before configuring a daemon")
    if getattr(args, "archive_id", None) not in (None, archive.identifier):
        raise ValueError("Archive ID no longer matches the installed service")
    if args.operation in ("install", "run", "once"):
        if not 0.1 <= args.interval <= 3600 or not math.isfinite(args.sync_interval) or args.sync_interval < 1:
            raise ValueError("Use a 0.1–3600 second scan interval and a sync interval of at least one second")
        args.codex_home, _ = _roots(args.codex_home, archive.root)
        if not args.no_sync:
            from .git_sync import check_config
            check_config(archive.root)
    result = 0
    if args.operation in ("install", "uninstall"):
        _configure(archive, args)
    elif args.operation in ("run", "once"):
        with _instance(archive, create=True) as directory:
            old = os.environ.get("GIT_TERMINAL_PROMPT")
            os.environ["GIT_TERMINAL_PROMPT"] = "0"
            try:
                result = _Capture(archive, args, directory).serve()
            finally:
                if old is None:
                    del os.environ["GIT_TERMINAL_PROMPT"]
                else:
                    os.environ["GIT_TERMINAL_PROMPT"] = old
    print(json.dumps(_status(archive), indent=2))
    return result
