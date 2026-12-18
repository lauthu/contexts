"""Single-session reads use a frozen, publicly filtered journal and exact byte references."""

import json
import os
from pathlib import Path
import tempfile
import unittest

from contexts.viewer_detail import build_detail, describe_tree, event_excerpt, open_detail_journal, public_evidence_text


class ViewerDetailTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "records"
        self.root.mkdir()
        self.context, self.sid, self.physical = "work", "logical", "hook-session"
        self.path = self.root / self.context / "sessions" / self.physical / "events.jsonl"
        self.path.parent.mkdir(parents=True)

    def write(self, entries):
        rows = []
        with self.path.open("wb") as stream:
            for i, (kind, payload) in enumerate(entries, 1):
                r = {"seq": i, "kind": kind, "ts": f"2026-12-12T04:01:{i:02}.000Z",
                     "event_id": str(i), "payload": payload}
                rows.append(r)
                stream.write((json.dumps(r, ensure_ascii=False) + "\n").encode())
        return rows

    def build(self, source="custom"):
        return build_detail(self.root, self.context, self.sid, self.physical, source, title="Local session")

    def test_generated_status_and_manual_note_have_distinct_labels(self):
        status, note = self.write([
            ("note", {"source": "claude_informational", "text": "Client update"}),
            ("note", {"text": "Manual entry"}),
        ])
        self.assertEqual(event_excerpt(status), ("Claude Code status", "Client update"))
        self.assertEqual(event_excerpt(note), ("Manual note", "Manual entry"))

    def test_timeline_preserves_public_lines_and_limits_text_without_clipping_evidence(self):
        question = "Check this output\n\n  first line\n    next line"
        answer = "Start\n" + "public reply " * 90 + "End"
        rows = self.write([
            ("user.message", {"text": question}),
            ("note", {"text": "Review\nthis note"}),
            ("item.started", {"item": {"type": "commandExecution", "command": "git status --ignored PRIVATE"}}),
            ("command.delta", {"item_id": "hidden", "text": "STREAM_PRIVATE"}),
            ("item.completed", {"item": {"type": "commandExecution", "status": "failed",
                                        "aggregatedOutput": "OUTPUT_PRIVATE"}}),
            ("item.completed", {"item": {"type": "agentMessage", "phase": "commentary",
                                        "text": "Progress\nnext step"}}),
            ("item.completed", {"item": {"type": "agentMessage", "phase": "final_answer", "text": answer}}),
        ])
        model, _ = self.build()
        trace = model["agents"][0]["events"]
        self.assertEqual([event["seq"] for event in trace], list(range(1, 8)))
        self.assertEqual(trace[0]["message"], question)
        self.assertEqual(trace[1]["message"], "Review\nthis note")
        self.assertNotIn("truncated", trace[1])
        self.assertEqual(trace[2]["preview"], "git status")
        self.assertEqual(trace[4]["status"], "failed")
        for event in trace[2:5]:
            self.assertNotIn("message", event)
        self.assertNotIn("PRIVATE", json.dumps(model))
        self.assertEqual(trace[5]["phase"], "commentary")
        self.assertEqual(trace[6]["phase"], "final_answer")
        self.assertEqual(trace[6]["message"], answer[:1000])
        self.assertTrue(trace[6]["truncated"])
        self.assertEqual(public_evidence_text(rows[6]), answer)

    def test_only_adjacent_repeat_deliveries_of_the_same_full_reply_are_linked(self):
        def reply(item_id, suffix):
            return "item.completed", {"item": {"type": "agentMessage", "id": item_id,
                                                "text": "One line. " * 110 + suffix, "phase": "final_answer"}}

        self.write([reply("a", "tail"), reply("a", "tail"), reply("a", "changed"),
                    reply("b", "changed"), ("user.message", {"text": "Again"}), reply("b", "changed")])
        trace = self.build()[0]["agents"][0]["events"]
        self.assertEqual([e.get("repeatOf") for e in trace], [None, 1, None, None, None, None])

    def test_timeline_fragments_keep_spacing_and_redact_across_boundaries(self):
        self.write([
            ("assistant.delta", {"item_id": "answer_PRIVATE", "text": "A "}),
            ("assistant.delta", {"item_id": "answer_PRIVATE", "text": "line\n  next"}),
            ("item.completed", {"item": {"type": "agentMessage", "id": "answer_PRIVATE", "text": "A line\n  next"}}),
            ("assistant.delta", {"item_id": "second", "text": "access_to"}),
            ("assistant.delta", {"item_id": "second", "text": "ken=SECRET_PRIVATE"}),
        ])
        trace = self.build()[0]["agents"][0]["events"]
        self.assertEqual(trace[0]["message"] + trace[1]["message"], trace[2]["message"])
        self.assertEqual(len({event["itemId"] for event in trace[:3]}), 1)
        self.assertNotEqual(trace[0]["itemId"], trace[3]["itemId"])
        self.assertNotIn("_PRIVATE", json.dumps(trace))

    def test_timeline_summarizes_completed_commands_without_arguments_or_output(self):
        def command(cmd, code, kind="item.completed"):
            return kind, {"item": {"type": "commandExecution", "command": cmd, "exitCode": code,
                                   "status": "failed" if code else "completed", "stdout": "LOG_PRIVATE"}}

        self.write([
            command(["/bin/zsh", "-lc", 'q=/tmp/PRIVATE; cd "$q"; cat file; rg "expr; git" | head'], 1),
            command("cat > OUT_PRIVATE <<'PY'\nrg ARG_PRIVATE\nPY", 0),
            command(["/usr/bin/python3", "SCRIPT_PRIVATE", ";", "rm"], True),
            command("bash -lc 'set -e; pwd && tail FILE_PRIVATE'", "1"),
            command("custom-tool rg head", None),
            command("cat FILE_PRIVATE", 0, kind="item.started"),
            ("item.completed", {"item": {"type": "commandExecution", "command": "rm", "channel": "analysis"}}),
        ])
        model, _ = self.build()
        trace = model["agents"][0]["events"]
        self.assertEqual(len(trace), 6)
        self.assertEqual([e["commandLabel"] for e in trace if e.get("command")],
                         ["cat · rg · head", "cat", "python3", "pwd · tail", "Command"])
        self.assertEqual([e["exitCode"] for e in trace if "exitCode" in e], [1, 0])
        self.assertEqual(trace[0]["status"], "failed")
        self.assertNotIn("command", trace[-1])
        self.assertNotIn("PRIVATE", json.dumps(model))
        plain, _ = build_detail(self.root, self.context, self.sid, self.physical, "custom",
                                title="Local session", timeline=False)
        self.assertEqual(plain["story"], model["story"])
        self.assertTrue(all(set(e) == {"seq", "at", "kind"} for e in plain["agents"][0]["events"]))

    def test_undispatched_message_keeps_its_result_separate_from_deliveries(self):
        self.write([
            ("item.started", {"item": {"type": "rolloutToolCall", "id": "s", "name": "send_message",
                                        "arguments": {"target": "worker", "message": "BODY_PRIVATE"}}}),
            ("item.completed", {"item": {"type": "rolloutToolCall", "id": "s", "output": "aborted before dispatch"}}),
            ("item.started", {"item": {"type": "rolloutToolCall", "id": "u", "name": "send_message",
                                        "arguments": {"target": "worker", "message": "BODY_PRIVATE"}}}),
        ])
        model, _ = build_detail(self.root, self.context, self.sid, self.physical, "custom",
                                children=[(self.context, "child", "child", self.sid, "worker")])
        canceled, _, pending = model["agents"][0]["events"]
        self.assertEqual(canceled["unsentSeq"], 2)
        self.assertEqual(canceled["intendedPeerId"], "child")
        self.assertNotIn("peerId", canceled)
        self.assertNotIn("unsentSeq", pending)
        self.assertNotIn("intendedPeerId", pending)
        self.assertNotIn("BODY_PRIVATE", json.dumps(model))

    def test_transfer_links_are_thread_local_unambiguous_and_body_free(self):
        def start(call, name="spawn_agent", **args):
            return "item.started", {"item": {"type": "rolloutToolCall", "name": name, "id": call,
                                             "arguments": json.dumps(args)}}

        def activity(call, peer, **extra):
            return "item.completed", {"item": {"type": "subAgentActivity", "id": call,
                                               "agentThreadId": peer, **extra}}

        self.write([
            start("CALL_PRIVATE", task_name="job", message="Run the tests"),
            activity("CALL_PRIVATE", "worker"),
            activity("send", "worker"),
            start("send", "collaboration.send_message", message="BODY_PRIVATE"),
            start("follow", "followup_task"), activity("follow", "worker"),
            start("outside"), activity("outside", "UNKNOWN_PRIVATE"),
            start("duplicate"), activity("duplicate", "worker"), activity("duplicate", "other"),
            start("hidden"), activity("hidden", "worker", visibility="private"),
            start("other", "exec_command"), activity("other", "worker"),
            start("orphan", "send_message", message="MORE_PRIVATE"),
            start("reused"), start("reused"), activity("reused", "other"),
            start("mixed"), activity("mixed", "worker"), activity("mixed", "UNKNOWN_PRIVATE"),
        ])
        root_path = self.path
        self.path = self.root / self.context / "sessions" / "worker" / "events.jsonl"
        self.path.parent.mkdir()
        self.write([activity("orphan", "other")])
        children = [(self.context, name, name, self.sid, name) for name in ("worker", "other")]
        model, index = build_detail(self.root, self.context, self.sid, self.physical, "custom", children=children)
        trace = model["agents"][0]["events"]
        self.assertEqual([(e["seq"], e["peerId"]) for e in trace if "peerId" in e],
                         [(1, "worker"), (4, "worker"), (5, "worker")])
        self.assertEqual([(e["seq"], e["transfer"]) for e in trace if "transfer" in e],
                         [(4, "send"), (5, "assign"), (16, "send")])
        self.assertEqual((trace[0]["taskName"], trace[0]["taskText"]), ("job", "Run the tests"))
        self.assertNotIn("PRIVATE", json.dumps(model))
        # The tree projection must derive the same fields using only its visible offsets.
        for sid, path in ((self.sid, root_path), ("worker", self.path)):
            journal = self.root / ("codex-" + sid) / "sessions" / sid / "events.jsonl"
            journal.parent.mkdir(parents=True)
            journal.write_bytes(path.read_bytes())
        plain, _ = build_detail(self.root, self.context, self.sid, self.physical, "custom",
                                children=children, timeline=False)
        self.assertEqual(plain["story"], model["story"])
        describe_tree(self.root, plain, index)
        self.assertEqual(plain["agents"], model["agents"])

    def test_semantic_summary_and_frozen_index_without_native_db(self):
        records = self.write([
            ("session.started", {}), ("user.message", {"text": "Check the first experiment"}),
            ("turn.started", {}), ("item.started", {"item": {"type": "commandExecution", "command": "/bin/zsh -lc 'git diff -- archive'"}}),
            ("item.completed", {"item": {"type": "commandExecution", "status": "completed", "exitCode": 0}}),
            ("user.message", {"text": "Review the second input"}), ("item.completed", {"item": {"type": "agentMessage",
                              "phase": "final_answer", "text": "The second input passed review."}}),
            ("turn.completed", {"status": "completed"}), ("session.ended", {"status": "completed"})])
        with self.path.open("ab") as stream:
            stream.write(b'{"seq":10')
        model,index = self.build("codex-native")
        self.assertEqual((model["root"],model["eventCount"],len(model["agents"])),(self.sid,9,1))
        trace = model["agents"][0]["events"]
        self.assertEqual(trace[3]["preview"], "git diff")
        self.assertEqual(trace[3]["type"], "item.started")
        self.assertEqual(trace[3]["kind"], "tool")
        self.assertEqual(model["agents"][0]["bins"][0]["count"], 9)
        story = model["story"]
        self.assertEqual(story["mode"], "automatic")
        self.assertEqual(len(story["phases"]), 2)
        for p, expected in zip(story["phases"], ("Check the first experiment", "Review the second input")):
            self.assertIn(expected, json.dumps(p, ensure_ascii=False))
            self.assertEqual([a["session"] for a in p["agents"]], [self.sid])
        self.assertIn("The second input passed review", json.dumps(story["summary"], ensure_ascii=False))
        fd = open_detail_journal(self.root,self.context,self.physical)
        try:
            for seq,(offset,length) in index[self.sid].items():
                self.assertEqual(json.loads(os.pread(fd,length,offset)), records[seq-1])
        finally:
            os.close(fd)

    def test_hook_origin_streamed_reply_and_observed_interruption(self):
        records = self.write([
            ("user.message", {"origin": "submitted_prompt_unverified", "text": "Continue with method A"}),
            ("assistant.delta", {"item_id": "first", "text": "Previous fragment"}),
            ("assistant.delta", {"item_id": "answer", "text": "Partial "}),
            ("assistant.delta", {"item_id": "answer", "text": "reply"}),
            ("command.delta", {"item_id": "tool", "text": "public output"}),
            ("session.ended", {"status": "interrupted"})])
        model,_ = self.build("claude-hook")
        summary = model["story"]["summary"]
        content = json.dumps(summary, ensure_ascii=False)
        self.assertIn("Submitted input", content)
        self.assertIn("Partial reply", content)
        refs = {ref["seq"] for point in summary for ref in point["refs"]}
        self.assertTrue({3,4} <= refs)
        self.assertIn("interrupted", content)
        self.assertEqual(public_evidence_text(records[4]), "public output")
        self.assertEqual(event_excerpt(records[4])[1], "")

    def test_private_envelopes_and_embedded_metadata_never_enter_public_preview(self):
        rows = self.write([
            ("user.message", {"text": "<environment_context>ENV_PRIVATE"}),
            ("item.completed", {"item": {"type": "agentMessage", "phase":"analysis", "text": "REASON_PRIVATE"}}),
            ("session.error", {"visibility": "private", "message":"INTERNAL_PRIVATE"}),
            ("assistant.delta", {"channel": "analysis", "text": "DELTA_PRIVATE"}),
            ("item.completed", {"item":{"type":"mcpToolCall","tool":"lookup","arguments":{"api_key":"KEY_PRIVATE"},
                             "result":{"content":[{"type":"text","annotations":{"audience":["assistant"]},
                                                  "text":"MCP_PRIVATE"}]}}}),
            ("item.completed", {"item":{"type":"commandExecution","command":"cat ~/.codex/sessions/rollout-1.jsonl",
                                        "aggregatedOutput":"TRANSCRIPT_PRIVATE"}}),
            ("note", {"text":"Bear" + "er SUBMITTED_PRIVATE"}),
            ("context.loaded", {"text":"REFERENCE_PRIVATE"}),
            ("user.message", {"text": "Visible goal", "metadata":{"systemPrompt":"METADATA_PRIVATE"}})])
        model,index = self.build("custom")
        self.assertEqual(set(index[self.sid]),{5,6,7,8,9})
        for row in rows[:4]:
            with self.assertRaises(ValueError):
                event_excerpt(row)
            with self.assertRaises(ValueError):
                public_evidence_text(row)
        exposed = json.dumps(model,ensure_ascii=False) + "".join(public_evidence_text(row) for row in rows[4:])
        self.assertNotIn("_PRIVATE", exposed)
        self.assertIn("Visible goal", exposed)
        self.assertIn("lookup", exposed)

    def test_review_uses_only_public_delegation_text_and_ignores_placeholders(self):
        def spawn(args):
            return ("item.started", {"item": {"type": "rolloutToolCall", "name": "spawn_agent", "arguments": args}})
        self.write([
            ("user.message", {"text": "Analyze the records"}),
            spawn({"task_name": "review", "message": "Check the sort order"}),
            spawn({"task_name": "hidden", "message": "SECRET_FIELD", "channel": "analysis"}),
            spawn({"task_name": "reader", "message": "HISTORY_FIELD", "command": "cat ~/.codex/sessions/t"}),
            ("item.completed", {"item": {"type": "commandExecution", "name": "spawn_agent",
                                        "arguments": {"message": "UNDOCUMENTED_FIELD"}}}),
            ("item.completed", {"item": {"type": "agentMessage", "phase": "final_answer",
                                        "text": "Review complete.[binary data omitted]<oai-mem-citation>PRIVATE_CITATION"}}),
        ])
        model, _ = self.build()
        trace = model["agents"][0]["events"]
        self.assertEqual((trace[1]["taskName"], trace[1]["taskText"]), ("review", "Check the sort order"))
        self.assertTrue(all("taskText" not in row for row in trace[2:]))
        story = json.dumps(model["story"], ensure_ascii=False)
        self.assertIn("Check the sort order", story)
        self.assertIn("Review complete", story)
        for excluded in ("SECRET_FIELD", "HISTORY_FIELD", "UNDOCUMENTED_FIELD", "PRIVATE_CITATION", "[binary data omitted]"):
            self.assertNotIn(excluded, json.dumps(model))

    def test_timeline_describes_only_the_task_in_a_namespaced_spawn_call(self):
        args = {"task_name": "review", "message": "Check api_key=KEY_PRIVATE\n" + "another step " * 50,
                "other": "ARG_PRIVATE"}
        self.write([("item.started", {"item": {"type": "rolloutToolCall", "name": "functions.spawn_agent",
                                                "arguments": json.dumps(args)}})])
        model, _ = self.build()
        event = model["agents"][0]["events"][0]
        self.assertEqual(event["taskName"], "review")
        self.assertEqual(len(event["taskText"]), 220)
        self.assertTrue(event["taskText"].startswith("Check api_key=[redacted] another step"))
        self.assertNotIn("_PRIVATE", json.dumps(model))

    def test_legacy_tree_and_generic_evidence_share_filters_and_support_streams(self):
        from contexts.session_web import evidence_data, _open_journal
        sid = "00000000-0000-0000-0000-000000000012"
        root = self.base / "legacy"
        journal = root / ("codex-" + sid) / "sessions" / sid / "events.jsonl"
        journal.parent.mkdir(parents=True)
        records = self.write([
            ("session.bound", {"thread_id": "t", "metadata": {"api_key":"SKIP_PRIVATE"}}),
            ("request.declined", {"method":"approval"}), ("capture.gap", {"message":"unspecified"}),
            ("item.started", {"item":{"type":"rolloutToolCall","name":"exec",
                                     "arguments":"await tools.exec_command({cmd: someOption})"}}),
            ("item.details", {"item":{"type":"commandExecution","stdout":"first line\nsecond line"}}),
            ("command.delta", {"item_id":"c", "text":"partial command output"}),
            ("assistant.delta", {"item_id":"a", "text":"partial answer"}),
            ("unknown.hidden", {"text":"UNKNOWN_PRIVATE"}),
            ("user.message", {"role":"tool", "text":"WRONG_ROLE_PRIVATE"})])
        journal.write_bytes(self.path.read_bytes())
        model,index = build_detail(root, "codex-"+sid, sid, sid, "native")
        trace = model["agents"][0]["events"]
        self.assertEqual([r["seq"] for r in trace], list(range(1,8)))
        self.assertEqual(trace[3]["preview"], "exec · exec_command")
        with os.fdopen(_open_journal(root,sid),"rb") as f:
            def read(seq):
                return evidence_data(index[sid].read(f.fileno(), seq), sid, seq)["text"]

            for seq in index[sid]:
                text = read(seq)
                self.assertEqual(text,public_evidence_text(records[seq-1]))
                self.assertNotIn("_PRIVATE",text)
            self.assertIn("first line\nsecond line", read(5))
            start,n=index[sid][7]
            os.truncate(journal, start + n - 1)
            with self.assertRaisesRegex(ValueError,"incomplete evidence"):
                read(7)

    def test_native_fallback_identifies_potentially_inherited_archive_inputs(self):
        records = self.write([("session.started",{}),("session.started",{}),
                              ("user.message",{"text":"Previous goal"}),("turn.completed",{"status":"completed"})])
        with self.path.open("wb") as f:
            for record in records:
                record["source_id"]="native-import:byte:"+str(record["seq"])
                f.write((json.dumps(record)+"\n").encode())
        model,_=self.build("codex")
        self.assertIn("inherited",model["story"]["subtitle"])
        self.assertTrue(model["ownershipUncertain"])
        self.assertIn("Archived", json.dumps(model["story"]["summary"], ensure_ascii=False))

    def test_empty_missing_and_partial_journals_do_not_create_records(self):
        for exists in (False, True):
            if exists:self.path.write_bytes(b'{"seq":1')
            model,index = self.build()
            self.assertIsNone(model["start"])
            self.assertIsNone(model["end"])
            self.assertEqual((model["eventCount"],index), (0,{self.sid:{}}))
            self.assertEqual(model["story"]["summary"][0]["refs"], [])
            self.assertEqual(self.path.exists(), exists)
        model,_=build_detail(self.root, "missing-context", "session-a", "session-a", "native")
        self.assertEqual(model["eventCount"],0)
        self.assertFalse((self.root / "missing-context").exists())

    def test_tree_summary_respects_owned_selected_offsets(self):
        self.write([("user.message", {"text":"Excluded inherited content"}),
                    ("user.message", {"text":"Current goal"}),("turn.started", {}),
                    ("item.completed",{"item":{"type":"agentMessage","phase":"commentary","text":"Checking the results"}})])
        model,index=self.build()
        # Even an indexed row must be omitted if it is not on this agent's timeline.
        self.assertIn(1, index[self.sid])
        model["agents"][0]["events"].pop(0)
        native_path = self.root / ("codex-" + self.sid) / "sessions" / self.sid / "events.jsonl"
        native_path.parent.mkdir(parents=True)
        native_path.write_bytes(self.path.read_bytes())
        story = describe_tree(self.root, model, index, title="Child thread")
        content = json.dumps(story, ensure_ascii=False)
        self.assertNotIn("Excluded", content)
        self.assertIn("Current goal", content)
        self.assertIn("Checking the results", content)
        times = [e["at"] for e in model["agents"][0]["events"]]
        manual = {"mode": "curated", "summary": [{"heading": "Curated conclusion"}],
                  "phases": [{"title": "First curated phase", "start": times[0]},
                             {"title": "Second curated phase", "start": times[-1]}]}
        reviewed = describe_tree(self.root, model, index, curated=manual)
        self.assertEqual(reviewed["summary"], manual["summary"])
        self.assertEqual(reviewed["agentWorkMode"], "automatic")
        for before, after in zip(manual["phases"], reviewed["phases"]):
            self.assertEqual(before, {k: v for k, v in after.items() if k != "agents"})
        self.assertEqual(reviewed["phases"][1]["agents"][0]["refs"], [{"session": self.sid, "seq": 4}])

    def test_identifiers_and_links_cannot_escape_the_supplied_root(self):
        outside = self.base/"outside"
        outside.write_text("sensitive")
        for ids in (("../outside",self.sid,self.physical),(self.context,"../logical",self.physical),
                    (self.context,self.sid,"../outside")):
            with self.assertRaises(ValueError):
                build_detail(self.root,*ids,"custom")
        self.path.symlink_to(outside)
        with self.assertRaises(OSError):self.build()
        self.path.unlink()
        os.link(outside,self.path)
        with self.assertRaisesRegex(ValueError,"invalid evidence journal"):self.build()
        self.path.unlink()
        self.path.parent.rmdir()
        self.path.parent.symlink_to(self.base,target_is_directory=True)
        with self.assertRaises(OSError):self.build()


if __name__ == "__main__":
    unittest.main()
