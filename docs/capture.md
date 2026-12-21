# Capture sessions and resume work

[Contexts](../README.md) · [Chat instructions](agents.md) · [Archive setup](archive.md) · [Viewer](viewer.md)

The examples use `ctx`. From a source checkout, substitute `./ctx`. Keep the archive outside the repository. Start with [one thread or project](agents.md) to limit what gets copied.

| Goal | Choice | Scope |
| --- | --- | --- |
| Browse past sessions | [Import](#import-existing-sessions) | All visible history in the selected source |
| Keep Codex sessions up to date | [Follow](#follow-all-codex-sessions) | Selected IDs or every local thread |
| Load a goal or handoff on startup | [Workspace hooks](#record-a-workspace) | Events the client delivers inside the configured workspace |
| Start a new recorded Codex thread | [Run or resume](#record-and-resume-work) | A new main thread, optionally with an earlier handoff |

## Import existing sessions

### Codex

This imports across projects, including archived threads. For one thread use [selective capture](agents.md#codex).

```sh
ctx import-codex --verify
```

The importer reads active and archived sessions from `$CODEX_HOME` or `~/.codex`. Use `--codex-home <path>` to choose another source. It prefers native JSONL and falls back to the historical SQLite projection for threads available only there.

Open `codex-import-index.md` in the archive to browse by month, title and archive status. Each native thread gets a context named `codex-<UUID>`. Forks retain their own thread IDs. To open a thread as a standalone timeline, run `ctx timeline codex-<UUID> <UUID>`.

The importer takes a byte snapshot of each source file when it starts reading. It defers any incomplete last line until the next import. Run the command again to pick up new events. Original timestamps and previously assigned event IDs stay stable. If the source conflicts with an imported prefix, the report identifies the session and the existing journal stays intact.

With `--verify`, Contexts reads the journal back, checks a SHA-256 digest covering event identity, timestamp, kind and content, then replays the same source range and checks that it adds zero events. The JSON report on standard output includes counts, per-thread source ranges and verification results. Progress goes to standard error.

### Claude Code

This example imports every project below the specified directory. To limit the import, supply one project transcript directory instead.

```sh
ctx import-claude --projects ~/.claude/projects --verify
```

The importer reads native JSONL for main sessions and subagents. You can use a projects directory copied from another machine. Preserve its relative paths and each session's `tool-results/` directory so the importer can resolve long tool outputs.

To include submitted prompts from `history.jsonl`, add `--history-file <file> --project-root <absolute-project-path-on-original-machine>`. In the viewer, select **Input history** for a Claude Code session. It preserves timestamps and repeated submissions, including prompts from sessions with no surviving transcript.

The JSON report lists source byte counts, SHA-256 digests, import counts and errors. Reimporting the same source preserves event IDs.

## Follow all Codex sessions

```sh
ctx follow-codex --all --interval 2
```

The follower scans `sessions/` and `archived_sessions/` for native threads, forks and subagents. It also discovers new threads as they appear. Each native journal lives under `codex-<UUID>/sessions/<UUID>/`, separate from hook recordings. Use `ctx list` to find newly discovered contexts.

The follower verifies existing records, fills gaps and then reads complete new lines at each poll. It defers partial lines. You can read `events.jsonl` while a session runs. New user input, including mid-turn corrections, and turn endings trigger a Markdown refresh in the same poll. The handoff identifies replies that predate the latest input.

- To follow specific threads, replace `--all` with one or more `--session '<UUID>'` options.
- To synchronize once and exit, add `--once`.
- To pin a background service to one archive, use `ctx --archive /absolute/path/to/archive follow-codex --all`. The older `python3 -m contexts.follow_codex --home ~/.codex --root <path> --all` command also works.

## Record and resume work

To record a new run, sign in to a local Codex CLI that supports `codex app-server --listen stdio://`. Run these commands from the project you want Codex to inspect.

```sh
work=$(pwd)
id=$(ctx new 'Understand how this project stores session history')
ctx run "$id" 'Use one command to inspect how events reach disk. Summarize the result.' --cwd "$work"
ctx list "$id"
```

Each run starts a new Codex thread. The CLI prints the context ID, session ID and directory to standard error. It displays replies and available command output after the corresponding events reach disk. Use the printed session ID to inspect or continue the work.

```sh
session='<session ID>'
ctx show "$id" "$session" --view history
ctx show "$id" "$session" --view summary
ctx show "$id" "$session" --view handoff
ctx timeline "$id" "$session"    # Print the path to a local HTML timeline
ctx search 'fsync' --context "$id"
ctx resume "$id" "$session" 'Use the handoff to list what still needs verification.' --cwd "$work"
```

`ctx resume` gives a new thread the goal, source session and latest handoff. The log keeps the new request separate from the supplied reference material. Recheck anything that depends on current code, external services or unfinished tools. You can run `show` or `timeline` in another terminal during a session to inspect everything written so far.

## Connect native clients

Hooks are optional. Use them to load a goal or handoff at startup and record callbacks such as prompts, tool inputs and tool results. Check the destination and workspace before enabling them. The plugin is separate from the [Codex review skill](reviews.md#review-one-session-from-codex).

From the checkout, package the runtime and manifests in a new directory outside your projects and archives. Keep it available while using the plugin.

```sh
marketplace="$HOME/.local/share/contexts-marketplace"
python3 scripts/package_plugin.py "$marketplace"
```

For **Codex** only, register the marketplace and install the plugin.

```sh
codex plugin marketplace add "$marketplace"
codex plugin add contexts@contexts-local
```

### Record a workspace

In the same shell, set the archive, an existing context ID from `ctx list` and the absolute path to the project. You can create a context with `ctx new 'Project goal'`. The client must inherit these settings.

```sh
export CONTEXTS_ROOT="$(ctx archive path)"
export CONTEXTS_ID="<existing context ID>"
export CONTEXTS_WORKSPACE="/absolute/path/to/opted-in-project"
# Optionally set CONTEXTS_RESUME_SESSION to the session ID to resume.
cd "$CONTEXTS_WORKSPACE"
```

- **Codex** — Start `codex`. Review and trust the plugin in `/hooks` on first use.
- **Claude Code** — Load the plugin for one session with `claude --plugin-dir "$marketplace/plugins/contexts"`.

This mode applies only to the selected workspace and its subdirectories. The plugin supplies a bounded excerpt of the goal and optional handoff to the client at startup. Coverage depends on which callbacks the client delivers. An abrupt exit can lose the last fragment shown in the native UI.

### Configure Codex desktop on macOS

This default can record Codex callbacks **across workspaces**. After installing and trusting the plugin, set a destination in `~/Library/Application Support/contexts/desktop.json`. Use the absolute path from `ctx archive path` for `records_root`.

```json
{"enabled": true, "records_root": "/absolute/path/to/records"}
```

Desktop callbacks go to `codex-<UUID>/sessions/hook-<UUID>/events.jsonl`. The stop hook generates Markdown at the end of a turn. Set `enabled` to `false` to disable this default. Explicit `CONTEXTS_*` workspace settings still select the configured work context.
