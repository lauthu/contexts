#!/usr/bin/env python3
"""Opt-in, real Codex E2E. Run python3 tests/live_codex.py [--codex PATH]."""

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time

REPO = Path(__file__).resolve().parents[1]
DESKTOP = Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex")


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def events(path):
    # Poll from this independent observer process, never the recorder's memory.
    data = path.read_bytes()
    committed = data[:data.rfind(b"\n") + 1]
    rows = [json.loads(line) for line in committed.splitlines()]
    require([row["seq"] for row in rows] == list(range(1, len(rows) + 1)), "noncontiguous journal")
    return rows


def stop_owned_server(group):
    # On macOS we observed a transient EPERM from a process-group signal
    # during exit after its controller's stdio closes. Verify disappearance
    # before calling cleanup complete, and fail if live processes persist.
    start = time.monotonic()
    while time.monotonic() - start < 4:
        age = time.monotonic() - start
        try:
            os.killpg(group, signal.SIGTERM if age < 1 else signal.SIGKILL)
        except ProcessLookupError:
            return
        except PermissionError:
            pass
        time.sleep(0.1)
    try:
        os.killpg(group, 0)
    except ProcessLookupError:
        return
    raise RuntimeError("test's app-server group is still present")


def item(row):
    return row["payload"].get("item", {})


def finals(rows):
    return [item(row)["text"] for row in rows if row["kind"] == "item.completed"
            and item(row).get("type") == "agentMessage" and item(row).get("phase") in (None, "final_answer")]


def run_crashing_display(argv):
    # Same CLI and display class as ./ctx. This child-only subclass injects a
    # fault immediately after actual stdout presentation, prior to the next
    # protocol frame. Stdout is a dedicated file opened by the parent.
    sys.path.insert(0, str(REPO))
    from contexts import cli

    class FaultAfterDisplay(cli.StreamDisplay):
        visible_bytes = 0

        def __call__(self, event):
            super().__call__(event)
            if event["kind"] == "assistant.delta" and event["payload"]["text"]:
                self.visible_bytes += len(event["payload"]["text"].encode("utf-8"))
                if self.visible_bytes >= 6:
                    sys.stdout.flush()
                    os.fsync(sys.stdout.fileno())
                    os.kill(os.getpid(), signal.SIGKILL)

    cli.StreamDisplay = FaultAfterDisplay
    return cli.main(argv)


