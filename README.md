# Contexts

Contexts keeps the visible history of Codex and Claude Code sessions in a local archive you control. Search past work, follow a main agent and its subagents on one timeline, or hand a task to a new thread. Summaries and reviews link back to the events that support them.

A **context** holds a goal and related sessions. A **session** is one recording or imported thread. Each **event** has a stable ID, a position in the session, a timestamp and the content the client exposed.

The application and the archive live separately. You can share the application, keep your own archive private and browse a copy on another machine without installing either agent there.

The interface and default archive labels are in English. Messages, tool output and quotations retain their original language. Rebuilding a reading view updates its labels without changing the underlying events.

## Quick start

On macOS or Linux, use Python 3.9 or later. Contexts uses only the Python standard library at runtime. From the source checkout, install the CLI in a virtual environment.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
```

You can also run `./ctx` from the checkout without installing it. The examples below use `ctx`.

Choose an archive directory outside the checkout. Each import reads **all visible history** from the selected source and leaves the source files unchanged.

```sh
ctx archive init ~/ContextArchives/personal
ctx import-codex                 # Or run ctx import-claude
ctx viewer
```

Open the local URL printed in the terminal. If you already have an archive, run `ctx --archive /path/to/archive viewer`. By default the viewer reads only that archive. Browsing works offline and does not start a model or import local history.

## Choose or move an archive

```sh
ctx archive status                          # Path, selection source and archive ID
ctx archive path                            # Print just the path for scripts
ctx archive init ~/ContextArchives/test     # Create or adopt an archive and select it
ctx archive use ~/ContextArchives/personal  # Select an existing archive
ctx --archive ~/ContextArchives/test list   # Override the selection for one command
```

Contexts checks these locations in order.

1. The `--archive` option, also available as `--root`
2. The `CONTEXTS_ROOT` environment variable
3. The selection saved in `~/.config/contexts/active.json`
4. The default directory `~/.local/share/contexts/default`

Absolute `XDG_CONFIG_HOME` and `XDG_DATA_HOME` paths override the standard base directories. The saved selection binds a directory to its archive ID. If you move or replace it, run `ctx archive use <new-path>` to select it again. Changing the selection leaves plugin recording settings and running services unchanged.

### Personalize archive output

To change the generated files for one archive, use the ID printed by `ctx archive status`. Create `~/.config/contexts/archives/<archive-id>.json` on the recording machine. If you use `XDG_CONFIG_HOME`, put the file under `$XDG_CONFIG_HOME/contexts/archives/` instead.

```json
{
  "review_language": "zh-CN",
  "labels": {
    "Session history": "Transcript",
    "Session summary": "Summary",
    "Handoff": "Next steps"
  }
}
```

`review_language` selects English (`en`, the default) or Simplified Chinese (`zh-CN`) for the next explicit semantic review. `labels` maps English labels to single-line replacements in generated Markdown, the Codex index and offline timelines. Keep all named placeholders such as `{link}` in a replacement. Missing or invalid labels fall back to English. Set the optional `lang` field to `zh-CN` for an offline timeline with Chinese labels.

The CLI, follower and plugin read this local profile when they generate files. The viewer interface stays in English. Copy the profile separately if you move the archive to another machine. Existing files remain as written until you regenerate them.

### Migrate an older `records/` directory

1. Pause any plugin or follower writing to the old directory.
2. Move the entire `records/` directory outside the checkout, including hidden files.
3. Run `ctx archive init <new-path>` to adopt it. On the original machine, run `ctx archive snapshot` to save any available Codex thread relationships.
4. Check `ctx list` and the viewer. Update any fixed paths in the desktop plugin and background services before resuming capture.

Contexts does not search the source checkout for old archives or rewrite archived events.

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

## Import existing sessions

### Codex

```sh
ctx import-codex --verify
```

The importer reads active and archived sessions from `$CODEX_HOME` or `~/.codex`. Use `--codex-home <path>` to choose another source. It prefers native JSONL and falls back to the historical SQLite projection for threads available only there.

Open `codex-import-index.md` in the archive to browse by month, title and archive status. Each native thread gets a context named `codex-<UUID>`. Forks retain their own thread IDs. To open a thread as a standalone timeline, run `ctx timeline codex-<UUID> <UUID>`.

The importer takes a byte snapshot of each source file when it starts reading. It defers any incomplete last line until the next import. Run the command again to pick up new events. Original timestamps and previously assigned event IDs stay stable. If the source conflicts with an imported prefix, the report identifies the session and the existing journal stays intact.

With `--verify`, Contexts reads the journal back, checks a SHA-256 digest covering event identity, timestamp, kind and content, then replays the same source range and checks that it adds zero events. The JSON report on standard output includes counts, per-thread source ranges and verification results. Progress goes to standard error.

### Claude Code

```sh
ctx import-claude --projects ~/.claude/projects --verify
```

The importer reads native JSONL for main sessions and subagents. You can use a projects directory copied from another machine. Preserve its relative paths and each session's `tool-results/` directory so the importer can resolve long tool outputs.

To include submitted prompts from `history.jsonl`, add `--history-file <file> --project-root <absolute-project-path-on-original-machine>`. In the viewer, select **Input history** for a Claude Code session. It preserves timestamps and repeated submissions, including prompts from sessions with no surviving transcript.

The JSON report lists source byte counts, SHA-256 digests, import counts and errors. Reimporting the same source preserves event IDs.

## Archive layout and durability

An archive can be a local directory or a private repository you manage separately. Contexts never commits or pushes it automatically. Treat transcripts, tool outputs, indexes and reviews as private project data. Share only the source or installation package when distributing the application.

| File relative to the archive | Contents |
| --- | --- |
| `.contexts.json` | Portable format version and archive ID, with no machine-specific path |
| `.codex-metadata.json` | Thread titles, agent names, creation times, parent relationships and turn ownership |
| `<context_id>/.claude-tree.json` | Links between Claude Code sessions, subagents and input history |
| `.semantic/<session_id>.json` | A semantic review tied to a specific version of the events |
| `.featured.json` | An optional featured review with `story` and `snapshot` objects |

Codex imports update thread metadata. The follower refreshes it periodically. Before copying an archive, run `ctx archive snapshot` on the original machine, optionally with `--codex-home <path>`. This updates metadata only. Without saved relationships, individual logs remain readable but some subagents may lack a parent. Use `ctx viewer --codex-home ~/.codex` to supplement the archive with local metadata for that run.

```text
<archive>/<context_id>/
  context.md                       Editable goal and constraints
  sessions/<session_id>/
    events.jsonl                   Events, source IDs, sequence numbers, timestamps and content
    history.md                     Full readable history with event references
    summary.md                     Requests, results and open issues through a specified event
    handoff.md                     A brief for the next agent
    timeline.html                  On-demand view of requests, replies, tools and interruptions
