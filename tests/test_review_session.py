"""End-to-end session selection, generation, reuse and live coverage."""

from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from contexts.archive_text import ArchiveText
from contexts.cli import main
from contexts.review_session import review_session
from contexts.review_target import resolve_session
from contexts.task_review import RESULT_GUIDANCE


SID = "00112233-0000-0000-0000-000000000001"
OTHER = "00112244-0000-0000-0000-000000000002"
WORKER = "00112255-0000-0000-0000-000000000003"


def claim(seq):
    return dict(text="Summary", evidence=[seq])


def task_answer(groups, codex, language):
    requests = [g["id"] for g in groups]
    runs = [run["run"] for g in groups for run in g["runs"]]
    return dict(title="Review", overview=claim(1), tasks=[
        dict(title="Test", requests=requests[:2], summary=claim(1)),
        dict(title="Publish", requests=requests[2:], summary=claim(3))],
        contributions=[dict(run=n, text="Worker result") for n in runs])


def stage_answer(packets, codex, language):
    return dict(stages=[dict(firstRound=p["round"], title="Experiment", summary=claim(p["messages"][0]["id"]))
                        for p in packets])


def delta_answer(prompt, packet, schema, codex, **kwargs):
    if "requests" in packet:
        return dict(assignments=[dict(request=r["request"], task=r["request"]) for r in packet["requests"]])
    patches, contributions = [], []
    for item in packet["changes"]:
        messages = list(item["messages"])
        for worker in item["workers"]:
            contributions.append(dict(worker=worker["worker"], text="New finding"))
            messages.extend(worker["messages"])
        patches.append(dict(task=item["task"], title="Updated", summary=claim(messages[-1]["id"])))
    return dict(title="New session", overview=dict(patches[-1]["summary"], text="New overview"),
                tasks=patches, contributions=contributions)


class ReviewSessionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        threads = {SID: dict(title="Test the search"), OTHER: dict(title="Test the search again"),
                   WORKER: dict(title="Helper", parent=SID, name="Helper")}
        (self.root / ".codex-metadata.json").write_text(json.dumps(dict(version=1, threads=threads)))
        self.journal = self.append(SID, 1)
        self.append(WORKER, 1)
        self.append(SID, 2)
        self.append(SID, 3)
        self.append(OTHER, 1)
        self.receipt = self.root / ".semantic" / (SID + ".workflow.json")
        self.ask = self.mock("contexts.task_review.ask_codex", side_effect=task_answer)
        self.select = self.mock("contexts.auto_stages.select_tasks", return_value=[1])
        self.stages = self.mock("contexts.stage_review.ask_codex", side_effect=stage_answer)
        self.delta = self.mock("contexts.incremental_tasks.run_codex", side_effect=delta_answer)
        self.delta_stage = self.mock("contexts.incremental_stages.run_codex", return_value=dict(stages=[]))
        self.open = self.mock("contexts.review_session.open_review",
                              return_value=dict(url="http://127.0.0.1:8765/", started=False, opened=False))

    def mock(self, target, **kwargs):
        patcher = patch(target, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def append(self, sid, seq, text="Question", *, second=None, kind="user.message", payload=None):
        path = self.root / ("codex-" + sid) / "sessions" / sid / "events.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        row = dict(seq=seq, event_id=sid + str(seq), source_id="native-import:byte:" + str(seq),
                   ts=f"2026-01-01T01:00:{second or seq:02}Z", kind=kind, payload=payload or dict(text=text))
        with path.open("a") as stream:
            stream.write(json.dumps(row) + "\n")
        return path

    def test_resolves_native_root_and_rejects_ambiguous_or_wrong_targets(self):
        with patch.dict(os.environ, CODEX_THREAD_ID=SID):
            for query in ("current", "Test the SEARCH", SID[:8], "codex-" + SID,
                          "codex://threads/" + SID, f"http://localhost:8123/?context=codex-{SID}&session={SID}"):
                self.assertEqual(resolve_session(self.root, query), SID)
        for query in ("", "missing", WORKER, "https://example.org/?session=" + SID,
                      f"http://localhost/?session={SID}&session={SID}",
                      f"http://localhost/?session={SID}&context=codex-{OTHER}"):
            with self.assertRaises(ValueError):
                review_session(self.root, query)
        with self.assertRaisesRegex(ValueError, "Ambiguous") as error:
            review_session(self.root, "search")
        self.assertIn(SID, str(error.exception))
        self.assertIn(OTHER, str(error.exception))
        self.ask.assert_not_called()
        self.open.assert_not_called()

    def test_title_can_include_a_link_as_text(self):
        title = "Review https://example.org/project/pull/7"
        path = self.root / ".codex-metadata.json"
        doc = json.loads(path.read_bytes())
        doc["threads"][SID]["title"] = title
        path.write_text(json.dumps(doc))
        self.assertEqual(resolve_session(self.root, title), SID)

    def test_cli_verifies_stages_worker_and_original_citations_before_opening(self):
        before = self.journal.read_bytes()
        out = StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(["--archive", str(self.root), "review", "--no-browser",
                                   "--port", "8766", "--", "Test the search"]), 0)
        result = json.loads(out.getvalue())
        self.assertEqual([result[k] for k in ("mode", "tasks", "subagents", "stages", "staged_tasks",
                                              "flat_tasks", "citations")], ["generated", 2, 1, 2, 1, 1, 6])
        self.assertEqual(self.open.call_args.kwargs, dict(port=8766, open_browser=False))
        review = self.open.call_args.args[2]
        first, second = review["tasks"]
        self.assertEqual(first["workers"][0]["summary"]["refs"][0]["session"], WORKER)
        self.assertEqual(len(first["stages"][0]["summary"]["refs"][0]["sha256"]), 64)
        self.assertNotIn("stages", second)
        self.assertEqual(review_session(self.root, SID)["mode"], "reused")
        self.ask.assert_called_once()
        self.select.assert_called_once()
        self.stages.assert_called_once()
        self.assertEqual(self.journal.read_bytes(), before)

    def test_all_flat_is_cached_even_without_a_stage_document(self):
        self.select.return_value = []
        self.assertEqual(review_session(self.root, SID)["flat_tasks"], 2)
        self.assertEqual(review_session(self.root, SID)["mode"], "reused")
        self.select.assert_called_once()
        self.stages.assert_not_called()
        review_session(self.root, SID, refresh=True)
        self.assertEqual(self.ask.call_count, 2)

    def test_live_append_retains_prefix_and_open_only_never_calls_codex(self):
        with self.assertRaisesRegex(ValueError, "No valid"):
            review_session(self.root, SID, open_only=True)
        self.ask.assert_not_called()

        def live(*args):
            self.append(SID, 4, "Later objective")
            return task_answer(*args)

        self.ask.side_effect = live
        result = review_session(self.root, SID)
        self.assertEqual((result["events"], result["new_events"]), (4, 1))
        self.assertEqual(review_session(self.root, SID, open_only=True)["new_events"], 1)
        self.ask.assert_called_once()
        self.ask.side_effect = task_answer
        updated = review_session(self.root, SID)
        self.assertEqual((updated["events"], updated["new_events"]), (5, 0))
        self.ask.assert_called_once()
        self.assertEqual(updated["mode"], "incremental")
        self.assertEqual(updated["increment"]["created_tasks"], [3])
        self.assertEqual(updated["increment"]["reused_tasks"], 2)
        self.assertEqual(updated["increment"]["reused_stages"], 2)
        self.assertEqual(self.delta.call_count, 2)
        self.delta_stage.assert_not_called()
        for call in self.delta.call_args_list:
            self.assertNotIn("Question", json.dumps(call.args[1]))
            self.assertNotIn(SID, json.dumps(call.args[1]))
        self.assertEqual(review_session(self.root, SID)["mode"], "reused")
        self.assertEqual(self.delta.call_count, 2)

    def test_continuation_revises_only_the_last_stage_of_an_earlier_task(self):
        review_session(self.root, SID)
        before = self.open.call_args.args[2]
        self.append(SID, 4, "Continue experiments")
        self.delta.side_effect = lambda p, data, *args, **kw: (
            dict(assignments=[dict(request=4, task=1)]) if "requests" in data
            else delta_answer(p, data, *args, **kw))
        self.delta_stage.side_effect = self.one_stage
        result = review_session(self.root, SID)
        after = self.open.call_args.args[2]
        self.assertEqual(result["increment"]["updated_tasks"], [1])
        self.assertEqual(result["increment"]["updated_stages"], 1)
        self.assertEqual(after["tasks"][1], before["tasks"][1])
        self.assertEqual(after["tasks"][0]["stages"][0], before["tasks"][0]["stages"][0])
        self.assertEqual(after["tasks"][0]["requests"], [1, 2, 4])
        self.assertEqual(after["overview"]["refs"][-1]["seq"], 4)
        self.assertEqual(after["tasks"][0]["stages"][1]["summary"]["refs"][-1]["seq"], 4)
        self.assertNotIn("Question", json.dumps(self.delta_stage.call_args.args[1]))
        self.assertEqual(self.delta.call_args.args[1]["changes"][0]["task"], 1)
        self.ask.assert_called_once()
        self.stages.assert_called_once()

    @staticmethod
    def one_stage(prompt, packets, *args, **kwargs):
        new = next(m["id"] for p in packets for m in p["messages"] if "id" in m)
        return dict(stages=[dict(firstRound=1, title="Revised stage", summary=claim(new))])

    def test_late_worker_updates_earlier_stage_without_main_input(self):
        review_session(self.root, SID)
        before = self.open.call_args.args[2]
        self.append(WORKER, 2, second=1, kind="item.completed",
                    payload=dict(item=dict(type="agentMessage", phase="final_answer", text="Success")))
        self.delta_stage.side_effect = self.one_stage
        result = review_session(self.root, SID)
        after = self.open.call_args.args[2]
        self.delta.assert_called_once()
        self.assertEqual(result["increment"]["updated_tasks"], [1])
        self.assertEqual(after["tasks"][0]["stages"][1], before["tasks"][0]["stages"][1])
        self.assertEqual(after["tasks"][1], before["tasks"][1])
        worker = after["tasks"][0]["workers"][0]["summary"]
        self.assertEqual(worker["text"], "New finding")
        self.assertEqual([ref["seq"] for ref in worker["refs"]], [1, 2])
        self.assertEqual(after["overview"]["refs"][-1]["session"], WORKER)
        self.assertEqual(after["tasks"][0]["stages"][0]["summary"]["refs"][-1]["seq"], 2)
        for call in (self.delta.call_args, self.delta_stage.call_args):
            packet = json.dumps(call.args[1])
            self.assertIn("Success", packet)
            self.assertNotIn("Question", packet)
            self.assertNotIn(WORKER, packet)

    def test_long_final_reports_keep_results_and_limits_across_full_and_incremental_reviews(self):
        def report(sid, seq, second, result):
            text = ("Compare builds. " + "Intermediate step. " * 210 +
                    "api_key=PRIVATE_VALUE " + result + "<oai-mem-citation>PRIVATE_NOTE")
            self.append(sid, seq, second=second, kind="item.completed",
                        payload=dict(item=dict(type="agentMessage", phase="final_answer", text=text)))

        report(SID, 4, 4, "Baseline 12 ms, revised 9 ms.")
        report(WORKER, 2, 1, "Verified 27 of 30 tests.")
        before = self.journal.read_bytes()
        review_session(self.root, SID)
        groups = self.ask.call_args.args[0]
        reply = groups[-1]["replies"][0]
        self.assertEqual(reply["id"], 4)
        self.assertLessEqual(len(reply["text"]), 1000)
        self.assertIn("Baseline 12 ms, revised 9 ms.", reply["text"])
        self.assertTrue(reply["text"].startswith("Compare builds."))
        for packet in (groups, self.stages.call_args.args[0]):
            self.assertIn("Verified 27 of 30 tests.", json.dumps(packet))
            self.assertNotIn("PRIVATE", json.dumps(packet))
        self.assertEqual(self.journal.read_bytes(), before)

        report(WORKER, 3, 1, "Retested 29 of 30. One failure remains.")
        self.delta_stage.side_effect = self.one_stage
        self.assertEqual(review_session(self.root, SID)["mode"], "incremental")
        for call in (self.delta.call_args, self.delta_stage.call_args):
            self.assertIn(RESULT_GUIDANCE, call.args[0])
            sent = json.dumps(call.args[1])
            self.assertIn("Retested 29 of 30. One failure remains.", sent)
            self.assertNotIn("27 of 30", sent)
            self.assertNotIn("PRIVATE", sent)

    def test_bookkeeping_only_extends_coverage_and_rebinds_stages_without_inference(self):
        review_session(self.root, SID)
        before = self.open.call_args.args[2]
        self.append(WORKER, 2, second=1, kind="turn.completed", payload=dict(status="completed"))
        result = review_session(self.root, SID)
        after = self.open.call_args.args[2]
        self.assertEqual(result["events"], 5)
        self.assertEqual(result["increment"]["updated_tasks"], [])
        self.assertEqual(after["tasks"], before["tasks"])
        self.assertEqual(after["overview"], before["overview"])
        self.delta.assert_not_called()
        self.delta_stage.assert_not_called()
        self.assertEqual(review_session(self.root, SID)["mode"], "reused")

    def test_invalid_delta_leaves_all_artifacts_unchanged(self):
        review_session(self.root, SID)
        saved = {p: p.read_bytes() for p in self.receipt.parent.iterdir()}
        self.append(SID, 4, "New topic")
        self.append(SID, 5, "Different topic")

        def crossed(*args, **kwargs):
            raw = delta_answer(*args, **kwargs)
            if "tasks" in raw:
                raw["tasks"][0]["summary"] = raw["tasks"][1]["summary"]
            return raw

        self.delta.side_effect = crossed
        with self.assertRaisesRegex(ValueError, "outside its task"):
            review_session(self.root, SID)
        self.assertEqual(saved, {p: p.read_bytes() for p in self.receipt.parent.iterdir()})
        self.open.assert_called_once()
        self.ask.assert_called_once()

    def test_one_stage_for_a_new_task_does_not_discard_an_earlier_update(self):
        review_session(self.root, SID)
        before = self.open.call_args.args[2]
        self.append(SID, 4, kind="item.completed", payload=dict(
            item=dict(type="agentMessage", phase="final_answer", text="Published")))
        self.append(SID, 5, "Investigate another feature")
        self.append(SID, 6, kind="item.completed", payload=dict(
            item=dict(type="agentMessage", phase="commentary", text="Started investigation")))
        self.delta_stage.side_effect = self.one_stage
        out = review_session(self.root, SID)
        after = self.open.call_args.args[2]
        self.assertEqual(out["increment"]["updated_tasks"], [2])
        self.assertEqual(out["increment"]["created_tasks"], [3])
        self.assertEqual(after["tasks"][0], before["tasks"][0])
        self.assertNotIn("stages", after["tasks"][2])
        self.assertEqual(after["tasks"][1]["summary"]["refs"][-1]["seq"], 4)
        self.assertEqual(after["tasks"][2]["summary"]["refs"][-1]["seq"], 6)
        self.assertEqual(review_session(self.root, SID)["mode"], "reused")
        self.assertEqual(self.delta.call_count, 2)
        self.delta_stage.assert_called_once()
        self.ask.assert_called_once()

    def test_growth_while_updating_is_deferred_and_edits_abort_publication(self):
        review_session(self.root, SID)
        self.append(SID, 4, "New topic")

        def grow(*args, **kwargs):
            if "changes" in args[1]:
                self.append(SID, 5, "Later")
            return delta_answer(*args, **kwargs)

        self.delta.side_effect = grow
        updated = review_session(self.root, SID)
        self.assertEqual((updated["events"], updated["new_events"]), (5, 1))
        saved = {p: p.read_bytes() for p in self.receipt.parent.iterdir()}

        def edit(*args, **kwargs):
            if "changes" in args[1]:
                self.journal.write_bytes(self.journal.read_bytes().replace(b"Question", b"Modified"))
            return delta_answer(*args, **kwargs)

        self.delta.side_effect = edit
        with self.assertRaisesRegex(ValueError, "inputs changed"):
            review_session(self.root, SID)
        self.assertEqual(saved, {p: p.read_bytes() for p in self.receipt.parent.iterdir()})
        with self.assertRaisesRegex(ValueError, "--refresh"):
            review_session(self.root, SID)
        self.ask.assert_called_once()

    def test_invalid_evidence_never_marks_complete_and_retry_uses_saved_tasks(self):
        self.stages.side_effect = ValueError("Bad evidence")
        with self.assertRaisesRegex(ValueError, "Bad evidence"):
            review_session(self.root, SID)
        self.assertFalse(self.receipt.exists())
        self.open.assert_not_called()
        self.stages.side_effect = stage_answer
        self.assertEqual(review_session(self.root, SID)["mode"], "completed")
        self.ask.assert_called_once()
        path = self.receipt.with_name(SID + ".stages.json")
        doc = json.loads(path.read_bytes())
        doc["tasks"]["1"]["stages"][0]["summary"]["refs"][0]["sha256"] = "stale"
        path.write_text(json.dumps(doc))
        self.assertEqual(review_session(self.root, SID)["stages"], 2)
        self.assertEqual(self.stages.call_count, 3)

    def test_unfinished_stages_are_completed_before_incremental_append(self):
        self.stages.side_effect = ValueError("Bad evidence")
        with self.assertRaisesRegex(ValueError, "Bad evidence"):
            review_session(self.root, SID)
        self.append(SID, 4, "Unrelated work")
        self.stages.side_effect = stage_answer
        result = review_session(self.root, SID)
        self.assertEqual(result["mode"], "incremental")
        self.assertEqual(result["increment"]["created_tasks"], [3])
        self.assertEqual(result["increment"]["reused_stages"], 2)
        self.assertEqual(self.stages.call_count, 2)
        self.ask.assert_called_once()
        self.assertEqual(review_session(self.root, SID)["mode"], "reused")

    def test_interruption_before_another_turn_is_not_lost(self):
        review_session(self.root, SID)
        self.append(SID, 4, kind="turn.completed", payload=dict(status="interrupted"))
        self.append(SID, 5, kind="turn.started")
        result = review_session(self.root, SID)
        self.delta.assert_called_once()
        packet = self.delta.call_args.args[1]
        self.assertEqual(packet["changes"][0]["messages"][0]["status"], "interrupted")
        self.assertEqual(result["increment"]["updated_tasks"], [2])

    def test_language_change_and_failed_stage_selection_do_not_repeat_task_generation(self):
        review_session(self.root, SID)
        settings = ArchiveText(dict(review_language="zh-CN"))
        with patch("contexts.archive_text.for_archive", return_value=settings), \
                patch("contexts.review_session.for_archive", return_value=settings), \
                patch("contexts.auto_stages.for_archive", return_value=settings):
            self.select.side_effect = ValueError("Stopped")
            with self.assertRaisesRegex(ValueError, "Stopped"):
                review_session(self.root, SID)
            self.select.side_effect = None
            self.assertEqual(review_session(self.root, SID)["mode"], "completed")
        self.assertEqual(self.ask.call_count, 2)
        self.assertEqual(self.ask.call_args.args[2], "Simplified Chinese")
        self.assertEqual(self.stages.call_args.args[2], "Simplified Chinese")
