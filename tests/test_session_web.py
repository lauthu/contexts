import http.client
from hashlib import sha256
from http.server import ThreadingHTTPServer
import json
import tempfile
import threading
import unittest

from contexts.session_web import _story, evidence_data, make_handler
from contexts.viewer_detail import JournalIndex


SID = "00000000-0000-0000-0000-000000000001"
START = "2026-12-11T00:00:00Z"
END = "2026-12-11T01:30:00Z"


class SessionWebTests(unittest.TestCase):
    def setUp(self):
        self.model = {"root": SID, "start": START, "end": END, "agents": [], "eventCount": 1}
        self.file = tempfile.TemporaryFile()
        self.addCleanup(self.file.close)
        raw = json.dumps({"seq": 7, "event_id": "example", "ts": START, "kind": "user.message",
                          "payload": {"text": "proof"}}).encode() + b"\n"
        self.file.write(raw)
        self.file.flush()
        self.index = {SID: JournalIndex()}
        self.index[SID].add(7, 0, len(raw), sha256(raw).digest())
        self.ref = {"session": SID, "seq": 7}

    def test_story_rejects_missing_or_inherited_evidence(self):
        story = {"title": "Topic", "subtitle": "", "summary": [{"heading":"Conclusion", "text":"Description", "refs":[self.ref]}],
                 "phases":[{"title":"Start", "text":"Description", "start":"2026-12-11T00:02:00Z", "refs":[self.ref]}]}
        self.assertEqual(_story(self.model, self.index, story)["phases"][0]["start"], START)
        story["summary"][0]["refs"] = [{"session": SID, "seq": 2}]
        with self.assertRaisesRegex(ValueError, "evidence"):
            _story(self.model, self.index, story)

    def test_long_public_text_keeps_its_middle_on_expansion(self):
        text = "visible line\n" * 700 + "marker" + "more lines\n" * 700
        record = {"seq": 7, "event_id": "example", "ts": START, "kind": "user.message",
                  "payload": {"text": text}}
        self.assertEqual(evidence_data(record, SID, 7)["text"], text)

    def test_viewer_only_serves_this_snapshot_and_loopback_host(self):
        handler = make_handler(self.model, self.index, {SID: self.file.fileno()},
                               {"/": ("text/html", b"ok")})
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.addCleanup(server.server_close)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(server.shutdown)

        def request(path, headers=None, method="GET"):
            conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            try:
                conn.request(method, path, headers=headers or {})
                reply = conn.getresponse()
                return reply.status, reply.read()
            finally:
                conn.close()

        headers = {"Origin": f"http://127.0.0.1:{server.server_port}", "X-Contexts-Review": "confirm"}
        self.assertEqual(request("/api/review", headers, "POST")[0], 405)
        status, data = request(f"/api/evidence/{SID}/7")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data)["text"], "proof")
        self.assertEqual(request(f"/api/evidence/{SID}/8")[0], 404)
        self.assertEqual(request("/../records/")[0], 404)
        self.assertEqual(request("/", {"Host": "unrelated.invalid"})[0], 403)
        self.assertEqual(request("/api/session", {"Sec-Fetch-Site":"cross-site"})[0], 403)
        self.assertEqual(json.loads(request("/api/session")[1])["root"], SID)
        self.file.seek(0)
        changed = self.file.read().replace(b"proof", b"other")
        self.file.seek(0)
        self.file.write(changed)
        self.file.flush()
        self.assertEqual(request(f"/api/evidence/{SID}/7")[0], 409)
