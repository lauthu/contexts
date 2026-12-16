from datetime import datetime
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest

from contexts.session_tree import build_tree


def uid(n):
    return "00000000-0000-7000-8000-" + str(n).zfill(12)


A, B, C, D = [uid(i) for i in range(1, 5)]
T0 = "2026-12-11T09:00:00.000Z"
T1 = "2026-12-11T10:00:00.000Z"
T2 = "2026-12-11T11:00:00.000Z"


class SessionTreeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        self.root, self.home = base / "records", base / "native"
        self.home.mkdir()
        self.state = sqlite3.connect(self.home / "state_5.sqlite")
        self.addCleanup(self.state.close)
        self.state.executescript("""
            CREATE TABLE threads(id, name, agent_path, created_at_ms);
            CREATE TABLE thread_spawn_edges(parent_thread_id, child_thread_id);
        """)
        for sid, name, ts, parent in [(A, "Root", T0, None), (B, "/root/worker", T1, A),
                                      (C, "/root/worker/verifier", T2, B), (D, "Elsewhere", T0, None)]:
            created = int(datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp() * 1000)
            self.state.execute("INSERT INTO threads VALUES (?,?,?,?)",
                               (sid, name, name if parent else None, created))
            if parent:
                self.state.execute("INSERT INTO thread_spawn_edges VALUES (?,?)", (parent, sid))
        self.state.commit()
        self.history = sqlite3.connect(self.home / "thread_history_1.sqlite")
        self.addCleanup(self.history.close)
        self.history.execute("CREATE TABLE thread_turns(thread_id,turn_id)")
        self.history.executemany("INSERT INTO thread_turns VALUES (?,?)", [(A, "ta"), (B, "tb"), (C, "tc")])
        self.history.commit()

    def path(self, sid):
        return self.root / ("codex-" + sid) / "sessions" / sid / "events.jsonl"

    def journal(self, sid, events):
        path = self.path(sid)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("wb") as f:
            for seq, (at, kind, payload) in enumerate(events, 1):
                event = {"seq": seq, "ts": at, "kind": kind, "payload": payload,
                         "source_id": "native-import:byte:" + str(seq) + ":test"}
                f.write(json.dumps(event).encode() + b"\n")

    def test_nested_forks_remove_copied_prefix_but_keep_own_header_and_exact_refs(self):
        self.journal(A, [(T0, "session.started", {}), (T0, "turn.started", {"turn_id": "ta"}),
                         (T0, "user.message", {"text": "fixture body"})])
        self.journal(B, [(T1, "session.started", {}), (T1, "session.started", {}),
                         (T1, "user.message", {"text": "cloned before any turn boundary"}),
                         (T1, "turn.completed", {"turn_id": "ta"}),
                         (T1, "turn.started", {"turn_id": "tb"}),
                         (T1, "item.completed", {"item": {"type": "agentMessage", "text": "selected body"}}),
                         (T1, "turn.completed", {"turn_id": "tb"})])
        self.journal(C, [(T2, "session.started", {}), (T2, "session.started", {}),
                         (T2, "turn.started", {"turn_id": "ta"}),
                         (T2, "turn.started", {"turn_id": "tb"}),
                         (T2, "turn.started", {"turn_id": "tc"}),
                         (T2, "item.started", {"item": {"type": "rolloutToolCall", "arguments": "command"}})])
        model, index = build_tree(self.root, self.home, A)
        self.assertEqual([a["parent"] for a in model["agents"]], [None, A, B])
        self.assertEqual([a["name"] for a in model["agents"]], ["Root", "worker", "verifier"])
        self.assertEqual([a["count"] for a in model["agents"]], [3, 4, 3])
        self.assertEqual([a["excludedCount"] for a in model["agents"]], [0, 3, 3])
        self.assertEqual(set(index[B]), {1, 5, 6, 7})
        self.assertEqual(set(index[C]), {1, 5, 6})
        self.assertEqual(model["eventCount"], 10)
        self.assertEqual((model["start"], model["end"]), (T0, T2))
        self.assertNotIn("body", json.dumps(model))
        self.assertEqual(model["agents"][1]["bins"][0]["kinds"]["assistant"], 1)
        self.assertEqual(model["agents"][2]["bins"][0]["kinds"]["tool"], 1)
        offset, length = index[B][6]
        with self.path(B).open("rb") as f:
            f.seek(offset)
            evidence = json.loads(f.read(length))
        self.assertEqual((evidence["seq"], evidence["payload"]["item"]["text"]), (6, "selected body"))
        # Choosing a fork as the story root also excludes its upstream turns.
        nested, nested_index = build_tree(self.root, self.home, B)
        self.assertEqual(set(nested_index[B]), set(index[B]))
        self.assertEqual(nested["agents"][0]["parent"], None)

    def test_byte_freeze_skips_partial_last_line_later_threads_and_nonpublic_records(self):
        self.journal(A, [(T0, "user.message", {"text": "fixture"}),
                         (T1, "item.completed", {"item": {"type": "agentMessage", "phase": "analysis"}}),
                         (T1, "item.completed", {"item": {"type": "reasoning"}}),
                         (T2, "user.message", {"text": "later partial"})])
        self.journal(D, [(T2, "user.message", {"text": "unrelated"})])
        snapshot = {"root": A, "capturedAt": T2, "limits": {
            A: self.path(A).stat().st_size - 3, D: self.path(D).stat().st_size}}
        model, index = build_tree(self.root, self.home, A, snapshot=snapshot)
        self.assertEqual((model["capturedAt"], model["eventCount"], set(index)), (T2, 1, {A}))
        self.assertEqual(model["agents"][0]["events"], [{"seq": 1, "at": T0, "kind": "user"}])
        with self.path(A).open("ab") as f:
            f.write(b"later bytes outside frozen capture")
        self.journal(B, [(T2, "user.message", {"text": "newly discovered"})])
        self.assertEqual((model, index), build_tree(self.root, self.home, A, snapshot=snapshot))
        snapshot["limits"][A] = self.path(A).stat().st_size + 1
        with self.assertRaisesRegex(ValueError, "missing bytes"):
            build_tree(self.root, self.home, A, snapshot=snapshot)

    def test_private_structural_markers_block_inherited_history_without_becoming_evidence(self):
        self.journal(A, [(T0, "turn.started", {"turn_id": "ta"})])
        self.journal(B, [(T1, "session.started", {}), (T1, "session.started", {"role": "developer"}),
                         (T1, "user.message", {"text": "copied public message"}),
                         (T1, "turn.started", {"turn_id": "tb"}),
                         (T1, "user.message", {"text": "private user-shaped input", "channel": "analysis"}),
                         (T1, "item.completed", {"item": {"type": "agentMessage", "role": "system"}}),
                         (T1, "user.message", {"text": "<environment_context>injected</environment_context>"}),
                         (T1, "user.message", {"text": "public input"})])
        model, index = build_tree(self.root, self.home, A)
        self.assertEqual(set(index[B]), {1, 4, 8})
        self.assertEqual(model["agents"][1]["excludedCount"], 1)

    def test_frozen_and_live_limit_reads_refuse_redirected_directories_and_hardlinks(self):
        self.journal(A, [(T0, "user.message", {"text": "fixture"})])
        path = self.path(A)
        frozen = {"root": A, "capturedAt": T0, "limits": {A: path.stat().st_size}}
        target = self.root.parent / "outside"
        path.parent.rename(target)
        path.parent.symlink_to(target, target_is_directory=True)
        for snapshot in (None, frozen):
            with self.assertRaises((OSError, ValueError)):
                build_tree(self.root, self.home, A, snapshot=snapshot)
        path.parent.unlink()
        target.rename(path.parent)
        os.link(path, self.root.parent / "alias.jsonl")
        for snapshot in (None, frozen):
            with self.assertRaisesRegex(ValueError, "invalid evidence journal"):
                build_tree(self.root, self.home, A, snapshot=snapshot)

    def test_lagging_turn_projection_uses_ancestor_turns_and_rejects_predating_rows(self):
        self.history.execute("DELETE FROM thread_turns")
        self.history.commit()
        self.journal(A, [(T0, "turn.started", {"turn_id": "ta"})])
        self.journal(B, [(T1, "session.started", {}), (T0, "user.message", {"text": "historical"}),
                         (T1, "session.started", {}), (T1, "turn.started", {"turn_id": "ta"}),
                         (T1, "turn.started", {"turn_id": "new-turn-not-projected"}),
                         (T1, "user.message", {"text": "current"})])
        model, index = build_tree(self.root, self.home, A)
        self.assertEqual(set(index[B]), {1, 5, 6})
        self.assertEqual(model["agents"][2]["events"], [])
        self.assertIsNone(model["agents"][2]["first"])


if __name__ == "__main__":
    unittest.main()
