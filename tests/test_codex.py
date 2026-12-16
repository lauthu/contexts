import json
import os
from pathlib import Path
import signal
import sys
import tempfile
import unittest
from unittest import mock

from contexts import codex


# Fake an actual line-buffered app-server subprocess. Frames intentionally race
# startup replies and include prohibited control fields that must not hit disk.
SERVER = """
import json, os, signal, sys, time
def get():
    return json.loads(sys.stdin.readline())
def send(**msg):
    print(json.dumps(msg), flush=True)
def note(method, **params):
    send(method=method, params=dict(threadId='thread', turnId='turn', **params))
case = sys.argv[1]
request = get()
assert request['method'] == 'initialize'
if case == 'hang':
    time.sleep(30)
if case == 'malformed':
    print('DO_NOT_LOG', flush=True)
    sys.exit(0)
if case == 'rpc-failure':
    send(id=1, error={'code': -32001, 'message': 'DO_NOT_LOG'})
    sys.exit(0)
send(id=1, result={'accountId': 'DO_NOT_LOG'})
assert get()['method'] == 'initialized'
assert get()['method'] == 'thread/start'
send(id=2, result={'thread': {'id': 'thread', 'configuration': 'DO_NOT_LOG'}})
start = get()
inputs = start['params']['input']
assert start['method'] == 'turn/start' and inputs[-1]['text'] == 'User input'
if case == 'complete':
    assert len(inputs) == 2 and 'prior turn' in inputs[0]['text']
note('turn/started', turn={'id':'turn','status':'inProgress'})
send(id=3, result={'turn':{'id':'turn','status':'inProgress'}})
if case == 'sigterm':
    # Wait until the recorder has processed the turn ID before interrupting it.
    send(id=7, method='item/commandExecution/requestApproval', params={'threadId':'thread','turnId':'turn'})
    assert get()['result']['decision'] == 'decline'
    os.kill(os.getppid(), signal.SIGTERM)
    assert get()['method'] == 'turn/interrupt'
    with open('interrupted', 'w') as out:
        out.write('ok')
    sys.exit(0)
if case == 'eof':
    print('DO_NOT_LOG', file=sys.stderr)
    sys.exit(7)
if case == 'complete':
    note('item/completed', item={'type':'reasoning','id':'r','content':['DO_NOT_LOG']})
    note('item/started', item={'type':'hookPrompt','id':'h','fragments':['DO_NOT_LOG']})
    note('item/reasoning/textDelta', delta='DO_NOT_LOG', itemId='r')
    send(method='account/updated', params={'accountId':'DO_NOT_LOG'})
    send(method='item/agentMessage/delta',params={'threadId':'another','turnId':'turn','itemId':'m','delta':'DO_NOT_LOG'})
    send(method='item/agentMessage/delta',params={'threadId':'thread','turnId':'another','itemId':'m','delta':'DO_NOT_LOG'})
    note('item/completed', item={'type':'userMessage','id':'u','content':[{'text':'User input'}]})
    note('item/agentMessage/delta', itemId='m', delta='Ready ')
    note('item/agentMessage/delta', itemId='m', delta='✓')
    note('item/commandExecution/outputDelta', itemId='cmd', delta='Tool output')
    note('item/completed', item={'type':'commandExecution','id':'cmd','command':'printf foo','exitCode':0,'aggregatedOutput':'Tool output'})
    note('item/completed', item={'type':'mcpToolCall','id':'t','server':'test','tool':'exec',
        'arguments':{'code':'return tools.demo()'},'result':{'content':[{'type':'text','text':'nested tool payload','_meta':'DO_NOT_LOG'}],
        'structuredContent':{'result': 42,'api_key':'DO_NOT_LOG'},'_meta':'DO_NOT_LOG'},'appContext':{'secret':'DO_NOT_LOG'}})
    note('item/completed', item={'type':'agentMessage','id':'m','text':'Ready ✓','phase':'final_answer','memoryCitation':'DO_NOT_LOG'})
    send(id=5, method='item/commandExecution/requestApproval',params={'threadId':'thread','turnId':'turn','command':'DO_NOT_LOG'})
    assert get()['result']['decision'] == 'decline'
status={'complete':'completed','failed':'failed','unknown':'unknown','cancel':'interrupted'}[case]
note('turn/completed',turn={'id':'turn','status':status,'error':{'message':'DO_NOT_LOG','codexErrorInfo':'unauthorized'},
    'items':[{'id':'m','type':'agentMessage','text':'Ready ✓','memoryCitation':'DO_NOT_LOG'}]})
"""

