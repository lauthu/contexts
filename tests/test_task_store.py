"""Task summaries cover a prefix of a live session and cite its visible events."""

from copy import deepcopy
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from contexts.cli import execute, parser
from contexts.stage_review import generate as generate_stages
from contexts.task_store import coverage, load_review, prefix_digest, review_stamp, save_review
from contexts.viewer import LibraryViewer


ROOT = "00000000-0000-0000-0000-000000000001"
CHILD = "00000000-0000-0000-0000-000000000002"
LATER = "00000000-0000-0000-0000-000000000003"


def claim(seq, sid=ROOT):
    return dict(text="Observed work", refs=[dict(session=sid, seq=seq)])


class TaskStoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / ".semantic" / (ROOT + ".tasks.json")
        self.threads = {ROOT: dict(name="Main"), CHILD: dict(name="Helper", parent=ROOT)}
        self.metadata()
        self.append(ROOT, 1, "Start")
        self.append(ROOT, 2, "Hidden", hidden=True)
        self.append(ROOT, 3, "Other work")
        self.append(ROOT, 4, "Return to first task")
        self.append("hook-" + ROOT, 1, "Callback")
        self.append(CHILD, 1, "First reply")
        self.append(CHILD, 2, "Second reply")
        self.child = self.append(CHILD, 3, "Unused", second=8)
        limits = {sid: self.journal(sid).stat().st_size for sid in self.threads}
        snapshot = dict(root=ROOT, capturedAt="2026-01-01T01:01:00Z", limits=limits)
        self.viewer = LibraryViewer(self.root, None, ROOT, snapshot=snapshot)
        self.model, self.index = self.viewer.review_inputs(ROOT, timeline=True)
        self.review = dict(title="Work review", overview=claim(1), tasks=[
            dict(title="Other", requests=[3], summary=claim(3),
                 workers=[dict(worker=CHILD, summary=claim(2, CHILD))]),
            dict(title="First", requests=[4, 1], summary=claim(1),
                 workers=[dict(worker=CHILD, summary=claim(1, CHILD))])])

    def metadata(self):
        (self.root / ".codex-metadata.json").write_text(json.dumps(dict(version=1, threads=self.threads)))

    def journal(self, sid):
        return self.root / ("codex-" + sid.removeprefix("hook-")) / "sessions" / sid / "events.jsonl"

    def append(self, sid, seq, text, *, hidden=False, second=None):
        path = self.journal(sid)
        path.parent.mkdir(parents=True, exist_ok=True)
        row = dict(seq=seq, event_id=sid + str(seq), source_id="native-import:byte:" + str(seq),
                   ts=f"2026-01-01T01:00:{second or seq:02}Z", kind="user.message", payload=dict(text=text))
        if hidden:
            row["visibility"] = "private"
        with path.open("a") as stream:
            stream.write(json.dumps(row) + "\n")
        return path

    def get(self, **params):
        return json.loads(self.viewer.route("/api/session", urlencode(dict({"edition": "latest"}, **params))))

    def save(self):
        return save_review(self.root, self.model, self.index, self.review)

    @staticmethod
    def stage_answer(packets, codex, language):
        assert len(packets) == 2
        assert ROOT not in json.dumps(packets) and "Hidden" not in json.dumps(packets)
        assert "Other work" not in json.dumps(packets) and "Second reply" not in json.dumps(packets)
        return dict(stages=[dict(firstRound=p["round"], title="Step " + str(p["round"]),
                                 summary=dict(text="Finding", evidence=[m["id"] for m in p["messages"]]))
                            for p in packets])

    def test_stage_cli_preserves_parent_and_other_tasks_across_refresh(self):
        parent = self.save().read_bytes()
        original = self.get()
        args = parser().parse_args(["--root", str(self.root), "semantic-review", ROOT, "--stages", "1"])
        with patch("contexts.stage_review.ask_codex", side_effect=self.stage_answer) as ask, redirect_stdout(StringIO()):
            self.assertEqual(execute(args), 0)
            ask.assert_called_once()
        self.assertEqual(self.path.read_bytes(), parent)
        view = self.get()
        first, other = view["taskReview"]["tasks"]
        self.assertNotIn("stages", other)
        self.assertEqual([p["start"] for p in first["stages"]], [1, 4])
        self.assertEqual(first["stages"][0]["summary"]["refs"][1]["sha256"], self.index[CHILD].digest(1).hex())
        self.assertNotIn("stages", self.get(view=original["viewVersion"])["taskReview"]["tasks"][0])
        self.append(ROOT, 5, "New work", second=1)
        view = self.get(refresh=1)
        mapped = {(a["id"], e["seq"]): e["stageStart"] for a in view["agents"]
                  for e in a["events"] if "stageStart" in e}
        self.assertEqual(mapped, {(ROOT, 1): 1, (ROOT, 4): 4, (CHILD, 1): 1, (CHILD, 3): 4})

    def test_auto_review_can_keep_flat_tasks_and_preserves_existing_stages(self):
        parent = self.save().read_bytes()
        args = parser().parse_args(["--root", str(self.root), "semantic-review", ROOT, "--stages", "auto"])
        output = StringIO()
        with patch("contexts.auto_stages.select_tasks", return_value=[]) as choose, \
                patch("contexts.stage_review.ask_codex", side_effect=self.stage_answer) as ask, redirect_stdout(output):
            self.assertEqual(execute(args), 0)
            self.assertEqual(json.loads(output.getvalue())["flat"], [1, 2])
            self.assertFalse((self.path.parent / (ROOT + ".stages.json")).exists())
            ask.assert_not_called()
            choose.return_value = [1]
            self.assertEqual(execute(args), 0)
            before = (self.path.parent / (ROOT + ".stages.json")).read_bytes()
            self.assertEqual(execute(args), 0)
            self.assertEqual((self.path.parent / (ROOT + ".stages.json")).read_bytes(), before)
            ask.assert_called_once()
        self.assertEqual(self.path.read_bytes(), parent)
        first, other = self.get()["taskReview"]["tasks"]
        self.assertEqual(len(first["stages"]), 2)
        self.assertNotIn("stages", other)

    def test_auto_review_validates_all_selected_tasks_before_publishing(self):
        self.append(ROOT, 5, "Second task follow-up", second=10)
        self.review["tasks"][0]["requests"].append(5)
        self.model, self.index = self.viewer.review_inputs(ROOT, timeline=True)
        self.save()
        args = parser().parse_args(["--root", str(self.root), "semantic-review", ROOT, "--stages", "auto"])

        def answer(packets, codex, language):
            return dict(stages=[dict(firstRound=p["round"], title="Step",
                                     summary=dict(text="Finding", evidence=[p["messages"][0]["id"]]))
                                for p in packets])

        def fail_second(packets, codex, language):
            if any(m["text"] == "Other work" for m in packets[0]["messages"]):
                return dict(stages=[])
            return answer(packets, codex, language)

        with patch("contexts.auto_stages.select_tasks", return_value=[1, 2]), redirect_stdout(StringIO()):
            with patch("contexts.stage_review.ask_codex", side_effect=fail_second), self.assertRaises(ValueError):
                execute(args)
            self.assertIsNone(review_stamp(self.root, ROOT, stages=True))
            with patch("contexts.stage_review.ask_codex", side_effect=answer):
                self.assertEqual(execute(args), 0)
            self.assertEqual([len(t["stages"]) for t in self.get()["taskReview"]["tasks"]], [2, 2])

    def test_auto_review_can_repair_an_invalid_entry(self):
        self.save()
        args = parser().parse_args(["--root", str(self.root), "semantic-review", ROOT, "--stages", "auto"])
        with patch("contexts.auto_stages.select_tasks", return_value=[1]), \
                patch("contexts.stage_review.ask_codex", side_effect=self.stage_answer), redirect_stdout(StringIO()):
            self.assertEqual(execute(args), 0)
            path = self.path.parent / (ROOT + ".stages.json")
            doc = json.loads(path.read_bytes())
            doc["tasks"]["1"]["stages"][0]["summary"]["refs"][0]["sha256"] = "stale"
            path.write_text(json.dumps(doc))
            self.assertNotIn("stages", self.get()["taskReview"]["tasks"][0])
            self.assertEqual(execute(args), 0)
            self.assertEqual(len(self.get()["taskReview"]["tasks"][0]["stages"]), 2)

    def test_bad_stage_does_not_hide_task_or_partially_annotate_it(self):
        self.save()
        with patch("contexts.stage_review.ask_codex", side_effect=self.stage_answer):
            path = Path(generate_stages(self.root, None, ROOT, "codex", 1)["review"])
        doc = json.loads(path.read_bytes())
        for change in ("digest", "other stage", "boundary", "order", "fingerprint"):
            edited = deepcopy(doc)
            entry = edited["tasks"]["1"]
            a, b = entry["stages"]
            if change == "digest":
                b["summary"]["refs"][0]["sha256"] = "bad"
            elif change == "other stage":
                b["summary"]["refs"] = a["summary"]["refs"]
            elif change == "boundary":
                b["start"] = 3
            elif change == "order":
                b["start"] = a["start"]
            else:
                entry["fingerprint"] = "stale"
            path.write_text(json.dumps(edited))
            view = self.get(refresh=1)
            self.assertNotIn("stages", view["taskReview"]["tasks"][0])
            self.assertFalse(any("stageStart" in e for a in view["agents"] for e in a["events"]))

    def test_stages_skip_unreviewed_or_invalid_tasks_and_reject_stale_generation(self):
        def changed(*args):
            self.review["tasks"][1]["title"] = "Changed"
            self.save()
            return self.stage_answer(*args)

        with patch("contexts.stage_review.ask_codex", side_effect=changed) as ask:
            with self.assertRaisesRegex(ValueError, "--tasks"):
                generate_stages(self.root, None, ROOT, "codex", 1)
            self.save()
            for number in (0, 2, 3):
                with self.assertRaises(ValueError):
                    generate_stages(self.root, None, ROOT, "codex", number)
            ask.assert_not_called()
            with self.assertRaisesRegex(ValueError, "changed"):
                generate_stages(self.root, None, ROOT, "codex", 1)
            self.assertIsNone(review_stamp(self.root, ROOT, stages=True))

    def test_visible_on_latest_after_atomic_save_with_pinned_original_links(self):
        self.assertNotIn("taskReview", self.get())
        self.assertIsNone(review_stamp(self.root, ROOT))
        self.assertFalse(self.path.parent.exists())
        self.assertEqual(self.save(), self.path)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        model = self.get()
        review = model["taskReview"]
        self.assertEqual(review["generator"], "Codex")
        self.assertTrue(review["generatedAt"].endswith("Z"))
        self.assertEqual(review["coveredAt"], "2026-01-01T01:00:08.000Z")
        self.assertEqual(review["coverage"], {ROOT: 4, CHILD: 3})
        self.assertEqual((review["eventCount"], review["newEventCount"]), (6, 0))
        self.assertEqual([t["requests"] for t in review["tasks"]], [[1, 4], [3]])
        ref = review["tasks"][0]["workers"][0]["summary"]["refs"][0]
        self.assertEqual(ref, dict(session=CHILD, seq=1, sha256=self.index[CHILD].digest(1).hex()))
        params = dict(model["selection"], view=model["viewVersion"])
        event = json.loads(self.viewer.route("/api/evidence/" + CHILD + "/1", urlencode(params)))
        self.assertEqual(event["text"], "First reply")
        for other in (self.get(edition="snapshot"), self.get(source="hook"), self.viewer.review_inputs(ROOT)[0]):
            self.assertNotIn("taskReview", other)
            self.assertFalse(any("taskRequest" in e for a in other["agents"] for e in a["events"]))
        self.path.unlink()
        self.assertNotIn("taskReview", self.get())
        self.assertEqual(self.get(**params)["taskReview"], review)

    def test_many_worker_reports_keep_every_reference_without_lifting_the_overview_limit(self):
        for seq in range(4, 29):
            self.append(CHILD, seq, "Worker reply")
        self.model, self.index = self.viewer.review_inputs(ROOT, timeline=True)
        refs = [dict(session=CHILD, seq=n) for n in range(4, 29)]
        self.review["tasks"][0]["workers"][0]["summary"]["refs"] = refs
        self.save()
        saved = load_review(self.root, self.model, self.index)
        actual = saved["tasks"][1]["workers"][0]["summary"]["refs"]
        self.assertEqual([ref["seq"] for ref in actual], list(range(4, 29)))
        self.review["overview"]["refs"] = refs
        with self.assertRaisesRegex(ValueError, "24 references"):
            self.save()

    def test_later_turns_and_threads_survive_even_when_timestamp_is_earlier(self):
        limits = coverage(self.model)
        before = prefix_digest(self.model, self.index, limits)
        self.append(ROOT, 5, "New request", second=1)
        self.append(CHILD, 4, "More replies")
        self.threads[LATER] = dict(name="New", parent=ROOT)
        self.metadata()
        self.append(LATER, 1, "New worker")
        current, index = LibraryViewer(self.root, None).review_inputs(ROOT, timeline=True)
        self.assertEqual(before, prefix_digest(current, index, limits))
        # A frozen model can be saved against a more recent, verified journal index.
        save_review(self.root, self.model, index, self.review)
        view = self.get(refresh=1)
        review = view["taskReview"]
        mapped = {(a["id"], e["seq"]): e["taskRequest"] for a in view["agents"]
                  for e in a["events"] if "taskRequest" in e}
        self.assertEqual(mapped, {(ROOT, 1): 1, (ROOT, 3): 3, (ROOT, 4): 4,
                                  (CHILD, 1): 1, (CHILD, 2): 3, (CHILD, 3): 4})
        self.assertEqual(review["coverage"], limits)
        self.assertEqual((review["eventCount"], review["newEventCount"]), (6, 3))
        self.review["overview"] = claim(5)
        with self.assertRaises(ValueError):
            save_review(self.root, self.model, index, self.review)

    def test_uncited_edits_missing_records_and_ownership_changes_hide_the_review(self):
        self.save()
        raw = self.child.read_bytes()
        for changed in (raw.replace(b"Unused", b"Edited"), b"".join(raw.splitlines(keepends=True)[:-1])):
            self.child.write_bytes(changed)
            self.assertNotIn("taskReview", self.get(refresh=1))
        self.child.write_bytes(raw)
        self.assertIn("taskReview", self.get(refresh=1))
        for key in ("parent", "name"):
            model = deepcopy(self.model)
            model["agents"][1][key] = "different"
            self.assertIsNone(load_review(self.root, model, self.index))
        self.model["agents"].pop()
        self.assertIsNone(load_review(self.root, self.model, self.index))

    def test_missing_or_overlapping_groups_and_bad_citations_preserve_the_previous_review(self):
        original = self.save().read_bytes()
        task, other = self.review["tasks"]
        for requests in ([], [1], [True], [3, 3], [2, 3], [3, 4]):
            with self.subTest(requests=requests), self.assertRaises(ValueError):
                task["requests"] = requests
                self.save()
        task["requests"] = [3]
        worker, = task["workers"]
        other["workers"] = []
        for workers in ([], [worker, worker], [dict(worker=ROOT, summary=claim(1))],
                        [dict(worker=CHILD, summary=claim(3))]):
            with self.subTest(workers=workers), self.assertRaises(ValueError):
                task["workers"] = workers
                self.save()
        task["workers"] = [worker]
        for summary in (claim(2), claim(True), claim(1, LATER), claim(4, CHILD), dict(text="None", refs=[]),
                        dict(text="Duplicate", refs=claim(1)["refs"] * 2)):
            with self.subTest(summary=summary), self.assertRaises(ValueError):
                task["summary"] = summary
                self.save()
        self.assertEqual(self.path.read_bytes(), original)

    def test_malformed_and_unsafe_artifacts_fall_back_to_automatic_view(self):
        doc = json.loads(self.save().read_bytes())
        doc["overview"]["refs"][0]["sha256"] = "forged"
        for raw in (json.dumps(doc), "[]", "{", "[" * 2000, " " * (2 * 1024 * 1024 + 1)):
            self.path.write_text(raw)
            view = self.get(refresh=1)
            self.assertNotIn("taskReview", view)
            self.assertEqual(view["story"]["mode"], "automatic")
        other = self.root / "untouched"
        other.write_text("original")
        for link in (os.symlink, os.link):
            self.path.unlink()
            link(other, self.path)
            self.assertIsNone(review_stamp(self.root, ROOT))
            self.assertIsNone(load_review(self.root, self.model, self.index))
            with self.assertRaises((OSError, ValueError)):
                self.save()
            self.assertEqual(other.read_text(), "original")
