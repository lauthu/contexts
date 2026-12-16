import os
import stat
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from contexts.import_index import write_index


def row(number, when, title, origin="sessions", history=True, messages=1):
    session = str(uuid.UUID(int=number))
    return {"context_id": "codex-" + session, "session_id": session, "title": title,
            "origin": origin, "events": 2 * messages, "users": messages,
            "assistants": messages, "last_ts": when, "history": history}


class ImportIndexTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)

    def test_dates_links_counts_and_unknown_status(self):
        latest = row(1, "2026-12-01T00:00:00.1Z", "Latest project")
        earlier = row(2, "2026-12-01T05:00:00+08:00", "Earlier project", origin="archived_sessions")
        unknown = row(3, None, None, origin="sqlite", history=False, messages=0)
        pending = row(4, "2026-10-01T00:00:00Z", "Pending project", history=False)
        path = write_index(self.root, [unknown, earlier, latest, pending])
        text = path.read_text()
        self.assertLess(text.index("Latest project"), text.index("2026-11-30"))
        self.assertLess(text.index("2026-11-30"), text.index("Pending project"))
        self.assertIn("## 2026-12", text)
        self.assertIn("Last activity (UTC)", text)
        self.assertIn("2026-11-30 21:00:00", text)
        self.assertIn("Unknown | Untitled", text)
        self.assertIn("Sessions with generated views · 2 of 4", text)
        self.assertIn("Archived", text)
        self.assertIn("SQLite (archive status unknown)", text)
        self.assertIn("Metadata only", text)
        self.assertIn("Views not yet generated", text)
        for view in ("history", "summary", "handoff"):
            self.assertIn(f'({latest["context_id"]}/sessions/{latest["session_id"]}/{view}.md)', text)
        self.assertNotIn(unknown["session_id"] + "/history", text)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_untrusted_title_is_plain_text(self):
        text = write_index(self.root, [row(1, None, 'a | b\n![alt](https://host/image) <img src=x>')]).read_text()
        self.assertNotIn("![", text)
        self.assertNotIn("<img", text)
        self.assertNotIn("https://", text)
        self.assertIn("a &#124; b", text)

    def test_archive_labels_preserve_user_titles_links_and_unchanged_index(self):
        record = row(1, None, "History")
        labels = {"Codex session index": "Session list", "History": "Transcript", "of": "/",
                  "Unknown date": "No date", "Unarchived": "Active", "Views": "Documents"}
        with patch("contexts.import_index.for_archive", return_value=lambda key: labels.get(key, key)):
            path = write_index(self.root, [record])
            text = path.read_text()
            self.assertIn("# Session list", text)
            self.assertIn("Sessions with generated views · 1 / 1", text)
            self.assertIn("## No date", text)
            self.assertIn("| Documents |", text)
            self.assertIn("| History | Active |", text)
            self.assertIn(f'[Transcript]({record["context_id"]}/sessions/{record["session_id"]}/history.md)', text)
            before = path.stat()
            self.assertEqual(write_index(self.root, [record]).stat().st_ino, before.st_ino)
        self.assertIn("# Codex session index", write_index(self.root, [record]).read_text())

    def test_unmodified_rebuild_and_user_edits(self):
        rows = [row(1, None, "First"), row(2, None, "Second")]
        path = write_index(self.root, rows)
        os.utime(path, ns=(123456780000, 123456780000))
        original = path.stat()
        self.assertEqual(path, write_index(self.root, reversed(rows)))
        self.assertEqual(original.st_mtime_ns, path.stat().st_mtime_ns)
        self.assertEqual(original.st_ino, path.stat().st_ino)
        rows[0]["title"] = "Revised"
        self.assertIn("Revised", write_index(self.root, rows).read_text())
        with path.open("a") as stream:
            stream.write("manual addition")
        with self.assertRaisesRegex(ValueError, "local edits"):
            write_index(self.root, rows)
        self.assertIn("manual addition", path.read_text())

    def test_foreign_index_and_unsafe_ids(self):
        path = self.root / "codex-import-index.md"
        path.write_text("independent file")
        with self.assertRaisesRegex(ValueError, "not generated"):
            write_index(self.root, [])
        self.assertEqual(path.read_text(), "independent file")
        unsafe = row(2, None, "x")
        unsafe["context_id"] = "../another"
        with self.assertRaises(ValueError):
            write_index(self.root, [unsafe])

    def test_metadata_only_record_can_still_have_readable_views(self):
        session = row(9, None, "Metadata session", history=True, messages=0)
        session["metadata_only"] = True
        text = write_index(self.root, [session]).read_text()
        self.assertIn("Metadata only · [History]", text)
