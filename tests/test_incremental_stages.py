"""Incremental stage review uses previous summaries and visible additions only."""

from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from contexts.incremental_stages import update_stages


ROOT, WORKER = "root-journal", "worker-journal"


def row(seq, message="", *, kind="assistant", sid=ROOT, event="item.completed", **extra):
    return sid, dict(seq=seq, message=message, kind=kind, type=event, **extra)


def turn(seq):
    return row(seq, kind="lifecycle", event="turn.started")


def answer(first, *ids):
    return dict(firstRound=first, title="Updated", summary=dict(text="Revised", evidence=list(ids)))


class IncrementalStagesTests(unittest.TestCase):
    def setUp(self):
        self.rows = [turn(1), row(2, "OLD input", kind="user"), row(1, "OLD report", sid=WORKER),
                     row(3, "OLD findings"), turn(4), row(5, "OLD request", kind="user"),
                     row(2, "OLD update", sid=WORKER), row(6, "OLD results")]
        self.limits = {ROOT: 6, WORKER: 2}
        self.first = dict(start=1, title="Investigate", summary=dict(
            text="Initial findings", refs=[dict(session=ROOT, seq=3, sha256="a" * 64)]))
        self.second = dict(start=4, title="Measure", summary=dict(
            text="Second experiment", refs=[dict(session=ROOT, seq=6, sha256="b" * 64)]))
        self.flat = dict(title="Compare", requests=[2, 5], workers=[],
                         summary=dict(text="Saved overview", refs=[dict(session=ROOT, seq=3)]))
        self.previous = dict(self.flat, stages=[self.first, self.second])
        self.task = dict(self.flat, summary=dict(text="Revised overview", refs=[dict(session=ROOT, seq=7)]))
        mock = patch("contexts.incremental_stages.run_codex")
        self.addCleanup(mock.stop)
        self.ask = mock.start()

    def review(self, previous, rows):
        before = deepcopy((self.task, previous, rows))
        result = update_stages(ROOT, self.task, previous, rows, self.limits, "codex", "Simplified Chinese")
        self.assertEqual((self.task, previous, rows), before)
        return result

    def evidence(self):
        self.ask.assert_called_once()
        prompt, packets, _, codex = self.ask.call_args.args
        self.assertIn("Simplified Chinese", prompt)
        self.assertEqual(codex, "codex")
        sent = json.dumps(packets)
        for private in ("OLD", ROOT, WORKER, "sha256", "TOOL", "DUPLICATE", "/home/user", "x" * 40):
            self.assertNotIn(private, sent)
        return sent

    def test_continue_final_stage_with_sanitized_new_evidence_only(self):
        additions = [row(7, "TOOL", kind="tool"), row(8, "DUPLICATE", repeatOf=6),
                     row(9, "Verified /home/user/run " + "x" * 40)]
        self.ask.return_value = dict(stages=[answer(1, 1002)])
        first, second = self.review(self.previous, self.rows + additions)
        self.assertEqual(first, self.first)
        self.assertEqual(second["start"], 4)
        self.assertEqual(second["summary"]["refs"],
                         self.second["summary"]["refs"] + [dict(session=ROOT, seq=9)])
        sent = self.evidence()
        self.assertIn("Verified", sent)
        self.assertIn("Second experiment", sent)
        self.assertNotIn("Initial findings", sent)

    def test_pivot_preserves_old_stage_and_adds_main_turn_boundary(self):
        self.ask.return_value = dict(stages=[answer(1, 1001), answer(2, 1002, 1003)])
        rows = self.rows + [turn(7), row(8, "New method", kind="user"), row(9, "Tested")]
        stages = self.review(self.previous, rows)
        self.assertEqual(stages[:2], [self.first, self.second])
        self.assertEqual(stages[2]["start"], 7)
        self.assertEqual(stages[2]["summary"]["refs"], [dict(session=ROOT, seq=n) for n in (8, 9)])
        self.evidence()

    def test_late_worker_updates_only_the_stage_at_its_timeline_position(self):
        self.ask.return_value = dict(stages=[answer(1, 1001, 1002)])
        rows = self.rows[:4] + [row(3, "Late worker result", sid=WORKER)] + self.rows[4:]
        first, second = self.review(self.previous, rows)
        self.assertEqual(first["summary"]["refs"],
                         self.first["summary"]["refs"] + [dict(session=WORKER, seq=3)])
        self.assertEqual(second, self.second)
        sent = self.evidence()
        self.assertIn("Late worker result", sent)
        self.assertNotIn("Second experiment", sent)

    def test_two_affected_stages_receive_only_their_own_additions(self):
        self.ask.return_value = dict(stages=[answer(1, 1002)])
        rows = self.rows[:4] + [row(3, "Delayed result", sid=WORKER)] + self.rows[4:] + [row(7, "Correction")]
        first, second = self.review(self.previous, rows)
        self.assertEqual(first["summary"]["refs"][-1], dict(session=WORKER, seq=3))
        self.assertEqual(second["summary"]["refs"][-1], dict(session=ROOT, seq=7))
        early, late = [json.dumps(call.args[1]) for call in self.ask.call_args_list]
        self.assertNotIn("Correction", early)
        self.assertNotIn("Delayed result", late)
        self.assertNotIn("OLD", early + late)

    def test_late_main_turn_cannot_split_off_a_covered_worker_citation(self):
        self.second["summary"]["refs"].append(dict(session=WORKER, seq=2))
        rows = self.rows[:6] + [turn(7), row(8, "Early input", kind="user")] + self.rows[6:]
        self.ask.return_value = dict(stages=[answer(1, 1003)])
        _, second = self.review(self.previous, rows)
        self.assertEqual(second["summary"]["refs"][:-1], self.second["summary"]["refs"])
        self.assertEqual(len(self.ask.call_args.args[1]), 1)

    def test_previous_flat_task_can_split_using_only_its_old_summary_and_relevant_refs(self):
        self.flat["summary"]["refs"].append(dict(session=ROOT, seq=99))
        rows = self.rows + [row(7, "Compare a new approach", kind="user")]
        self.ask.return_value = dict(stages=[answer(1, 1001), answer(2, 1002)])
        first, second = self.review(self.flat, rows)
        self.assertEqual(first, dict(start=1, title="Compare", summary=dict(
            text="Saved overview", refs=[dict(session=ROOT, seq=3)])))
        self.assertEqual(second["start"], 7)
        self.assertIn("Saved overview", self.evidence())

    def test_new_task_only_considers_splitting_multiple_rounds_and_can_stay_flat(self):
        rows = [row(7, "Explore", kind="user"), row(8, "Initial results")]
        self.assertEqual(self.review(None, rows), [])
        self.ask.assert_not_called()
        rows.append(row(9, "Revise strategy", phase="commentary"))
        self.ask.return_value = dict(stages=[])
        self.assertEqual(self.review(None, rows), [])
        self.evidence()
        self.ask.return_value = dict(stages=[answer(1, 1002), answer(2, 1003)])
        self.assertEqual([s["start"] for s in self.review(None, rows)], [7, 9])

    def test_no_call_for_flat_continuation_or_invisible_activity(self):
        rows = self.rows + [row(7, "Same experiment")]
        self.assertEqual(self.review(self.flat, rows), [])
        rows = self.rows + [turn(7), row(8, "TOOL", kind="tool"), row(9, "DUPLICATE", repeatOf=5),
                            row(10, "Partial", event="assistant.delta")]
        self.assertEqual(self.review(self.previous, rows), self.previous["stages"])
        self.assertEqual(self.review(self.flat, rows), [])
        self.ask.assert_not_called()

    def test_reject_missing_updates_invalid_boundaries_and_cross_stage_citations(self):
        rows = self.rows + [turn(7), row(8, "New comparison", kind="user")]
        for replies in ([], [answer(1, 1001)], [answer(2, 1002)], [answer(1, 1001), answer(3, 1002)],
                        [answer(1, 1001), answer(2, 1001)], [answer(1, 1002), answer(2, 1002)],
                        [answer(1, 1001), answer(2, True)], [answer(1, 1001), answer(2, 98)]):
            with self.subTest(replies=replies), self.assertRaises(ValueError):
                self.ask.return_value = dict(stages=replies)
                self.review(self.previous, rows)
        self.ask.return_value = dict(stages=[answer(1, 9999)])
        with self.assertRaisesRegex(ValueError, "Unknown stage citation"):
            self.review(self.flat, rows)

    def test_a_valid_single_group_stays_flat_for_both_new_and_resumed_tasks(self):
        rows = [row(7, "New task", kind="user"), row(8, "Results", phase="commentary")]
        self.ask.return_value = dict(stages=[answer(1, 1001, 1002)])
        self.assertEqual(self.review(None, rows), [])
        self.assertEqual(self.review(self.flat, self.rows + rows), [])
        self.assertEqual(self.ask.call_count, 2)
