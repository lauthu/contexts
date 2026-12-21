"""Review work by request rather than relying on the automatic phase outline."""

from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from contexts import stage_review, task_review
from contexts.task_review import bind_task_events, evidence_packets, resolve_review


def event(seq, second, kind, tag, **fields):
    return dict(seq=seq, at=f"2026-01-02T00:00:{second:02}Z", kind=kind, type=tag, **fields)


def request(seq, second, text):
    return event(seq, second, "user", "user.message", message=text)


def reply(seq, second, text):
    return event(seq, second, "assistant", "item.completed", message=text, phase="final_answer")


def turn(seq, second):
    return event(seq, second, "lifecycle", "turn.started")


def claim(*numbers):
    return dict(text="Result", evidence=list(numbers))


class TaskReviewTests(unittest.TestCase):
    def setUp(self):
        self.model = dict(root="main", agents=[
            dict(id="main", events=[
                request(1, 1, "Build"), event(2, 2, "tool", "item.started", peerId="worker-id",
                                            taskName="checks", taskText="HIDDEN TOOL INPUT"),
                reply(3, 3, "Started"), request(4, 4, "Write guide"),
                event(5, 5, "tool", "item.completed", preview="HIDDEN TOOL OUTPUT"),
                reply(6, 8, "Documented"), request(7, 9, "Verify the build"), reply(8, 12, "Verified")]),
            dict(id="worker-id", parent="main", events=[
                turn(1, 5), reply(2, 6, "Built"), reply(3, 6, "Built"),
                turn(4, 7), reply(5, 8, "Checked guide"),
                turn(6, 10), event(7, 11, "lifecycle", "turn.completed", status="interrupted")])])
        self.groups, self.runs = evidence_packets(self.model)
        self.raw = dict(title="Release", overview=claim(6, 8), tasks=[
            dict(title="Build", requests=[1, 7], summary=claim(3, 8)),
            dict(title="Guide", requests=[4], summary=claim(6))],
            contributions=[dict(run=i, text=text) for i, text in enumerate(["Built.", "Read.", "Interrupted."], 1)])

    def test_reused_worker_stays_with_dispatch_even_if_next_request_arrives_first(self):
        self.assertEqual(self.runs, {1: (1, "worker-id", [2]), 2: (4, "worker-id", [5]),
                                     3: (7, "worker-id", [7])})
        prompt = json.dumps(self.groups)
        self.assertNotIn("HIDDEN", prompt)
        self.assertNotIn("worker-id", prompt)
        self.assertIn("interrupted", prompt)
        review = resolve_review(self.raw, "main", self.groups, self.runs)
        build, guide = review["tasks"]
        self.assertEqual(build["workers"][0]["summary"], dict(text="Built. Interrupted.", refs=[
            dict(session="worker-id", seq=2), dict(session="worker-id", seq=7)]))
        self.assertEqual(guide["workers"][0]["summary"]["text"], "Read.")

        review["coverage"] = {"main": 8, "worker-id": 7}
        bind_task_events(self.model, review)
        main, worker = self.model["agents"]
        self.assertEqual([e["taskRequest"] for e in main["events"]], [1, 1, 1, 4, 4, 4, 7, 7])
        self.assertEqual([e["taskRequest"] for e in worker["events"]], [1, 1, 1, 4, 4, 7, 7])

    def test_turn_start_header_and_mid_turn_correction_follow_the_right_input(self):
        rows = [event(1, 1, "lifecycle", "session.started"), turn(2, 2), request(3, 3, "Build"),
                reply(4, 4, "Built"), event(5, 5, "lifecycle", "turn.completed"),
                turn(6, 6), request(7, 7, "Docs"), event(8, 8, "tool", "item.started"),
                request(9, 9, "Also examples"), reply(10, 10, "Done")]
        model = dict(root="main", agents=[dict(id="main", events=rows)])
        bind_task_events(model, dict(coverage={"main": 10}, tasks=[]))
        self.assertEqual([e["taskRequest"] for e in rows], [3, 3, 3, 3, 3, 7, 7, 7, 9, 9])

    def test_nested_dispatch_carries_the_parent_request_across_concurrent_work(self):
        main = [request(1, 1, "Build"), event(2, 2, "tool", "item.started", peerId="child", transfer="assign"),
                request(3, 3, "Docs")]
        child = [event(1, 1, "lifecycle", "session.started"), turn(2, 4),
                 event(3, 5, "tool", "item.started", peerId="nested", taskName="tests"),
                 reply(4, 9, "Built")]
        nested = [turn(1, 6), reply(2, 8, "Tests passed"), event(3, 9, "lifecycle", "turn.completed")]
        model = dict(root="main", agents=[dict(id="main", events=main), dict(id="child", parent="main", events=child),
                                         dict(id="nested", parent="child", events=nested)])
        _, runs = evidence_packets(model)
        self.assertEqual(runs, {1: (1, "child", [4]), 2: (1, "nested", [2])})
        bind_task_events(model, dict(coverage={"main": 3, "child": 4, "nested": 3}, tasks=[]))
        self.assertEqual({e["taskRequest"] for e in child + nested}, {1})

    def test_worker_without_turn_markers_does_not_mix_requests(self):
        main = [request(1, 1, "Build"), request(2, 4, "Docs")]
        worker = [reply(1, 2, "Built"), reply(2, 5, "Documented")]
        model = dict(root="main", agents=[dict(id="main", events=main),
                                         dict(id="checks", parent="main", events=worker)])
        bind_task_events(model, dict(coverage={"main": 2, "checks": 2}, tasks=[]))
        self.assertEqual([e["taskRequest"] for e in worker], [1, 2])
        worker.append(event(3, 6, "lifecycle", "turn.completed"))
        tasks = [dict(requests=[i], workers=[dict(worker="checks",
                 summary=dict(refs=[dict(session="checks", seq=i)]))]) for i in [1, 2]]
        bind_task_events(model, dict(coverage={"main": 2, "checks": 3}, tasks=tasks))
        self.assertEqual([e["taskRequest"] for e in worker], [1, 2, 2])

    def test_invalid_or_incomplete_bindings_are_rejected(self):
        for change in (lambda r: r["tasks"].pop(),
                       lambda r: r["tasks"][0].update(requests=[1, 1, 7]),
                       lambda r: r["tasks"][0].update(summary=claim(6)),
                       lambda r: r["overview"].update(evidence=[5]),
                       lambda r: r["contributions"].pop(),
                       lambda r: r["contributions"][0].update(run=2)):
            raw = deepcopy(self.raw)
            change(raw)
            with self.assertRaises(ValueError):
                resolve_review(raw, "main", self.groups, self.runs)

    def test_open_request_without_workers(self):
        groups, runs = evidence_packets(dict(root="main", agents=[dict(id="main", events=[request(1, 0, "Test")])]))
        self.assertEqual(groups, [dict(id=1, text="Test", replies=[], runs=[])])
        self.assertEqual(runs, {})

    def test_task_and_stage_generation_ask_for_evidence_backed_results(self):
        for module in (task_review, stage_review):
            with self.subTest(module=module.__name__), patch.object(module, "run_codex") as ask:
                module.ask_codex([], "codex", "Simplified Chinese")
                prompt = ask.call_args.args[0]
                self.assertIn("Simplified Chinese", prompt)
                self.assertIn(task_review.RESULT_GUIDANCE, prompt)
                self.assertIn("summary.evidence", prompt)

    def test_budget_fallback_preserves_worker_turns_and_sources(self):
        worker = self.model["agents"][1]["events"]
        report = "Verified the expected output. " * 26 + "Passed 58 of 60 checks."
        worker[1]["message"] = worker[2]["message"] = report
        full, runs = evidence_packets(self.model)
        size = len(json.dumps(full, ensure_ascii=False, separators=(",", ":")))
        with patch("contexts.task_review._EVIDENCE_LIMIT", size - 1):
            compact, sources = evidence_packets(self.model)
        self.assertEqual(sources, runs)
        excerpt = compact[0]["runs"][0]["records"][0]["text"]
        self.assertLessEqual(len(excerpt), 290)
        self.assertIn("Passed 58 of 60 checks.", excerpt)
        self.assertEqual(compact[0]["replies"], full[0]["replies"])
        self.assertEqual(compact[1:], full[1:])
        self.assertEqual(worker[1]["message"], report)
        with patch("contexts.task_review._EVIDENCE_LIMIT", 1):
            with self.assertRaisesRegex(ValueError, "budget"):
                evidence_packets(self.model)

    def test_opaque_input_keeps_request_without_sending_its_value(self):
        original = "abcdefgh" * 6
        self.model["agents"][0]["events"][0]["message"] = original
        groups, runs = evidence_packets(self.model)
        self.assertNotIn(original, json.dumps(groups))
        self.assertEqual(groups[0]["text"], "[Opaque input omitted]")
        self.assertEqual(groups[0]["id"], 1)
        self.assertEqual(runs, self.runs)

    def test_no_requests(self):
        with self.assertRaisesRegex(ValueError, "user request"):
            evidence_packets(dict(root="main", agents=[dict(id="main", events=[])]))
