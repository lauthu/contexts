import argparse
from contextlib import redirect_stdout
import fcntl
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from contexts import daemon
from contexts.archive import initialize, resolve_archive


SID = "10000000-1111-2222-3333-444444444444"


class DaemonTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.home = self.base / "codex source"
        self.native = self.home / "sessions" / ("rollout-" + SID + ".jsonl")
        self.native.parent.mkdir(parents=True)
        self.root = self.base / "archive % $data"
        self.id = initialize(self.root)
        self.archive = resolve_archive(self.root)
        self.journal = self.root / ("codex-" + SID) / "sessions" / SID / "events.jsonl"
        env = patch.dict(os.environ, {"HOME": str(self.base), "CODEX_HOME": str(self.home),
                                     "GIT_TERMINAL_PROMPT": "1"}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.parser = argparse.ArgumentParser()
        self.parser.set_defaults(root=self.root)
        daemon.add_options(self.parser)
        self.git = SimpleNamespace(check_config=Mock(return_value={}), sync=Mock(return_value={}))
        module = patch.dict(sys.modules, {"contexts.git_sync": self.git})
        module.start()
        self.addCleanup(module.stop)

    def emit(self, text):
        with self.native.open("a") as stream:
            row = dict(timestamp="2026-01-01T00:00:00Z", type="event_msg",
                       payload=dict(type="user_message", message=text))
            stream.write(json.dumps(row) + "\n")

    def invoke(self, *args, code=0):
        out = StringIO()
        with redirect_stdout(out):
            status = daemon.daemon(self.parser.parse_args(args))
        self.assertEqual(code, status, out.getvalue())
        return json.loads(out.getvalue())

    def test_once_follows_before_sync_and_recovers_offline(self):
        self.emit("first")
        def offline(root):
            self.assertEqual(root, self.root)
            self.assertEqual("0", os.environ["GIT_TERMINAL_PROMPT"])
            self.assertIn("first", self.journal.read_text())
            raise ValueError("private details")
        self.git.sync.side_effect = offline
        report = self.invoke("once", code=1)
        self.assertFalse(report["running"])
        self.assertEqual("ValueError", report["sync"]["error"])
        self.assertNotIn("private details", json.dumps(report))
        self.assertEqual(os.environ["GIT_TERMINAL_PROMPT"], "1")
        self.assertEqual(report, self.invoke("status"))
        self.emit("second")
        self.git.sync.side_effect = None
        report = self.invoke("once")
        self.assertEqual(2, len(self.journal.read_text().splitlines()))
        self.assertEqual(1, report["capture"]["checked"])
        self.assertEqual("ok", report["sync"]["state"])
        self.assertEqual(2, self.git.sync.call_count)

    def test_divergent_source_quarantined_locally_until_exact_prefix_returns(self):
        self.emit("first")
        original = self.native.read_bytes()
        self.invoke("once")
        recorded = self.journal.read_bytes()
        self.native.unlink()
        self.emit("changed")
        for _ in range(2):
            result = self.invoke("once", code=1)
            self.assertEqual(1, result["capture"]["quarantined"])
            self.assertEqual(0, result["capture"]["checked"])
            self.assertEqual("ok", result["sync"]["state"])
            self.assertEqual(recorded, self.journal.read_bytes())
        folder = self.root / ".contexts-local" / "conflicts" / SID
        alternate, = folder.iterdir()
        self.assertIn("changed", alternate.read_text())
        self.assertEqual(sha256(alternate.read_bytes()).hexdigest(), alternate.stem)
        self.assertEqual(0o600, alternate.stat().st_mode & 0o777)
        self.native.write_bytes(original)
        self.emit("more")
        result = self.invoke("once")
        self.assertEqual(0, result["capture"]["quarantined"])
        self.assertTrue(self.journal.read_bytes().startswith(recorded))
        self.assertIn("more", self.journal.read_text())
        self.assertTrue(alternate.is_file())

    def test_instance_lock_no_sync_and_stale_status(self):
        self.assertFalse(self.invoke("status")["running"])
        self.assertFalse(daemon._local(self.archive).exists())
        with daemon._instance(self.archive, create=True):
            self.assertTrue(self.invoke("status")["running"])
            with self.assertRaisesRegex(ValueError, "already running"):
                self.invoke("once", "--no-sync")
        self.assertEqual("disabled", self.invoke("once", "--no-sync")["sync"]["state"])
        self.git.check_config.assert_not_called()
        self.git.sync.assert_not_called()
        self.assertNotIn("pid", self.invoke("status"))

    def test_status_observes_remote_file_lock_without_a_local_directory_lock(self):
        report = self.invoke("once", "--no-sync")
        self.assertTrue(report["host"])
        with (daemon._local(self.archive) / ".process.lock").open("r+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertTrue(self.invoke("status")["running"])
            with self.assertRaisesRegex(ValueError, "already running"):
                self.invoke("once", "--no-sync")
        self.assertFalse(self.invoke("status")["running"])

    def test_refuse_bad_config_archive_or_state(self):
        for option in ("--interval", "--sync-interval"):
            with self.assertRaises(ValueError):
                self.invoke("once", option, "nan")
        with self.assertRaisesRegex(ValueError, "Archive ID"):
            self.invoke("run", "--archive-id", "other")
        self.git.check_config.side_effect = ValueError("not configured")
        with self.assertRaisesRegex(ValueError, "not configured"):
            self.invoke("install")
        target = self.base / "outside"
        target.mkdir()
        (self.root / ".contexts-local").symlink_to(target)
        with self.assertRaisesRegex(ValueError, "symbolic"):
            self.invoke("once", "--no-sync")
        self.assertEqual([], list(target.iterdir()))

    def test_macos_install_and_uninstall(self):
        with patch.object(sys, "platform", "darwin"), patch.object(daemon, "_manager") as manager:
            self.assertTrue(self.invoke("install", "--sync-interval", "90")["installed"])
            path = daemon._service(self.archive)
            plist = plistlib.loads(path.read_bytes())
            self.assertEqual(path.stem, plist["Label"])
            self.assertTrue(plist["KeepAlive"])
            self.assertEqual(0o077, plist["Umask"])
            cmd = plist["ProgramArguments"]
            self.assertIn(str(self.home), cmd)
            self.assertIn(str(self.root), cmd)
            self.assertIn(self.id, cmd)
            self.assertIn("90.0", cmd)
            self.assertNotIn("--no-sync", cmd)
            with self.assertRaisesRegex(ValueError, "already installed"):
                self.invoke("install")
            self.assertFalse(self.invoke("uninstall")["installed"])
            target = f"gui/{os.getuid()}"
            self.assertEqual([call("launchctl", "bootstrap", target, str(path)),
                              call("launchctl", "bootout", target + "/" + path.stem)],
                             manager.call_args_list)

    def test_linux_user_unit_escapes_paths_and_uses_explicit_capture_only_flag(self):
        with patch.object(sys, "platform", "linux"), patch.object(daemon, "_manager") as manager:
            self.invoke("install", "--no-sync")
            path = daemon._service(self.archive)
            unit = path.read_text()
            self.assertIn("archive %% $$data", unit)
            self.assertIn('"--no-sync"', unit)
            self.assertIn("--archive-id", unit)
            self.assertIn("UMask=0077", unit)
            self.invoke("uninstall")
            manager.assert_any_call("systemctl", "--user", "enable", "--now", path.name)
            manager.assert_any_call("systemctl", "--user", "disable", "--now", path.name)
            self.assertFalse(path.exists())

    def test_registration_failure_allows_retry_without_overwriting_an_existing_job(self):
        with patch.object(sys, "platform", "darwin"), patch.object(daemon, "_manager") as manager:
            path = daemon._service(self.archive)
            manager.side_effect = RuntimeError("unavailable")
            with self.assertRaisesRegex(RuntimeError, "unavailable"):
                self.invoke("install")
            self.assertFalse(path.exists())
            manager.side_effect = None
            self.assertTrue(self.invoke("install")["installed"])
            path.write_bytes(b"unrelated job")
            with self.assertRaisesRegex(ValueError, "unrelated"):
                self.invoke("uninstall")
            self.assertEqual(path.read_bytes(), b"unrelated job")

    def test_slow_git_retry_and_graceful_shutdown_do_not_block_native_capture(self):
        # An independent process exercises the actual SIGTERM and flock behavior.
        script = """
from contexts import daemon
import argparse, pathlib, sys, time, types
def sync(root):
    marker = root / ".first-attempt"
    if not marker.exists():
        marker.touch()
        until = time.monotonic() + 10
        while not (root / ".continue").exists() and time.monotonic() < until:
            time.sleep(.05)
        raise ValueError("private error")
    (root / ".retried").touch()
sys.modules['contexts.git_sync'] = types.SimpleNamespace(sync=sync, check_config=lambda _: {})
p = argparse.ArgumentParser()
daemon.add_options(p)
p.set_defaults(root=pathlib.Path(sys.argv[1]))
raise SystemExit(daemon.daemon(p.parse_args(["run", "--interval", ".1", "--sync-interval", "1"])))
"""
        child = subprocess.Popen([sys.executable, "-B", "-c", script, str(self.root)],
                                 cwd=Path(__file__).resolve().parents[1],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        def wait_for(predicate):
            until = time.monotonic() + 8
            while time.monotonic() < until:
                if predicate():
                    return
                if child.poll() is not None:
                    self.fail(child.communicate())
                time.sleep(.05)
            self.fail("Timed out waiting for daemon")
        try:
            wait_for(lambda: (self.root / ".first-attempt").exists())
            self.assertTrue(self.invoke("status")["running"])
            self.emit("live")
            wait_for(lambda: self.journal.exists() and "live" in self.journal.read_text())
            (self.root / ".continue").touch()
            wait_for(lambda: (self.root / ".retried").exists())
            wait_for(lambda: self.invoke("status")["sync"]["state"] == "ok")
            child.terminate()
            out, err = child.communicate(timeout=5)
            self.assertEqual(child.returncode, 0, err)
            self.assertNotIn("private error", out + err)
            self.assertFalse(json.loads(out)["running"])
        finally:
            if child.poll() is None:
                child.kill()
                child.communicate()
