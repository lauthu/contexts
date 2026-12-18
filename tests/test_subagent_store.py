"""Worker reviews stay isolated by assignment and worker-owned turn."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
import unittest

from contexts.store import _encode
from contexts.subagent_store import load_reviews, review_stamp, save_review, scope_digest
from contexts.viewer_detail import JournalIndex


ROOT = "00000000-0000-0000-0000-000000000001"
WORKER = "00000000-0000-0000-0000-000000000002"
OTHER = "00000000-0000-0000-0000-000000000003"


def event(seq, second, kind, row_type, **fields):
    return dict(seq=seq, at=f"2026-01-01T00:00:{second:02}Z", kind=kind, type=row_type, **fields)


def claim(sid, seq):
    return dict(text="Recorded work", refs=[dict(session=sid, seq=seq)])


def evidence(model, changed=None):
    index = {}
    for agent in model["agents"]:
        sid = agent["id"]
        index[sid] = JournalIndex()
        for row in agent["events"]:
            raw = _encode([row, (sid, row["seq"]) == changed])
            index[sid].add(row["seq"], 0, len(raw), sha256(raw).digest())
    return index


class SubagentStoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / ".semantic"
        self.path = self.folder / (ROOT + ".subagents.json")
        selection = dict(context="codex-" + ROOT, session=ROOT, source="native", edition="latest")
        self.model = dict(root=ROOT, selection=selection, agents=[
            dict(id=ROOT, parent=None, name="Session", events=[
                event(1, 0, "tool", "item.started", taskName="helper", peerId=WORKER, preview="spawn_agent"),
                event(2, 3, "user", "user.message", message="Other request"),
                event(3, 9, "tool", "item.started", taskName="helper", peerId=WORKER, preview="followup_task"),
            ]),
            dict(id=WORKER, parent=ROOT, name="helper", events=[
                event(10, 1, "lifecycle", "turn.started"),
                event(11, 2, "tool", "item.completed", command=True),
                event(13, 4, "assistant", "item.completed", phase="final_answer", message="Ready"),
                event(14, 5, "lifecycle", "turn.completed", status="completed"),
                event(15, 10, "lifecycle", "turn.started"),
                event(16, 12, "assistant", "item.completed", phase="final_answer", message="Done"),
                event(17, 13, "lifecycle", "turn.completed", status="completed"),
            ]),
            dict(id=OTHER, parent=ROOT, name="other", events=[event(1, 2, "lifecycle", "turn.started")]),
        ])
        self.index = evidence(self.model)
        self.first = dict(worker=WORKER, startSeq=10, endSeq=14, replySeq=13, assignments=[dict(session=ROOT, seq=1)])
        self.next = dict(worker=WORKER, startSeq=15, endSeq=17, replySeq=16, assignments=[dict(session=ROOT, seq=3)])
        self.review = dict(goal=[claim(WORKER, 13)], approach=[], issues=[], outcome=[claim(WORKER, 13)])

    def save(self, scope=None):
        target = scope or self.first
        review = self.review if target == self.first else dict(self.review, goal=[claim(ROOT, 3)], outcome=[])
        return save_review(self.root, self.model, self.index, target, review)

    def load(self, changed=None):
        return load_reviews(self.root, self.model, evidence(self.model, changed))

    def test_roundtrip_parallel_turns_and_independent_cache_stamp(self):
        self.assertEqual(self.load(), [])
        self.assertIsNone(review_stamp(self.root, ROOT))
        self.assertFalse(self.folder.exists())
        self.folder.mkdir()
        session_review = self.folder / (ROOT + ".json")
        session_review.write_text("original")
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(list(pool.map(self.save, [self.first, self.next])), [self.path, self.path])
        self.assertEqual(session_review.read_text(), "original")
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        before = review_stamp(self.root, ROOT)
        self.assertIsNotNone(before)
        self.review["approach"].append(claim(ROOT, 1))
        self.save()
        self.assertNotEqual(before, review_stamp(self.root, ROOT))
        first, second = sorted(self.load(), key=lambda r: r["startSeq"])
        self.assertEqual((first["replySeq"], second["replySeq"]), (13, 16))
        self.assertEqual(first["generator"], "Codex")
        self.assertTrue(first["generatedAt"].endswith("Z"))
        self.assertEqual(first["approach"][0]["refs"],
                         [dict(session=ROOT, seq=1, sha256=self.index[ROOT].digest(1).hex())])

    def test_all_rows_and_assignments_bound_but_later_or_unrelated_events_ignored(self):
        self.save()
        self.save(self.next)
        original = scope_digest(self.model, self.index, self.first)
        for changed in [(WORKER, 11), (WORKER, 13), (ROOT, 1)]:
            with self.subTest(changed=changed):
                self.assertEqual([item["startSeq"] for item in self.load(changed)], [15])
                self.assertNotEqual(scope_digest(self.model, evidence(self.model, changed), self.first), original)
        self.model["agents"][1]["events"].append(event(18, 15, "lifecycle", "turn.started"))
        for changed in [(WORKER, 16), (OTHER, 1), (ROOT, 2)]:
            with self.subTest(changed=changed):
                self.assertEqual(scope_digest(self.model, evidence(self.model, changed), self.first), original)
                self.assertIn(10, [item["startSeq"] for item in self.load(changed)])

    def test_interrupted_turn_without_a_reply_has_no_invented_output(self):
        rows = self.model["agents"][1]["events"]
        rows.pop(2)
        rows[2]["status"] = "aborted"
        scope = dict(self.first, replySeq=None)
        review = dict(goal=[claim(ROOT, 1)], approach=[claim(WORKER, 11)],
                      issues=[claim(WORKER, 14)], outcome=[])
        save_review(self.root, self.model, evidence(self.model), scope, review)
        loaded, = self.load()
        self.assertIsNone(loaded["replySeq"])
        self.assertEqual(loaded["outcome"], [])
        self.assertEqual(loaded["issues"][0]["refs"][0]["seq"], 14)

    def test_wrong_source_turn_and_invalid_citations_do_not_replace_previous_review(self):
        saved = self.save().read_bytes()
        for scope in [dict(self.first, worker=ROOT), dict(self.first, startSeq=10.0),
                      dict(self.first, endSeq=17), dict(self.first, assignments=[])]:
            with self.subTest(scope=scope), self.assertRaises(ValueError):
                self.save(scope)
        for goal in [[], [claim(WORKER, 12)], [claim(WORKER, 16)], [claim(OTHER, 1)],
                     [claim(ROOT, 2)], [claim(ROOT, True)], [dict(text="empty", refs=[])],
                     [dict(text="dup", refs=claim(ROOT, 1)["refs"] * 2)],
                     [dict(text="forged", refs=[dict(session=ROOT, seq=1, sha256="bad")])]]:
            with self.subTest(goal=goal), self.assertRaises(ValueError):
                save_review(self.root, self.model, self.index, self.first, dict(self.review, goal=goal))
        for key, value in [("source", "hook"), ("edition", "snapshot")]:
            model = deepcopy(self.model)
            model["selection"][key] = value
            self.assertEqual(load_reviews(self.root, model, self.index), [])
            with self.assertRaises(ValueError):
                save_review(self.root, model, self.index, self.first, self.review)
        self.assertEqual(self.path.read_bytes(), saved)

    def test_forged_citation_hides_only_affected_turn(self):
        self.save()
        doc = json.loads(self.save(self.next).read_bytes())
        entry = next(v for v in doc["turns"].values() if v["scope"]["startSeq"] == 10)
        entry["review"]["goal"][0]["refs"][0]["sha256"] = "wrong"
        self.path.write_text(json.dumps(doc))
        self.assertEqual([item["startSeq"] for item in self.load()], [15])
        for raw in ("[]", "{", '{"version":1}', "[" * 2000, " " * (2 * 1024 * 1024 + 1)):
            self.path.write_text(raw)
            self.assertEqual(self.load(), [])

    def test_unsafe_files_are_never_followed(self):
        self.folder.mkdir()
        other = self.root / "untouched"
        other.write_text("original")
        for link in (os.symlink, os.link):
            link(other, self.path)
            self.assertIsNone(review_stamp(self.root, ROOT))
            self.assertEqual(self.load(), [])
            with self.assertRaises((OSError, ValueError)):
                self.save()
            self.assertEqual(other.read_text(), "original")
            self.path.unlink()
