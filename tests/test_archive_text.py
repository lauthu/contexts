"""Generated labels follow the archive ID without changing evidence or the app UI."""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from contexts.archive import initialize
from contexts.archive_text import for_archive
from contexts.hook import run_hook
from contexts.store import SessionStore
from contexts.timeline import write_timeline
from contexts.viewer_detail import event_excerpt
from contexts.views import render


class ArchiveTextTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        env = patch.dict(os.environ, XDG_CONFIG_HOME=str(base / "config"))
        env.start()
        self.addCleanup(env.stop)
        self.root = base / "archive"
        identifier = initialize(self.root)
        self.profile = base / "config" / "contexts" / "archives" / (identifier + ".json")
        self.profile.parent.mkdir(parents=True)
        self.store = SessionStore(self.root, "work", "session")

    def test_labels_follow_the_archive_and_keep_source_text_and_links(self):
        self.profile.write_text(json.dumps({"lang": "zh-CN", "labels": {
            "Session history": "Transcript", "Handoff": "Next steps", "User request": "Input",
            "Session timeline": "Timeline & notes", "Event": "Record", "event": "entry",
            "Covers {count} through {link}. The last `event_id` is `{event_id}`.":
                "Through {link} ({count}) [{event_id}]",
        }}))
        record = self.store.append("user.message", {"text": "Handoff"})
        journal = self.store.path / "events.jsonl"
        original = journal.read_bytes()
        paths = render(self.store)
        self.assertTrue(paths["history"].read_text().startswith("# Transcript\n"))
        self.assertIn("## 1 · Input", paths["history"].read_text())
        handoff = paths["handoff"].read_text()
        self.assertTrue(handoff.startswith("# Next steps\n"))
        self.assertIn("    Handoff", handoff)
        self.assertIn(f"Through [Record 1](history.md#event-1) (1 entry) [{record['event_id']}]", handoff)
        html = write_timeline(self.store).read_text()
        self.assertIn('lang="zh-CN"', html)
        self.assertIn("Timeline &amp; notes", html)
        self.assertEqual(event_excerpt(record), ("User request", "Handoff"))
        self.assertEqual(journal.read_bytes(), original)
        other = self.root.parent / "other"
        initialize(other)
        self.assertEqual(for_archive(other)("Handoff"), "Handoff")
        moved = self.root.rename(self.root.parent / "moved")
        self.assertEqual(for_archive(moved)("Handoff"), "Next steps")

    def test_invalid_settings_fall_back_without_losing_evidence(self):
        for value in ["{", "[]", json.dumps({"labels": {"Heading": "One\nTwo", "ID {id}": "No ID"}})]:
            self.profile.write_text(value)
            tr = for_archive(self.root)
            self.assertEqual(tr("Heading"), "Heading")
            self.assertEqual(tr("ID {id}", id=12), "ID 12")

    def test_stop_hook_reads_local_labels(self):
        self.profile.write_text(json.dumps({"labels": {"Handoff": "Next steps"}}))
        env = {"CONTEXTS_ROOT": str(self.root), "CONTEXTS_ID": "work", "CONTEXTS_WORKSPACE": str(self.root)}
        event = {"session_id": "session", "hook_event_name": "Stop", "cwd": str(self.root),
                 "last_assistant_message": "Handoff"}
        self.assertEqual(run_hook(event, env), {})
        text = (self.store.path / "handoff.md").read_text()
        self.assertTrue(text.startswith("# Next steps\n"))
        self.assertIn("    Handoff", text)
