import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from contexts import segments
from contexts.store import SessionStore


class SegmentTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = SessionStore(self.root, "c", "s")
        self.live = self.store.path
        self.events = self.live / "events.jsonl"
        self.portable = self.root / "events"
        self.target = self.root / "other"
        self.manifest = self.portable / "manifest.json"
        self.first = self.portable / "000001.jsonl"

    def append(self, count=1):
        for _ in range(count):
            self.store.append("message", {"text": "café\r\nline 2"})

    def sync(self, **options):
        return segments.reconcile(self.live, self.portable, **options)

    def test_round_trip_preserves_bytes_and_extends_both_directions(self):
        self.append(2)
        original = self.events.read_bytes().replace(b'":', b'": ').replace(b'\n', b'\r\n')
        self.events.write_bytes(original)
        self.assertEqual(self.sync(export=False)["direction"], "ahead")
        self.assertFalse(self.portable.exists())
        expected = {"direction": "export", "count": 2, "sha256": hashlib.sha256(original).hexdigest()}
        self.assertEqual(self.sync(verify=True), expected)
        self.assertEqual(self.first.read_bytes(), original)
        self.assertEqual(self.sync(), dict(expected, direction="equal"))
        self.assertEqual(segments.reconcile(self.target, self.portable, export=False, verify=True),
                         dict(expected, direction="import"))
        self.append(3)
        self.assertEqual(self.sync(export=False)["count"], 5)
        self.assertEqual(self.first.read_bytes(), original)
        self.assertEqual(self.sync()["direction"], "export")
        self.assertEqual(segments.reconcile(self.target, self.portable)["direction"], "import")
        self.assertEqual((self.target / "events.jsonl").read_bytes(), self.events.read_bytes())

    def test_empty_session(self):
        self.assertEqual(self.sync()["direction"], "equal")
        self.events.touch()
        self.assertEqual(self.sync()["direction"], "export")
        self.assertEqual(json.loads(self.manifest.read_bytes())["segments"], [])
        segments.reconcile(self.target, self.portable)
        self.assertEqual((self.target / "events.jsonl").read_bytes(), b"")

    @patch.object(segments, "_TARGET", 400)
    def test_sealed_segments_never_change_and_large_event_stands_alone(self):
        self.append(5)
        self.sync()
        first = self.first.stat()
        raw = self.first.read_bytes()
        self.assertTrue(raw.endswith(b"\n"))
        self.assertLessEqual(len(raw), 400)
        self.store.append("large", {"text": "x" * 1200})
        self.append(2)
        self.assertEqual(self.sync(verify=True)["count"], 8)
        self.assertEqual(self.first.stat().st_ino, first.st_ino)
        self.assertEqual(self.first.read_bytes(), raw)
        manifest = json.loads(self.manifest.read_text())
        big = [entry for entry in manifest["segments"] if entry["bytes"] > 400]
        self.assertEqual([(row["first"], row["last"]) for row in big], [(6, 6)])
        segments.reconcile(self.target, self.portable)
        self.assertEqual((self.target / "events.jsonl").read_bytes(), self.events.read_bytes())

    def test_different_prefix_never_wins_by_length(self):
        self.append(2)
        self.sync()
        original = self.events.read_bytes()
        changed = original.replace(b"message", b"updated")
        for data in (changed, changed.splitlines(keepends=True)[0], changed + b"{}\n"):
            self.events.write_bytes(data)
            with self.assertRaisesRegex(ValueError, "divergent"):
                self.sync()
            self.assertEqual(self.events.read_bytes(), data)
            self.assertEqual(self.first.read_bytes(), original)

    def test_tampering_and_missing_segments_fail_without_installing(self):
        self.append(2)
        self.sync()
        original = self.first.read_bytes()
        for raw in (original[:-1], original.replace(b"message", b"changed"), b""):
            self.first.write_bytes(raw)
            with self.assertRaises(ValueError):
                segments.reconcile(self.target, self.portable)
            self.assertFalse((self.target / "events.jsonl").exists())
        self.first.unlink()
        with self.assertRaises(ValueError):
            self.sync()
        self.first.write_bytes(original)
        manifest = json.loads(self.manifest.read_bytes())
        manifest["segments"][0]["sha256"] = "0" * 64
        self.manifest.write_text(json.dumps(manifest))
        with self.assertRaises(ValueError):
            self.sync()
        self.manifest.unlink()
        with self.assertRaises(ValueError):
            self.sync()

    def test_invalid_source_never_published(self):
        self.store.append("event", {}, source_id="a")
        first = self.events.read_bytes()
        second = dict(json.loads(first), seq=2)
        for line in (b'{', b'{}\n', first, json.dumps(second).encode() + b"\n",
                     json.dumps(dict(second, event_id="different")).encode() + b"\n"):
            self.events.write_bytes(first + line)
            with self.assertRaises(ValueError):
                self.sync()
            self.assertFalse(self.portable.exists())
            self.assertEqual(self.events.read_bytes(), first + line)

    def test_session_and_file_links_are_rejected(self):
        self.append()
        self.sync()
        link = self.root / "link"
        for source in (self.live, self.portable):
            link.symlink_to(source, target_is_directory=True)
            with self.assertRaises((ValueError, OSError)):
                segments.reconcile(link if source == self.live else self.live,
                                   link if source == self.portable else self.portable)
            link.unlink()
        for file in (self.first, self.manifest, self.events):
            file.rename(link)
            file.symlink_to(link)
            with self.assertRaises(ValueError):
                self.sync()
            file.unlink()
            link.rename(file)

    def test_import_cannot_overwrite_concurrent_append(self):
        self.append()
        self.sync()
        peer = SessionStore(self.root, "peer", "s")
        segments.reconcile(peer.path, self.portable)
        self.append()
        self.sync()
        check = segments._check

        def append_during_import(*args):
            check(*args)
            peer.append("new", {"from": "concurrent writer"})

        with patch.object(segments, "_check", side_effect=append_during_import):
            with self.assertRaisesRegex(ValueError, "changed"):
                segments.reconcile(peer.path, self.portable)
        self.assertEqual(peer.events()[-1]["kind"], "new")

    def test_exports_only_the_pinned_snapshot(self):
        self.append()
        publish = segments._publish

        def append_before_publish(*args):
            self.append()
            publish(*args)

        with patch.object(segments, "_publish", side_effect=append_before_publish):
            self.assertEqual(self.sync(verify=True)["count"], 1)
        self.assertEqual(self.sync(verify=True)["count"], 2)
