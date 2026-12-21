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

An archive can be a local directory or a dedicated private Git repository. Local-only recording is the default. Git publication requires an explicit connection on each machine. Treat transcripts, tool outputs, indexes and reviews as private project data. Share only the source or installation package when distributing the application.

| File relative to the archive | Contents |
| --- | --- |
| `.contexts.json` | Portable format version and archive ID, with no machine-specific path |
| `.codex-metadata.json` | Thread titles, agent names, creation times, parent relationships and turn ownership |
| `<context_id>/.claude-tree.json` | Links between Claude Code sessions, subagents and input history |
| `.semantic/<session_id>.json` | A semantic review tied to a specific version of the events |
| `.semantic/<session_id>.tasks.json` | A task review with per-thread coverage, user requests and cited worker contributions |
| `.semantic/<session_id>.stages.json` | Optional stages within reviewed tasks, each with a summary and original event references |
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

## Sync a private archive across machines

Every machine runs the same CLI. A Git remote on `main` is the only transport. Each machine keeps a full local copy including the sessions it imports from other machines. Only one collector should own a given native source at a time, including on shared home directories. You can generate an AI review on another machine while its source session keeps growing.

### Upgrade an existing Git archive

Back up the entire directory, including ignored files and hidden metadata. Keep the source checkout outside the archive. Use a standalone Git checkout on branch `main` with a matching private `origin` and a clean staging area. Save any hand-edited reading views separately. Run these commands on the first machine.

```sh
ctx archive status
ctx archive migrate       # Local commit only. Keeps the parent and all live journals.
ctx archive restore       # Offline verification and local view reconstruction
ctx sync --connect        # Pin the origin and archive ID on this machine and sync now
ctx daemon install        # Start automatic capture and periodic Git sync
ctx daemon status
```

Migration checks the committed log prefix and projects complete JSONL records into a fresh Git tree. An interruption during the branch transition can be recovered by rerunning `ctx archive migrate`. The previous commit remains available with the original local paths. To inspect that version, use a separate clone. Avoid switching branches, cleaning ignored files or pulling an upgrade into a running legacy archive. Its ignored files include unsent events.

### Join an existing v2 archive

On each additional machine, use a fresh checkout. A separate clone also works for an offline restore test. Inspect the remote and its access controls before connecting. The daemon uses your existing noninteractive Git access. A private remote gives its readers access to the stored content and Git history.

```sh
git clone <private-repository> ~/ContextArchives/personal
ctx --archive ~/ContextArchives/personal archive restore
ctx archive use ~/ContextArchives/personal
ctx sync --connect
ctx daemon install
```

For offline browsing, stop after `archive use`. Copy the optional local language profile separately. When moving a recording to a new owner, sync the old machine and fetch on the new one before continuing work. The CLI never writes into the agent's native history.

### What gets synced

The root `.contexts.json` keeps its existing ID and local reader contract. `portable/format.json` marks the Git format as version 2. Git tracks the following projection along with the archive identity and repository documentation.

| Path under `portable/` | Content |
| --- | --- |
| `sessions/<context>/<session>/events/` | Manifest and numbered JSONL segments preserving exact bytes, IDs and sequence numbers |
| `contexts/<context>/` | Context Markdown and optional Claude session tree |
| `threads/<thread>/metadata.json` | Codex title, creation time, parent and turn ownership |
| `threads/<thread>/review/` | Saved session, task, stage and subagent reviews and incremental workflow receipt |
| `featured.json` | Optional curated snapshot and story |

Segments target 4 MiB. A single event can occupy a standalone segment up to 64 MiB. Only the last segment may grow. Each manifest records inclusive event ranges, sizes and SHA-256 digests for segments and the whole journal. The live paths above remain available for plugins, evidence links and the viewer. Reading Markdown and indexes can be rebuilt locally. The local checkpoint, locks, credentials and service state stay out of Git. AI reviews require an explicit command or confirmation in the Viewer.

### Sync and recovery

`ctx sync` fetches the remote tip, validates the archive identity and paths, imports longer exact journal prefixes and merges sidecars against the last synced hashes. Changes are staged in a temporary directory with an isolated Git index. A racing push triggers a fresh fetch and replay, up to four attempts. Publication uses ordinary fast-forward pushes. Local working journals stay writable during publication. A successful push confirms delivery to the remote. Other machines see the data on their next sync.

