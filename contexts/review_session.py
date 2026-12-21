"""Run the cited task and selective stage reviews on one archived session."""

import fcntl

from . import auto_stages, incremental_review, semantic_store, stage_store, task_review, task_store
from .archive_text import for_archive
from .review_target import resolve_session
from .review_viewer import open_review, review_digest
from .viewer import LibraryViewer


def _snapshot(root, sid):
    if not task_store.review_stamp(root, sid):
        return None, None, None
    model, index = LibraryViewer(root, None).review_inputs(sid, timeline=True)
    review = task_store.load_review(root, model, index)
    if review:
        task_review.bind_task_events(model, review)
        stage_store.bind_stages(root, model, index, review)
    return model, index, review


def _load(root, sid):
    return _snapshot(root, sid)[2]


def _receipt(root, sid):
    # A valid task review alone cannot tell us whether Codex already chose
    # to leave some (or all) tasks flat. Never trust this hint without _load.
    try:
        with semantic_store._directory(root) as folder:
            value = semantic_store._read_json(folder, sid + ".workflow.json")
        if isinstance(value, dict) and value.get("version") == 1:
            return value
    except semantic_store._INVALID:
        pass
    return {}


def _stage_counts(review):
    return {n: len(t["stages"]) for n, t in enumerate(review["tasks"], 1) if t.get("stages")}


def review_action(root, sid, review, *, saved=None):
    """Describe the next normal workflow run without invoking Codex."""
    language = for_archive(root).review_language
    if not review:
        if saved is None:
            saved = bool(task_store.review_stamp(root, sid))
        state = "invalid" if saved else "unreviewed"
    else:
        receipt = _receipt(root, sid)
        if review.get("language", receipt.get("language", language)) != language:
            state = "language_changed"
        elif receipt.get("digest") != review_digest(review):
            state = "incomplete"
        else:
            state = "outdated" if review["newEventCount"] else "current"
    return dict(state=state, language=language)


def _record(root, sid, checked, language):
    with semantic_store._directory(root) as folder:
        fcntl.flock(folder, fcntl.LOCK_EX)
        semantic_store._write_json(folder, sid + ".workflow.json", dict(
            version=1, language=language, digest=review_digest(checked)))


def _complete(root, sid, review, codex, language, progress):
    report = auto_stages.generate(root, None, sid, codex, progress=progress)
    stamps = incremental_review.stamps(root, sid)
    model, index, checked = _snapshot(root, sid)
    expected = {**report["preserved"], **report["generated"]}
    if (not checked or review["generatedAt"] != checked["generatedAt"]
            or len(checked["tasks"]) != report["tasks"] or _stage_counts(checked) != expected):
        raise ValueError("The saved task or stage review changed during generation. Retry the review.")
    _record(root, sid, checked, language)
    return model, index, checked, stamps


def _counts(review):
    tasks = review["tasks"]
    stages = _stage_counts(review)
    citations = len(review["overview"]["refs"])
    for task in tasks:
        citations += len(task["summary"]["refs"])
        for item in task["workers"] + task.get("stages", []):
            citations += len(item["summary"]["refs"])
    return dict(tasks=len(tasks), requests=sum(len(t["requests"]) for t in tasks),
                subagents=len(review["coverage"]) - 1, staged_tasks=len(stages),
                stages=sum(stages.values()), flat_tasks=len(tasks) - len(stages), citations=citations,
                events=review["eventCount"], covered_at=review["coveredAt"], new_events=review["newEventCount"])


def review_session(root, selector, *, codex="codex", port=8765, open_browser=True,
                   open_only=False, refresh=False, progress=None):
    if not 0 <= port <= 65535:
        raise ValueError("Invalid viewer port")
    sid = resolve_session(root, selector)
    stamps = incremental_review.stamps(root, sid)
    model, index, review = (None, None, None) if refresh and not open_only else _snapshot(root, sid)
    details = {}
    if open_only:
        if not review:
            raise ValueError("No valid saved task review. Run without --open-only to generate one.")
        mode = "open-only"
    else:
        action = review_action(root, sid, review, saved=bool(stamps[0]) and not refresh)
        language = action["language"]
        mode = "reused"
        if action["state"] == "invalid":
            raise ValueError("Saved review no longer matches the archived history. Use --refresh for a full review.")
        if action["state"] in ("unreviewed", "language_changed"):
            # Review a single captured prefix even when live events keep arriving.
            if progress:
                progress("Generating the session, task and subagent summaries with Codex.")
            task_review.generate(root, None, sid, codex)
            review = _load(root, sid)
            if not review:
                raise ValueError("Could not verify the generated task review")
            mode = "generated"
        # A prior interruption may have left a task review without a completed
        # stage pass. Finish that baseline before marking any new work reviewed.
        appended = mode == "reused" and review["newEventCount"] > 0
        if mode == "generated" or action["state"] == "incomplete":
            if progress:
                progress(f"Verified {len(review['tasks'])} tasks. Checking which need stages.")
            model, index, review, stamps = _complete(root, sid, review, codex, language, progress)
            if mode == "reused":
                mode = "completed"
        if appended:
            digest, details["increment"] = incremental_review.generate(
                root, model, index, review, stamps, codex, language, progress)
            review = _load(root, sid)
            if not review or review_digest(review) != digest:
                raise ValueError("Could not verify the updated task and stage summaries")
            _record(root, sid, review, language)
            mode = "incremental"
    if progress:
        progress("Verifying the saved review in the local Viewer.")
    viewer = open_review(root, sid, review, port=port, open_browser=open_browser)
    return dict(session=sid, title=review["title"], mode=mode, **_counts(review), **details, **viewer)
