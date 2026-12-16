"""Synthetic SQLite projections, including updates that exist only in the WAL."""

import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from contexts.thread_db import open_history


class ThreadDBTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.path = self.home / "thread_history_1.sqlite"
        self.writer = sqlite3.connect(self.path)
        self.addCleanup(self.writer.close)
        self.writer.executescript("""
          PRAGMA journal_mode=WAL;
          PRAGMA wal_autocheckpoint=0;
          CREATE TABLE thread_history_projection_state(thread_id TEXT, next_rollout_byte_offset INT, next_rollout_ordinal INT);
          CREATE TABLE thread_turns(thread_id TEXT, turn_id TEXT, rollout_ordinal INT, rollout_end_ordinal INT,
                                    started_at INT, completed_at INT, status TEXT);
          CREATE TABLE thread_items(thread_id TEXT, turn_id TEXT, item_id TEXT, rollout_ordinal INT, created_at_ms INT,
                                    item_type TEXT, item_json TEXT, started_at_ms INT, completed_at_ms INT);
          INSERT INTO thread_history_projection_state VALUES ('a',900,12),('empty',15,1);
          INSERT INTO thread_turns VALUES ('a','turn',1,11,1700000000,1700000001,'completed');
        """)

    def add(self, ordinal, kind, **fields):
        item_id = str(ordinal)
        raw = {"type": kind, "id": item_id, **fields}
        self.writer.execute("INSERT INTO thread_items VALUES (?,?,?,?,?,?,?,?,?)",
                            ("a", "turn", item_id, ordinal, 1700000000000 + ordinal, kind, json.dumps(raw),
                             None, 1700000000000 + ordinal))
        self.writer.commit()

    def test_public_messages_and_tool_content(self):
        self.add(2, "userMessage", content=[{"type":"text","text":"hello"},
                                            {"type":"text","text":"<environment_context>SECRET"}])
        self.add(3, "reasoning", content=["SECRET"])
        self.add(4, "agentMessage", phase="analysis", text="SECRET")
        self.add(5, "agentMessage", phase="final_answer", text="a visible reply", memoryCitation={"hidden":"SECRET"})
        self.add(6, "mcpToolCall", tool="lookup", arguments={"query":"test"}, result={
            "content":[{"type":"text","text":"visible tool result"},
                       {"type":"text","text":"SECRET","annotations":{"audience":["assistant"]}}],
            "_meta":{"token":"SECRET"}})
        self.add(7, "commandExecution", command="cat /some/.codex/sessions/rollout-123.jsonl",
                 status="completed", aggregatedOutput="SECRET")
        self.add(8, "commandExecution", command="pwd", status="completed", aggregatedOutput="/example")
        self.add(9, "hookPrompt", content="SECRET")
        self.add(10, "userMessage", role="developer", content=[{"type":"text","text":"SECRET"}])
        stats = {}
        with open_history(self.home) as db:
            self.assertEqual(set(db.threads()), {"a", "empty"})
            self.assertEqual(db.projection("a"), (900, 12))
            self.assertEqual(list(db.events("empty", stats)), [])
            rows = list(db.events("a", stats))
        self.assertEqual([row[2] for row in rows],
                         ["turn.started", "user.message", "item.completed", "item.completed",
                          "item.completed", "item.completed", "turn.completed"])
        self.assertEqual(rows[0][1], "2023-11-14T22:13:20.000Z")
        self.assertEqual(rows[1][3]["text"], "hello")
        self.assertEqual(rows[2][3]["item"]["text"], "a visible reply")
        self.assertEqual(rows[3][3]["item"]["result"]["content"][0]["text"], "visible tool result")
        self.assertIn("content_omitted", rows[4][3]["item"])
        self.assertEqual(rows[5][3]["item"]["aggregatedOutput"], "/example")
        self.assertNotIn("SECRET", json.dumps(rows))
        self.assertEqual(len({r[0] for r in rows}), len(rows))
        self.assertEqual(stats["db_threads_without_public_items"], 1)

    def test_snapshot_sees_committed_wal_excludes_subsequent_commits(self):
        self.add(2, "userMessage", content=[{"type":"text","text":"before"}])
        with open_history(self.home) as db:
            self.add(3, "userMessage", content=[{"type":"text","text":"after"}])
            rows = list(db.events("a", {}))
            self.assertIn("before", json.dumps(rows))
            self.assertNotIn("after", json.dumps(rows))
            self.assertEqual(rows, list(db.events("a", {})))
            with self.assertRaisesRegex(sqlite3.OperationalError, "readonly"):
                db._db.execute("DELETE FROM thread_items")
        with open_history(self.home) as db:
            self.assertIn("after", json.dumps(list(db.events("a", {}))))

    def test_missing_db_does_not_create_files(self):
        other = self.home / "other"
        other.mkdir()
        with open_history(other) as db:
            self.assertEqual(list(db.threads()), [])
            self.assertEqual(list(db.events("none", {})), [])
            self.assertIsNone(db.projection("none"))
        self.assertEqual(list(other.iterdir()), [])

    def test_v2_attachment_positions_match_rollout_without_copying_images(self):
        self.add(2, "userMessage", content=[
            {"type": "text", "text": "first"},
            {"type": "localImage", "path": "/SECRET/file"},
            {"type": "text", "text": "last"},
            {"type": "image", "url": "data:image/png;base64,SECRET"},
        ])
        with open_history(self.home) as db:
            stats = {}
            rows = list(db.events("a", stats))
        self.assertEqual(rows[1][3]["text"], "first\n[image attachment omitted]\nlast\n[image attachment omitted]")
        self.assertNotIn("SECRET", json.dumps(rows))
        self.assertEqual(stats["binary_omitted"], 2)

    def test_ignore_malformed_public_row_and_unparseable_private_row(self):
        self.writer.executemany("INSERT INTO thread_items VALUES ('a','turn',?,3,1,?,?,NULL,NULL)",
                                [("p","agentMessage","not JSON"), ("r","reasoning","not JSON")])
        self.writer.commit()
        with open_history(self.home) as db:
            stats = {}
            rows = list(db.events("a", stats))
        self.assertEqual([r[2] for r in rows], ["turn.started", "turn.completed"])
        self.assertEqual(stats["db_invalid_items"], 1)
        self.assertEqual(stats["db_nonpublic_or_unknown_items_skipped"], 1)