```

The recorder locks the session, appends each event and calls `fsync` before displaying it. If the process stops partway through a line, readers skip that tail and the next writer trims it. A corrupt complete record raises an error. Source IDs allow duplicate deliveries to be recognized. You can rebuild Markdown and HTML from the journal.

Contexts records the visible messages, tool activity and turn boundaries the host exposes. It filters or marks internal reasoning, system injections, binary attachments and embedded private histories. If the host buffers command output, the completion event may be the first time the recorder sees it. The handoff flags tools with no completion event. A summary cannot recover missing output.

`ctx run` captures the thread it starts, including text, common tools and visible streaming updates. Use the Codex follower below to record subagents in their own journals.

## Connect native clients

The checkout includes a local plugin for Codex and Claude Code. Export it to a fresh directory to package just the runtime and manifests. Review and enable the hooks in the client you use.

```sh
python3 scripts/package_plugin.py /tmp/contexts-marketplace
codex plugin marketplace add /tmp/contexts-marketplace
codex plugin add contexts@contexts-local
```

### Record a workspace

Set these variables in the environment inherited by the client. Desktop apps may have a different environment from your shell.

```sh
export CONTEXTS_ROOT="$(ctx archive path)"
export CONTEXTS_ID="<existing context ID>"
export CONTEXTS_WORKSPACE="/absolute/path/to/opted-in-project"
# Optionally set CONTEXTS_RESUME_SESSION to the session ID to resume.
cd "$CONTEXTS_WORKSPACE"

