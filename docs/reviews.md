# AI reviews

[Contexts](../README.md) · [Viewer](viewer.md#review-a-session-in-the-viewer) · [Chat instructions](agents.md)

For a task review, start with an archived **native Codex main thread**. Choose **Generate AI review** in the Viewer or use the Codex skill below. A Claude Code transcript or hook recording can be browsed and searched locally. It cannot be the source for this review workflow.

**Model usage and data.** Explicit reviews send selected message excerpts and, for updates, relevant previous summaries to the model through the signed-in Codex CLI. One review may use several model calls. Browsing and reading a saved review in the Viewer use no model calls. The CLI runs in a temporary directory in ephemeral, read-only mode with the current environment and existing credentials. The agent chat you use to make a request has its own data handling and usage.

The examples use `ctx`. From a source checkout, substitute `./ctx`.

## Review one session from Codex

In a Codex chat opened in the Contexts checkout, invoke the [contexts-review skill](../.agents/skills/contexts-review/SKILL.md) with a native Codex main thread ID or a unique session title.

```text
$contexts-review Investigate search latency
```

The skill reads the selected archive. It does not import new events. To read an existing review, ask Codex to open it without generating anything. If the skill is unavailable in your project, use the [Viewer](viewer.md#review-a-session-in-the-viewer) or have your agent run one of these commands.

| Goal | Command |
| --- | --- |
| Review a session by title | `ctx review 'Investigate search latency'` |
| Review the archived thread identified by `CODEX_THREAD_ID` | `ctx review current` |
| Open a saved review without model calls | `ctx review --open-only '<thread UUID>'` |

You can also paste a Codex thread link or a local Viewer session URL. Contexts uses only the thread identity from a link. It looks in the selected archive and opens **Native log** → **Latest**. Ambiguous titles return a list of candidates before any model call.

One run summarizes the session, groups requests by objective, summarizes each task and its subagents, and asks Codex which tasks benefit from stages. It verifies citations against the archived events, starts or reuses a local Viewer for that archive and opens the task outline. Use `--no-browser` to get the verified link without opening a tab.

New or revised task summaries cover the goal, key decision, result and remaining gaps. When the evidence supports it, task and stage summaries include one to three figures with units, scope and a baseline for comparisons. Long final replies contribute excerpts from both ends to preserve results and caveats. Middle details may be omitted. Follow the citations to check the underlying report.

An unchanged completed run reuses its summaries and stage decisions. The file `.semantic/<thread UUID>.workflow.json` records the [review language](archive.md#personalize-archive-output) and a digest of the validated review. A saved task review without this record may still need stage selection.

### Update a running session

First [capture any new events](agents.md#codex) unless a follower already does this. Run the same review again, for example `$contexts-review current`. Each run freezes a separate sequence number for the main thread and every worker. Events arriving during the run appear in **New activity** and are picked up next time.

Contexts checks the earlier records and citations locally. For an append, only new visible evidence goes to Codex, together with the prior session overview, the task titles needed to route new requests and the relevant task, stage or worker summaries. An older task can resume, and a late worker report can update an earlier stage. Unaffected summaries, stage boundaries and references are reused. Routine log entries can advance coverage without a model call.

An unfinished stage pass completes before processing new events. A task with one group stays flat. Updated overviews, tasks and stages keep up to 24 citations each, preserving the first reference and the latest evidence. If validation fails, the saved review stays intact.

In `mode: incremental`, the CLI's `increment` object lists processed events, updated and created task numbers and counts of reused tasks and stages. The separate `new_events` count covers activity after the cutoff. Changing the review language or requesting `--refresh` triggers full generation. If reviewed evidence was edited or removed, inspect the archive before explicitly rebuilding.

## Review specific parts of a session

The commands below are alternatives for targeted analysis. The regular task workflow already groups requests, summarizes workers and selects stages.

### Generate a semantic review with Codex

For a recorded native Codex session, choose a paused or finished main thread and run the following command.

```sh
ctx semantic-review '<main thread UUID>'
```

Open the session's native log in the viewer. If the version selector appears, choose **Latest**. Open **Session summary**. If the page was already open, select **Refresh session**. From a curated snapshot, use **Latest summary**. When a review matches the current recording, each **Phase review** shows goal changes, key decisions, failed attempts and conclusions with citations. When the recording changes, the viewer falls back to its automatic review until you generate a new matching review.

Choose a Codex executable with `--codex` and a location for native thread metadata with `--codex-home`.

The generator uses the automatic phase boundaries and the archive's review language. It prioritizes user requests and final replies, truncating or sampling excerpts to fit the budget. It excludes raw tool output. If a phase lacks enough visible evidence, generation stops and the previous version stays in place. Missing evidence of failure is marked in the viewer. Citation checks verify the event, phase and content version. Read the cited events to judge the conclusions.

Contexts writes the result atomically to `.semantic/<main-thread-UUID>.json` in the archive. If the visible records change during generation, it rejects the stale result. Later updates hide outdated reviews until you regenerate them. Producing a review leaves the original logs and curated snapshots unchanged.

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

This makes one additional Codex call for the selected task. The input contains excerpts of visible user messages, main agent updates, replies and worker reports. The request omits raw tool records. Messages may still quote tool output. Codex groups consecutive rounds by goal, approach and findings. A long single turn can use user messages and progress updates as boundaries. The command needs at least two rounds with visible messages and a maximum of 110,000 serialized evidence characters.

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
