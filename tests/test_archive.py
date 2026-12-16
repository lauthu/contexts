"""Exercise the product boundary using separate homes, archives and native inputs."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from contexts.archive import featured_review, resolve_archive
from contexts.cli import main
from contexts.hook import run_hook
from contexts.viewer import LibraryViewer


SID = "10000000-1111-2222-3333-444444444444"


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.first = self.home / "my library"
        self.second = self.home / "other"
        env = patch.dict(os.environ, {"HOME": str(self.home)}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def cli(self, *args, success=True):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = main([str(arg) for arg in args])
        self.assertEqual(result, 0 if success else 1, err.getvalue())
        return (out if success else err).getvalue().strip()

    def test_fresh_install_and_xdg(self):
        self.assertEqual(self.cli("list"), "")
        root = self.home / ".local/share/contexts/default"
        self.assertEqual(self.cli("archive", "path"), str(root))
        self.assertFalse(root.exists())
        os.environ["XDG_DATA_HOME"] = str(self.home / "data")
        cid = self.cli("new", "independent")
        root = self.home / "data/contexts/default"
        self.assertEqual((root / cid / "context.md").read_text(), "independent\n")
        self.assertEqual(root.stat().st_mode & 0o077, 0)
        self.assertTrue(json.loads(self.cli("archive", "status"))["id"])
        self.assertFalse((self.home / ".config").exists())

    def test_init_use_and_per_command_selection(self):
        os.environ["XDG_CONFIG_HOME"] = str(self.home / "settings")
        first = json.loads(self.cli("archive", "init", self.first))
        self.assertEqual(first, json.loads(self.cli("archive", "init", self.first)))
        cid = self.cli("new", "only in first")
        second = json.loads(self.cli("archive", "init", self.second))
        self.assertNotEqual(second["id"], first["id"])
        self.assertNotIn(str(self.home), (self.first / ".contexts.json").read_text())
        self.assertEqual(self.cli("list"), "")
        self.assertEqual(self.cli("--archive", self.first, "list"), cid)
        self.assertEqual(self.cli("archive", "path"), str(self.second))
        os.environ["CONTEXTS_ROOT"] = str(self.first)
        self.assertEqual(self.cli("list"), cid)
        self.assertEqual(self.cli("--root", self.second, "list"), "")
        del os.environ["CONTEXTS_ROOT"]
        self.cli("archive", "use", self.first)
        self.assertEqual(self.cli("list"), cid)
        config = self.home / "settings/contexts/active.json"
        self.assertEqual(config.stat().st_mode & 0o077, 0)
        self.assertEqual(json.loads(config.read_text())["root"], str(self.first))

    def test_moved_archive_does_not_create_a_replacement(self):
        self.cli("archive", "init", self.first)
        old = self.cli("new", "original")
        self.first.rename(self.second)
        self.assertIn("unavailable", self.cli("new", "lost mount", success=False))
        self.assertFalse(self.first.exists())
        self.cli("--archive", self.first, "new", "different archive")
        self.assertIn("replaced", self.cli("new", "wrong destination", success=False))
        self.cli("archive", "use", self.second)
        self.assertEqual(self.cli("list"), old)

    def test_running_capture_stays_pinned_and_stops_on_replacement(self):
        self.cli("archive", "init", self.first)
        capture = resolve_archive()
        self.cli("archive", "init", self.second)
        capture.check_identity()
        self.first.rename(self.home / "moved")
        self.second.rename(self.first)
        with self.assertRaisesRegex(ValueError, "replaced"):
            capture.check_identity()

    def test_invalid_input_does_not_create_a_default_archive(self):
        self.cli("import-codex", "--codex-home", self.home / "missing", success=False)
        self.cli("import-claude", "--projects", self.home / "missing", success=False)
        self.cli("new", "   ", success=False)
        self.assertFalse(resolve_archive().root.exists())

    def test_legacy_read_does_not_migrate_and_init_preserves_content(self):
        context = self.first / "alpha"
        context.mkdir(parents=True)
        marker = context / "context.md"
        marker.write_bytes(b"legacy")
        self.assertEqual(self.cli("--root", self.first, "list"), "alpha")
        self.assertFalse((self.first / ".contexts.json").exists())
        self.cli("archive", "use", self.first, success=False)
        self.cli("archive", "init", self.first)
        self.assertEqual(marker.read_bytes(), b"legacy")
        self.assertEqual(self.cli("list"), "alpha")
        self.second.mkdir()
        (self.second / "README.md").touch()
        self.cli("archive", "init", self.second, success=False)
        self.assertFalse((self.second / ".contexts.json").exists())
        self.assertEqual(resolve_archive().root, self.first)

    def test_bad_manifest_or_config_never_silently_redirects_writes(self):
        self.cli("archive", "init", self.first)
        manifest = self.first / ".contexts.json"
        manifest.write_text('{"format":"contexts","version":999}')
        self.cli("archive", "init", self.first, success=False)
        self.cli("new", "skip", success=False)
        manifest.unlink()
        manifest.symlink_to(self.home / "other.json")
        self.cli("archive", "init", self.first, success=False)
        (self.home / ".config/contexts/active.json").write_text("{}")
        self.cli("new", "skip", success=False)
        self.assertFalse((self.home / ".local").exists())
        self.cli("archive", "init", self.second)
        self.assertEqual(self.cli("archive", "path"), str(self.second))

    def test_viewer_uses_archive_only_and_hook_capture_is_separate(self):
        self.cli("archive", "init", self.first)
        os.environ["CODEX_HOME"] = str(self.home / "native")
        with patch("contexts.viewer.serve_library", return_value=0) as serve:
            self.cli("viewer")
            self.assertEqual(serve.call_args.args[:2], (self.first, None))
            self.cli("viewer", "--codex-home", self.home)
            self.assertEqual(serve.call_args.args[:2], (self.first, self.home))
        event = dict(session_id=SID, hook_event_name="SessionStart", cwd=str(self.home))
        self.assertEqual(run_hook(event, {"CONTEXTS_HOOK_HOST": "codex"}), {})
        self.assertFalse((self.first / ("codex-" + SID)).exists())
        data = {"story": {"title": "sample"}, "snapshot": {"root": SID}}
        (self.first / ".featured.json").write_text(json.dumps(data))
        self.assertEqual(featured_review(self.first), (SID, data["story"], data["snapshot"]))
        view = LibraryViewer(self.first, None)
        self.assertEqual(view._library()["archiveName"], self.first.name)

    def test_import_and_follower_save_metadata_into_only_the_target_archive(self):
        self.cli("archive", "init", self.first)
        native = self.home / "native"
        folder = native / "sessions"
        folder.mkdir(parents=True)
        row = dict(timestamp="2026-01-01T00:00:00Z", type="event_msg",
                   payload=dict(type="user_message", message="a task"))
        (folder / ("rollout-" + SID + ".jsonl")).write_text(json.dumps(row) + "\n")
        (native / "session_index.jsonl").write_text(json.dumps(dict(id=SID, thread_name="sample")) + "\n")
        result = json.loads(self.cli("import-codex", "--codex-home", native, "--verify"))
        self.assertEqual(result["metadata"]["threads"], 1)
        self.assertFalse(json.loads(self.cli("archive", "snapshot", "--codex-home", native))["changed"])
        self.cli("--archive", self.second, "follow-codex", "--home", native, "--once", "--all")
        self.assertEqual(resolve_archive().root, self.first)
        for archive in (self.first, self.second):
            self.assertTrue((archive / ".contexts.json").is_file())
            meta = json.loads((archive / ".codex-metadata.json").read_text())
            self.assertEqual(meta["threads"][SID]["title"], "sample")
            self.assertTrue((archive / ("codex-" + SID) / "sessions" / SID / "events.jsonl").is_file())
