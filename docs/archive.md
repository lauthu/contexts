# Set up an archive

[Contexts](../README.md) · [Chat instructions](agents.md) · [Capture sessions](capture.md) · [Git sync](sync.md)

## Run from source

On macOS or Linux with Python 3.9+, run `./ctx` from the repository root. It uses only the Python standard library. The reference guides use `ctx` for the same command. To run it from any directory, optionally install the CLI in a virtual environment.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
```

## Start with a private directory

Keep the archive outside your source repositories and native agent logs. Treat it as sensitive. Prompts, file names, tool output and generated text can include credentials or private code, even after filtering. A local archive works without a Git remote.

A first capture can initialize the default location automatically. Check the selection before changing it.

## Choose or move an archive

| Goal | Command |
| --- | --- |
| Inspect the path, selection source, ID and sync settings | `ctx archive status` |
| Get just the path | `ctx archive path` |
| Create or adopt an archive and save the selection | `ctx archive init ~/ContextArchives/test` |
| Select an existing archive for future sessions | `ctx archive use ~/ContextArchives/work` |
| Override the selection once | `ctx --archive ~/ContextArchives/test list` |

Contexts checks these locations in order.

1. The `--archive` option, also available as `--root`
2. The `CONTEXTS_ROOT` environment variable
3. The selection saved in `~/.config/contexts/active.json`
4. The default directory `~/.local/share/contexts/default`

Absolute `XDG_CONFIG_HOME` and `XDG_DATA_HOME` paths override the standard base directories. The saved selection binds a directory to its archive ID. If you move or replace it, run `ctx archive use <new-path>` to select it again. Changing the selection leaves plugin recording settings and running services unchanged.

### Personalize archive output

The interface and default labels are in English. Messages, tool output and quotations retain their original language. To customize generated files, use the ID from `ctx archive status`. Create `~/.config/contexts/archives/<archive-id>.json` on the recording machine. If you use `XDG_CONFIG_HOME`, put the file under `$XDG_CONFIG_HOME/contexts/archives/` instead.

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

## Archive layout and durability

A **context** holds a goal and related sessions. A **session** is one recording or imported thread. Each **event** has a stable ID, a position in the session, a timestamp and the content the client exposed.

| File relative to the archive | Contents |
| --- | --- |
| `.contexts.json` | Portable format version and archive ID, with no machine-specific path |
| `.codex-metadata.json` | Thread titles, agent names, creation times, parent relationships and turn ownership |
| `<context_id>/.claude-tree.json` | Links between Claude Code sessions, subagents and input history |
| `.semantic/<session_id>.json` | A semantic review tied to a specific version of the events |
| `.semantic/<session_id>.tasks.json` | A task review with per-thread coverage, user requests and cited worker contributions |
| `.semantic/<session_id>.stages.json` | Optional stages within reviewed tasks, each with a summary and original event references |
| `.semantic/<session_id>.workflow.json` | Review language and a digest of the completed task and stage review |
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

Contexts records the visible messages, tool activity and turn boundaries the host exposes. Filtering varies by source. A journal can contain sensitive material, and the recorded history can be incomplete. If the host buffers command output, the completion event may be the first time the recorder sees it. The handoff flags tools with no completion event. A summary cannot recover missing output.

`ctx run` captures the thread it starts, including text, common tools and visible streaming updates. Use the [Codex follower](capture.md#follow-all-codex-sessions) to record subagents in their own journals.
