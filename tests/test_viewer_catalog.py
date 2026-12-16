import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from contexts.viewer_catalog import _TITLE_LINE_BYTES, _TITLE_SCAN_BYTES, _first_prompt, catalog


A = "00000000-1111-2222-3333-444444444444"
B = "00000000-1111-2222-3333-555555555555"
C = "00000000-1111-2222-3333-666666666666"
D = "00000000-1111-2222-3333-777777777777"


class ViewerCatalogTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root, self.home = self.base / "records", self.base / "home"
        self.root.mkdir()
        self.home.mkdir()

    def journal(self, context, session, title, day, *, kind="user.message"):
        path = self.root / context / "sessions" / session / "events.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {"kind": kind, "payload": {"text": title}, "seq": 1,
                "ts": f"2026-12-{day:02d}T11:22:33.123Z"}
        path.write_bytes(json.dumps(data).encode() + b"\n")
        return path

    def test_custom_context_multi_session_empty_ids_and_visible_title_only(self):
        self.journal("project.v1", "session-A", "First question", 1)
        self.journal("project.v1", "hook-" + B, "Second visible " + "word " * 40, 2)
        (self.root / "project.v1" / "context.md").write_text("# Objective\n\nLocal optimizer\n")
        (self.root / "empty").mkdir()
        (self.root / "empty" / "context.md").write_text("# Empty workspace\n")
        rows = {r["id"]: r for r in catalog(self.root, self.home)["contexts"]}
        self.assertEqual(rows["empty"]["sessions"], [])
        self.assertEqual(rows["empty"]["title"], "Empty workspace")
        row = rows["project.v1"]
        self.assertEqual(row["title"], "Local optimizer")
        self.assertIsNone(row["parentContext"])
        self.assertEqual([s["id"] for s in row["sessions"]], ["hook-" + B, "session-A"])
        late, early = row["sessions"]
        self.assertEqual(row["updatedAt"], "2026-12-02T11:22:33.123Z")
        self.assertEqual(early["title"], "First question")
        self.assertEqual(late["recordings"], {"recorded": "hook-" + B})
        self.assertEqual(late["sources"], ["recorded"])
        self.assertTrue(late["title"].endswith("…"))
        self.assertLessEqual(len(late["title"]), 72)
        self.assertNotIn("word " * 25, json.dumps(rows))

    def test_legacy_context_headings_do_not_become_titles(self):
        project = self.root / "project"
        project.mkdir()
        legacy_headings = "# \u4e0a\u4e0b\u6587\n## \u76ee\u6807\uff1a\n"
        (project / "context.md").write_text(legacy_headings + "Café project\n", encoding="utf-8")
        self.assertEqual(catalog(self.root)["contexts"][0]["title"], "Café project")

    def test_native_links_sources_and_enrichment_never_create_records(self):
        self.journal("codex-" + A, A, "User original", 1)
        self.journal("codex-" + A, "hook-" + A, "User hook", 2)
        self.journal("codex-" + B, "hook-" + B, "Child hook", 3)
        self.journal("codex-" + C, C, "Fallback from user message", 4)
        (self.root / ("codex-" + C) / "context.md").write_text("Imported Codex session\n")
        (self.root / ("codex-" + A) / "context.md").write_text("# Authored context\n")
        db = sqlite3.connect(self.home / "state_5.sqlite")
        with db:
            db.execute("CREATE TABLE threads(id,name,agent_path,title)")
            db.execute("CREATE TABLE thread_spawn_edges(parent_thread_id,child_thread_id)")
            db.executemany("INSERT INTO threads VALUES(?,?,?,?)", [
                (A, "Renamed native thread", None, "Older prompt"),
                (B, None, "/root/compiler", "Inherited text"),
                (D, "Unstored", None, "Unused")])
            db.executemany("INSERT INTO thread_spawn_edges VALUES(?,?)", [(A, B), (A, D)])
        db.close()
        rows = catalog(self.root, self.home)["contexts"]
        self.assertEqual([r["id"] for r in rows], ["codex-" + C, "codex-" + B, "codex-" + A])
        third, child, root = rows
        self.assertEqual(root["title"], "Authored context")
        self.assertEqual(root["sessions"][0], {"id": A, "title": "Renamed native thread",
            "sources": ["native", "hook"], "recordings": {"native": A, "hook": "hook-" + A},
            "updatedAt": "2026-12-02T11:22:33.123Z"})
        self.assertEqual(child["parentContext"], "codex-" + A)
        self.assertEqual(child["sessions"][0]["recordings"], {"hook": "hook-" + B})
        self.assertEqual(child["title"], "compiler")
        self.assertEqual(third["title"], "Fallback from user message")

    def test_prompt_title_uses_only_projected_visible_messages_and_bounded_reads(self):
        entries = [
            {"kind": "user.message", "role": "developer", "payload": {"text": "private role"}},
            {"kind": "user.message", "payload": {"channel": "analysis", "text": "private channel"}},
            {"kind": "user.message", "payload": {"text": "<environment_context>injected</environment_context>"}},
            {"kind": "user.message", "payload": {"text": "oversized" * _TITLE_LINE_BYTES}},
            {"kind": "user.message", "payload": {"text": "Review api_key=my-private-key"}}]
        path = self.root / "custom" / "sessions" / "run" / "events.jsonl"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"".join(json.dumps(row).encode() + b"\n" for row in entries))
        title = catalog(self.root)["contexts"][0]["sessions"][0]["title"]
        self.assertIn("Review", title)
        self.assertNotIn("my-private-key", title)
        self.assertIn("[redacted]", title)

        class BoundedStream(io.BytesIO):
            def readline(self, size=-1):
                assert 0 < size <= _TITLE_LINE_BYTES
                return super().readline(size)
        stream = BoundedStream(b"x" * (_TITLE_SCAN_BYTES + 1) + b"\n")
        self.assertEqual(_first_prompt(stream), ("", False))
        self.assertEqual(stream.tell(), _TITLE_SCAN_BYTES)

    def test_host_templates_yield_short_distinct_ids_or_a_later_visible_goal(self):
        auto = "This is an app-generated request for the host."
        transfer = "Prior conversation supplied as background."
        self.journal("codex-" + A, "hook-" + A, auto, 1)
        self.journal("codex-" + B, B, transfer, 2)
        p = self.journal("codex-" + C, C, auto, 3)
        with p.open("ab") as f:
            f.write(json.dumps({"kind": "user.message", "payload": {"text": "Review the optimizer"},
                                "ts": "2026-12-04T00:00:00Z"}).encode() + b"\n")
        db = sqlite3.connect(self.home / "state_5.sqlite")
        with db:
            db.execute("CREATE TABLE threads(id,title)")
            db.execute("INSERT INTO threads VALUES (?,?)", (B, transfer))
        db.close()
        rows = {r["id"]: r for r in catalog(self.root, self.home)["contexts"]}
        self.assertEqual(rows["codex-" + A]["title"], "Automated task · " + A[-8:])
        self.assertEqual(rows["codex-" + B]["title"], "Codex session · " + B[-8:])
        self.assertEqual(rows["codex-" + C]["title"], "Review the optimizer")
        self.assertEqual(rows["codex-" + A]["sessions"][0]["id"], A)

    def test_safe_files_only_and_refresh_on_append(self):
        hidden = self.base / "hidden"
        hidden.mkdir()
        (hidden / "context.md").write_text("Hidden title")
        (self.root / "alias").symlink_to(hidden, target_is_directory=True)
        (self.root / "illegal+id").mkdir()
        p = self.journal("c", "s", "visible text", 1)
        (self.root / "c" / "context.md").symlink_to(hidden / "context.md")
        sessions = p.parent.parent
        (sessions / "other").symlink_to(p.parent, target_is_directory=True)
        (sessions / "no-source").mkdir()
        (sessions / "no-source" / "events.jsonl").symlink_to(p)
        (self.home / "state_5.sqlite").write_bytes(b"invalid sqlite")
        rows = catalog(self.root, self.home)["contexts"]
        self.assertEqual([r["id"] for r in rows], ["c"])
        self.assertEqual(rows[0]["title"], "visible text")
        info = {s["id"]: s for s in rows[0]["sessions"]}
        self.assertEqual(set(info), {"s", "no-source"})
        self.assertEqual(info["no-source"]["sources"], [])
        with patch("contexts.viewer_catalog._first_prompt", side_effect=AssertionError("unexpected journal rescan")):
            self.assertEqual(catalog(self.root, self.home)["contexts"], rows)
        with p.open("ab") as stream:
            stream.write(b'{"kind":"note","payload":{},"ts":"2026-12-08T00:00:00Z"}\n')
        info = catalog(self.root, self.home)["contexts"][0]["sessions"]
        self.assertEqual(next(s["updatedAt"] for s in info if s["id"] == "s"), "2026-12-08T00:00:00.000Z")
        alias = self.base / "records-alias"
        alias.symlink_to(self.root, target_is_directory=True)
        self.assertEqual(catalog(alias, self.home), {"contexts": []})

    def test_claude_orphan_and_manifest_validation(self):
        cid = "claude-" + A
        self.journal(cid, "agent-alone", "A child instruction", 1)
        path = self.root / cid / ".claude-tree.json"
        data = {"version": 1, "root": A, "sessions": {"agent-alone": {"parent": A, "role": "subagent"}}}
        path.write_text(json.dumps(data))
        ctx = catalog(self.root)["contexts"][0]
        self.assertEqual([s["id"] for s in ctx["sessions"]], ["agent-alone"])
        self.assertEqual(ctx["sessions"][0]["role"], "subagent")
        self.assertNotEqual(ctx["title"], "A child instruction")
        for changed in (dict(data, root=B), {"version": 1, "root": A, "sessions": []}):
            path.write_text(json.dumps(changed))
            session = catalog(self.root)["contexts"][0]["sessions"][0]
            self.assertEqual(session["recordings"], {"recorded": "agent-alone"})
        target = self.base / "foreign-metadata"
        target.write_text(json.dumps(data))
        path.unlink()
        path.symlink_to(target)
        self.assertNotIn("role", catalog(self.root)["contexts"][0]["sessions"][0])

    def test_claude_recall_without_transcript_remains_a_selectable_source(self):
        cid, physical = "claude-" + A, "recall-" + A
        self.journal(cid, physical, "Submitted input only", 1)
        (self.root / cid / ".claude-tree.json").write_text(json.dumps({
            "version": 1, "root": A, "sessions": {physical: {"parent": None, "role": "recall"}}}))
        ctx = catalog(self.root)["contexts"][0]
        self.assertEqual(ctx["title"], "Submitted input only")
        session, = ctx["sessions"]
        self.assertEqual((session["id"], session["recordings"]), (A, {"claude-recall": physical}))


if __name__ == "__main__":
    unittest.main()