If histories diverge or a review is edited on two machines, sync stops and preserves both versions. Inspect the live file and its counterpart in `portable/` and reconcile them before retrying. For a remote change to a review that you want to keep, first back up your local version, then copy the selected remote version to the live path. Deletions require separate manual handling. Use `ctx sync --verify` for a full online check or `ctx archive restore` for an offline check. Neither generates AI summaries.

### Background operation

The daemon polls native Codex logs every two seconds and runs Git sync independently every five minutes by default. It retries failed syncs with backoff while recording continues locally. Stop a previous standalone follower before switching to the new service. The CLI supports macOS launchd and Linux systemd user services. On clusters without a service manager, use foreground mode on a persistent host or schedule `daemon once` against shared persistent storage.

```sh
ctx daemon run --interval 2 --sync-interval 300  # Foreground
ctx daemon once                                 # One capture and sync pass
ctx daemon install --no-sync                    # Optional capture-only service
ctx daemon status
ctx daemon uninstall
```

Only run one daemon per archive directory. Provide `--codex-home` when the source lives outside the default Codex directory. Claude Code archives imported with `ctx import-claude` participate in Git sync. Automatic discovery currently follows Codex.

For a shared filesystem, verify that the mount supports cross-host advisory locks on regular files. The daemon and Git sync each hold a separate process lock. Use one scheduler job per shared archive. In `daemon status`, `host` identifies the reporting machine, `running` reflects the process lock, and `installed` refers to a launchd or systemd unit on the current machine. A daemon started through a cluster scheduler can be running with `installed: false`.

If a local native log no longer extends its recorded journal, the daemon preserves the journal and writes a separate normalized snapshot to `.contexts-local/conflicts/<session-id>/<sha256>.jsonl`. These snapshots stay on that machine. The daemon reports them under `capture.quarantined` separately from successful checks, retries when either file changes, and continues syncing the canonical archive. `daemon once` returns a nonzero exit code while conflicts remain. Back up both histories before manual reconciliation. Replacing existing events may invalidate review references.

## Browse the archive

```sh
ctx viewer --port 8765
```

Open the address printed in the terminal. The page and its API listen only on the local loopback interface. All web assets are local.

**Find a session.** Select **Sessions** or press **⌘ K** or **Ctrl K**. Search by title, ID or subagent name, filter by client, then expand a context to choose a session. **Locate** clears filters and finds the current session.

**Choose a recording.** Codex sessions open the **Native log** by default. If a session also has plugin events, open **Data sources** in the top bar to switch to **Plugin hooks**. Sessions recorded only by hooks open directly. Links to a specific recording keep that source and its event references. Claude Code sessions keep their log and input history selector.

**Follow the timeline.** Read from top to bottom. The left outline highlights the current phase as you scroll. Select a dot or title to jump to that phase, or use the phase selector on narrow screens. Times use Asia/Shanghai. User inputs are blue, main agent messages are teal and subagent work is purple. Expand a group of tool or session events to inspect individual log entries in order.

**Trace an agent.** Select a subagent name to follow one worker. **Next reply** and **Assignment** connect tasks to recorded replies. Follow-ups during an open turn can share one reply. The viewer uses the recorded recipient when available and falls back to a unique worker name. An interrupted turn or a missing final reply is marked on the assignment. Search covers timeline previews, names, tool labels and event numbers.

**Inspect a worker's turn.** Expand **Work log** on an assignment or reply. It groups commands, message calls, progress updates and turn boundaries in time order. Select a row to see its original record. **Command issues** includes nonzero exit codes and failed or interrupted commands. Exit codes apply to the entire command. **File writes** recognizes literal shell redirections using `cat` with a here-document and requests just the target basenames when selected. These are attempted writes. Other tools and dynamically computed paths may be missing from this filter.

**Follow communication.** Message calls show the direction of communication when available. Explicitly canceled sends are marked **Unsent**. A call alone cannot establish delivery. Some archives omit the assignment or message body. The viewer retains the available timestamps, participants and evidence links. Use **Copy link** with the work log open to share a local link to the selected filter.

**Read the summary.** Open **Session summary** for goals, results and recorded status. Expand **Phase notes** or **Phase review** beside a phase title for the details and supporting events. The automatic review uses visible activity from the selected source. New requests to the main agent usually start a phase. Longer sessions also use delegation, tool activity and progress updates to identify phases.

