"""Exercise discovery through the CLI, with synthetic native rollouts and a live poll loop."""

from contextlib import contextmanager
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest



REPO = Path(__file__).resolve().parents[1]
PARENT = "10000000-1111-2222-3333-444444444444"
CHILD = "20000000-1111-2222-3333-444444444444"
ARCHIVED = "30000000-1111-2222-3333-444444444444"
SIBLING = "40000000-1111-2222-3333-444444444444"


def line(text):
    return (json.dumps({"timestamp": "2026-12-12T01:02:03.004Z", "type": "event_msg",
                        "payload": {"type": "user_message", "message": text}}) + "\n").encode()


class FollowDiscoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.home = self.base / "native"
        self.root = self.base / "records"
        self.active = self.home / "sessions" / "2026" / "12" / "12"
        self.archive = self.home / "archived_sessions"
        self.active.mkdir(parents=True)
        self.archive.mkdir()
        self.args = ["--home", str(self.home), "--root", str(self.root)]

    def rollout(self, sid, *messages, folder=None, parent=None):
        suffix = parent + "_" + sid if parent else sid
        path = (folder or self.active) / ("rollout-2026-12-12T01-02-03-" + suffix + ".jsonl")
        path.write_bytes(b"".join(line(text) for text in messages))
        return path

    def journal(self, sid):
        return self.root / ("codex-" + sid) / "sessions" / sid / "events.jsonl"

    def contents(self, sid):
        journal = self.journal(sid)
        if not journal.exists():
            return []
        # A reader can catch an append between a write and the newline.
        data = journal.read_bytes().split(b"\n")[:-1]
        rows = [json.loads(record) for record in data]
        self.assertEqual([r["seq"] for r in rows], list(range(1, len(rows) + 1)))
        return [r["payload"]["text"] for r in rows if r["kind"] == "user.message"]

    def once(self, *mode):
        return subprocess.run([sys.executable, "-m", "contexts.follow_codex", *self.args, *mode, "--once"],
                              cwd=REPO, capture_output=True, text=True, timeout=15)

    @contextmanager
    def running(self):
        with (self.base / "daemon.log").open("w+") as log:
            proc = subprocess.Popen([sys.executable, "-m", "contexts.follow_codex",
                                     *self.args, "--all", "--interval", "0.1"],
                                    cwd=REPO, stdout=log, stderr=log)
            try:
                yield proc
            finally:
                if proc.poll() is None:
                    proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()

    def wait_messages(self, proc, sid, expected):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                self.fail("poll loop exited " + str(proc.returncode) + ": " +
                          (self.base / "daemon.log").read_text())
            if self.contents(sid) == expected:
                return
            time.sleep(0.025)
        self.fail(f"timed out on {sid}: " + (self.base / "daemon.log").read_text())

    def test_live_discovers_forks_archival_move_and_incremental_tail(self):
        source = self.rollout(PARENT, "initial")
        with self.running() as proc:
            self.wait_messages(proc, PARENT, ["initial"])
            first_bytes = self.journal(PARENT).read_bytes()
            fork = self.rollout(CHILD, "child only", parent=PARENT)
            self.rollout(ARCHIVED, "first seen in archive", folder=self.archive)
            self.wait_messages(proc, CHILD, ["child only"])
            self.wait_messages(proc, ARCHIVED, ["first seen in archive"])
            self.assertEqual(self.contents(PARENT), ["initial"])
            moved = source.rename(self.archive / source.name)
            with moved.open("ab") as stream:
                stream.write(line("after archive"))
            self.wait_messages(proc, PARENT, ["initial", "after archive"])
            self.assertTrue(self.journal(PARENT).read_bytes().startswith(first_bytes))
            raw = line("small completed append")
            with fork.open("ab") as stream:
                stream.write(raw[:-3])
            # Another newly discovered thread proves the monitor kept polling.
            self.rollout(SIBLING, "sibling")
            self.wait_messages(proc, SIBLING, ["sibling"])
            self.assertEqual(self.contents(CHILD), ["child only"])
            child_inode = self.journal(CHILD).stat().st_ino
            with fork.open("ab") as stream:
                stream.write(raw[-3:])
            self.wait_messages(proc, CHILD, ["child only", "small completed append"])
            self.assertEqual(child_inode, self.journal(CHILD).stat().st_ino)
        stable = {sid: (self.journal(sid).read_bytes(), self.journal(sid).stat().st_mtime_ns)
                  for sid in (PARENT, CHILD, ARCHIVED, SIBLING)}
        result = self.once("--all")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(stable, {sid: (self.journal(sid).read_bytes(), self.journal(sid).stat().st_mtime_ns)
                                  for sid in stable})

    def test_foreign_journal_and_bad_source_line_do_not_block_other_threads(self):
        self.rollout(PARENT, "canonical")
        selected = self.once("--session", PARENT)
        self.assertEqual(selected.returncode, 0, selected.stderr)
        foreign = self.journal(PARENT).read_bytes().replace(b"canonical", b"conflicts")
        self.journal(PARENT).write_bytes(foreign)
        valid = self.rollout(CHILD, "first")
        with valid.open("ab") as stream:
            stream.write(b"invalid json\n" + line("second"))
        result = self.once("--all")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(PARENT, result.stderr)
        self.assertEqual(self.journal(PARENT).read_bytes(), foreign)
        self.assertEqual(self.contents(CHILD), ["first", "second"])

    def test_conflicting_claims_are_isolated_until_archival_move_finishes(self):
        self.rollout(PARENT, "original")
        duplicate = self.rollout(PARENT, "conflicting", folder=self.archive)
        self.rollout(CHILD, "independent")
        result = self.once("--all")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(PARENT, result.stderr)
        self.assertFalse(self.journal(PARENT).exists())
        self.assertEqual(self.contents(CHILD), ["independent"])

        duplicate.unlink()
        result = self.once("--all")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.contents(PARENT), ["original"])
        self.assertEqual(self.contents(CHILD), ["independent"])

    def test_explicit_sessions_remain_selective_and_mutually_exclusive(self):
        for sid in (PARENT, CHILD, ARCHIVED):
            self.rollout(sid, sid)
        result = self.once("--session", PARENT, "--session", CHILD)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.contents(PARENT), [PARENT])
        self.assertEqual(self.contents(CHILD), [CHILD])
        self.assertFalse(self.journal(ARCHIVED).exists())
        for mode in ((), ("--all", "--session", ARCHIVED)):
            with self.subTest(mode=mode):
                result = self.once(*mode)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertFalse(self.journal(ARCHIVED).exists())


if __name__ == "__main__":
    unittest.main()