# In Codex, review and trust the plugin in /hooks on first use.
codex

# Alternatively, load the plugin for one Claude Code session.
claude --plugin-dir /tmp/contexts-marketplace/plugins/contexts
```

In this mode the plugin responds only within the selected workspace and its subdirectories. It supplies a bounded excerpt of reference material at startup and records tool callbacks as they arrive. Hook coverage depends on which callbacks the client delivers. An abrupt exit can lose the last fragment shown in the native UI. For direct streaming over stdio, use `ctx run`.

### Configure Codex desktop on macOS

After installing and trusting the plugin, set a default destination in `~/Library/Application Support/contexts/desktop.json`. Use the absolute path from `ctx archive path` for `records_root`. This mode works without a global `CONTEXTS_ROOT`.

```json
{"enabled": true, "records_root": "/absolute/path/to/records"}
```

Desktop callbacks go to `codex-<UUID>/sessions/hook-<UUID>/events.jsonl`. The stop hook generates Markdown at the end of a turn. Set `enabled` to `false` to disable this default. Explicit `CONTEXTS_*` workspace settings still select the configured work context.

### Follow all Codex sessions

```sh
ctx follow-codex --all --interval 2
```

The follower scans `sessions/` and `archived_sessions/` for native threads, forks and subagents. It also discovers new threads as they appear. Each native journal lives under `codex-<UUID>/sessions/<UUID>/`, separate from hook recordings. Use `ctx list` to find newly discovered contexts.

The follower verifies existing records, fills gaps and then reads complete new lines at each poll. It defers partial lines. You can read `events.jsonl` while a session runs. New user input, including mid-turn corrections, and turn endings trigger a Markdown refresh in the same poll. The handoff identifies replies that predate the latest input.

- To follow specific threads, replace `--all` with one or more `--session '<UUID>'` options.
- To synchronize once and exit, add `--once`.
- To pin a background service to one archive, use `ctx --archive /absolute/path/to/archive follow-codex --all`. The older `python3 -m contexts.follow_codex --home ~/.codex --root <path> --all` command also works.

## Browse the archive

```sh
ctx viewer --port 8765
```

Open the address printed in the terminal. The page and its API listen only on the local loopback interface. All web assets are local.

**Find a session.** The sidebar lists contexts by recent activity. Filter by client or press **⌘ K** or **Ctrl K** to search by title, ID or subagent name. Expand a context to choose a session. You can collapse subagents in the search results. **Locate** clears filters and finds the current session. Switch sources and versions in the detail pane.

**Read the overview.** The viewer builds an automatic review from the visible events in the selected source. It summarizes the goal, the main agent's reported progress or results, subagent contributions and recorded status. New requests to the main agent usually start a phase. For longer work, the viewer also considers delegation, tool activity and progress updates. It groups final replies with the work they describe. Hook-only sessions and sparse recordings show only the available evidence.

**Inspect a phase.** Open **Phases** to see which agents were active and what each did. Select an agent to narrow the view or follow a citation to the original event. **Timeline** and **Events** share the phase and agent filters. Each phase includes its start and ends just before the next phase starts. The final phase includes the last event. Events appear newest first, 30 per page, with type filters and a page selector.

**Return to a record.** Select **Copy link** to preserve the session, source, version, filters and page. Copy from the event dialog to link to one record. Press **Esc** or use the browser's Back button to return to your previous position.

**Refresh a running session.** Use **Refresh session** for new activity and **Refresh** in the sidebar to discover sessions. A **Latest** link reopens the current version, so event positions can shift. While a page is open, the viewer uses a consistent version for events and details. It checks content when reopening an event and asks you to refresh if the version expires or the record changes.

### Generate a semantic review with Codex

For a recorded native Codex session, choose a paused or finished main thread and run the following command.

```sh
ctx semantic-review '<main thread UUID>'
```

Open the session in the viewer, select **Native log** and **Latest**, then open **Semantic review**. If the page was already open, select **Refresh session**. From a curated snapshot, use **View latest semantic review**. Jump to any phase to inspect changes in goals, key decisions, failed attempts and conclusions. Follow a citation to the supporting event or open the corresponding timeline and event list.

**Data sent to the model.** Browsing and automatic reviews run locally. The explicit `semantic-review` command sends selected visible message excerpts from the main thread and subagents to the model through your signed-in Codex CLI. This may incur usage charges. Choose an executable with `--codex` and a location for native thread metadata with `--codex-home`. The CLI runs in a temporary directory in ephemeral, read-only mode. It ignores user configuration and uses the current process environment and existing credentials.

The generator uses the automatic phase boundaries and the archive's review language. It prioritizes user requests and final replies, truncating or sampling excerpts to fit the budget. It excludes raw tool output. If a phase lacks enough visible evidence, generation stops and the previous version stays in place. Missing evidence of failure is marked in the viewer. Citation checks verify the event, phase and content version. Read the cited events to judge the conclusions.

Contexts writes the result atomically to `.semantic/<main-thread-UUID>.json` in the archive. If the visible records change during generation, it rejects the stale result. Later updates hide outdated reviews until you regenerate them. Producing a review leaves the original logs and curated snapshots unchanged.

### Present a curated snapshot

To offer a curated review alongside the latest events, pass the main session, story and snapshot boundaries when starting the viewer.

```sh
ctx viewer --featured-session '<main thread UUID>' --story story.json --snapshot snapshot.json
```

The viewer keeps the supplied text and phase times, then adds agent activity and event references for each phase. For a standalone view of a single session tree as it appeared at startup, run the following command.

```sh
ctx session-web '<main thread UUID>' --port 8765
```

The timeline includes the main thread and all its descendants. Each lane counts only that thread's visible activity. Gaps represent elapsed wall time, including overnight pauses. Filter by phase or agent and select an event to see its text, time and ID.

The standalone viewer also accepts `--story` and `--snapshot`.

- A story contains `title`, `subtitle`, `phases` and `summary`. Each phase has `title`, a timezone-aware `start`, `text` and `refs`. Each summary entry has `heading`, `text` and `refs`.
- A reference looks like `{"session":"<native UUID>","seq":42}`. The server checks that references belong to the selected tree at startup.
- A snapshot contains `root`, `capturedAt` and `limits`. Each limit is a byte offset at a complete line boundary in that thread's archived `events.jsonl`. These offsets reproduce a historical cutoff but cannot detect a same-length edit made before the first read.

## Tests

Run the unit tests from the checkout with `python3 -m unittest discover -s tests -v`.

The optional browser tests require Chrome, Node.js and `playwright-core`. They use temporary archives and mock responses to exercise navigation, filters, pagination, refresh, event links, semantic reviews and narrow screens without calling a model.

```sh
node --test tests/viewer_browser.cjs tests/semantic_browser.cjs
```

For an offline packaging check, install `build`, `setuptools>=61` and `wheel` in a development environment and run `python3 -I tests/package_smoke.py`. It builds a source distribution and wheel in a temporary directory, checks their contents and tests the installed CLI and web assets in a fresh virtual environment.

The optional `python3 tests/live_codex.py` test uses a real Codex client, new sessions and random test files. It checks live reads, resuming from a handoff in an empty directory and recovery after `SIGKILL` during a long command or a partial assistant reply. For the latter, it compares displayed and recovered bytes. It leaves results and test sessions in the temporary directory it prints and does not read existing chats.
