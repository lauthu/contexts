import json
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from contexts.follow_codex import RolloutFollower
from contexts.import_store import write_import
from contexts.rollout_decode import iter_rollout


SID = "00000000-1111-2222-3333-444444444444"
OTHER = "abcd0000-1111-2222-3333-444444444444"


def row(outer, **p):
    return (json.dumps({"timestamp":"2026-12-11T05:01:02.123Z", "type":outer, "payload":p}) + "\n").encode()


def message(text):
    return row("event_msg", type="user_message", message=text)


class FollowCodexTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.home = self.base / "native"
        self.src = self.home / "sessions" / ("rollout-test-" + SID + ".jsonl")
        self.src.parent.mkdir(parents=True)
        self.src.write_bytes(row("event_msg", type="task_started", turn_id="t") + message("goal"))
        self.root = self.base / "records"
        self.w = RolloutFollower(self.home, self.root, SID)
        self.journal = self.w.store.path / "events.jsonl"

    def append(self, data):
        with self.src.open("ab") as f:
            f.write(data)

    def assert_matches_full_import(self):
        other = self.base / "reference"
        with self.src.open("rb") as f:
            write_import(other, "codex-" + SID, SID, iter_rollout(f, self.src.stat().st_size, Counter()))
        reference = other / ("codex-" + SID) / "sessions" / SID / "events.jsonl"
        self.assertEqual(self.journal.read_bytes(), reference.read_bytes())

    def test_incremental_preserves_offsets_and_native_dedup_across_batches(self):
        self.src.with_name("rollout-test-" + OTHER + ".jsonl").write_bytes(message("other thread"))
        self.assertEqual(self.w.poll()["events"], 2)
        self.assertFalse((self.root / ("codex-" + OTHER)).exists())
        file_id = self.journal.stat().st_ino
        raw = row("event_msg", type="agent_message", message="done", phase="final_answer")
        self.append(raw[:-7])
        self.assertFalse(self.w.poll()["changed"])
        with patch("contexts.follow_codex.import_snapshot", side_effect=AssertionError("full rescan")):
            self.append(raw[-7:])
            self.assertEqual(self.w.poll()["added"], 1)
            self.append(row("event_msg", type="item_completed", item={"type":"AgentMessage", "id":"later",
                            "phase":"final_answer", "content":[{"type":"Text", "text":"done"}]}))
            self.assertEqual(self.w.poll()["added"], 0)
            self.append(row("event_msg", type="task_complete", turn_id="t", last_agent_message="done"))
            self.assertEqual(self.w.poll()["added"], 1)
            self.assertIn("done", (self.w.store.path / "handoff.md").read_text())
            with patch("contexts.follow_codex.os.fsync", side_effect=AssertionError("idle fsync")):
                self.assertIsNone(self.w.poll())
        self.assertEqual(self.journal.stat().st_ino, file_id)
        self.assert_matches_full_import()

    def test_interrupted_batch_and_restart_recover_without_duplicate_records(self):
        self.w.poll()
        previous = self.journal.read_bytes()
        self.append(message("one") + message("two"))

        def fail(src, dst, **kwargs):
            dst.write(src.read(20))
            raise OSError("simulated interruption")

        with patch("contexts.follow_codex.shutil.copyfileobj", side_effect=fail):
            with self.assertRaises(OSError):
                self.w.poll()
        self.assertEqual(len(self.journal.read_bytes()), len(previous) + 20)
        recovered = RolloutFollower(self.home, self.root, SID)
        self.assertEqual(recovered.poll()["events"], 4)
        self.assert_matches_full_import()
        self.assertFalse(RolloutFollower(self.home, self.root, SID).poll()["changed"])

    def test_new_user_goal_refreshes_handoff_before_the_next_turn_finishes(self):
        self.append(row("event_msg", type="task_complete", turn_id="t", last_agent_message="old result"))
        self.w.poll()
        self.append(row("event_msg", type="task_started", turn_id="next") + message("new goal"))
        self.w.poll()
        self.append(message("corrected goal"))
        self.w.poll()
        for name in ("history", "handoff", "summary"):
            text = (self.w.store.path / (name + ".md")).read_text()
            self.assertIn("corrected goal", text)
            if name != "history":
                self.assertIn("before the latest input", text)
                self.assertIn("old result", text)
                self.assertIn("started", text)
                self.assertIn(self.w.store.events()[-1]["event_id"], text)
        with patch("contexts.follow_codex.render", side_effect=AssertionError("render on tool activity")):
            self.append(row("response_item", type="function_call", name="read", call_id="tool", arguments="{}"))
            self.assertEqual(self.w.poll()["added"], 1)
        self.assert_matches_full_import()

    def test_outside_edits_fail_closed_and_archival_move_can_continue(self):
        self.w.poll()
        archive = self.home / "archived_sessions" / self.src.name
        archive.parent.mkdir()
        self.src.rename(archive)
        self.src = archive
        self.append(message("after move"))
        self.assertEqual(self.w.poll()["added"], 1)
        self.w.store.append("note", {"text":"foreign hook axis"}, source_id="hook:unrelated")
        foreign = self.journal.read_bytes()
        self.append(message("later"))
        with self.assertRaises(ValueError):
            self.w.poll()
        self.assertEqual(self.journal.read_bytes(), foreign)

    def test_changed_source_boundary_is_not_treated_as_an_append(self):
        self.w.poll()
        original = self.journal.read_bytes()
        self.src.write_bytes(message("replacement") * 5)
        with self.assertRaises(ValueError):
            self.w.poll()
        self.assertEqual(self.journal.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
