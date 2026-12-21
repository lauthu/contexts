# Contexts

Contexts turns local **Codex** and **Claude Code** history into a searchable archive. See messages, tool calls and subagent work on one timeline. Trace a summary back to the original events or pick up a task in a new chat.

## Open your first session

Use **macOS or Linux with Python 3.9+**. Your agent needs file and shell access on the machine with your logs. No package or plugin installation is required.

**Keep your archive private.** Store it outside source repositories. Logs can contain secrets, and anything read into chat may reach the model. The local Viewer has no login. Keep its port private.

In your project chat, give the agent the path to this repo or ask it to clone [Contexts](https://github.com/lauthu/contexts) outside your project. Then paste one of these prompts.

### Codex

```text
Follow docs/agents.md in Contexts. Save only this Codex thread and open it
in the Viewer. Return the local link and counts only. Skip AI review and sync.
```

This saves a snapshot. Repeat to capture new events. For separately recorded subagents, include their thread IDs too.

### Claude Code

```text
Follow docs/agents.md in Contexts. Ask which project to open and confirm its
Claude Code transcript directory. Import only that directory. Open the Viewer
and return the local link and counts only. Skip AI review and sync.
```

This copies all sessions and subagents under the selected transcript directory. The original logs stay in place.

**Already have an archive?** Ask either agent to open your existing archive without importing anything.

## Explore the timeline

Browsing works offline. Open **Sessions** to search by title, ID or subagent. Use the outline to jump between requests. Expand **Work log** on a subagent assignment or click an event number to inspect the original record.

To continue in another chat, give the agent the context and session IDs. Ask it to [read the handoff](docs/agents.md#search-or-continue), check the current project and list the next steps.

## Get a task summary

The Viewer summarizes phases locally for both clients. **Generate AI review** groups an archived **native Codex main thread** into tasks, splits complex tasks into stages and summarizes results with citations. It sends selected excerpts and relevant prior summaries through your signed-in Codex CLI and may use several model calls.

If the [review skill](.agents/skills/contexts-review/SKILL.md) is available in your Codex chat, run this after archiving the current thread.

```text
$contexts-review current
```

You can replace `current` with a thread ID, unique title or Viewer link. Expand a task or stage to see its timeline. A flag marks mid-turn user input. **Update review** processes newly archived events and reuses unchanged work.

## Guides

[Chat instructions](docs/agents.md) · [Viewer](docs/viewer.md) · [AI reviews](docs/reviews.md) · [Archive setup](docs/archive.md) · [Imports and hooks](docs/capture.md) · [Private Git sync](docs/sync.md) · [Tests](docs/testing.md)
