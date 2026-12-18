"""Launch a local viewer against synthetic, cited task and stage reviews."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from contexts import review_viewer, stage_store, task_store
from contexts.task_review import bind_task_events
from contexts.viewer import LibraryViewer


SID = "00000000-0000-0000-0000-000000000001"


def claim(seq):
    return dict(text="Observed", refs=[dict(session=SID, seq=seq)])


class ReviewViewerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "first" / "archive"
        journal = self.root / ("codex-" + SID) / "sessions" / SID / "events.jsonl"
        journal.parent.mkdir(parents=True)
        with journal.open("w") as stream:
            for seq in (1, 2):
                row = dict(seq=seq, event_id=SID + str(seq), source_id="native-import:byte:" + str(seq),
                           ts=f"2026-01-01T01:00:0{seq}Z", kind="user.message", payload=dict(text="Question"))
                stream.write(json.dumps(row) + "\n")
        model, index = LibraryViewer(self.root, None).review_inputs(SID, timeline=True)
        task_store.save_review(self.root, model, index, dict(title="Summary", overview=claim(1), tasks=[
            dict(title="Task", requests=[1, 2], summary=claim(2), workers=[])]))
        self.review = task_store.load_review(self.root, model, index)
        bind_task_events(model, self.review)
        task = self.review["tasks"][0]
        stage_store.save_stages(self.root, SID, task, stage_store.task_rows(model, task), index, [
            dict(start=i, title="Step", summary=claim(i)) for i in (1, 2)])
        stage_store.bind_stages(self.root, model, index, self.review)

        start = review_viewer._start

        def launch(*args):
            child, port = start(*args)
            self.addCleanup(child.wait, timeout=5)
            self.addCleanup(child.terminate)
            return child, port

        launcher = patch.object(review_viewer, "_start", launch)
        launcher.start()
        self.addCleanup(launcher.stop)

    def test_start_reuse_and_verify_current_review(self):
        with patch("webbrowser.open", side_effect=OSError) as browser:
            previous = os.getcwd()
            try:
                os.chdir(self.root)
                result = review_viewer.open_review(self.root, SID, self.review, port=0)
            finally:
                os.chdir(previous)
            port = urlsplit(result["url"]).port
            link = f"http://127.0.0.1:{port}/?context=codex-{SID}&session={SID}&source=native&edition=latest#tasks"
            self.assertEqual(result, dict(url=link, started=True, opened=False))
            browser.assert_called_once_with(link, new=2)
            self.review["newEventCount"] = 10
            reused = review_viewer.open_review(self.root, SID, self.review, port=port, open_browser=False)
            self.assertEqual(reused, dict(url=link, started=False, opened=False))
            browser.assert_called_once()
            browser.side_effect = None
            browser.return_value = True
            self.assertTrue(review_viewer.open_review(self.root, SID, self.review, port=port)["opened"])
            self.review["tasks"][0]["stages"][0]["summary"]["text"] = "Stale"
            with self.assertRaisesRegex(RuntimeError, "verify"):
                review_viewer.open_review(self.root, SID, self.review, port=port)
            self.assertEqual(browser.call_count, 2)

    def test_different_archive_even_with_identical_content_and_name(self):
        first = review_viewer.open_review(self.root, SID, self.review, port=0, open_browser=False)
        other = self.root.parents[1] / "second" / "archive"
        shutil.copytree(self.root, other)
        second = review_viewer.open_review(other, SID, self.review, port=urlsplit(first["url"]).port, open_browser=False)
        self.assertTrue(second["started"])
        self.assertNotEqual(first["url"], second["url"])

    def test_collision_never_sends_a_session_id_or_follows_redirects(self):
        paths = []

        class Redirect(BaseHTTPRequestHandler):
            def do_GET(self):
                paths.append(self.path)
                self.send_response(302)
                self.send_header("Location", "/elsewhere")
                self.end_headers()

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
        self.addCleanup(server.server_close)
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        with patch.dict(os.environ, http_proxy=f"http://127.0.0.1:{server.server_port}", no_proxy=""):
            result = review_viewer.open_review(self.root, SID, self.review, port=server.server_port, open_browser=False)
        self.assertTrue(result["started"])
        self.assertNotEqual(urlsplit(result["url"]).port, server.server_port)
        self.assertEqual(paths, ["/api/review"])
