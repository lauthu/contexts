import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from contexts.import_claude import import_claude


ROOT = "00000000-0000-4000-8000-000000000001"
OTHER = "00000000-0000-4000-8000-000000000002"
WHEN = "2026-03-18T09:00:00.123Z"


def message(role, content, owner=ROOT):
    return {"type": role, "sessionId": owner, "timestamp": WHEN, "message": {"role": role, "content": content}}


class ClaudeImportTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.projects = self.base / "projects"
        self.project = self.projects / "-scratch-me"
        self.root = self.base / "records"
        self.project.mkdir(parents=True)
        self.ctx = self.root / ("claude-" + ROOT)

    def put(self, relative, *rows):
        path = self.project / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"".join((json.dumps(r) + "\n").encode() for r in rows))
        return path

    def read(self, sid, owner=ROOT):
        path = self.root / ("claude-" + owner) / "sessions" / sid / "events.jsonl"
        return [json.loads(line) for line in path.read_bytes().splitlines()]

    def run_import(self, **options):
        return import_claude(self.projects, self.root, verify=True, **options)

    def test_legacy_status_replay_preserves_bytes_and_rejects_unrecognized_edits(self):
        status = dict(type="system", subtype="informational", isMeta=False, timestamp=WHEN, sessionId=ROOT)
        name = ROOT + ".jsonl"
        self.put(name, status)
        old = "Legacy notice"
        with patch.dict("contexts.claude_decode._STATUS_NOTES", informational=old):
            self.assertEqual(self.run_import()["errors"], [])
        journal = self.ctx / "sessions" / ROOT / "events.jsonl"
        prefix = journal.read_bytes()
        self.assertIn(old.encode(), prefix)
        self.put("archive/" + name, status)
        self.put(name, status, status)
        checksum = hashlib.sha256(old.encode()).hexdigest()
        with patch.dict("contexts.import_claude._LEGACY_STATUS", claude_informational=checksum):
            self.assertEqual(self.run_import()["errors"], [])
            self.assertTrue(journal.read_bytes().startswith(prefix))
            self.assertEqual(self.read(ROOT)[1]["payload"]["text"], "Claude Code reported a status update.")
            self.assertEqual(self.run_import()["counts"]["unchanged"], 1)
            edited = journal.read_bytes().replace(old.encode(), b"Edited notice")
            journal.write_bytes(edited)
            self.assertTrue(self.run_import()["errors"])
            self.assertEqual(journal.read_bytes(), edited)

    def test_main_modern_legacy_and_orphan_tree_growth_replay(self):
        main = self.put(ROOT + ".jsonl", message("user", "hello"))
        self.put(ROOT + "/subagents/agent-aaa.jsonl", message("assistant", "first worker"))
        self.put("agent-bbb.jsonl", message("assistant", "second worker"))
        self.put(OTHER + "/subagents/agent-ccc.jsonl", message("user", "agent only", OTHER))
        result = self.run_import()
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["verified_and_replayed"], 4)
        source = result["sources"][str(main.relative_to(self.projects))]
        self.assertEqual(source["source_sha256"], hashlib.sha256(main.read_bytes()).hexdigest())
        self.assertEqual(source["source_bytes"], main.stat().st_size)
        tree = json.loads((self.ctx / ".claude-tree.json").read_text())
        self.assertEqual(tree["sessions"], {ROOT: {"parent": None, "role": "main"},
                         "agent-aaa": {"parent": ROOT, "role": "subagent"},
                         "agent-bbb": {"parent": ROOT, "role": "subagent"}})
        self.assertEqual((self.ctx / "context.md").read_text(), "Imported Claude Code session\n")
        self.assertFalse((self.root / ("claude-" + OTHER) / "sessions" / OTHER).exists())
        session = self.ctx / "sessions" / ROOT
        files = [session / f for f in ("history.md", "handoff.md", "summary.md", "events.jsonl")] + [self.ctx / ".claude-tree.json"]
        before = [p.stat().st_mtime_ns for p in files]
        self.assertTrue(all((p.stat().st_mode & 0o777) == 0o600 for p in files))
        self.assertEqual(self.run_import()["counts"]["unchanged"], 4)
        self.assertEqual(before, [p.stat().st_mtime_ns for p in files])
        event = self.read(ROOT)[0]
        with main.open("ab") as f:
            f.write(json.dumps(message("assistant", "done")).encode())
        self.assertEqual(self.run_import()["decode"]["partial_tail"], 1)
        self.assertEqual(self.read(ROOT), [event])
        with main.open("ab") as f:
            f.write(b"\n")
        self.assertEqual(self.run_import()["counts"]["changed"], 1)
        self.assertEqual(self.read(ROOT)[0], event)
        self.assertEqual(len(self.read(ROOT)), 2)

    def test_duplicate_and_prefix_copies_and_conflicts_preserve_destination(self):
        rows = [message("user", "one"), message("assistant", "two")]
        self.put(ROOT + ".jsonl", *rows)
        self.put("moved/" + ROOT + ".jsonl", *rows)
        self.put("archive/" + ROOT + ".jsonl", rows[0])
        result = self.run_import()
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["counts"]["events"], 2)
        self.assertEqual(result["counts"]["duplicate"], 1)
        self.assertEqual(result["counts"]["prefix"], 1)
        self.assertEqual(sorted(f["events"] for f in result["sources"].values()), [1, 2, 2])
        self.put("conflict/" + ROOT + ".jsonl", message("user", "different"))
        result = self.run_import()
        self.assertEqual(len(result["errors"]), 4)
        self.assertTrue(all(r["status"] == "error" for r in result["sources"].values()))
        self.assertEqual(len(self.read(ROOT)), 2)

    def test_missing_legacy_owner_malformed_and_unrecognized_files_remain_accounted(self):
        self.put(ROOT + ".jsonl", message("assistant", "ok"))
        bad = self.put(OTHER + ".jsonl")
        bad.write_bytes(b"invalid complete\n")
        self.put("agent-missing.jsonl", {"type": "attachment"})
        self.put("other-format.jsonl", {"hello": 1})
        result = self.run_import()
        self.assertEqual(result["discovered_files"], 4)
        self.assertEqual(result["imported"], 1)
        self.assertEqual(len(result["errors"]), 3)
        self.assertEqual(sum(f["status"] == "error" for f in result["sources"].values()), 3)

    def test_histories_keep_repeated_prompts_and_project_scope_separate_from_transcript(self):
        self.put(ROOT + ".jsonl", message("user", "hello"))
        picker = self.base / "history.jsonl"
        def entry(sid, path, text):
            return {"sessionId": sid, "project": path, "display": text, "timestamp": 1739000000000,
                    "pastedContents": {"contents": "DO_NOT_COPY"}}
        data = [entry(ROOT, "/scratch/me", "hello"), entry(ROOT, "/scratch/me", "hello"),
                entry(OTHER, "/scratch/me/work", "only index"), entry(OTHER, "/scratch/me-too", "not selected")]
        picker.write_bytes(b"".join((json.dumps(r) + "\n").encode() for r in data))
        result = self.run_import(history_file=picker, project_root="/scratch/me")
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["imported"], 3)
        self.assertEqual(result["counts"]["events"], 1)
        self.assertEqual(result["counts"]["recall_inputs"], 3)
        self.assertEqual(result["history"]["counts"]["outside_scope"], 1)
        self.assertEqual(result["history"]["source_sha256"], hashlib.sha256(picker.read_bytes()).hexdigest())
        events = self.read("recall-" + ROOT)
        self.assertEqual(len(events), 2)
        self.assertNotEqual(events[0]["event_id"], events[1]["event_id"])
        self.assertTrue(all(event["payload"]["origin"] == "submitted_prompt_unverified" for event in events))
        self.assertNotIn("DO_NOT_COPY", json.dumps(events))
        self.assertEqual(len(self.read(ROOT)), 1)
        orphan = self.root / ("claude-" + OTHER) / "sessions"
        self.assertEqual([p.name for p in orphan.iterdir()], ["recall-" + OTHER])
        self.assertEqual(self.run_import(history_file=picker, project_root="/scratch/me")["counts"]["unchanged"], 3)

    def test_verify_reopens_referenced_tool_output_and_ignores_unreferenced_files(self):
        name = "b23c457ab.txt"
        rel = ROOT + "/tool-results/" + name
        path = self.project / rel
        path.parent.mkdir(parents=True)
        path.write_text("first line\nlast line\n")
        (path.parent / "unused.txt").write_text("UNREFERENCED")
        persisted = ("<persisted-output>\nOutput too large. Full output saved to: /some/.claude/projects/-scratch-me/"
                     + rel + "\n\nPreview:\nfirst line\n</persisted-output>")
        self.put(ROOT + ".jsonl", message("assistant", [{"type": "tool_use", "id": "toolu_123",
                 "name": "Bash", "input": {"command": "pwd"}}]),
                 message("user", [{"type": "tool_result", "tool_use_id": "toolu_123", "content": persisted}]))
        result = self.run_import()
        self.assertEqual(result["errors"], [])
        source = result["sources"]["-scratch-me/" + ROOT + ".jsonl"]
        self.assertEqual(source["tool_outputs"], {"-scratch-me/" + rel: {"source_bytes": path.stat().st_size,
                                                   "source_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}})
        self.assertIn("last line", self.read(ROOT)[-1]["payload"]["item"]["output"])
        self.assertNotIn("UNREFERENCED", str(self.read(ROOT)))


if __name__ == "__main__":
    unittest.main()