**Inspect original records.** Select an event number, log row or citation. Press **Esc** or use the browser's Back button to return to your reading position. For the full event log, select the event count in the session header. It lists records newest first, 30 per page, with phase, agent and type filters. **Copy link** in the log preserves those filters and the page. Copy from the original record dialog to link to one event.

**Refresh a running session.** Use **Refresh session** in the top bar for new activity and **Refresh** in **Sessions** to discover sessions. A **Latest** link reopens the current version, so event positions can shift. While a page is open, the viewer uses a consistent version for events and details. It checks content when reopening an event and asks you to refresh if the version expires or the record changes.

### Review a session in the Viewer

Open a Codex main session under **Native log** → **Latest**. The outline shows **Timeline** with automatic phases until a task review is available. Select **Generate AI review** above the outline, or above the session on narrow screens. Check the session and summary language in the dialog before confirming.

This runs the same workflow as `ctx review`. The Viewer needs a signed-in `codex` on its PATH. Codex receives selected excerpts from the session and its subagents. Task grouping, stage selection and individual stages can each consume model usage. Browsing, refreshing and canceling the confirmation do not call a model.

Keep the Viewer server running. You can switch sessions or reload the page while Codex works. The Viewer tracks progress for each session and opens **Tasks** when the review finishes. Expand a task or stage to see its timeline and follow numbered citations to original events.

**Find user follow-ups.** The blue `+N` in the outline counts user inputs after the opening request for that task. A flag marks tasks with a **Mid-turn** input, a follow-up sent during the same recorded turn as an earlier request in that task. Select **Follow-ups** beside a task title to preview the messages, then select one to jump to its position in the timeline. Subagent messages and unreviewed events are excluded. These markers also work on saved reviews without another model call.

**AI reviewed** shows coverage or the number of new events. Confirm **Update review** to process new activity or finish a partial review. An unchanged, completed review is reused. If generation fails, refresh the session to see any verified summaries already saved. The Viewer never retries a model call automatically. If saved evidence no longer matches, inspect the archive before explicitly rebuilding with `ctx review --refresh '<thread UUID>'`.

### Generate a semantic review with Codex

For a recorded native Codex session, choose a paused or finished main thread and run the following command.

```sh
ctx semantic-review '<main thread UUID>'
```

Open the session's native log in the viewer. If the version selector appears, choose **Latest**. Open **Session summary**. If the page was already open, select **Refresh session**. From a curated snapshot, use **Latest summary**. When a review matches the current recording, each **Phase review** shows goal changes, key decisions, failed attempts and conclusions with citations. When the recording changes, the viewer falls back to its automatic review until you generate a new matching review.

**Data sent to the model.** Browsing and automatic reviews run locally. The explicit `semantic-review` command sends selected visible message excerpts from the main thread and subagents to the model through your signed-in Codex CLI. This may incur usage charges. Choose an executable with `--codex` and a location for native thread metadata with `--codex-home`. The CLI runs in a temporary directory in ephemeral, read-only mode. It ignores user configuration and uses the current process environment and existing credentials.

The generator uses the automatic phase boundaries and the archive's review language. It prioritizes user requests and final replies, truncating or sampling excerpts to fit the budget. It excludes raw tool output. If a phase lacks enough visible evidence, generation stops and the previous version stays in place. Missing evidence of failure is marked in the viewer. Citation checks verify the event, phase and content version. Read the cited events to judge the conclusions.

Contexts writes the result atomically to `.semantic/<main-thread-UUID>.json` in the archive. If the visible records change during generation, it rejects the stale result. Later updates hide outdated reviews until you regenerate them. Producing a review leaves the original logs and curated snapshots unchanged.

### Review one session from Codex

In a Codex chat opened in the Contexts checkout, invoke the [contexts-review skill](.agents/skills/contexts-review/SKILL.md) with a native Codex main thread ID or a unique session title.

```text
$contexts-review Investigate search latency
```

The same workflow is available from the CLI.

```sh
ctx review 'Investigate search latency'
ctx review current                         # Uses CODEX_THREAD_ID in a Codex chat
ctx review --open-only '<thread UUID>'     # Open the saved review without model calls
```

You can also paste a Codex thread link or a local Viewer session URL. Contexts uses only the thread identity from a link. It looks in the selected archive and opens **Native log** → **Latest**. Ambiguous titles return a list of candidates before any model call.

One run summarizes the session, groups requests by objective, summarizes each task and its subagents, and asks Codex which tasks benefit from stages. It verifies citations against the archived events, starts or reuses a local Viewer for that archive and opens the task outline. Use `--no-browser` to get the verified link without opening a tab.

