import json
from pathlib import Path
import tempfile
import unittest
from uuid import UUID
from unittest.mock import patch

from contexts.import_codex import import_codex
from contexts.import_index import write_index
from contexts.store import SessionStore


START = "2026-12-09T00:01:02.345Z"
LATER = "2026-12-10T01:02:03.456Z"


def native(when, kind, **payload):
    return {"timestamp": when, "type": kind, "payload": payload}


def append(path, *rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")


class ImportCodexTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name) / "synthetic-native"
        self.root = Path(directory.name) / "imported"

    def rollout(self, origin, sid, *rows, parent=None):
        suffix = f"{parent}-{sid}" if parent else sid
        path = self.home / origin / "2026" / "12" / "09" / f"rollout-2026-12-09-{suffix}.jsonl"
        append(path, native(START, "session_meta", id=sid), *rows)
        return path

    def test_missing_and_empty_source_leave_no_destination(self):
        with self.assertRaises((ValueError, FileNotFoundError)):
            import_codex(self.home, self.root, verify=True)
        self.assertFalse(self.root.exists())
        self.home.mkdir()
        with self.assertRaisesRegex(ValueError, "no local"):
            import_codex(self.home, self.root, verify=True)
        self.assertFalse(self.root.exists())

    def test_normal_archived_and_sibling_forks_generate_index(self):
        sid, archived, left, right = [str(UUID(int=i)) for i in range(1, 5)]
        self.rollout("sessions", sid, native(START, "event_msg", type="user_message", message="Find the record"),
                     native(LATER, "event_msg", type="agent_message", message="Record found", phase="final_answer"))
        self.rollout("archived_sessions", archived)
        for fork, text in ((left, "Left fork"), (right, "Right fork")):
            self.rollout("sessions", fork, native(LATER, "event_msg", type="user_message", message=text),
                         parent=sid)
        (self.home / "session_index.jsonl").write_text(json.dumps({"id": sid, "thread_name": "Main session 🌐"}) + "\n")
        rows = {}

        def capture_index(root, records):
            rows.update((row["session_id"], row) for row in records)
            return write_index(root, records)

        with patch("contexts.import_codex.write_index", side_effect=capture_index):
            result = import_codex(self.home, self.root, verify=True)
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["discovered"], 4)
        self.assertEqual(result["verified_and_replayed"], 4)
        self.assertEqual(result["counts"]["sessions"], 3)
        self.assertEqual(result["counts"]["archived_sessions"], 1)
        self.assertEqual(result["counts"]["users"], 3)
        self.assertEqual(result["counts"]["assistants"], 1)
        self.assertEqual(rows[sid]["title"], "Main session 🌐")
        self.assertEqual(rows[sid]["last_ts"], LATER)
        self.assertFalse(rows[sid]["metadata_only"])
        self.assertTrue(rows[archived]["metadata_only"])
        self.assertEqual(rows[archived]["origin"], "archived_sessions")
        index = Path(result["index"]).read_text()
        for session in (sid, archived, left, right):
            for view in ("history", "summary", "handoff"):
                link = f"codex-{session}/sessions/{session}/{view}.md"
                self.assertIn(f"({link})", index)
                self.assertTrue((self.root / link).is_file())
        self.assertIn("Metadata only", index)
        for session, title in ((left, "Left fork"), (right, "Right fork")):
            self.assertEqual(rows[session]["title"], title)
            self.assertEqual(rows[session]["users"], 1)

    def test_tail_growth_and_noop_replay(self):
        sid = str(UUID(int=17))
        path = self.rollout("sessions", sid, native(START, "event_msg", type="user_message", message="First message"))
        first = import_codex(self.home, self.root, verify=True)
        self.assertEqual(first["errors"], [])
        store = SessionStore(self.root, f"codex-{sid}", sid)
        snapshot = store.events()
        self.assertEqual(snapshot[-1]["ts"], START)
        line = json.dumps(native(LATER, "event_msg", type="agent_message", message="New reply 💬", phase="final_answer"))
        with path.open("a") as stream:
            stream.write(line)
        partial = import_codex(self.home, self.root, verify=True)
        self.assertEqual(partial["errors"], [])
        self.assertEqual(partial["counts"]["unchanged"], 1)
        self.assertEqual(store.events(), snapshot)
        with path.open("a") as stream:
            stream.write("\n")
        final = import_codex(self.home, self.root, verify=True)
        self.assertEqual(final["errors"], [])
        self.assertEqual(final["counts"]["changed"], 1)
        updated = store.events()
        self.assertEqual(updated[:-1], snapshot)
        self.assertEqual(updated[-1]["payload"]["item"]["text"], "New reply 💬")
        self.assertEqual(updated[-1]["ts"], LATER)
        files = [Path(final["index"]), store.path / "events.jsonl", store.path / "history.md"]
        mtimes = [file.stat().st_mtime_ns for file in files]
        replay = import_codex(self.home, self.root, verify=True)
        self.assertEqual(replay["errors"], [])
        self.assertEqual(replay["counts"]["unchanged"], 1)
        self.assertEqual(mtimes, [file.stat().st_mtime_ns for file in files])
        self.assertEqual(store.events(), updated)
