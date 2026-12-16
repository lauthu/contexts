"""Local semantic reviews must bind to the same journal projection as the viewer."""

from copy import deepcopy
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from urllib.parse import urlencode

from contexts.semantic_store import load_review, review_available, save_review
from contexts.viewer import LibraryViewer


ROOT = "00000000-0000-0000-0000-000000000001"
CHILD = "00000000-0000-0000-0000-000000000002"


def claim(seq, sid=ROOT):
    return {"text": "Recorded activity", "refs": [{"session": sid, "seq": seq}]}


class SemanticStoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "records"
        self.directory = self.root / ".semantic"
        self.path = self.directory / (ROOT + ".json")
        self.home = self.base / "home"
        self.home.mkdir()
        with sqlite3.connect(self.home / "state_5.sqlite") as db:
            db.execute("CREATE TABLE threads(id, name)")
            db.executemany("INSERT INTO threads VALUES (?,?)", [(ROOT, "main"), (CHILD, "helper")])
            db.execute("CREATE TABLE thread_spawn_edges(parent_thread_id, child_thread_id)")
            db.execute("INSERT INTO thread_spawn_edges VALUES (?,?)", (ROOT, CHILD))
        limits = {}
        for sid, events in [(ROOT, [(1, "first"), (2, "hidden"), (3, "second")]),
                            (CHILD, [(2, "worker"), (3, "report"), (4, "unused")]),
                            ("hook-" + ROOT, [(1, "callback")])]:
            path = self.root / ("codex-" + sid.removeprefix("hook-")) / "sessions" / sid / "events.jsonl"
            path.parent.mkdir(parents=True)
            with path.open("w") as stream:
                for i, (t, text) in enumerate(events, 1):
                    row = dict(seq=i, source_id="native-import:byte:" + str(i), event_id=sid + str(i),
                               kind="user.message", ts=f"2026-01-01T01:00:0{t}Z", payload={"text": text})
                    if text == "hidden":
                        row["visibility"] = "private"
                    stream.write(json.dumps(row) + "\n")
            if sid == CHILD:
                self.child_journal = path
            if not sid.startswith("hook-"):
                limits[sid] = path.stat().st_size
        snapshot = dict(root=ROOT, capturedAt="2026-01-01T02:00:00Z", limits=limits)
        self.viewer = LibraryViewer(self.root, self.home, ROOT, snapshot=snapshot)
        self.model, self.index = self.viewer.review_inputs(ROOT)
        first, second = self.model["story"]["phases"]
        self.review = dict(title="Two requests", overview=claim(3, CHILD), phases=[
            dict(start=first["start"], title="First phase", goal=claim(1), decision=claim(1, CHILD),
                 failure=None, conclusion=None),
            dict(start=second["start"], title="Second phase", goal=claim(3), decision=None,
                 failure=None, conclusion=claim(2, CHILD))])

    def get(self, **params):
        return json.loads(self.viewer.route("/api/session", urlencode(params)))

    def save(self):
        return save_review(self.root, self.model, self.index, self.review)

    def test_exact_projection_and_versioned_links_only_on_native_latest(self):
        self.assertFalse(self.directory.exists())
        before = self.get(edition="latest")
        self.assertNotIn("semanticAvailable", self.get())
        self.assertNotIn("semantic", before)
        self.assertFalse(self.directory.exists())
        self.assertEqual(self.save(), self.path)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        updated = self.get(edition="latest")
        result = updated["semantic"]
        self.assertNotEqual(before["viewVersion"], updated["viewVersion"])
        self.assertEqual((result["title"], result["eventCount"], result["generator"]), ("Two requests", 5, "Codex"))
        self.assertTrue(result["generatedAt"].endswith("Z"))
        ref = result["phases"][1]["conclusion"]["refs"][0]
        self.assertEqual(ref, dict(session=CHILD, seq=2, sha256=self.index[CHILD].digest(2).hex()))
        params = dict(updated["selection"], view=updated["viewVersion"])
        data = json.loads(self.viewer.route("/api/evidence/" + CHILD + "/2", urlencode(params)))
        self.assertEqual(data["text"], "report")
        self.assertNotIn("semantic", self.get(source="hook"))
        self.assertNotIn("semantic", self.get())
        self.assertTrue(self.get()["semanticAvailable"])
        self.assertNotIn("semantic", self.viewer.review_inputs(ROOT)[0])
        self.path.unlink()
        self.assertNotIn("semantic", self.get(edition="latest"))
        self.assertNotIn("semanticAvailable", self.get())
        self.assertEqual(self.get(**params)["semantic"], result)

    def test_misplaced_hidden_duplicate_and_forged_refs_do_not_replace_previous_review(self):
        saved = self.save().read_bytes()
        for ref in [claim(2), claim(3), claim(3, CHILD), claim(True), claim(1, "other"),
                    dict(text="no refs", refs=[]), dict(text="", refs=claim(1)["refs"]),
                    dict(text="doubled", refs=claim(1)["refs"] * 2),
                    dict(text="forged", refs=[dict(session=ROOT, seq=1, sha256="wrong")])]:
            with self.subTest(ref=ref):
                self.review["phases"][0]["goal"] = ref
                with self.assertRaises(ValueError):
                    self.save()
                self.assertEqual(self.path.read_bytes(), saved)

    def test_uncited_same_length_rewrite_or_new_data_invalidates_review(self):
        self.save()
        raw = self.child_journal.read_bytes()
        self.child_journal.write_bytes(raw.replace(b"unused", b"edited"))
        self.assertNotIn("semantic", self.get(edition="latest", refresh=1))
        self.child_journal.write_bytes(raw)
        self.assertIn("semantic", self.get(edition="latest", refresh=1))
        new = json.loads(raw.splitlines()[-1])
        new.update(seq=4, ts="2026-01-01T01:01:00Z", event_id="new")
        with self.child_journal.open("a") as stream:
            stream.write(json.dumps(new) + "\n")
        self.assertNotIn("semantic", self.get(edition="latest", refresh=1))

    def test_other_boundaries_ownership_or_source_are_not_interchangeable(self):
        self.save()
        for change in ("start", "parent", "agent", "source", "edition"):
            with self.subTest(change=change):
                model = deepcopy(self.model)
                if change == "start":
                    model["story"]["phases"][1]["start"] = "2026-01-01T01:00:02.999999Z"
                elif change == "parent":
                    model["agents"][1]["parent"] = None
                elif change == "agent":
                    model["agents"][1]["name"] = "different worker"
                else:
                    model["selection"][change] = "hook" if change == "source" else "snapshot"
                self.assertIsNone(load_review(self.root, model, self.index))
        self.review["phases"].reverse()
        with self.assertRaises(ValueError):
            self.save()

    def test_malformed_documents_fall_back_to_the_automatic_review(self):
        doc = json.loads(self.save().read_bytes())
        doc["overview"]["refs"][0]["sha256"] = "bad"
        for raw in (json.dumps(doc), "[]", "{", "[" * 2000, " " * (2 * 1024 * 1024 + 1)):
            self.path.write_text(raw)
            body = self.get(edition="latest", refresh=1)
            self.assertNotIn("semantic", body)
            self.assertEqual(body["story"]["mode"], "automatic")

    def test_no_symlink_traversal_or_shared_file_writes(self):
        other = self.base / "private"
        other.mkdir()
        dest = other / self.path.name
        dest.write_bytes(b"sensitive")
        self.directory.symlink_to(other, target_is_directory=True)
        for mode in ("directory", "file", "hardlink"):
            with self.subTest(mode=mode):
                if mode == "file":
                    self.directory.unlink()
                    self.directory.mkdir()
                    self.path.symlink_to(dest)
                if mode == "hardlink":
                    self.path.unlink()
                    os.link(dest, self.path)
                self.assertFalse(review_available(self.root, ROOT))
                self.assertIsNone(load_review(self.root, self.model, self.index))
                with self.assertRaises((ValueError, OSError)):
                    self.save()
                self.assertEqual(dest.read_bytes(), b"sensitive")
