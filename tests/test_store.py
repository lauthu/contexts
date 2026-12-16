import fcntl
import json
import multiprocessing
import os
import signal
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from contexts.store import CorruptLogError, SessionStore, SourceIdConflict
from contexts import store as store_module


def _append_worker(root, start, number):
    store = SessionStore(root, "ctx", "parallel")
    if not start.wait(15):
        raise RuntimeError("timed out waiting for other writers")
    store.append("start", {"shared": True}, source_id="common")
    for index in range(10):
        store.append("progress", [number, index], source_id=f"{number}-{index}")


def _partial_writer(path, ready):
    directory = os.open(os.path.dirname(path), os.O_RDONLY | os.O_DIRECTORY)
    fcntl.flock(directory, fcntl.LOCK_EX)
    with open(path, "ab", buffering=0) as log:
        log.write(b'{"seq":2,"kind":"progress","payload":"\xe4\xb8')
        ready.send(True)
        signal.pause()


class SessionStoreTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.store = SessionStore(self.root, "ctx", "one")
        self.log = self.store.path / "events.jsonl"

    def test_round_trip_and_idempotency(self):
        self.assertEqual(self.store.events(), [])
        self.assertEqual(self.store.path, self.root / "ctx" / "sessions" / "one")
        payload = {"text": "A new turn — café\nsecond line", "value": 2}
        event = self.store.append("message", payload, source_id="src:01")
        payload["value"] = 3
        reopened = SessionStore(self.root, "ctx", "one")
        retry = reopened.append("message", dict(reversed(list(event["payload"].items()))), "src:01")
        self.assertEqual(retry, event)
        second = reopened.append("done", {"ok": True})
        self.assertNotIn("source_id", second)
        self.assertEqual(second["seq"], 2)
        self.assertEqual(self.store.events(), [event, second])
        self.assertEqual([json.loads(line) for line in self.log.read_bytes().splitlines()], [event, second])
        for kind, different in (("message", payload), ("different", event["payload"])):
            with self.assertRaises(SourceIdConflict):
                self.store.append(kind, different, "src:01")
        self.assertEqual(self.store.events(), [event, second])

    def test_failed_fsync_is_not_acknowledged_and_retry_is_idempotent(self):
        with patch("contexts.store.os.fsync", side_effect=OSError("disk unavailable")):
            with self.assertRaises(OSError):
                self.store.append("action", {"n": 1}, "stable")
        event = self.store.append("action", {"n": 1}, "stable")
        self.assertEqual(self.store.events(), [event])
        self.assertEqual(event["seq"], 1)

    def test_streaming_appends_avoid_rescanning_until_another_writer_changes_file(self):
        with patch("contexts.store._read_journal", wraps=store_module._read_journal) as scan:
            event = self.store.append("prompt", {"text": "original"}, "s1")
            event["payload"]["text"] = "mutated"
            for index in range(50):
                self.store.append("delta", {"text": str(index)})
            self.assertEqual(self.store.append("prompt", {"text": "original"}, "s1")["seq"], 1)
            self.assertEqual(scan.call_count, 1)
            peer = SessionStore(self.root, "ctx", "one")
            self.assertEqual(peer.append("other", {})["seq"], 52)
            self.assertEqual(self.store.append("last", {})["seq"], 53)
            self.assertEqual(scan.call_count, 3)

    def test_killed_writer_releases_lock_and_partial_tail_is_recovered(self):
        first = self.store.append("start", {})
        ctx = multiprocessing.get_context("spawn")
        reader, writer = ctx.Pipe(duplex=False)
        child = ctx.Process(target=_partial_writer, args=(str(self.log), writer))
        try:
            child.start()
            writer.close()
            self.assertTrue(reader.poll(15), "writer did not append partial record")
            self.assertTrue(reader.recv())
            child.kill()
            child.join(15)
            self.assertEqual(child.exitcode, -signal.SIGKILL)
        finally:
            if child.is_alive():
                child.kill()
                child.join(5)
            writer.close()
            reader.close()
        self.assertEqual(self.store.events(), [first])
        last = self.store.append("done", {"n": 1})
        self.assertEqual(last["seq"], 2)
        self.assertEqual(self.store.events(), [first, last])

    def test_corrupt_complete_line_is_never_discarded(self):
        self.store.append("start", {})
        for line in (b"bad\n", b"{}\n", b"\xff\n", b"\n"):
            with self.subTest(line=line):
                corrupt = self.log.read_bytes().split(b"\n", 1)[0] + b"\n" + line + b'{"partial":'
                self.log.write_bytes(corrupt)
                with self.assertRaises(CorruptLogError):
                    self.store.events()
                with self.assertRaises(CorruptLogError):
                    self.store.append("finish", {})
                self.assertEqual(self.log.read_bytes(), corrupt)

    def test_concurrent_writers_sequence_and_shared_id(self):
        ctx = multiprocessing.get_context("spawn")
        start = ctx.Event()
        children = [ctx.Process(target=_append_worker, args=(self.root, start, n)) for n in range(4)]
        try:
            for child in children:
                child.start()
            start.set()
            for child in children:
                child.join(20)
                self.assertEqual(child.exitcode, 0)
        finally:
            for child in children:
                if child.is_alive():
                    child.kill()
                    child.join(5)
        events = SessionStore(self.root, "ctx", "parallel").events()
        self.assertEqual([e["seq"] for e in events], list(range(1, 42)))
        self.assertEqual(len({e["source_id"] for e in events}), 41)
        self.assertEqual(len({e["event_id"] for e in events}), 41)
        self.assertEqual({tuple(e["payload"]) for e in events[1:]}, {
            (n, i) for n in range(4) for i in range(10)
        })

    def test_prevents_traversal_and_symlink_escape(self):
        for part in ("", ".", "..", "../outside", "/etc", "two/parts", "bad\n"):
            for args in ((part, "one"), ("ctx", part)):
                with self.subTest(args=args), self.assertRaises(ValueError):
                    SessionStore(self.root, *args)
        outside = self.root / "other"
        outside.mkdir()
        (self.root / "redirect").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(OSError):
            SessionStore(self.root, "redirect", "one")
        marker = outside / "file"
        marker.write_text("untouched")
        self.log.symlink_to(marker)
        with self.assertRaises(OSError):
            self.store.append("bad", {})
        self.assertEqual(marker.read_text(), "untouched")


if __name__ == "__main__":
    unittest.main()
