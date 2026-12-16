import tempfile
import unittest
from pathlib import Path

from contexts.store import SessionStore
from contexts.views import render, search


class ViewsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = SessionStore(self.temp.name, "project", "one")

    def test_full_history_and_rebuild(self):
        long_text = "é🌿" * 5000 + "\n</a>\n```"
        self.store.append("user.message", {"text": long_text})
        self.store.append("assistant.delta", {"item_id": "a", "text": "One small "})
        self.store.append("assistant.delta", {"item_id": "a", "text": "step 🚀"})
        finished = self.store.append("item.completed", {"item": {
            "type": "agentMessage", "id": "a", "phase": "final_answer", "text": "One small step 🚀."}})
        paths = render(self.store)
        history = paths["history"].read_text()
        self.assertTrue(history.startswith("# Session history\n"))
        self.assertIn("## 4 · Assistant message · Completed", history)
        self.assertIn("é🌿" * 5000, history)
        self.assertIn("    </a>", history)
        self.assertEqual(history.count("One small step 🚀"), 1)
        for i in range(1, 5):
            self.assertIn(f'id="event-{i}"', history)
        for view, title in (("handoff", "Handoff"), ("summary", "Session summary")):
            text = paths[view].read_text()
            self.assertTrue(text.startswith(f"# {title}\n"))
            self.assertIn("Covers 4 events through [Event 4](history.md#event-4)", text)
            self.assertIn(finished["event_id"], text)
            self.assertIn("One small step 🚀.", text)
        self.assertEqual(search(self.temp.name, "One small step 🚀")[0]["event_id"], finished["event_id"])
        self.assertEqual(history, render(self.store)["history"].read_text())

    def test_capture_gap_unknown_tool_outcome_and_context_load(self):
        self.store.append("context.loaded", {"text": "old secret handoff"})
        self.store.append("turn.started", {"turn_id": "1"})
        self.store.append("item.started", {"item": {
            "type": "commandExecution", "id": "cmd", "command": "sample-command"}})
        self.store.append("command.delta", {"item_id": "cmd", "text": "partial output"})
        self.store.append("session.error", {"message": "disconnected"})
        views = render(self.store)
        history = views["history"].read_text()
        summary = views["summary"].read_text()
        self.assertIn("old secret handoff", history)
        self.assertIn("partial output", history)
        self.assertNotIn("old secret handoff", summary)
        self.assertIn("No session end event", summary)
        self.assertIn("No completion event", summary)
        self.assertIn("commandExecution · cmd", summary)
        self.assertIn("disconnected", summary)
        self.assertIn("Turn 1", summary)

    def test_tool_results_and_revised_output_are_retained(self):
        self.store.append("command.delta", {"item_id": "c", "text": "early-diagnostic"})
        self.store.append("item.completed", {"item": {
            "type": "commandExecution", "id": "c", "aggregatedOutput": "final-only", "exitCode": 2}})
        self.store.append("item.completed", {"item": {
            "type": "mcpToolCall", "id": "m", "result": {"content": ["a retained tool result"]}}})
        views = render(self.store)
        history = views["history"].read_text()
        for marker in ("early-diagnostic", "final-only", "a retained tool result"):
            self.assertIn(marker, history)
        hits = search(self.temp.name, "RETAINED TOOL", context_id="project")
        self.assertEqual(len(hits), 1)
        self.assertEqual(Path(hits[0]["path"]), views["history"])
        self.assertIn('id="' + hits[0]["anchor"] + '"', history)
        self.assertFalse(search(self.temp.name, "RETAINED TOOL", context_id="other"))

    def test_unrendered_session_search_and_scope(self):
        self.store.append("note", {"text": "café"})
        self.assertEqual(len(search(self.temp.name, "CAFÉ")), 1)
        self.assertFalse((self.store.path / "history.md").exists())
        with self.assertRaises(ValueError):
            search(self.temp.name, " ")

    def test_hook_scope_source_and_resumed_status(self):
        self.store.append("session.ended", {"status": "end_observed"})
        self.store.append("session.resumed", {"trigger": "resume"})
        self.store.append("user.message", {"origin": "submitted_prompt_unverified", "text": "scheduled",
                                          "visibility": "hook_payload_only"})
        paths = render(self.store)
        for name in ("history", "summary", "handoff"):
            text = paths[name].read_text()
            self.assertIn("source unverified", text)
            self.assertIn("Hooks record only the fields the client sends.", text)
        self.assertIn("No session end event", paths["handoff"].read_text())

    def test_claude_turn_end_and_local_output_do_not_look_like_unfinished_work(self):
        local = {"type": "rolloutToolCall", "name": "/effort", "id": "claude-local:32"}
        self.store.append("item.started", {"item": local})
        self.store.append("item.details", {"item": dict(local, output="high"),
                                          "source_variant": "claude.local_command_stdout"})
        self.store.append("note", {"source": "claude_informational", "text": "Status update"})
        self.store.append("turn.completed", {"source": "claude_turn_duration"}, "native-import:byte:80")
        paths = render(self.store)
        history = paths["history"].read_text()
        self.assertIn("Local command output", history)
        self.assertIn("Claude Code status", history)
        for name in ("summary", "handoff"):
            text = paths[name].read_text()
            self.assertIn("Turn ended without a recorded outcome", text)
            self.assertIn("/effort", text)
            self.assertNotIn("started", text)
            self.assertNotIn("No completion event", text)
            self.assertNotIn("manual note", text.lower())
        self.store.append("user.message", {"text": "Another task"}, "native-import:byte:90")
        self.assertIn("Latest turn status in the imported snapshot (before the latest input)",
                      render(self.store)["handoff"].read_text())

    def test_ordinary_tool_details_keep_the_operation_pending(self):
        tool = {"type": "rolloutToolCall", "name": "read", "id": "cmd"}
        self.store.append("item.started", {"item": tool})
        self.store.append("item.details", {"item": dict(tool, output="partial")})
        handoff = render(self.store)["handoff"].read_text()
        self.assertIn("No completion event", handoff)
        self.assertIn("rolloutToolCall · cmd", handoff)
