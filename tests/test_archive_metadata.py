"""Portable Codex trees must preserve ownership, review digests and original links."""

from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from contexts.archive_metadata import snapshot_metadata
from contexts.semantic_store import save_review
from contexts.session_tree import build_tree
from contexts.viewer import LibraryViewer
from contexts.viewer_catalog import catalog


ROOT, CHILD, HOOK, OTHER = [f"00000000-0000-0000-0000-{n:012}" for n in range(4)]


class ArchiveMetadataTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root, self.home = self.base / "archive", self.base / "home"
        self.path = self.root / ".codex-metadata.json"
        self.home.mkdir()
        with closing(sqlite3.connect(self.home / "state_5.sqlite")) as db, db:
            db.execute("CREATE TABLE threads(id, name, agent_path, created_at_ms, title)")
            db.executemany("INSERT INTO threads VALUES (?,?,?,?,?)", [
                (ROOT, None, None, 10000, "Original"),
                (CHILD, "worker label", "/root/compiler", 20000, "Inherited"),
                (HOOK, "Task api_key=REDACT_ME", None, None, "callback"),
                (OTHER, "unrelated name", None, 0, "unrelated title")])
            db.execute("CREATE TABLE thread_spawn_edges(parent_thread_id,child_thread_id)")
            db.executemany("INSERT INTO thread_spawn_edges VALUES (?,?)", [
                (OTHER, ROOT), (ROOT, CHILD), (CHILD, HOOK)])
        with closing(sqlite3.connect(self.home / "thread_history_1.sqlite")) as db, db:
            db.execute("CREATE TABLE thread_turns(thread_id,turn_id)")
            db.executemany("INSERT INTO thread_turns VALUES (?,?)", [
                (ROOT, "parent-turn"), (CHILD, "own-turn"), (OTHER, "unrelated-turn")])
        (self.home / "session_index.jsonl").write_text(
            json.dumps({"id": ROOT, "thread_name": "Archive demo"}) + "\n")
        self.journal(ROOT, [(9, "user.message", {"text": "predates thread"}),
                            (10, "user.message", {"text": "journal body"})])
        self.journal(CHILD, [
            (20, "turn.completed", {"turn_id": "parent-turn"}),
            (20, "user.message", {"text": "inherited body"}),
            (21, "turn.started", {"turn_id": "own-turn"}),
            (22, "item.completed", {"item": {"type": "agentMessage", "text": "result body"}})])
        self.journal(HOOK, [(23, "user.message", {"text": "callback body"})], hook=True)
        (self.root / ("codex-" + OTHER)).mkdir()  # A directory alone is not a recording.

    def journal(self, sid, rows, hook=False):
        physical = "hook-" + sid if hook else sid
        path = self.root / ("codex-" + sid) / "sessions" / physical / "events.jsonl"
        path.parent.mkdir(parents=True)
        with path.open("w") as stream:
            for seq, (second, kind, payload) in enumerate(rows, 1):
                row = dict(seq=seq, kind=kind, ts=f"1970-01-01T00:00:{second:02d}Z", payload=payload,
                           source_id="native-import:byte:" + str(seq), event_id=sid + str(seq))
                stream.write(json.dumps(row) + "\n")

    def test_moved_archive_retains_tree_review_and_evidence_without_host(self):
        (self.root / ("codex-" + OTHER)).rmdir()
        before = catalog(self.root, self.home)
        model, index = LibraryViewer(self.root, self.home).review_inputs(ROOT)
        self.assertEqual(set(index[ROOT]), {2})
        self.assertEqual(set(index[CHILD]), {3, 4})
        claim = dict(text="test", refs=[dict(session=CHILD, seq=4)])
        phase, = model["story"]["phases"]
        save_review(self.root, model, index, dict(title="review", overview=claim, phases=[
            dict(start=phase["start"], title="phase", goal=claim)]))
        snapshot_metadata(self.root, self.home)
        moved = self.root.rename(self.base / "moved")
        shutil.rmtree(self.home)
        with patch("sqlite3.connect", side_effect=AssertionError("host access")):
            self.assertEqual(catalog(moved), before)
            tree, offline = build_tree(moved, None, ROOT)
            self.assertEqual(tree["agents"], model["agents"])
            self.assertEqual(set(offline[CHILD]), {3, 4})
            _, child_index = build_tree(moved, None, CHILD)
            self.assertEqual(set(child_index[CHILD]), {3, 4})
            self.assertEqual(catalog(moved, self.home), before)
            viewer = LibraryViewer(moved, None)
            query = urlencode(dict(session=ROOT, context="codex-" + ROOT))
            result = json.loads(viewer.route("/api/session", query))
            self.assertEqual(result["semantic"]["title"], "review")
            ref = result["semantic"]["overview"]["refs"][0]
            self.assertEqual(ref["sha256"], index[CHILD].digest(4).hex())
            evidence = json.loads(viewer.route("/api/evidence/" + CHILD + "/4", query))
            self.assertEqual(evidence["text"], "result body")

    def test_snapshot_is_minimal_idempotent_and_survives_partial_sources(self):
        self.assertEqual(snapshot_metadata(self.root, self.home),
                         dict(threads=3, edges=2, turns=2, changed=True))
        before = self.path.stat()
        self.assertEqual(before.st_mode & 0o777, 0o600)
        raw = self.path.read_text()
        for forbidden in (OTHER, "unrelated", "REDACT_ME", "body", "Inherited", "/root/"):
            self.assertNotIn(forbidden, raw)
        rows = json.loads(raw)["threads"]
        self.assertEqual(rows[CHILD]["createdAtMs"], 20000)
        self.assertEqual(rows[CHILD]["name"], "compiler")
        self.assertEqual(rows[HOOK]["parent"], CHILD)
        self.assertNotIn("parent", rows[ROOT])
        self.assertFalse(snapshot_metadata(self.root, self.home)["changed"])
        (self.home / "session_index.jsonl").unlink()
        (self.home / "thread_history_1.sqlite").unlink()
        with closing(sqlite3.connect(self.home / "state_5.sqlite")) as db, db:
            db.execute("DELETE FROM threads WHERE id=?", (CHILD,))
            db.execute("DELETE FROM thread_spawn_edges")
        self.assertFalse(snapshot_metadata(self.root, self.home)["changed"])
        self.assertEqual(self.path.stat().st_ino, before.st_ino)
        self.assertEqual(self.path.read_text(), raw)
        (self.home / "state_5.sqlite").write_bytes(b"invalid sqlite")
        with self.assertRaises(ValueError):
            snapshot_metadata(self.root, self.home)
        self.assertEqual(self.path.read_text(), raw)

    def test_redirected_or_invalid_sidecar_is_never_used_or_replaced(self):
        snapshot_metadata(self.root, self.home)
        outside = self.path.rename(self.base / "outside")
        for mode in ("symlink", "hardlink", "unknown"):
            with self.subTest(mode=mode):
                if mode == "symlink":
                    self.path.symlink_to(outside)
                elif mode == "hardlink":
                    os.link(outside, self.path)
                else:
                    self.path.write_text('{"version":2,"threads":{}}')
                inode = self.path.lstat().st_ino
                self.assertTrue(all(c["parentContext"] is None for c in catalog(self.root)["contexts"]))
                with self.assertRaises((OSError, ValueError)):
                    snapshot_metadata(self.root, self.home)
                self.assertEqual(self.path.lstat().st_ino, inode)
                self.path.unlink()


if __name__ == "__main__":
    unittest.main()
