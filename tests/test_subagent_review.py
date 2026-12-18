"""Exercise the opt-in worker review through a temporary native archive."""

from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from contexts.cli import execute, parser
from contexts.subagent_review import evidence_packets, resolve_review, select_turn
from contexts.viewer import LibraryViewer


ROOT = "00000000-0000-0000-0000-000000000051"
CHILD = "00000000-0000-0000-0000-000000000052"


def claim(text, *tokens):
    return {"text": text, "evidence": list(tokens)}


def response(*_args):
    return dict(goal=[claim("Investigate a regression", 1, 2)], approach=[claim("Check the run", 2)],
                issues=[], outcome=[claim("One check passed", 3)])


class WorkerReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.home = self.root / "home"
        self.viewer = LibraryViewer(self.root, self.home)
        threads = {ROOT: dict(name="main"), CHILD: dict(name="helper", parent=ROOT, turns=["a", "b"])}
        (self.root / ".codex-metadata.json").write_text(json.dumps(dict(version=1, threads=threads)))
        self.write(ROOT, [
            (1, "user.message", dict(text="UNRELATED_ROOT")),
            (2, "item.started", dict(item=dict(type="rolloutToolCall", name="spawn_agent", id="link",
                                               arguments=dict(task_name="helper", message="[binary data omitted]")))),
            (3, "item.completed", dict(item=dict(type="subAgentActivity", id="link", agentThreadId=CHILD))),
        ])
        command = "cat > subdir/README.md <<'NOTE'\nCheck a result api_key=API_PRIVATE\n" \
                  "```sh\nCOMMAND_PRIVATE\n```\nNOTE\necho TRAILING_PRIVATE"
        self.journal = self.write(CHILD, [
            (4, "turn.started", dict(turn_id="a")),
            (5, "item.completed", dict(item=dict(type="commandExecution", command=["/bin/sh", "-lc", command],
                                                 exitCode=0, aggregatedOutput="OUTPUT_PRIVATE"))),
            (6, "item.completed", dict(item=dict(type="agentMessage", phase="final_answer", text="One check passed"))),
            (7, "turn.completed", dict(turn_id="a", status="completed")),
            (8, "turn.started", dict(turn_id="b")),
            (9, "item.completed", dict(item=dict(type="agentMessage", phase="final_answer", text="NEXT_PRIVATE"))),
            (10, "turn.completed", dict(turn_id="b", status="completed")),
        ])
        self.args = ["--root", str(self.root), "semantic-review", ROOT, "--codex-home", str(self.home)]

    def write(self, sid, events):
        path = self.root / ("codex-" + sid) / "sessions" / sid / "events.jsonl"
        path.parent.mkdir(parents=True)
        with path.open("w") as f:
            for i, (sec, kind, payload) in enumerate(events, 1):
                row = dict(seq=i, ts=f"2026-01-01T00:00:{sec:02}Z", event_id=f"{sid}-{i}",
                           kind=kind, payload=payload, source_id=f"native-import:byte:{i}")
                f.write(json.dumps(row) + "\n")
        return path

    def test_opt_in_evidence_and_fresh_view_only(self):
        query = f"context=codex-{ROOT}&session={ROOT}&source=native&edition=latest"
        before = json.loads(self.viewer.route("/api/session", query))
        original = self.journal.read_bytes()
        model, index = self.viewer.review_inputs(ROOT, timeline=True)
        scope = select_turn(model, CHILD, 3)
        self.assertEqual(scope, select_turn(model, "helper", 1))
        self.assertEqual(scope["assignments"], [dict(session=ROOT, seq=2)])
        self.assertEqual((scope["startSeq"], scope["replySeq"], scope["endSeq"]), (1, 3, 4))
        packets, addresses = evidence_packets(self.root, model, index, scope)
        self.assertNotIn("README.md", json.dumps(packets))
        self.assertNotIn("Check a result", json.dumps(packets))
        self.assertTrue(packets[0]["textUnavailable"])
        self.assertEqual(addresses[3], dict(session=CHILD, seq=3))
        with patch("contexts.subagent_review.run_codex", side_effect=response) as call, redirect_stdout(StringIO()):
            execute(parser().parse_args(self.args + ["--subagent", "helper", "--turn", "3", "--include-readme"]))
        prompt, packets, schema, _ = call.call_args.args
        self.assertIn("English", prompt)
        self.assertEqual(set(schema["required"]), {"goal", "approach", "issues", "outcome"})
        text = json.dumps(packets)
        self.assertIn("Check a result api_key=[redacted]", text)
        self.assertIn("README.md", text)
        for hidden in (ROOT, CHILD, "UNRELATED_ROOT", "subdir", "PRIVATE", "binary data omitted"):
            self.assertNotIn(hidden, text)
        after = json.loads(self.viewer.route("/api/session", query))
        self.assertNotEqual(after["viewVersion"], before["viewVersion"])
        saved = after["subagentReviews"][0]
        self.assertEqual(saved["replySeq"], 3)
        ref = saved["outcome"][0]["refs"][0]
        self.assertEqual(ref["sha256"], index[CHILD].digest(3).hex())
        pinned = json.loads(self.viewer.route("/api/session", query + "&view="+before["viewVersion"]))
        self.assertNotIn("subagentReviews", pinned)
        self.assertEqual(self.journal.read_bytes(), original)


    def test_scope_and_unissued_citations_are_rejected(self):
        model, index = self.viewer.review_inputs(ROOT, timeline=True)
        with self.assertRaises(ValueError):
            select_turn(model, ROOT, 1)
        with self.assertRaises(ValueError):
            select_turn(model, CHILD, 42)
        turn = select_turn(model, CHILD, 3)
        _, addresses = evidence_packets(self.root, model, index, turn)
        for tokens in ([999], [True], [], ["2"]):
            invalid = response()
            invalid["goal"][0]["evidence"] = tokens
            with self.subTest(tokens=tokens), self.assertRaises(ValueError):
                resolve_review(invalid, addresses)
        model["agents"][-1]["events"].pop()
        with self.assertRaises(ValueError):
            select_turn(model, CHILD, 6)

    def test_only_this_turn_invalidates_an_in_flight_review(self):
        def run(*_args):
            self.journal.write_text(self.journal.read_text().replace("OUTPUT_PRIVATE", "CHANGED_PRIVATE"))
            return response()
        args = parser().parse_args(self.args + ["--subagent", CHILD, "--turn", "3"])
        with patch("contexts.subagent_review.run_codex", side_effect=run), self.assertRaisesRegex(ValueError, "changed"):
            execute(args)
        self.assertFalse((self.root / ".semantic").exists())

        def later(*_args):
            self.journal.write_text(self.journal.read_text().replace("NEXT_PRIVATE", "LATER_PRIVATE"))
            return response()
        with patch("contexts.subagent_review.run_codex", side_effect=later), redirect_stdout(StringIO()):
            execute(args)
        self.assertTrue((self.root / ".semantic" / (ROOT + ".subagents.json")).is_file())

    def test_incomplete_worker_options_never_trigger_a_session_review(self):
        with patch("contexts.semantic_review.ask_codex") as session, patch("contexts.subagent_review.run_codex") as child:
            for options in (["--subagent", CHILD], ["--turn", "1"], ["--include-readme"],
                            ["--subagent", CHILD, "--turn", "0"]):
                with self.subTest(options=options), self.assertRaises(ValueError):
                    execute(parser().parse_args(self.args + options))
            child.assert_not_called()
            session.assert_not_called()
