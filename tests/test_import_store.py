import os
import subprocess
import sys
import tempfile
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from unittest.mock import patch

from contexts.import_store import write_import
from contexts.store import SessionStore


def record(key, text):
    return (key, "2026-12-11T00:00:00.252469123Z", "user.message", {"text": text})


class ImportStoreTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.args = (self.root, "codex-fixture", "fixture")
        self.store = SessionStore(*self.args)
        self.journal = self.store.path / "events.jsonl"
        self.index = self.root / "codex-fixture" / "context.md"
        self.one = [record("line:1", "hello")]
        self.two = self.one + [record("line:2", "world")]

    def test_stable_reimport_and_extension(self):
        self.assertEqual(write_import(*self.args, iter(self.one)), (True, 1))
        event = self.store.events()[0]
        self.assertEqual(uuid.UUID(event["event_id"]).version, 5)
        self.assertEqual(event["ts"], self.one[0][1])
        original_stat = self.journal.stat()
        self.index.write_text("edited by the user")
        self.assertEqual(write_import(*self.args, iter(self.one)), (False, 1))
        self.assertEqual(original_stat.st_ino, self.journal.stat().st_ino)
        self.assertEqual(original_stat.st_mtime_ns, self.journal.stat().st_mtime_ns)
        self.assertEqual(write_import(*self.args, self.two), (True, 2))
        self.assertEqual(self.store.events()[0], event)
        self.assertEqual(self.store.events()[1]["seq"], 2)
        self.assertEqual(self.index.read_text(), "edited by the user")
        other_root = self.root / "second-import"
        write_import(other_root, *self.args[1:], self.two)
        self.assertEqual(SessionStore(other_root, *self.args[1:]).events(), self.store.events())

    def test_conflicts_do_not_delete_or_rewrite(self):
        write_import(*self.args, self.two)
        original = self.journal.read_bytes()
        for bad in (self.one, [record("line:1", "edited"), *self.two[1:]], self.two + self.one,
                    self.two + [("3", "yesterday", "note", {})]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                write_import(*self.args, bad)
            self.assertEqual(self.journal.read_bytes(), original)
        self.store.append("note", {"text": "handwritten event"})
        with self.assertRaises(ValueError):
            write_import(*self.args, self.two + [record("line:3", "added")])
        self.assertEqual(self.store.events()[-1]["payload"]["text"], "handwritten event")

    def test_nonimport_and_partial_data_protected(self):
        self.store.append("note", {"text": "manual data"})
        previous = self.journal.read_bytes()
        with self.assertRaises(ValueError):
            write_import(*self.args, self.two)
        self.assertEqual(self.journal.read_bytes(), previous)
        self.journal.unlink()
        write_import(*self.args, self.two)
        self.journal.write_bytes(self.journal.read_bytes()[:-2])
        previous = self.journal.read_bytes()
        with self.assertRaisesRegex(ValueError, "partial"):
            write_import(*self.args, self.two)
        self.assertEqual(self.journal.read_bytes(), previous)

    def test_incomplete_input_and_publish_failure(self):
        write_import(*self.args, self.one)

        def interrupted():
            yield from self.two
            raise OSError("source stopped")

        with self.assertRaises(OSError):
            write_import(*self.args, interrupted())
        with patch("contexts.import_store.os.replace", side_effect=OSError("I/O")):
            with self.assertRaises(OSError):
                write_import(*self.args, self.two)
        self.assertEqual(len(self.store.events()), 1)
        self.assertFalse(list(self.store.path.glob(".import-*")))
        self.assertEqual(write_import(*self.args, self.two), (True, 2))

    def test_reader_observes_previous_snapshot_during_import(self):
        write_import(*self.args, self.one)
        paused, proceed = Event(), Event()

        def delayed():
            yield self.two[0]
            paused.set()
            if not proceed.wait(5):
                raise AssertionError("timed out")
            yield self.two[1]

        with ThreadPoolExecutor(2) as workers:
            future = workers.submit(write_import, *self.args, delayed())
            self.assertTrue(paused.wait(5))
            try:
                self.assertEqual(len(workers.submit(self.store.events).result(2)), 1)
            finally:
                proceed.set()
            self.assertEqual(future.result(), (True, 2))
        self.assertEqual(len(self.store.events()), 2)

    def test_symlinks_never_followed(self):
        outside = self.root / "external"
        outside.write_text("keep")
        self.journal.symlink_to(outside)
        with self.assertRaises((OSError, ValueError)):
            write_import(*self.args, self.one)
        self.journal.unlink()
        self.index.symlink_to(outside)
        with self.assertRaises((OSError, ValueError)):
            write_import(*self.args, self.one)
        self.assertFalse(self.journal.exists())
        self.assertEqual(outside.read_text(), "keep")

    def test_fsync_count_is_bounded_per_batch(self):
        with patch("contexts.import_store.os.fsync", wraps=os.fsync) as fsync:
            self.assertEqual(write_import(*self.args, (record(str(i), str(i)) for i in range(1000))),
                             (True, 1000))
        self.assertLess(fsync.call_count, 10)


    def test_killed_importer_preserves_acknowledged_snapshot(self):
        write_import(*self.args, self.one)
        script = """
import os, signal, sys
from contexts.import_store import write_import
def interrupted():
    yield ("line:1", "2026-12-11T00:00:00.252469123Z", "user.message", {"text": "hello"})
    os.kill(os.getpid(), signal.SIGKILL)
write_import(sys.argv[1], "codex-fixture", "fixture", interrupted())
"""
        proc = subprocess.run([sys.executable, "-c", script, str(self.root)],
                              cwd=Path(__file__).resolve().parents[1])
        self.assertLess(proc.returncode, 0)
        self.assertEqual(len(self.store.events()), 1)
        self.assertTrue(list(self.store.path.glob(".import-*")))
        self.assertEqual(write_import(*self.args, self.two), (True, 2))
        self.assertFalse(list(self.store.path.glob(".import-*")))
