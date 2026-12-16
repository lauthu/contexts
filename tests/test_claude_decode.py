from collections import Counter
from io import BytesIO
import json
import unittest

from contexts.claude_decode import decode_claude, recall_text


TS = "2026-09-05T08:16:48.123Z"


def message(role, content, **fields):
    return {"type": role, "timestamp": TS, "message": {"role": role, "content": content, **fields}}


def lines(*rows):
    return b"".join(json.dumps(row, ensure_ascii=False).encode() + b"\n" for row in rows)


def project(raw, limit=None):
    stats = Counter()
    events = list(decode_claude(BytesIO(raw), len(raw) if limit is None else limit, stats))
    return events, stats


class ClaudeDecodeTests(unittest.TestCase):
    def test_messages_calls_results_and_source_positions(self):
        user = message("user", "Check a synthetic input.")
        worker = message("assistant", [{"type": "thinking", "thinking": "OMIT_REASON", "signature": "OMIT_SIG"},
                                       {"type": "text", "text": "running a check"},
                                       {"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {"command": "pwd"}}],
                         stop_reason="tool_use")
        result = message("user", [{"type": "tool_result", "tool_use_id": "toolu_1", "is_error": False,
                                   "content": [{"type": "text", "text": "/demo"}, {"type": "image", "source": "OMIT_IMAGE"}]}])
        raw = lines(user, worker, result, message("assistant", "Done.", stop_reason="end_turn"))
        events, stats = project(raw)
        self.assertEqual([event[2] for event in events],
                         ["user.message", "item.completed", "item.started", "item.completed", "item.completed"])
        self.assertEqual(events[1][0], f"byte:{len(lines(user))}:1")
        self.assertEqual(events[2][0], f"byte:{len(lines(user))}:2")
        self.assertTrue(all(e[1] == TS for e in events))
        self.assertEqual(events[1][3]["item"]["phase"], "commentary")
        self.assertEqual(events[-1][3]["item"]["phase"], "final_answer")
        call, answer = events[2][3]["item"], events[3][3]["item"]
        self.assertEqual((call["id"], call["name"], call["arguments"]), ("toolu_1", "Bash", {"command": "pwd"}))
        self.assertEqual((call["id"], call["name"]), (answer["id"], answer["name"]))
        self.assertIn("/demo", answer["output"])
        self.assertNotIn("OMIT_", str(events))
        self.assertEqual(stats["complete_lines"], 4)

    def test_protected_results_auxiliary_injected_and_private_layers(self):
        private = [
            {"type": "progress", "timestamp": TS, "data": {"message": message("assistant", "OMIT_PROGRESS")}},
            {"type": "summary", "summary": "OMIT_SUMMARY"},
            dict(message("user", "OMIT_META"), isMeta=True),
            dict(message("user", "OMIT_COMPACT"), isCompactSummary=True),
            message("user", "<system-reminder>OMIT_INJECTED</system-reminder>actual input"),
            message("user", "<command-name>/compact</command-name>"),
            message("assistant", [{"type": "text", "visibility": "private", "text": "OMIT_HIDDEN"}]),
            message("assistant", [{"type": "tool_use", "id": "read", "name": "Read",
                                   "input": {"file_path": "/home/demo/.claude/projects/p/session.jsonl"}},
                                  {"type": "tool_use", "id": "secret", "name": "Read",
                                   "input": {"file_path": ".env"}}]),
            message("user", [{"type": "tool_result", "tool_use_id": key, "content": "OMIT_RESULT"}
                             for key in ("secret", "read", "absent")]),
            {"type": "new-host-type", "value": "OMIT_UNKNOWN"},
        ]
        events, stats = project(lines(*private))
        self.assertIn("actual input", str(events))
        self.assertNotIn("OMIT_", str(events))
        self.assertTrue(stats["auxiliary_skipped"])
        self.assertEqual(stats["unknown_types"], 1)
        self.assertEqual(stats["protected_tool_results"], 2)
        self.assertEqual(stats["unpaired_tool_results"], 1)

    def test_tool_payloads_hidden_fields_nested_history_and_auth_not_persisted(self):
        rows = [message("assistant", [{"type": "tool_use", "id": "call", "name": "Sample", "input": {
            "text": "keep this", "some_token": "OMIT_TOKEN", "AWS_SECRET_ACCESS_KEY": "OMIT_AWS",
            "description": "password='OMIT WITH SPACES' https://foo:OMIT_URL@local.test/",
            "contents": [{"type": "thinking", "thinking": "OMIT_REASON"}]}}]),
                message("user", [{"type": "tool_result", "tool_use_id": "call",
                                   "content": [{"type":"text","text":'{"thinking":"OMIT_NESTED"}'},
                                               {"type":"text","text":"Authorization: Bearer OMIT_AUTH"},
                                               {"type":"text","text":"keep output"}]}])]
        events, stats = project(lines(*rows))
        self.assertNotIn("OMIT", str(events))
        self.assertIn("keep this", str(events))
        self.assertIn("keep output", str(events))
        self.assertGreaterEqual(stats["credentials_redacted"], 3)

    def test_persisted_results_must_belong_to_source_session_and_visible_call(self):
        sid = "12340000-0000-4000-a000-000000000789"
        def ref(parent, name):
            return f"<persisted-output>\nOutput too large (43KB). Full output saved to: /home/archive/{parent}/tool-results/{name}\n\nPreview: short\n</persisted-output>"
        rows = [message("assistant", [{"type":"tool_use","id":ident,"name":"Read","input":{"file_path":file}}
                                      for ident,file in (("safe","example.md"),("hidden",".env"))])]
        for ident, parent, name in (("safe", sid,"safe.txt"),("safe", "another","private.txt"),
                                    ("safe", "../"+sid,"traversal.txt"),("hidden",sid,"secret.txt")):
            rows.append(dict(message("user", [{"type":"tool_result", "tool_use_id":ident,
                                               "content": ref(parent,name)}]), sessionId=sid))
        calls = []
        def artifact(call, filename):
            calls.append((call,filename))
            return "complete visible results\nAuthorization: Bearer OMIT_SECRET"
        raw, stats = lines(*rows), Counter()
        events = list(decode_claude(BytesIO(raw), len(raw), stats, tool_output=artifact))
        self.assertEqual(calls,[("safe","safe.txt")])
        self.assertIn("complete visible results",str(events))
        self.assertNotIn("OMIT_SECRET",str(events))
        self.assertEqual([stats[k] for k in ("persisted_results","persisted_resolved","persisted_unresolved","persisted_filtered")],
                         [4,1,2,1])

    def test_recall_only_projects_visible_input(self):
        stats=Counter()
        self.assertEqual(recall_text("<local-command-caveat>injected</local-command-caveat>",stats),"")
        self.assertEqual(recall_text("<system-reminder>internal</system-reminder>hello",stats),"hello")
        self.assertNotIn("SECRET",recall_text("some text token=SECRET",stats))

    def test_user_and_system_command_envelopes_match_only_by_parent_uuid(self):
        def cmd(name, args=""):
            return f"<command-name>/{name}</command-name>\n<command-message>{name}</command-message>\n<command-args>{args}</command-args>"
        def system(subtype, content="", **extra):
            return dict(type="system", subtype=subtype, timestamp=TS, isMeta=False, content=content, **extra)
        def stdout(text):
            return "<local-command-stdout>" + text + "</local-command-stdout>"
        rows = [
            dict(message("user",cmd("effort","high")), uuid="a"),
            dict(message("user",cmd("login","OMIT_ARGS")), uuid="b"),
            dict(message("user",stdout("effort is high")), parentUuid="a"),
            dict(message("user",stdout("OMIT_AUTH")), parentUuid="b"),
            system("local_command", cmd("model","sonnet"), uuid="c"),
            system("local_command", stdout("Model: sonnet; token=OMIT_KEY"), parentUuid="c"),
            system("local_command", stdout("OMIT_UNPAIRED"), parentUuid="missing"),
            system("local_command", cmd("resume", "OMIT_ID"), uuid="d"),
            system("local_command", stdout("OMIT_HISTORY"), parentUuid="d"),
            message("user", "<task-notification>" + cmd("login") + "</task-notification>"),
            message("user", "<system-reminder>" + cmd("effort") + "</system-reminder>"),
            dict(message("user",cmd("compact")), isMeta=True),
            system("informational", "OMIT_INTERNAL"),
            system("model_refusal_no_fallback", request="OMIT_INTERNAL"),
        ]
        records,stats=project(lines(*rows))
        self.assertNotIn("OMIT",str(records))
        self.assertNotIn("user.message",[r[2] for r in records])
        self.assertNotIn("item.completed",[r[2] for r in records])
        self.assertEqual([r[3]["item"]["name"] for r in records if r[2]=="item.started"], ["/effort","/login","/model","/resume"])
        actions=[r[3]["item"] for r in records if r[2]=="item.details"]
        self.assertEqual(actions[0]["id"], records[0][3]["item"]["id"])
        self.assertEqual(actions[0]["output"],"effort is high")
        self.assertEqual(actions[2]["output"],"Model: sonnet; token=[redacted]")
        self.assertNotIn("output",actions[1])
        self.assertNotIn("id",actions[3])
        self.assertEqual(sum(r[2]=="note" for r in records),2)
        self.assertEqual([stats[k] for k in ("local_command_starts","local_command_outputs","local_stdout_content_omitted")],[4,5,3])
        self.assertEqual(len({r[0] for r in records}),len(records))

    def test_partial_line_replay_never_changes_previous_event(self):
        head = lines(message("user", "alpha"))
        tail = lines(message("assistant", "omega"))
        events, stats = project(head + tail, len(head) + len(tail) - 1)
        self.assertEqual(events, project(head)[0])
        self.assertEqual(stats["partial_tail_bytes"], len(tail) - 1)
        full, _ = project(head + tail)
        self.assertEqual(full[:len(events)], events)
        self.assertEqual(project(head + tail)[0], full)
        for bad in (b"{}oops\n", b"[]\n"):
            with self.assertRaisesRegex(ValueError, f"at byte {len(head)}$"):
                project(head + bad)
        with self.assertRaisesRegex(ValueError, "timestamp at byte 0"):
            project(lines(dict(message("user", "bad timestamp"), timestamp="2020-01-01")))


if __name__ == "__main__":
    unittest.main()
