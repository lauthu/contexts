import fcntl
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from contexts import archive, git_sync, portable
from contexts.store import SessionStore

SID = "12345678-1234-1234-1234-1234567890ab"


def git(root, *cmd):
    return subprocess.run(["git", *cmd], cwd=root, check=True, text=True, capture_output=True).stdout.strip()


def record(root, name, data):
    session = SessionStore(root, name, "s")
    (root / name / "context.md").write_text(name)
    session.append("user.message", {"text": data})
    return session.path / "events.jsonl"


class GitSyncTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        env = patch.dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                         GIT_AUTHOR_NAME="Test", GIT_COMMITTER_NAME="Test",
                         GIT_AUTHOR_EMAIL="test@example.invalid", GIT_COMMITTER_EMAIL="test@example.invalid")
        env.start()
        self.addCleanup(env.stop)
        self.a, self.b, self.origin = (self.base / name for name in ("a", "b", "origin.git"))
        self.a.mkdir()
        git(self.a, "init", "-b", "main")
        archive.initialize(self.a)
        self.log = record(self.a, "topic", "before migration")
        self.review = Path(".semantic") / (SID + ".tasks.json")
        (self.a / ".semantic").mkdir()
        (self.a / self.review).write_bytes(b'{"saved":true}\n')
        (self.a / ".codex-metadata.json").write_text(json.dumps(
            {"version": 1, "threads": {SID: {"name": "test", "turns": ["turn"]}}}))
        git(self.a, "add", ".contexts.json", "topic", ".semantic", ".codex-metadata.json")
        git(self.a, "commit", "-m", "Before")
        git(self.base, "clone", "--bare", str(self.a), str(self.origin))
        git(self.a, "remote", "add", "origin", str(self.origin))

    def peers(self):
        git_sync.migrate(self.a)
        git_sync.sync(self.a, connect=True)
        git(self.base, "clone", str(self.origin), str(self.b))
        git_sync.restore(self.b)
        git_sync.sync(self.b, connect=True)

    def test_migration_idempotency_and_restore(self):
        before = git(self.a, "rev-parse", "HEAD")
        raw = self.log.read_bytes()
        self.peers()
        self.assertEqual(git(self.a, "rev-parse", "HEAD^"), before)
        self.assertEqual((self.b / self.log.relative_to(self.a)).read_bytes(), raw)
        self.assertEqual((self.b / self.review).read_bytes(), (self.a / self.review).read_bytes())
        self.assertEqual(json.loads((self.b / ".codex-metadata.json").read_bytes())["threads"][SID]["turns"], ["turn"])
        self.assertIn("before migration", (self.b / self.log.relative_to(self.a)).with_name("history.md").read_text())
        self.assertNotIn("history.md", git(self.a, "ls-files"))
        self.assertEqual(git(self.b, "status", "--porcelain"), "")
        self.assertFalse(git_sync.sync(self.a)["published"])
        self.assertEqual(git_sync.sync(self.a)["cached"], 1)

    def test_concurrent_push_replays_only_local_changes(self):
        self.peers()
        record(self.a, "desktop", "from A")
        record(self.b, "server", "from B")
        publish = git_sync._publish
        raced = []

        def compete(root, commit):
            if not raced:
                raced.append(True)
                git_sync.sync(self.b)
            publish(root, commit)

        with patch.object(git_sync, "_publish", compete):
            self.assertEqual(git_sync.sync(self.a)["retries"], 1)
        git_sync.sync(self.b)
        for topic in ("desktop", "server", "topic"):
            self.assertEqual(SessionStore(self.a, topic, "s").events(), SessionStore(self.b, topic, "s").events())
        self.assertEqual(git(self.a, "rev-parse", "HEAD"), git(self.b, "rev-parse", "HEAD"))

    def test_revalidation_only_stages_outbound_sessions(self):
        self.peers()
        record(self.a, "topic", "more")
        git_sync.sync(self.a)
        with patch("contexts.segments.shutil.copytree", side_effect=AssertionError("copied unchanged data")):
            self.assertEqual(1, git_sync.sync(self.b, verify=True)["import"])
            self.assertEqual(1, git_sync.sync(self.b, verify=True)["equal"])
        self.assertEqual((self.b / self.log.relative_to(self.a)).read_bytes(), self.log.read_bytes())

    def test_shared_lock_blocks_sync_even_when_directory_locks_are_local(self):
        self.peers()
        with (self.a / ".contexts-local" / ".process.lock").open("r+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(ValueError, "sync is in progress"):
                git_sync.sync(self.a)
        self.assertFalse(git_sync.sync(self.a)["published"])

    def test_racing_push_after_receiving_an_updated_review(self):
        self.peers()
        record(self.a, "desktop", "from A")
        (self.b / self.review).write_text('{"revision":1}')
        git_sync.sync(self.b)
        publish = git_sync._publish

        def compete(root, commit):
            if root == self.a and (root / self.review).read_text() == '{"revision":1}':
                (self.b / self.review).write_text('{"revision":2}')
                git_sync.sync(self.b)
            publish(root, commit)

        with patch.object(git_sync, "_publish", compete):
            self.assertEqual(git_sync.sync(self.a)["retries"], 1)
        git_sync.sync(self.b)
        self.assertEqual((self.a / self.review).read_text(), '{"revision":2}')
        self.assertEqual(SessionStore(self.b, "desktop", "s").events()[0]["payload"]["text"], "from A")

    def test_manual_review_during_recording(self):
        self.peers()
        record(self.a, "topic", "new event")
        (self.b / self.review).write_bytes(b'{"saved":"new"}\n')
        git_sync.restore(self.b)
        git_sync.sync(self.a)
        git_sync.sync(self.b)
        git_sync.sync(self.a)
        self.assertEqual((self.a / self.review).read_bytes(), b'{"saved":"new"}\n')
        self.assertEqual((self.a / self.review).read_bytes(), (self.b / self.review).read_bytes())
        self.assertEqual(len(SessionStore(self.b, "topic", "s").events()), 2)

    def test_review_written_after_inventory_waits_for_next_snapshot(self):
        self.peers()
        inventory = portable._inventory

        def during_review(*args):
            snapshot = inventory(*args)
            (self.a / self.review).write_text('{"revision":2}')
            return snapshot

        with patch.object(portable, "_inventory", during_review):
            with self.assertRaisesRegex(ValueError, "Reviews changed"):
                git_sync.sync(self.a)
        self.assertEqual(git(self.origin, "rev-parse", "main"), git(self.b, "rev-parse", "HEAD"))
        git_sync.sync(self.a)
        git_sync.sync(self.b)
        self.assertEqual((self.b / self.review).read_text(), '{"revision":2}')

    def test_new_thread_during_sync_cannot_publish_before_its_journal(self):
        self.peers()
        inventory = portable._inventory
        child = "12345678-1234-1234-1234-1234567890ac"

        def during_capture(*args):
            snapshot = inventory(*args)
            SessionStore(self.a, "codex-" + child, child).append("user.message", {"text": "child"})
            path = self.a / ".codex-metadata.json"
            metadata = json.loads(path.read_bytes())
            metadata["threads"][child] = {"parent": SID}
            path.write_text(json.dumps(metadata))
            return snapshot

        with patch.object(portable, "_inventory", during_capture):
            with self.assertRaisesRegex(ValueError, "New native threads"):
                git_sync.sync(self.a)
        self.assertEqual(git(self.origin, "rev-parse", "main"), git(self.b, "rev-parse", "HEAD"))
        git_sync.sync(self.a)
        git_sync.sync(self.b)
        self.assertEqual(json.loads((self.b / ".codex-metadata.json").read_bytes())["threads"][child]["parent"], SID)
        self.assertEqual(SessionStore(self.b, "codex-" + child, child).events()[0]["payload"]["text"], "child")

    def test_split_history_is_not_merged(self):
        self.peers()
        record(self.a, "topic", "a")
        other = record(self.b, "topic", "b").read_bytes()
        git_sync.sync(self.a)
        with self.assertRaisesRegex(ValueError, "divergent"):
            git_sync.sync(self.b)
        self.assertEqual((self.b / self.log.relative_to(self.a)).read_bytes(), other)
        self.assertEqual(SessionStore(self.a, "topic", "s").events()[-1]["payload"]["text"], "a")

    def test_concurrent_review_conflict_preserves_both(self):
        self.peers()
        for root in (self.a, self.b):
            (root / self.review).write_text(json.dumps({"by": root.name}))
        git_sync.sync(self.a)
        with self.assertRaisesRegex(ValueError, "Concurrent changes"):
            git_sync.sync(self.b)
        self.assertEqual(json.loads((self.b / self.review).read_bytes()), {"by": "b"})
        self.assertEqual(json.loads((self.b / "portable" / "threads" / SID / "review" / "tasks.json").read_bytes()), {"by": "a"})

    def test_unexpected_files_and_changed_origin(self):
        (self.a / "unrelated").write_text("local")
        git(self.a, "add", "unrelated")
        with self.assertRaisesRegex(ValueError, "staged"):
            git_sync.migrate(self.a)
        git(self.a, "restore", "--staged", "unrelated")
        self.peers()
        self.assertNotIn("unrelated", git(self.a, "ls-files"))
        git(self.a, "remote", "set-url", "origin", str(self.b))
        with self.assertRaisesRegex(ValueError, "not configured"):
            git_sync.sync(self.a)

    def test_peer_cannot_write_outside_transport(self):
        self.peers()
        (self.a / ".contexts-local" / "unexpected").write_text("not portable")
        git(self.a, "add", "-f", ".contexts-local/unexpected")
        git(self.a, "commit", "-m", "Unrecognized file")
        git(self.a, "push", "origin", "main")
        with self.assertRaisesRegex(ValueError, "Unexpected entry"):
            git_sync.sync(self.b)
        self.assertFalse((self.b / ".contexts-local" / "unexpected").exists())

    def test_shortened_tracked_journal_stops_migration(self):
        self.log.write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "prefix"):
            git_sync.migrate(self.a)
        self.assertFalse((self.a / "portable").exists())

    def test_offline_pending_edits(self):
        self.peers()
        record(self.a, "topic", "while offline")
        offline = self.base / "offline"
        self.origin.rename(offline)
        with self.assertRaises(git_sync.GitError):
            git_sync.sync(self.a)
        offline.rename(self.origin)
        git_sync.sync(self.a)
        git_sync.sync(self.b)
        self.assertEqual((self.b / self.log.relative_to(self.a)).read_bytes(), self.log.read_bytes())

    def test_interrupted_branch_update_recovers_without_rewriting_events(self):
        raw = self.log.read_bytes()
        real = git_sync._git

        def fail_read_tree(root, *args, **kwargs):
            if args[0] == "read-tree" and "overlay" not in kwargs:
                raise OSError("interrupted")
            return real(root, *args, **kwargs)

        with patch.object(git_sync, "_git", fail_read_tree):
            with self.assertRaisesRegex(OSError, "interrupted"):
                git_sync.migrate(self.a)
        commit = git(self.a, "rev-parse", "HEAD")
        self.assertEqual(git_sync.migrate(self.a)["commit"], commit)
        self.assertEqual(raw, self.log.read_bytes())
        self.assertEqual(git(self.a, "status", "--porcelain"), "")

    def test_one_shot_daemon_end_to_end(self):
        self.peers()
        source = self.base / "agent"
        native = source / "sessions" / ("rollout-" + SID + ".jsonl")
        native.parent.mkdir(parents=True)
        native.write_text(json.dumps(dict(timestamp="2026-01-01T00:00:00Z", type="event_msg",
                                          payload=dict(type="user_message", message="synthetic"))) + "\n")
        import sys
        result = subprocess.run([sys.executable, str(Path(__file__).resolve().parents[1] / "ctx"),
                                 "--archive", str(self.a), "daemon", "once", "--codex-home", str(source)],
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["sync"]["state"], "ok")
        git_sync.sync(self.b)
        journal = SessionStore(self.b, "codex-" + SID, SID).events()
        self.assertEqual(journal[0]["payload"]["text"], "synthetic")
