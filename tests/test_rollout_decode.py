import io
import json
import unittest
from collections import Counter
from unittest.mock import patch

from contexts.rollout_decode import iter_rollout, redact_text


STAMP = "2026-07-01T00:00:00.123Z"


def record(outer, **p):
    return (json.dumps({"timestamp": STAMP, "type": outer, "payload": p}) + "\n").encode()


def decode(raw, limit=None):
    stats = Counter()
    rows = list(iter_rollout(io.BytesIO(raw), len(raw) if limit is None else limit, stats))
    return rows, stats


def msg(outer, role, text, **extra):
    return record(outer, type="message", role=role, content=[{"type": "output_text", "text": text}], **extra)


def item(item_type, **extra):
    return record("event_msg", type="item_completed", item=dict(type=item_type, **extra))


class RolloutTests(unittest.TestCase):
    def test_redaction_preserves_surrounding_text_when_repeated(self):
        expected = "token [api_key=[redacted]]"
        for value in ("sample", "[redacted]", "[\u5df2\u9690\u85cf]"):
            self.assertEqual(redact_text(f"token [api_key={value}]"), expected)
        self.assertEqual(redact_text(expected), expected)

    def test_native_priority_preserves_distinct_commentary_and_exact_timestamps(self):
        raw = b"".join([
            record("session_meta", id="synthetic", base_instructions="private-rule"),
            record("event_msg", type="task_started", turn_id="T"),
            msg("response_item", "developer", "private-rule"),
            msg("response_item", "user", "# AGENTS.md instructions for /work\nprivate-rule"),
            msg("response_item", "user", "test me"),
            item("UserMessage", id="u", content=[{"type": "text", "text": "test me"}]),
            record("event_msg", type="user_message", message="test me"),
            msg("response_item", "assistant", "checking", phase="commentary"),
            msg("response_item", "assistant", "done", phase="final_answer"),
            item("AgentMessage", id="a", content=[{"type": "Text", "text": "done"}], phase="final_answer"),
            record("event_msg", type="task_complete", turn_id="T", last_agent_message="done"),
        ])
        rows, stats = decode(raw)
        self.assertEqual([r[2] for r in rows], [
            "session.started", "turn.started", "user.message", "item.completed", "item.completed", "turn.completed"])
        self.assertEqual(rows[2][3]["text"], "test me")
        self.assertEqual([r[3]["item"]["text"] for r in rows[3:5]], ["checking", "done"])
        self.assertTrue(all(r[1] == STAMP for r in rows))
        self.assertEqual(len(set(r[0] for r in rows)), len(rows))
        self.assertNotIn("private-rule", str(rows))
        self.assertGreaterEqual(stats["duplicate_wrappers"], 2)

    def test_older_call_result_and_task_complete_fallback(self):
        raw = (record("response_item", type="function_call", name="shell", call_id="c", arguments='{"cmd":"pwd"}')
               + record("response_item", type="function_call_output", call_id="c", output="a directory")
               + record("event_msg", type="task_complete", last_agent_message="done"))
        rows, _ = decode(raw)
        self.assertEqual([r[2] for r in rows], ["item.started", "item.completed", "item.completed", "turn.completed"])
        self.assertEqual(rows[1][3]["item"]["output"], "a directory")
        self.assertEqual(rows[2][3]["item"]["text"], "done")

    def test_preferences_do_not_copy_system_reasoning_archives_or_base64(self):
        protected = "hidden-record-value"
        blob = "A" * 1024
        raw = (record("compacted", replacement_history=[{"role": "system", "content": protected}])
               + record("response_item", type="reasoning", content=protected)
               + item("Reasoning", content=protected)
               + item("CommandExecution", id="c", command=["cat", "/x/.codex/sessions/rollout-a.jsonl"],
                      aggregated_output=protected)
               + item("McpToolCall", id="m", tool="search", result={"content": [
                   {"type": "text", "text": '{"type":"response_item","payload":"hidden-record-value"}'},
                   {"type": "image", "data": blob}], "_meta": protected})
               + item("FileChange", id="f", changes={"diff": "data:image/png;base64," + blob}))
        rows, stats = decode(raw)
        self.assertNotIn(protected, str(rows))
        self.assertNotIn(blob, str(rows))
        self.assertEqual(len(rows), 3)
        self.assertEqual(stats["private_records_skipped"], 3)
        self.assertGreater(stats["embedded_history_omitted"], 0)
        self.assertGreater(stats["binary_omitted"], 0)

    def test_raw_user_metadata_rejects_injected_content(self):
        blocks = [{"type":"input_text", "text": v} for v in ("env-only", "real question", "injected data")]
        raw = record("response_item", type="message", role="user", content=blocks,
                     internal_chat_message_metadata_passthrough={
                         "content_item_kinds":["environments.environment_context","user.text","user.text"],
                         "content_item_metadata":[None, {"provenance":{"type":"user"}}, {"provenance":{"type":"harness"}}]})
        rows, stats = decode(raw)
        self.assertEqual(rows[0][3]["text"], "real question")
        self.assertEqual(stats["injected_inputs_skipped"], 2)

    def test_byte_limit_partial_tail_unknown_and_bad_lines(self):
        first = record("event_msg", type="user_message", message="first")
        unknown = record("unrecognized", foo="not public")
        undated = b'{"type":"event_msg","payload":{"type":"user_message","message":"missing"}}\n'
        tail = record("event_msg", type="user_message", message="second")
        raw = first + unknown + b"not json\n" + undated + tail
        partial, stats = decode(raw, len(raw) - 3)
        full, _ = decode(raw)
        self.assertEqual(len(partial), 1)
        self.assertEqual(partial, full[:1])
        self.assertEqual(stats["complete_lines"], 4)
        self.assertEqual(stats["partial_tail"], 1)
        self.assertEqual(stats["unknown_types"], 1)
        self.assertEqual(stats["bad_lines"], 1)
        self.assertEqual(stats["missing_timestamp"], 1)

    def test_oversize_record_does_not_consume_next_line(self):
        raw = b"x" * 200 + b"\n" + record("event_msg", type="user_message", message="ok")
        with patch("contexts.rollout_decode._MAX_LINE", 150):
            rows, stats = decode(raw)
        self.assertEqual(rows[0][3]["text"], "ok")
        self.assertEqual(stats["oversized_lines"], 1)

    def test_growing_active_turn_is_append_only_for_messages_and_mixed_tools(self):
        entries = [
            record("event_msg", type="task_started", turn_id="T"),
            record("event_msg", type="agent_message", message="visible", phase="commentary"),
            item("AgentMessage", id="more-metadata", phase="commentary", content=[{"type":"Text","text":"visible"}]),
            record("response_item", type="function_call", name="shell", call_id="raw-A", arguments="pwd"),
            record("response_item", type="function_call_output", call_id="raw-A", output="workspace"),
            item("CommandExecution", id="raw-A", command=["pwd"], aggregated_output="workspace"),
            item("McpToolCall", id="native-B", server="sample", tool="list", result={"content":[]}),
            record("response_item", type="custom_tool_call", call_id="raw-C", name="edit", input="a patch"),
            record("response_item", type="custom_tool_call_output", call_id="raw-C", output="done"),
            record("event_msg", type="task_complete", turn_id="T", last_agent_message="final answer"),
            item("AgentMessage", id="final", phase="final_answer", content=[{"type":"Text","text":"final answer"}]),
            item("SubAgentActivity", id="sub", kind="started", agent_path="/worker", agent_thread_id="agent-1",
                 reasoning_effort="not-exported"),
        ]
        previous = []
        raw = b""
        for entry in entries:
            raw += entry
            rows, _ = decode(raw)
            self.assertEqual(rows[:len(previous)], previous)
            previous = rows
        items = [r[3]["item"] for r in previous if r[2] == "item.completed"]
        self.assertEqual([i.get("id") for i in items], [None, "raw-A", "native-B", "raw-C", None, "sub"])
        self.assertEqual([i["text"] for i in items if i["type"] == "agentMessage"], ["visible", "final answer"])
        self.assertEqual(items[-1]["agentThreadId"], "agent-1")
        self.assertNotIn("not-exported", str(rows))
        details = [r[3]["item"] for r in previous if r[2] == "item.details"]
        self.assertEqual(details, [{"id":"raw-A", "type":"commandExecution", "command":["pwd"]}])

    def test_repeated_id_preserves_new_status_output_and_distinct_agent_activity(self):
        raw = b"".join([
            item("McpToolCall", id="m", status="completed", result={"content": [{"type":"text", "text":"visible"}]}),
            item("McpToolCall", id="m", status="failed", result={"content": [
                {"type":"text", "text":"new visible"},
                {"type":"text", "annotations":{"audience":["assistant"]}, "text":"must-not-appear"}]}),
            item("SubAgentActivity", id="a", kind="started"), item("SubAgentActivity", id="a", kind="ended"),
        ])
        rows, stats = decode(raw)
        self.assertEqual([r[2] for r in rows], ["item.completed","item.details","item.completed","item.details"])
        self.assertEqual(rows[1][3]["item"]["status"], "failed")
        self.assertEqual(rows[3][3]["item"]["kind"], "ended")
        self.assertIn("new visible", str(rows))
        self.assertNotIn("must-not-appear", str(rows))
        self.assertEqual(stats["complementary_tool_records"], 2)


if __name__ == "__main__":
    unittest.main()