class RecordingStore:
    def __init__(self):
        self.events = []

    def append(self, kind, payload, source_id=None):
        event = {"kind": kind, "payload": payload}
        self.events.append(event)
        return event


class CodexTests(unittest.TestCase):
    def run_case(self, case):
        with tempfile.TemporaryDirectory() as work:
            store = RecordingStore()

            def display(event):
                self.assertIs(store.events[-1], event)

            code = codex.run_codex(
                store, "User input", work, [sys.executable, "-u", "-c", SERVER, case],
                display, context_text="prior turn" if case == "complete" else None,
            )
            if case == "sigterm":
                self.assertEqual((Path(work) / "interrupted").read_text(), "ok")
            self.assertNotIn("DO_NOT_LOG", json.dumps(store.events))
            return code, store.events

    def test_protocol_stream_and_privacy(self):
        code, events = self.run_case("complete")
        self.assertEqual(code, 0)
        kinds = [e["kind"] for e in events]
        self.assertEqual(kinds[:5], ["session.started", "context.loaded", "user.message", "session.bound", "turn.started"])
        self.assertEqual(kinds.count("turn.started"), 1)
        self.assertEqual([e["payload"]["text"] for e in events if e["kind"] == "assistant.delta"], ["Ready ", "✓"])
        self.assertEqual([e["payload"]["text"] for e in events if e["kind"] == "command.delta"], ["Tool output"])
        items = [e["payload"]["item"] for e in events if e["kind"] == "item.completed"]
        self.assertEqual([i["id"] for i in items], ["cmd", "t", "m"])
        self.assertEqual(items[0]["aggregatedOutput"], "Tool output")
        self.assertEqual(items[1]["result"]["content"][0]["text"], "nested tool payload")
        self.assertEqual(items[1]["result"]["structuredContent"], {"result": 42})
        self.assertEqual(items[2]["text"], "Ready ✓")
        self.assertIn("request.declined", kinds)
        self.assertEqual(events[-1]["payload"], {"status": "completed"})

    def test_unsuccessful_terminal_states_and_pipe_failures(self):
        for case in ("failed", "unknown", "eof", "malformed", "rpc-failure"):
            with self.subTest(case=case):
                code, events = self.run_case(case)
                self.assertEqual(code, 1)
                self.assertEqual(events[-1], {"kind": "session.ended", "payload": {"status": "failed"}})
                self.assertIn("session.error", [event["kind"] for event in events])

    def test_interrupt(self):
        for case in ("cancel", "sigterm"):
            with self.subTest(case=case):
                code, events = self.run_case(case)
                self.assertEqual(code, 130)
                self.assertEqual(events[-1]["payload"], {"status": "interrupted"})

    def test_handshake_timeout_and_reaping(self):
        with mock.patch.object(codex, "HANDSHAKE_TIMEOUT", 0.2):
            code, events = self.run_case("hang")
        self.assertEqual(code, 1)
        self.assertIn("timed out", events[-2]["payload"]["message"])

    def test_failure_to_launch_keeps_prompt(self):
        with tempfile.TemporaryDirectory() as work:
            store = RecordingStore()
            result = codex.run_codex(store, "hello", work, [os.path.join(work, "missing")], lambda event: None)
        self.assertEqual(result, 1)
        self.assertEqual(store.events[1]["payload"], {"text": "hello"})
        self.assertEqual(store.events[-1]["payload"], {"status": "failed"})