New or revised task summaries cover the goal, key decision, result and remaining gaps. When the evidence supports it, task and stage summaries include one to three figures with units, scope and a baseline for comparisons. Long final replies contribute excerpts from both ends to preserve results and caveats. Middle details may be omitted. Follow the citations to check the underlying report.

Generation uses the signed-in Codex CLI and the archive's review language. It sends the visible excerpts described below and can consume model usage for task grouping, stage selection and each selected task. An unchanged completed run reuses its summaries, including decisions to keep tasks flat. The small `.semantic/<thread UUID>.workflow.json` file records the language and a digest of the validated review. A saved task review without this record may still need stage selection. Use `--refresh` to regenerate task summaries. If stage generation stops, the saved task review remains available.

#### Update a running session

Run the same command again, for example `$contexts-review current`. Each run freezes a separate sequence number for the main thread and every worker. Events arriving during the run appear in **New activity** and are picked up next time. Journals and curated snapshots remain unchanged.

Contexts checks the earlier records and citations locally. For an append, only new visible evidence goes to Codex, together with the prior session overview, the task titles needed to route new requests and the relevant task, stage or worker summaries. An older task can resume, and a late worker report can update an earlier stage. Unaffected summaries, stage boundaries and references are reused. Routine log entries can advance coverage without a model call.

An unfinished stage pass is completed before processing new events. A task with a single group stays flat. Revised overviews, tasks and stages keep up to 24 citations each, preserving the first reference and the most recent evidence. The original events remain available in the timeline. If an incremental response fails validation, the saved review stays intact and later events remain visible in **New activity**.

The CLI reports `mode: incremental`. The `increment` object lists processed events, updated and created task numbers, and counts of reused tasks and stages. The separate `new_events` count covers activity beyond that run. Changing the review language or requesting `--refresh` triggers full generation. If previously reviewed evidence was edited or removed, the command stops so you can investigate before explicitly rebuilding.

### Group a session by task

To review a native Codex session by deliverable, run this command once from the checkout.

```sh
ctx semantic-review '<main thread UUID>' --tasks
```

The command makes one explicit Codex call, which consumes model usage. It sends bounded excerpts of visible user messages, replies and worker reports. If a turn has no final report, the evidence can include a progress message or turn status. It excludes raw tool output and replaces standalone long token-like inputs with a placeholder.

If the serialized evidence exceeds 110,000 characters, Contexts shortens long worker excerpts while keeping every turn and its references. If the evidence still exceeds the limit, the command stops before calling Codex. This character limit is separate from the model's token count.

Open the latest native recording in the viewer and refresh the session. The session summary appears above a list of tasks. Select a task in the outline or expand **Timeline** beneath its summary. The timeline interleaves the task's user inputs, main agent replies, subagent activity and tools. A task that resumes later includes its follow-ups and skips unrelated work in between. You can keep several tasks open. Use the role filters or search to find specific activity across tasks.

Expand **subagents** for contribution summaries and **Work log** on an assignment or reply for the worker's steps. Select a numbered citation to open the original record. If one message has multiple source records, use **Related events** to inspect them.

Each reviewed user input belongs to one task. The viewer groups worker turns using recorded dispatches and review citations where available. For incomplete records it falls back to timing. **New activity** at the end of the outline contains events beyond the review's coverage in each thread. Repeating the command generates a replacement review of the current session. Changes to reviewed evidence invalidate the old version. Browsing never triggers generation.

### Split a long task into stages

To let Codex decide which tasks benefit from an extra level of detail, run

```sh
ctx semantic-review '<main thread UUID>' --stages auto
```

This requires a task review. With eligible tasks, the command makes one Codex call to compare task titles, summaries and short conversation excerpts, then one call per newly selected task. Codex looks for distinct experiments or changes of direction. A single experiment with many tools, workers or retries can keep one timeline. Existing valid stages are preserved. New reviews are validated and saved together. The command lists the tasks it split, preserved and left flat.

In the session outline, a stage count marks tasks with an extra level. Select one to compare the stage summaries. Other tasks open directly on their timeline. Browsing and expanding timelines do not call Codex.

After generating a task review, choose the task number in the session outline. For example, to review the third task, run

```sh
ctx semantic-review '<main thread UUID>' --stages 3
```

