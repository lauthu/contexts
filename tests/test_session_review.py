"""Automatic reviews refer to public events inside the selected phase and thread."""

from datetime import datetime, timedelta, timezone
import unittest

from contexts.session_review import automatic_story, phase_agents


def row(session, seq, sec, kind, event_type, text="", **fields):
    t = datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=sec)
    return {"session": session, "seq": seq, "at": t.isoformat().replace("+00:00", "Z"),
            "kind": kind, "type": event_type, "text": text, **fields}


def model(*ids, **kwargs):
    return dict(root="main", agents=[{"id": sid, "name": sid} for sid in ("main", *ids)], **kwargs)


class SessionReviewTests(unittest.TestCase):
    def verify_refs(self, story, rows):
        records = {(r["session"], r["seq"]): r for r in rows}
        phases = story["phases"]
        starts = [p["start"] for p in phases]
        self.assertEqual(len(starts), len(set(starts)))
        def time(text):
            return datetime.fromisoformat(text.replace("Z", "+00:00"))
        for section in story["summary"]:
            self.assertTrue(section["refs"])
            for ref in section["refs"]:
                self.assertIn((ref["session"], ref["seq"]), records)
        for index, phase in enumerate(phases):
            lo = time(phase["start"])
            hi = time(starts[index + 1]) if index + 1 < len(starts) else None
            for entry in [phase] + phase["agents"]:
                self.assertTrue(entry["text"])
                self.assertTrue(entry["refs"])
                for ref in entry["refs"]:
                    when = time(records[ref["session"], ref["seq"]]["at"])
                    self.assertGreaterEqual(when, lo)
                    if hi is not None:
                        self.assertLess(when, hi)
                    if "session" in entry:
                        self.assertEqual(ref["session"], entry["session"])

    def test_two_goals_with_named_workers_and_observed_outcomes(self):
        rows = [
            row("main", 1, 0, "lifecycle", "turn.started"),
            row("main", 2, 1, "user", "user.message", "Can I see a side-by-side diff online?"),
            row("main", 3, 2, "assistant", "item.completed", "I’ll check Split mode.", phase="commentary"),
            row("main", 4, 6, "assistant", "item.completed", "You can use Split mode in the web review.", phase="final_answer"),
            row("main", 5, 8, "user", "user.message", "Now add a remote for my fork."),
            row("main", 6, 15, "assistant", "item.completed", "Added a remote to the [project](/path/unneeded)\n\n```text\nfork https://example.com/chosen.git\n```", phase="final_answer"),
            row("main", 7, 16, "lifecycle", "turn.completed", status="completed"),
            row("editor", 8, 4, "assistant", "item.completed", "The editor extension also supports side-by-side diffs.", phase="final_answer"),
            row("git", 9, 11, "assistant", "item.completed", "Current configuration\n- `origin` upstream\n- Branch main", phase="final_answer")]
        story = automatic_story(model("editor", "git"), iter(rows), title="Diff views and repository setup")
        self.assertEqual(story["mode"], "automatic")
        self.assertEqual(story["title"], "Diff views and repository setup")
        self.assertEqual([p["title"] for p in story["phases"]],
                         ["You can use Split mode in the web review", "Now add a remote for my fork"])
        self.assertEqual([[a["session"] for a in p["agents"]] for p in story["phases"]],
                         [["main", "editor"], ["main", "git"]])
        summary = "\n".join(s["text"] for s in story["summary"])
        for word in ["side-by-side", "Split mode", "fork https://example.com/chosen.git", "origin upstream", "editor extension"]:
            self.assertIn(word, summary)
        self.assertNotIn("unneeded", summary)
        self.verify_refs(story, rows)

    def test_phase_titles_preserve_source_text_and_handle_full_width_punctuation(self):
        inputs = [
            ("Please check v2.1. Start here.", "The checks passed.", "check v2.1"),
            ("How do I check the branch", "Use git status. It shows changes.", "Use git status"),
            ("Is café valid\uff1f", "Yes\uff0cUnicode is supported\u3002More details.", "Unicode is supported"),
        ]
        for request, answer, title in inputs:
            with self.subTest(request=request):
                rows = [row("main", 1, 0, "user", "user.message", request),
                        row("main", 2, 1, "assistant", "item.completed", answer, phase="final_answer")]
                story = automatic_story(model(), rows)
                phase = story["phases"][0]
                self.assertEqual(phase["title"], title)
                self.assertEqual(phase["agents"][0]["name"], "Main agent")
                self.assertIn(request, phase["text"])
                self.assertIn(answer, phase["text"])
                self.verify_refs(story, rows)

    def test_long_single_goal_has_observed_milestones_without_assuming_tests_passed(self):
        rows = [
            row("main", 1, 0, "user", "user.message", "Adjust the selector and verify it."),
            row("main", 2, 3, "tool", "item.completed", "rg"),
            row("main", 3, 120, "tool", "item.started", "apply_patch"),
            row("child", 4, 190, "assistant", "item.completed", "We need to keep the boundary values.", phase="commentary"),
            row("main", 4, 400, "tool", "item.started", "pytest"),
            row("main", 5, 700, "assistant", "item.completed", "Tests are still running.", phase="commentary")]
        story = automatic_story(model("child"), rows)
        self.assertGreaterEqual(len(story["phases"]), 3)
        self.assertNotIn("Tests passed", str(story))
        self.assertIn("Tests are still running", str(story["summary"]))
        self.verify_refs(story, rows)

    def test_generated_update_labels_are_separate_from_the_phase_title(self):
        for when, label in [(60, "Progress update"), (1900, "Work resumed")]:
            with self.subTest(label=label):
                rows = [row("main", 1, 0, "user", "user.message", "Progress update · Check the drafts")]
                rows.extend(row("main", i, i, "tool", "item.completed", "git status") for i in range(2, 6))
                rows.extend([
                    row("main", 6, when, "assistant", "item.completed", "All drafts are ready.", phase="commentary"),
                    row("main", 7, when+210, "assistant", "item.completed", "Published.", phase="final_answer")])
                story = automatic_story(model(), rows)
                request, update = story["phases"]
                self.assertEqual(request["title"], "Progress update · Check the drafts")
                self.assertNotIn("titleLabel", request)
                self.assertEqual(update["titleLabel"], label)
                self.assertEqual(update["title"], "All drafts are ready.")
                self.assertEqual(update["start"], rows[5]["at"])
                self.verify_refs(story, rows)

    def test_reply_stays_with_its_work_even_after_a_long_wait(self):
        rows = [
            row("main", 1, 0, "user", "user.message", "Check the working tree"),
            row("main", 2, 1, "assistant", "item.completed", "I’ll check the branch.", phase="commentary"),
            row("main", 3, 2, "tool", "item.started", "git status"),
            row("main", 4, 3, "tool", "item.completed", "git status"),
            row("main", 5, 4, "tool", "item.completed", "git diff"),
            row("main", 6, 2100, "assistant", "item.completed", "The branch has uncommitted changes.", phase="final_answer"),
            row("main", 7, 2100, "lifecycle", "turn.completed")]
        story = automatic_story(model(), rows)
        self.assertEqual(len(story["phases"]), 1)
        self.assertIn("The branch has uncommitted changes", story["phases"][0]["text"])
        self.verify_refs(story, rows)

    def test_repeated_goal_after_a_finished_turn_has_its_own_pending_status(self):
        rows = [
            row("main", 1, 0, "user", "user.message", "Check the status again"),
            row("main", 2, 1, "assistant", "item.completed", "The last check passed.", phase="final_answer"),
            row("main", 3, 2, "lifecycle", "turn.completed"),
            row("main", 4, 5, "user", "user.message", "Check the status again"),
            row("main", 5, 6, "tool", "item.started", "pytest")]
        story = automatic_story(model(), rows)
        self.assertEqual(len(story["phases"]), 2)
        self.assertNotIn("The last check passed", str(story["phases"][-1]))
        self.assertIn("No assistant reply has been recorded", story["summary"][-1]["text"])
        self.assertEqual(story["summary"][-1]["refs"], [{"session":"main","seq":4}])
        self.verify_refs(story, rows)

    def test_subagent_without_input_uses_its_own_report_or_tool_for_the_title(self):
        rows = [row("main", 1, 0, "tool", "item.completed", "git status")]
        story = automatic_story(model(), rows)
        self.assertIn("git status", story["phases"][0]["title"])
        rows.append(row("main", 2, 22, "assistant", "item.completed", "The current branch is main.", phase="final_answer"))
        self.assertIn("The current branch is main", automatic_story(model(), rows)["phases"][0]["title"])
        inputs = [row("main", 1, 0, "user", "user.message", "Input history", origin="submitted_prompt_unverified")]
        index_story = automatic_story(model(source="claude-recall"), inputs)
        self.assertEqual(len(index_story["summary"]), 1)
        self.assertEqual(index_story["summary"][0]["heading"], "Submitted input")

    def test_hook_scopes_unknown_outcome_empty_and_unresolved_parent(self):
        self.assertEqual(automatic_story(model(), [])["phases"], [])
        rows = [row("main", 1, 1, "user", "user.message", "Check the branch", origin="submitted_prompt_unverified"),
                row("main", 2, 2, "tool", "item.started", "git status"),
                row("main", 3, 3, "lifecycle", "turn.completed", status="interrupted")]
        story = automatic_story(model(), rows)
        self.assertIn("Submitted input", story["summary"][0]["text"])
        self.assertIn("interrupted", story["summary"][-1]["text"])
        self.assertNotIn("Verification passed", str(story))
        self.verify_refs(story, rows)
        inherited = automatic_story(model(ownershipUncertain=True), rows)
        self.assertIn("inherited", inherited["subtitle"])
        self.assertEqual(inherited["phases"][0]["agents"][0]["name"], "Archived history")

    def test_reply_fragments_and_submillisecond_requests_do_not_create_empty_phases(self):
        rows = [row("main", 1, .0002, "user", "user.message", "First input"),
                row("main", 2, .0006, "user", "user.message", "Corrected input"),
                row("main", 3, 1, "assistant", "assistant.delta", "Part", itemId="reply"),
                row("main", 4, 2, "assistant", "assistant.delta", "ial reply", itemId="reply")]
        story = automatic_story(model(), rows)
        self.assertEqual(len(story["phases"]), 1)
        self.assertIn("Corrected input", str(story["summary"]))
        result = next(s for s in story["summary"] if s["heading"] == "Main agent results and progress")
        self.assertIn("Partial reply", result["text"])
        self.assertEqual([r["seq"] for r in result["refs"]], [3, 4])
        self.verify_refs(story, rows)

    def test_delta_whitespace_and_filtering_after_reassembly(self):
        rows = [
            row("main", 1, 0, "assistant", "assistant.delta", "The", itemId="A", spaceAfter=True),
            row("main", 2, 1, "assistant", "assistant.delta", "build", itemId="A"),
            row("main", 3, 2, "assistant", "assistant.delta", "", itemId="A", spaceAfter=True),
            row("main", 4, 3, "assistant", "assistant.delta", "passed", itemId="A")]
        reply = automatic_story(model(), rows)["summary"][0]
        self.assertEqual(reply["text"], "The build passed")
        self.assertEqual(len(reply["refs"]), 4)
        split_secret = [row("main", 1, 0, "assistant", "assistant.delta", "access_to", itemId="B"),
                        row("main", 2, 1, "assistant", "assistant.delta", "ken=EXAMPLE_SENTINEL", itemId="B")]
        review = automatic_story(model(), split_secret)
        self.assertNotIn("EXAMPLE_SENTINEL", str(review))
        self.assertIn("[redacted]", str(review))

    def test_curated_starts_keep_order_empty_intervals_and_microsecond_precision(self):
        rows = [row("main", 1, 0, "user", "user.message", "Check the chart"),
                row("worker", 1, 8.0001, "assistant", "item.completed", "First subagent report", phase="commentary"),
                row("worker", 2, 8.0009, "assistant", "item.completed", "Second subagent report", phase="final_answer"),
                row("main", 2, 10, "assistant", "item.completed", "Main agent report", phase="final_answer")]
        starts = [row("main", 0, sec, "lifecycle", "")["at"] for sec in [0, 4, 8.0001, 8.0007, 9, 11]]
        roles = phase_agents(model("worker"), iter(rows), starts)
        self.assertEqual([[a["session"] for a in stage] for stage in roles], [["main"], [], ["worker"], ["worker"], ["main"], []])
        self.assertEqual(roles[2][0]["refs"], [{"session": "worker", "seq": 1}])
        self.assertEqual(roles[3][0]["refs"], [{"session": "worker", "seq": 2}])

    def test_long_session_retains_every_participant_in_its_actual_phase(self):
        rows = []
        agents = [f"worker-{i}" for i in range(30)]
        for i, agent in enumerate(agents):
            rows.append(row("main", i + 1, 10 * i, "user", "user.message", f"Check group {i}"))
            rows.append(row(agent, 1, 10 * i + 2, "tool", "item.completed", "git diff"))
        story = automatic_story(model(*agents), rows)
        self.assertLessEqual(len(story["phases"]), 14)
        self.assertEqual(set(agents) | {"main"}, {a["session"] for p in story["phases"] for a in p["agents"]})
        self.verify_refs(story, rows)
