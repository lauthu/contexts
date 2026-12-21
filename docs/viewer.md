# Use the Viewer

[Contexts](../README.md) · [Chat instructions](agents.md) · [AI reviews](reviews.md)

Ask your agent to open the Viewer for the selected archive. To start it yourself, run the command below, using `./ctx` from a source checkout.

```sh
ctx viewer --port 8765
```

Open the address printed in the terminal. The page and API listen on loopback without a login. Use a trusted machine and keep the port private. All web assets are local. Use `--port 0` to choose a free port.

## Navigate a session

Select **Sessions** or press **⌘ K** or **Ctrl K**. Search by title, ID or subagent name, filter by client, then expand a context to choose a session. **Locate** clears filters and finds the current session.

**Choose a recording.** Codex sessions open the **Native log** by default. If a session also has plugin events, open **Data sources** in the top bar to switch to **Plugin hooks**. Sessions recorded only by hooks open directly. Links to a specific recording keep that source and its event references. Claude Code sessions keep their log and input history selector.

**Follow the timeline.** Read from top to bottom. The left outline highlights the current phase as you scroll. Select a dot or title to jump to that phase, or use the phase selector on narrow screens. Times use Asia/Shanghai. User inputs are blue, main agent messages are teal and subagent work is purple. Expand a group of tool or session events to inspect individual log entries in order.

## Follow a subagent

Select a subagent name to follow one worker. **Next reply** and **Assignment** connect tasks to recorded replies. Follow-ups during an open turn can share one reply. The Viewer uses the recorded recipient when available and falls back to a unique worker name. An interrupted turn or a missing final reply is marked on the assignment. Search covers timeline previews, names, tool labels and event numbers.

**Inspect a worker's turn.** Expand **Work log** on an assignment or reply. It groups commands, message calls, progress updates and turn boundaries in time order. Select a row to see its original record. **Command issues** includes nonzero exit codes and failed or interrupted commands. Exit codes apply to the entire command. **File writes** recognizes literal shell redirections using `cat` with a here-document and requests just the target basenames when selected. These are attempted writes. Other tools and dynamically computed paths may be missing from this filter.

**Follow communication.** Message calls show the direction of communication when available. Explicitly canceled sends are marked **Unsent**. A call alone cannot establish delivery. Some archives omit the assignment or message body. The viewer retains the available timestamps, participants and evidence links. Use **Copy link** to bookmark this filter locally. Links may contain session IDs and work only with a Viewer serving the same archive.

## Check a summary against the log

Open **Session summary** for goals, results and recorded status. Expand **Phase notes** or **Phase review** beside a phase title for details and supporting events. The automatic review uses visible activity from the selected source. New requests to the main agent usually start a phase. Longer sessions also use delegation, tool activity and progress updates to identify phases.

**Inspect original records.** Select an event number, log row or citation. Press **Esc** or use the browser's Back button to return to your reading position. For the full event log, select the event count in the session header. It lists records newest first, 30 per page, with phase, agent and type filters. **Copy link** in the log preserves those filters and the page. Copy from the original record dialog to link to one event.

**Refresh a running session.** Use **Refresh session** in the top bar for new activity and **Refresh** in **Sessions** to discover sessions. A **Latest** link reopens the current version, so event positions can shift. While a page is open, the viewer uses a consistent version for events and details. It checks content when reopening an event and asks you to refresh if the version expires or the record changes.

## Review a session in the Viewer

Open a Codex main session under **Native log** → **Latest**. The outline shows **Timeline** with automatic phases until a task review is available. Select **Generate AI review** above the outline, or above the session on narrow screens. Check the session and summary language in the dialog before confirming.

This runs the same workflow as `ctx review`. The Viewer needs a signed-in `codex` on its PATH. Codex receives selected excerpts from the session and its subagents. Task grouping, stage selection and individual stages can each consume model usage. Browsing, refreshing and canceling the confirmation do not call a model.

Keep the Viewer server running. You can switch sessions or reload the page while Codex works. The Viewer tracks progress for each session and opens **Tasks** when the review finishes. Expand a task or stage to see its timeline and follow numbered citations to original events.

**Find user follow-ups.** The blue `+N` in the outline counts user inputs after the opening request for that task. A flag marks tasks with a **Mid-turn** input, a follow-up sent during the same recorded turn as an earlier request in that task. Select **Follow-ups** beside a task title to preview the messages, then select one to jump to its position in the timeline. Subagent messages and unreviewed events are excluded. These markers also work on saved reviews without another model call.

**AI reviewed** shows coverage or the number of new events. Confirm **Update review** to process new activity or finish a partial review. An unchanged, completed review is reused. If generation fails, refresh the session to see any verified summaries already saved. The Viewer never retries a model call automatically. If saved evidence no longer matches, inspect the archive before explicitly rebuilding with `ctx review --refresh '<thread UUID>'`.

## Present a curated snapshot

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