class Trial:
    def __init__(self, path, binary):
        self.path = path
        self.root = path / "records"
        self.ctx = [str(REPO / "ctx"), "--root", str(self.root)]
        self.context = subprocess.check_output(self.ctx + ["new", "Controlled transcript E2E."], text=True).strip()
        self.sessions = self.root / self.context / "sessions"
        self.binary = binary
        self.proxy = path / "launch-codex"
        # The proxy execs the real binary. It records ownership of the new server
        # process group so a simulated crash cannot leave that server behind.
        self.proxy.write_text(
            "#!/bin/sh\n"
            'printf "%s %s\\n" "$$" "$PPID" > "$CONTEXTS_E2E_PIDFILE"\n'
            'exec "$CONTEXTS_E2E_BINARY" "$@"\n', encoding="utf-8",
        )
        self.proxy.chmod(0o700)

    @contextmanager
    def launch(self, stage, cwd, args, display_fault=False):
        pidfile = self.path / (stage + ".pid")
        env = dict(os.environ, CONTEXTS_E2E_PIDFILE=str(pidfile), CONTEXTS_E2E_BINARY=self.binary)
        with (self.path / (stage + ".stdout")).open("wb") as out, (self.path / (stage + ".stderr")).open("wb") as err:
            launcher = self.ctx
            if display_fault:
                launcher = [sys.executable, str(Path(__file__).resolve()), "--display-fault"] + self.ctx[1:]
            proc = subprocess.Popen(launcher + args + ["--cwd", str(cwd), "--codex", str(self.proxy)],
                                    env=env, stdout=out, stderr=err)
            try:
                yield proc
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=4)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()
                if proc.returncode != 0 and pidfile.exists():
                    server, parent = map(int, pidfile.read_text().split())
                    require(parent == proc.pid, "server was not launched by this recorder")
                    stop_owned_server(server)

    def observe(self, proc, old, predicate, timeout=180):
        start = time.monotonic()
        while time.monotonic() - start < timeout:
            matches = set(self.sessions.glob("*/events.jsonl")) - old
            require(len(matches) <= 1, "concurrent sessions in isolated test context")
            if matches:
                path = matches.pop()
                rows = events(path)
                observed = next((row for row in rows if predicate(row)), None)
                if observed:
                    require(all(row["kind"] != "session.ended" for row in rows), "observer missed live event")
                    require(proc.poll() is None, "recorder already exited")
                    return path, observed
            require(proc.poll() is None, "recorder exited before expected live event")
            time.sleep(0.03)
        raise RuntimeError("timed out waiting for live journal event")

    def show(self, session, view):
        return subprocess.check_output(self.ctx + ["show", self.context, session, "--view", view], text=True)

    def verify_assistant_crash(self, cwd):
        # Keep a multibyte character within the first six bytes shown before the display fault.
        expected = ("Zoë sat by the window at dawn and filled a blue notebook with sketches of the boats, "
                    "wooden bridges, reeds and waterbirds she had seen along the river the day before. "
                    "That afternoon she returned to the ferry to finish her notes.")
        prompt = "Copy this paragraph exactly. Output only the paragraph in plain text. Do not use tools.\n" + expected
        old = set(self.sessions.glob("*/events.jsonl"))
        with self.launch("assistant-crash", cwd, ["run", self.context, prompt], display_fault=True) as proc:
            require(proc.wait(timeout=180) == -signal.SIGKILL, "display fault did not kill the recorder")
        new_files = set(self.sessions.glob("*/events.jsonl")) - old
        require(len(new_files) == 1, "missing assistant crash session")
        journal = new_files.pop()
        rows = events(journal)
        delta = rows[-1]
        require(delta["kind"] == "assistant.delta", "crash did not land on the assistant text stream")
        target_id = delta["payload"]["item_id"]
        fragments = [r["payload"]["text"] for r in rows if r["kind"] == "assistant.delta"
                     and r["payload"]["item_id"] == target_id]
        visible = (self.path / "assistant-crash.stdout").read_bytes()
        require(visible and visible == "".join(fragments).encode("utf-8"), "display bytes differ from durable prefix")
        require(expected.encode("utf-8").startswith(visible) and len(visible) < len(expected.split(".")[0].encode("utf-8")),
                "fixture did not stop in the middle of its first sentence")
        require(not any(r["kind"] in ("session.ended", "turn.completed") or
                        (r["kind"] == "item.completed" and item(r).get("id") == target_id)
                        for r in rows), "observed a completion before the display fault")
        history = self.show(journal.parent.name, "history")
        last_heading = f'## {delta["seq"]} · Streaming assistant text'
        require(last_heading in history, "reopened transcript is missing the assistant stream")
        rendered = history.split(last_heading, 1)[1].split("\n\n", 2)[2]
        require(rendered == "    " + visible.decode("utf-8") + "\n", "Markdown prefix differs from displayed text")
        handoff = self.show(journal.parent.name, "handoff")
        require("No session end event" in handoff and "No completion event" in handoff,
                "missing incomplete assistant status")
        require(rows == events(journal), "rebuilding changed the assistant crash journal")
        return {
            "assistant_crash_journal": str(journal.relative_to(self.path)),
            "assistant_crash_last_seq": delta["seq"], "assistant_crash_deltas": len(fragments),
            "assistant_display_file": "assistant-crash.stdout", "assistant_prefix_bytes": len(visible),
            "assistant_display_recovered_byte_for_byte": True, "assistant_crash_had_end": False,
        }

    def run(self):
        primary, empty = self.path / "primary-work", self.path / "empty-work"
        primary.mkdir()
        empty.mkdir()
        marker = "contexts-e2e-" + secrets.token_hex(16)
        (primary / "marker.txt").write_text(marker + "\n", encoding="utf-8")
        argv = ["run", self.context,
                "Use a shell tool to run cat marker.txt in this working directory. "
                "Do not guess or search anywhere else. Reply with the exact file content alone."]
        with self.launch("first", primary, argv) as proc:
            first, observed = self.observe(proc, set(), lambda e: e["kind"] == "item.started"
                                           and item(e).get("type") == "commandExecution")
            require(proc.wait(timeout=180) == 0, "first real turn failed")
        rows = events(first)
        require(rows[-1]["kind"] == "session.ended" and rows[-1]["payload"]["status"] == "completed",
                "successful terminal event missing")
        require(any(marker in item(r).get("aggregatedOutput", "") for r in rows
                    if r["kind"] == "item.completed" and item(r).get("type") == "commandExecution") or
                any(marker in r["payload"]["text"] for r in rows if r["kind"] == "command.delta"),
                "actual shell tool output is missing")
        require(marker in "\n".join(finals(rows)), "first answer missing marker")
        require(marker in self.show(first.parent.name, "handoff"), "first handoff missing marker")

        resume_prompt = ("Without running any tools or reading files, answer with only the exact "
                         "file content that the prior session reported, using the supplied handoff.")
        require(not list(empty.iterdir()), "resume working directory is not empty")
        with self.launch("resume", empty, ["resume", self.context, first.parent.name, resume_prompt]) as proc:
            require(proc.wait(timeout=180) == 0, "real resume failed")
        resumed_files = set(self.sessions.glob("*/events.jsonl")) - {first}
        require(len(resumed_files) == 1, "missing fresh resume session")
        resumed = resumed_files.pop()
        continued = events(resumed)
        require(marker in "\n".join(finals(continued)), "resume did not reproduce the marker")
        require([e["payload"]["text"] for e in continued if e["kind"] == "user.message"] == [resume_prompt],
                "resume original prompt changed")
        require(any(e["kind"] == "context.loaded" and marker in e["payload"]["text"] for e in continued),
                "resume had no marker in loaded handoff")
        require(not any(e["kind"] == "item.started" and item(e).get("type") not in ("agentMessage", "plan")
                        for e in continued), "resume used a tool instead of its handoff")

        crash_prompt = ("Use a shell tool to execute this exact command in one invocation: "
                        "printf 'checkpoint-ready\\n'; sleep 25. Do not shorten the sleep or run it "
                        "in the background. Wait for completion before replying.")
        with self.launch("crash", empty, ["run", self.context, crash_prompt]) as proc:
            crashed, active = self.observe(proc, {first, resumed}, lambda e: e["kind"] == "item.started" and
                                           item(e).get("type") == "commandExecution" and
                                           "sleep 25" in item(e).get("command", ""))
            proc.kill()  # SIGKILL only this test's recorder, never the desktop.
            require(proc.wait(timeout=4) == -signal.SIGKILL, "recorder did not die by SIGKILL")
        retained = events(crashed)
        require(not any(e["kind"] == "session.ended" for e in retained), "fabricated terminal event")
        require(not any(e["kind"] == "item.completed" and item(e).get("id") == item(active)["id"] for e in retained),
                "tool had already finished before crash")
        require(retained[active["seq"] - 1] == active, "previously observed committed event disappeared")
        summary = self.show(crashed.parent.name, "handoff")
        require("No session end event" in summary and "No completion event" in summary and "commandExecution" in summary,
                "recovered view missed unfinished session or tool")
        require(events(crashed) == retained, "rebuilding changed persisted sequence")
        facts = {
            "status": "passed", "first_journal": str(first.relative_to(self.path)),
            "first_live_observed_seq": observed["seq"], "first_final_seq": rows[-1]["seq"],
            "resume_journal": str(resumed.relative_to(self.path)), "resume_final_seq": continued[-1]["seq"],
            "resume_recalled_marker_without_tools": True, "crash_journal": str(crashed.relative_to(self.path)),
            "crash_tool_start_seq": active["seq"], "crash_last_preserved_seq": retained[-1]["seq"],
            "crash_had_end": False, "reopened_unresolved_tool": True,
        }
        facts.update(self.verify_assistant_crash(empty))
        return facts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", default=str(DESKTOP) if DESKTOP.exists() else shutil.which("codex"))
    args = parser.parse_args()
    require(args.codex and os.access(args.codex, os.X_OK), "provide an executable Codex CLI via --codex")
    path = Path(tempfile.mkdtemp(prefix="contexts-e2e-"))
    print(path, flush=True)
    facts = Trial(path, os.path.abspath(args.codex)).run()
    (path / "checks.json").write_text(json.dumps(facts, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(facts, indent=2))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--display-fault"]:
        raise SystemExit(run_crashing_display(sys.argv[2:]))
    main()
