"""Short-lived status for explicit reviews submitted by the local library Viewer."""

from collections import OrderedDict
from threading import Lock, Thread


def _failure(exc):
    # Never forward stderr, paths, archived content or model output to the page.
    reason = str(exc)
    if reason.startswith("Codex CLI not found"):
        return "Start the Viewer with the Codex CLI on PATH."
    if reason.startswith("Codex did not produce"):
        return "Codex returned no review. Check the CLI sign-in and connection."
    if reason.startswith("Codex timed out"):
        return "Codex timed out. Refresh to see any saved summaries."
    if "exceeds" in reason and "budget" in reason:
        return "The selected evidence exceeds the review size limit."
    if isinstance(exc, ValueError):
        return "Could not verify the review. Refresh to see any saved summaries."
    return "Review failed. Check the local archive and Codex CLI, then refresh."


class ReviewJobs:
    def __init__(self, root):
        self.root = root
        self.lock = Lock()
        self.jobs = OrderedDict()

    def status(self, sid):
        with self.lock:
            return self.jobs.get(sid, dict(status="idle", message=""))

    def start(self, sid, port):
        with self.lock:
            current = self.jobs.get(sid)
            if current and current["status"] == "running":
                return current
            job = dict(status="running", message="Checking the saved review and new events…")
            self.jobs[sid] = job
            Thread(target=self._run, args=(sid, port), daemon=True).start()
            return job

    def _run(self, sid, port):
        from .review_session import review_session

        def progress(message):
            with self.lock:
                self.jobs[sid] = dict(status="running", message=message)

        # Verification calls back into the same HTTP server. Hold no locks here.
        try:
            result = review_session(self.root, sid, port=port, open_browser=False, progress=progress)
            result.pop("title", None)
            job = dict(status="succeeded", message="Review complete.", result=result)
        except Exception as exc:
            job = dict(status="failed", message=_failure(exc))
        with self.lock:
            self.jobs[sid] = job
            self.jobs.move_to_end(sid)
            for key in list(self.jobs)[:-32]:
                if self.jobs[key]["status"] != "running":
                    del self.jobs[key]
