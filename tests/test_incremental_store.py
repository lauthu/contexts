"""Incremental publication keeps prior tasks and stages available on failure."""

from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from contexts import incremental_store, semantic_store, stage_store, task_review, task_store
from contexts.store import _encode
from contexts.viewer_detail import JournalIndex


SID = "00000000-0000-0000-0000-000000000001"


def claim(seq):
    return dict(text="Finding", refs=[dict(session=SID, seq=seq)])


class IncrementalStoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.events = []
        self.index = {SID: JournalIndex()}
        self.model = dict(root=SID, selection=semantic_store._selection(SID),
                          agents=[dict(id=SID, parent=None, events=self.events)])
        for seq in range(1, 5):
            self.append(seq)
        self.raw = dict(title="Before", overview=claim(1), tasks=[
            dict(title="First", requests=[1, 2], summary=claim(1), workers=[]),
            dict(title="Second", requests=[3, 4], summary=claim(3), workers=[])])
        self.tasks = task_store.save_review(self.root, self.model, self.index, self.raw, language="English")
        self.bind(task_store.load_review(self.root, self.model, self.index))
        self.stages = stage_store.save_batch(self.root, SID, self.index, [self.update(0), self.update(1)])
        self.append(5)
        self.raw["title"] = "After"
        self.raw["tasks"][1].update(requests=[3, 4, 5], summary=claim(5))
        self.doc, review = incremental_store.prepare(self.model, self.index, self.raw, "English")
        self.bind(review)

    def append(self, seq):
        event = dict(seq=seq, kind="user", type="user.message", at=f"2026-01-01T00:00:0{seq}Z")
        self.events.append(event)
        self.index[SID].add(seq, 0, 0, sha256(_encode(event)).digest())

    def bind(self, review):
        task_review.bind_task_events(self.model, review)
        self.review = review

    def update(self, number, *, flat=False):
        task = self.review["tasks"][number]
        stages = [] if flat else [dict(start=n, title="Step", summary=claim(n)) for n in task["requests"]]
        return task, stage_store.task_rows(self.model, task), stages

    def stamps(self):
        return task_store.review_stamp(self.root, SID), task_store.review_stamp(self.root, SID, stages=True)

    def publish(self, *updates, expected=None):
        incremental_store.publish(self.root, self.model, self.index, self.doc, updates, expected or self.stamps())

    def files(self):
        return {p.name: p.read_bytes() for p in self.tasks.parent.iterdir()}

    def test_prepare_matches_the_reader_and_preserves_unchanged_entries(self):
        prior = json.loads(self.stages.read_bytes())["tasks"]["1"]
        self.assertEqual(json.loads(self.tasks.read_bytes())["title"], "Before")
        self.assertEqual(self.review["newEventCount"], 0)
        self.assertEqual(self.review["tasks"][1]["language"], "English")
        self.assertNotIn("language", self.doc["tasks"][1])
        self.assertNotIn("stages", self.review["tasks"][1])
        self.publish(self.update(1))
        saved = task_store.load_review(self.root, self.model, self.index)
        self.assertEqual(saved, self.review)
        self.assertIn(_encode(prior), self.stages.read_bytes())
        stage_store.bind_stages(self.root, self.model, self.index, saved)
        first, second = saved["tasks"]
        self.assertEqual(first["stages"], prior["stages"])
        self.assertEqual(second["stages"][2]["summary"]["refs"][0]["sha256"], self.index[SID].digest(5).hex())
        self.assertEqual(self.tasks.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.stages.stat().st_mode & 0o777, 0o600)

    def test_flat_removes_only_its_entry_and_leaves_no_new_file_for_legacy_review(self):
        self.publish(self.update(1, flat=True))
        self.assertEqual(list(json.loads(self.stages.read_bytes())["tasks"]), ["1"])
        self.stages.unlink()
        self.doc, legacy = incremental_store.prepare(self.model, self.index, self.raw, None)
        self.bind(legacy)
        self.publish(self.update(1, flat=True))
        self.assertFalse(self.stages.exists())
        self.assertNotIn("language", legacy)
        self.assertNotIn("language", legacy["tasks"][0])
        self.assertEqual(legacy, task_store.load_review(self.root, self.model, self.index))

    def test_invalid_or_duplicate_updates_never_replace_either_file(self):
        before = self.stamps()
        task, rows, stages = self.update(1)
        stages[1]["summary"] = claim(5)
        for invalid in ((task, rows, stages), (task, rows[:-1], []), self.update(0),
                        (dict(task, title="Swapped"), rows, [])):
            with self.assertRaises(ValueError):
                self.publish(self.update(0), invalid)
        self.doc["overview"]["refs"][0]["sha256"] = "stale"
        with self.assertRaises(ValueError):
            self.publish(self.update(1))
        self.assertEqual(before, self.stamps())

    def test_same_content_swap_of_either_file_aborts_publication(self):
        for target in (self.tasks, self.stages):
            before = self.stamps()
            swap = self.root / "swap"
            swap.write_bytes(target.read_bytes())
            os.replace(swap, target)
            current = self.stamps()
            with self.assertRaisesRegex(ValueError, "changed"):
                self.publish(self.update(1), expected=before)
            self.assertEqual(current, self.stamps())

    def test_invalid_stage_file_is_never_treated_as_missing(self):
        original = self.tasks.read_bytes()
        other = self.root / "other"
        other.write_bytes(self.stages.read_bytes())
        for link in (os.symlink, os.link):
            self.stages.unlink()
            link(other, self.stages)
            with self.assertRaises((ValueError, OSError)):
                self.publish(self.update(1))
            self.assertTrue(self.stages.samefile(other))
            self.assertEqual(self.tasks.read_bytes(), original)

    def test_write_failure_restores_existing_or_absent_stages(self):
        write = semantic_store._write_json

        def fail(folder, name, doc):
            if name == target and not replaced:
                raise OSError("write failed")
            write(folder, name, doc)
            if name == target:
                raise OSError("sync failed")

        for target in (self.stages.name, self.tasks.name):
            for replaced in (False, True):
                for exists in (True, False):
                    if not exists:
                        self.stages.unlink()
                    before = self.files()
                    with self.subTest(target=target, replaced=replaced, exists=exists), \
                            patch.object(semantic_store, "_write_json", side_effect=fail), \
                            self.assertRaises(OSError):
                        self.publish(self.update(1))
                    self.assertEqual(before, self.files())
                    if not exists:
                        stage_store.save_batch(self.root, SID, self.index, [self.update(0)])
