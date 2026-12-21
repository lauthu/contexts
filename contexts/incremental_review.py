"""Update only affected tasks and stages against a verified archive prefix."""

from . import incremental_stages, incremental_store, incremental_tasks, stage_store, task_review, task_store
from .archive_text import for_archive
from .review_viewer import review_digest
from .viewer import LibraryViewer


def stamps(root, sid):
    return task_store.review_stamp(root, sid), task_store.review_stamp(root, sid, stages=True)


def _membership(model):
    return {(a["id"], e["seq"]): e.get("taskRequest") for a in model["agents"] for e in a["events"]}


def _stage_updates(model, index, previous, checked, changed, touched, codex, language, progress):
    old = {t["requests"][0]: t for t in previous["tasks"]}
    updated, created, updates, tasks = [], [], [], []
    kept_stages = changed_stages = new_stages = 0
    for number, task in enumerate(checked["tasks"], 1):
        key = task["requests"][0]
        prior = old.get(key)
        stages = prior.get("stages", []) if prior else []
        before = {s["start"]: s for s in stages}
        if key in changed or (stages and touched.intersection(task["requests"])):
            rows = stage_store.task_rows(model, task)
            if key in changed:
                (updated if prior else created).append(number)
                if progress:
                    progress(f"Checking stages for task {number}.")
                stages = incremental_stages.update_stages(
                    model["root"], task, prior, rows, previous["coverage"], codex, language)
            if stages:
                stages, _ = stage_store._validated(stages, model["root"], rows, index)
            if stages or before:
                updates.append((task, rows, stages))
        tasks.append(dict(task, stages=stages) if stages else task)
        for stage in stages:
            if stage["start"] not in before:
                new_stages += 1
            elif before[stage["start"]] == stage:
                kept_stages += 1
            else:
                changed_stages += 1
    report = dict(added_events=previous["newEventCount"], updated_tasks=updated, created_tasks=created,
                  reused_tasks=len(old) - len(updated), updated_stages=changed_stages,
                  created_stages=new_stages, reused_stages=kept_stages)
    return updates, review_digest(dict(checked, tasks=tasks)), report


def generate(root, model, index, previous, expected_stamps, codex, language, progress):
    sid = model["root"]
    if stamps(root, sid) != expected_stamps:
        raise ValueError("The saved review changed during loading. Retry the review.")
    if progress:
        progress(f"Processing {previous['newEventCount']} new events since the last review.")
    before = _membership(model)
    task_review.include_report_endings(root, model, index, previous["coverage"])
    proposed, changed = incremental_tasks.revise(model, previous, codex, language)
    # Leave language absent for legacy reviews so unaffected stage fingerprints remain valid.
    document, checked = incremental_store.prepare(model, index, proposed, previous.get("language"))
    task_review.bind_task_events(model, checked)
    # A turn header can precede its user input across a coverage boundary.
    # Rebind both tasks if any already-covered rows moved during assignment.
    touched = set()
    for address, request in _membership(model).items():
        if request != before[address]:
            touched.update((request, before[address]))
    updates, digest, report = _stage_updates(
        model, index, previous, checked, changed, touched, codex, language, progress)
    current, live = LibraryViewer(root, None).review_inputs(sid)
    if (task_store.prefix_digest(current, live, document["coverage"]) != document["fingerprint"]
            or for_archive(root).review_language != language):
        raise ValueError("Review inputs changed during generation. Previous review unchanged.")
    incremental_store.publish(root, model, index, document, updates, expected_stamps)
    return digest, report
