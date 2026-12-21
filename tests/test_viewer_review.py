"""Manual review requests against a real loopback Viewer and a synthetic archive."""

from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
from threading import Event, Thread
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from contexts import review_session, task_store
from contexts.archive_text import ArchiveText
from contexts.session_web import http_handler, read_assets
from contexts.viewer import LibraryViewer


SID = "00000000-0000-0000-0000-000000000001"
CHILD = "00000000-0000-0000-0000-000000000002"
SELECT = dict(context="codex-" + SID, session=SID, source="native", edition="latest")
QUERY = "?" + urlencode(SELECT)


class ViewerReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.journal = self.append(SID)
        self.append(SID, hook=True)
        mock = patch("contexts.review_session.review_session")
        self.run_review = mock.start()
        self.addCleanup(mock.stop)
        self.viewer = LibraryViewer(self.root, None)
        handler = http_handler(read_assets(), self.viewer.route, self.viewer.start_review)
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.addCleanup(server.server_close)
        Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(server.shutdown)
        self.port = server.server_port
        self.headers = {"Origin": f"http://127.0.0.1:{self.port}", "X-Contexts-Review": "confirm"}

    def append(self, sid, seq=1, *, hook=False):
        recording = "hook-" + sid if hook else sid
        journal = self.root / ("codex-" + sid) / "sessions" / recording / "events.jsonl"
        journal.parent.mkdir(parents=True, exist_ok=True)
        row = dict(seq=seq, event_id=recording + str(seq), ts=f"2026-01-01T01:00:{seq:02}Z",
                   kind="user.message", payload=dict(text="Question"))
        with journal.open("a") as stream:
            stream.write(json.dumps(row) + "\n")
        return journal

    def request(self, method, path, headers=None, body=None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            response = conn.getresponse()
            return response.status, response.read()
        finally:
            conn.close()

    def get(self, path):
        status, body = self.request("GET", path)
        self.assertEqual(status, 200, body)
        return json.loads(body)

    def start(self):
        status, body = self.request("POST", "/api/review" + QUERY, self.headers)
        self.assertEqual(status, 202, body)
        return json.loads(body)

    def finished(self):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            job = self.get("/api/review/status" + QUERY)
            if job["status"] != "running":
                return job
            time.sleep(0.01)
        self.fail("Review did not finish")

    def test_status_reflects_saved_workflow_and_coverage_without_generation(self):
        def state():
            action = self.get("/api/session" + QUERY + "&refresh=1")["reviewAction"]
            self.assertEqual(action["language"], "English")
            return action["state"]

        self.assertEqual(state(), "unreviewed")
        self.assertEqual(self.get("/api/review/status" + QUERY)["status"], "idle")
        self.assertIn("archive", self.get("/api/review"))
        self.assertIsNone(self.get("/api/review" + QUERY)["review"])
        self.assertEqual(self.request("HEAD", "/api/review" + QUERY), (200, b""))
        model, index = self.viewer.review_inputs(SID, timeline=True)
        claim = dict(text="Observed", refs=[dict(session=SID, seq=1)])
        task = dict(title="Task", requests=[1], summary=claim, workers=[])
        task_store.save_review(self.root, model, index, dict(title="Review", overview=claim, tasks=[task]))
        self.assertEqual(state(), "incomplete")
        review_session._record(self.root, SID, task_store.load_review(self.root, model, index), "English")
        self.assertEqual(state(), "current")
        profile = ArchiveText({"review_language": "zh-CN"})
        with patch("contexts.review_session.for_archive", return_value=profile):
            action = self.get("/api/session" + QUERY + "&refresh=1")["reviewAction"]
            self.assertEqual(action["state"], "language_changed")
            self.assertEqual(action["language"], "Simplified Chinese")
        self.append(SID, 2)
        self.assertEqual(state(), "outdated")
        self.journal.write_text(self.journal.read_text().replace("Question", "Rewritten"))
        self.assertEqual(state(), "invalid")
        self.run_review.assert_not_called()

    def test_post_rejects_missing_confirmation_wrong_origin_and_request_body(self):
        path = "/api/review" + QUERY
        for headers in ({}, {"Origin": self.headers["Origin"]}, {"X-Contexts-Review": "confirm"},
                        {**self.headers, "X-Contexts-Review": "false"},
                        {**self.headers, "Origin": f"http://localhost:{self.port}"},
                        {**self.headers, "Host": "example.invalid", "Origin": "http://example.invalid"},
                        {**self.headers, "Sec-Fetch-Site": "cross-site"}):
            with self.subTest(headers=headers):
                status, _ = self.request("POST", path, headers)
                self.assertIn(status, range(400, 500))
        status, _ = self.request("POST", path, self.headers, b"{}")
        self.assertIn(status, range(400, 500))
        self.run_review.assert_not_called()

    def test_only_an_explicit_native_latest_main_thread_can_start_a_review(self):
        self.append(CHILD)
        threads = {SID: dict(title="Main"), CHILD: dict(parent=SID, title="Worker")}
        (self.root / ".codex-metadata.json").write_text(json.dumps(dict(version=1, threads=threads)))
        hook = QUERY.replace("native", "hook")
        child = QUERY.replace(SID, CHILD)
        for query in (hook, child):
            self.assertNotIn("reviewAction", self.get("/api/session" + query))
        for query in ("", "?session=" + SID, hook, child, QUERY.replace("latest", "snapshot"),
                      QUERY.replace("codex-" + SID, "codex-" + CHILD), QUERY + "&session=" + SID,
                      QUERY + "&refresh=1", QUERY + "&codex=other"):
            with self.subTest(query=query):
                status, _ = self.request("POST", "/api/review" + query, self.headers)
                self.assertIn(status, range(400, 500))
        self.run_review.assert_not_called()

    def test_in_flight_job_reports_progress_and_deduplicates_a_second_tab(self):
        ready, release = Event(), Event()
        self.addCleanup(release.set)

        def generate(root, selector, *, progress, **kwargs):
            progress("Checking stages.")
            ready.set()
            if not release.wait(5):
                raise TimeoutError()
            return dict(session=selector, title="PRIVATE_TITLE", mode="generated", tasks=1, stages=0, staged_tasks=0,
                        subagents=0, events=1, citations=2, new_events=0, opened=False)

        self.run_review.side_effect = generate
        self.assertEqual(self.start()["status"], "running")
        self.assertTrue(ready.wait(5))
        self.assertEqual(self.start()["status"], "running")
        running = self.get("/api/review/status" + QUERY)
        self.assertEqual((running["status"], running["message"]), ("running", "Checking stages."))
        release.set()
        done = self.finished()
        self.assertEqual(done["status"], "succeeded", done)
        self.assertEqual(done["result"]["tasks"], 1)
        self.assertNotIn("PRIVATE_TITLE", json.dumps(done))
        self.run_review.assert_called_once()
        self.assertEqual(self.run_review.call_args.args, (self.root, SID))
        self.assertEqual(self.run_review.call_args.kwargs["port"], self.port)
        self.assertFalse(self.run_review.call_args.kwargs["open_browser"])

    def test_failed_job_is_reported_without_retrying_or_disclosing_private_details(self):
        self.run_review.side_effect = OSError("PRIVATE_DETAIL")
        self.start()
        failed = self.finished()
        self.assertEqual(failed["status"], "failed")
        self.assertTrue(failed["message"])
        self.assertNotIn("PRIVATE_DETAIL", json.dumps(failed))
        self.run_review.assert_called_once()
