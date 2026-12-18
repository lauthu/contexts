"""The stage review prompt and result stay inside the selected task."""

from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from contexts.auto_stages import outline, select_tasks
from contexts.stage_review import evidence_packets, resolve_review


def message(seq, text, **fields):
    return dict(seq=seq, kind="assistant", type="item.completed", message=text, **fields)


class StageReviewTests(unittest.TestCase):
    def setUp(self):
        self.rows = [
            ("main", dict(seq=1, type="turn.started", kind="lifecycle")),
            ("main", dict(seq=2, type="user.message", kind="user", message="Compare implementations")),
            ("main", dict(seq=3, type="item.completed", kind="tool", message="EXCLUDED OUTPUT")),
            ("child-uuid", message(1, "Profiled /home/name/run.txt on GPU", phase="final_answer")),
            ("main", message(4, "Measured", phase="final_answer")),
            ("main", message(5, "Duplicate", phase="final_answer", repeatOf=4)),
            ("main", dict(seq=6, type="turn.started", kind="lifecycle")),
            ("main", message(7, "New attempt", phase="commentary")),
            ("main", message(8, "Finished", phase="final_answer"))]
        self.packets, self.anchors, self.addresses = evidence_packets(self.rows, "main")
        self.raw = dict(stages=[
            dict(firstRound=1, title="Test", summary=dict(text="Measured", evidence=[1002, 1003])),
            dict(firstRound=2, title="Review", summary=dict(text="Finished", evidence=[1005]))])

    def test_rounds_only_send_visible_messages_and_resolve_original_addresses(self):
        self.assertEqual(self.anchors, [1, 6])
        self.assertEqual(len(self.addresses), 5)
        excerpt = json.dumps(self.packets)
        for private in ("EXCLUDED OUTPUT", "Duplicate", "child-uuid", "/home/name"):
            self.assertNotIn(private, excerpt)
        stages = resolve_review(self.raw, self.anchors, self.addresses)
        self.assertEqual(stages[0]["summary"]["refs"],
                         [dict(session="child-uuid", seq=1), dict(session="main", seq=4)])
        self.assertEqual(stages[1]["summary"]["refs"], [dict(session="main", seq=8)])

    def test_single_turn_can_split_at_progress_update(self):
        rows = [row for row in self.rows if row[1].get("seq") != 6]
        self.assertEqual(evidence_packets(rows, "main")[1], [1, 7])

    def test_selection_uses_short_main_excerpts_and_requires_a_complete_decision_set(self):
        item = outline(1, dict(title="Compare", summary=dict(text="Tested")), self.packets)
        self.assertNotIn("Profiled", json.dumps(item))
        self.assertIn("New attempt", json.dumps(item))
        outlines = [item, dict(item, task=2)]
        stay, split = dict(task=1, split=False), dict(task=2, split=True)
        with patch("contexts.auto_stages.run_codex") as ask:
            ask.return_value = dict(decisions=[split, stay])
            self.assertEqual(select_tasks(outlines, "codex", "English"), [2])
            for invalid in ([stay], [split, split], [stay, dict(split, task=3)],
                            [dict(stay, task=True), split], [stay, dict(split, split=1)]):
                ask.return_value = dict(decisions=invalid)
                with self.assertRaises(ValueError):
                    select_tasks(outlines, "codex", "English")

    def test_reject_invalid_boundaries_and_citations(self):
        for number in [True, 0, 1, 3]:
            result = deepcopy(self.raw)
            result["stages"][1]["firstRound"] = number
            with self.assertRaises(ValueError):
                resolve_review(result, self.anchors, self.addresses)
        for ids in ([], [1], [True], [1001], [1005, 1002]):
            result = deepcopy(self.raw)
            result["stages"][1]["summary"]["evidence"] = ids
            with self.assertRaises(ValueError):
                resolve_review(result, self.anchors, self.addresses)