This makes one additional Codex call for the selected task. The input contains excerpts of visible user messages, main agent updates, replies and worker reports. Tool output stays local. Codex groups consecutive rounds by goal, approach and findings. A long single turn can use user messages and progress updates as boundaries. The command needs at least two rounds with visible messages and a maximum of 110,000 serialized evidence characters.

Refresh the latest native recording and select the task to see its stages. Expand **Timeline** under any stage to inspect its events, or open several stages together. The start and end times span the first and last recorded activity. Worker counts include all distinct subagents with events in that stage. A numbered reference opens the original event. A stage link uses the first request and the stage's opening main event, so you can reopen that exact timeline.

The stage review is stored separately. A changed task or mismatched citation hides its stages and leaves the regular task timeline available. Appending new events outside the reviewed task keeps its stages intact.

### Review a single subagent turn

Open the parent session's latest native recording. Pick the worker's thread ID or unique name and an event number from that worker's turn. For example, use the number on its reply. The assignment number on the parent thread belongs to a different journal.

```sh
ctx semantic-review '<main thread UUID>' --subagent '<worker UUID or name>' --turn 42
```

This command asks Codex to review a single closed turn. It selects visible assignment text, worker messages, command labels, exit codes and turn status. Add `--include-readme` to include recognized file-write basenames and bounded prose excerpts from literal, quoted `README.md` here-documents recorded in the commands. The command reads those excerpts from the archive without opening files in the original project. It excludes raw tool output, shell scripts and fenced code blocks. As with session reviews, selected evidence goes to the model through your signed-in Codex CLI. Browsing alone never starts generation.

Refresh the session to see **Subagent review** on the assignment and reply. **Goal**, **Approach**, **Issues** and **Outcome** link each claim to its supporting events. Missing task text calls for an explicitly inferred goal. Review claims summarize the evidence available in that turn. They do not verify reported measurements. **Work log** still opens the underlying activity.

The private archive stores these reviews in `.semantic/<main-thread-UUID>.subagents.json`. Each review covers the recorded assignments and the worker's visible events from turn start through turn end. A subsequent turn can have a separate review. Changing the reviewed records invalidates that review without discarding unrelated reviews.

### Present a curated snapshot

To offer a curated review alongside the latest events, pass the main session, story and snapshot boundaries when starting the viewer.

```sh
ctx viewer --featured-session '<main thread UUID>' --story story.json --snapshot snapshot.json
```

The viewer keeps the supplied text and phase times, then adds agent activity and event references for each phase. For a standalone view of a single session tree as it appeared at startup, run the following command.

```sh
ctx session-web '<main thread UUID>' --port 8765
```

The standalone timeline interleaves visible activity from the main thread and its descendants. Use the outline to jump to a phase, filter by role or agent and select an event to see its text, time and ID.

The standalone viewer also accepts `--story` and `--snapshot`.

- A story contains `title`, `subtitle`, `phases` and `summary`. Each phase has `title`, a timezone-aware `start`, `text` and `refs`. Each summary entry has `heading`, `text` and `refs`.
- A reference looks like `{"session":"<native UUID>","seq":42}`. The server checks that references belong to the selected tree at startup.
- A snapshot contains `root`, `capturedAt` and `limits`. Each limit is a byte offset at a complete line boundary in that thread's archived `events.jsonl`. These offsets reproduce a historical cutoff but cannot detect a same-length edit made before the first read.

## Tests

Run the unit tests from the checkout with `python3 -m unittest discover -s tests -v`.

The optional browser tests require Chrome, Node.js and `playwright-core`. They use temporary archives and mock responses to exercise navigation, filters, pagination, refresh, event links, semantic reviews and narrow screens without calling a model.

```sh
node --test tests/viewer_browser.cjs tests/semantic_browser.cjs tests/worklog_browser.cjs tests/tasks_browser.cjs
```

For an offline packaging check, install `build`, `setuptools>=61` and `wheel` in a development environment and run `python3 -I tests/package_smoke.py`. It builds a source distribution and wheel in a temporary directory, checks their contents and tests the installed CLI and web assets in a fresh virtual environment.

The optional `python3 tests/live_codex.py` test uses a real Codex client, new sessions and random test files. It checks live reads, resuming from a handoff in an empty directory and recovery after `SIGKILL` during a long command or a partial assistant reply. For the latter, it compares displayed and recovered bytes. It leaves results and test sessions in the temporary directory it prints and does not read existing chats.
