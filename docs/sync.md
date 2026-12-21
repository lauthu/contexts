# Sync a private archive across machines

[Contexts](../README.md) · [Archive setup](archive.md) · [Capture sessions](capture.md)

Sync is optional. Use a dedicated private archive repository. Verify the remote and its access list yourself. Contexts checks the archive identity and pins the remote URL, but it cannot tell whether the repository is private. Journal segments preserve the original archived bytes. Anything in those records, including secrets, may reach the remote and remain in Git history.

The examples use `ctx`. From the source checkout, substitute `./ctx`. Both `ctx sync --connect` and `ctx sync --verify` can transfer data. For offline verification use `ctx archive restore` on a clean v2 archive.

Every machine runs the same CLI. A Git remote on `main` is the only transport. Each machine keeps a full local copy including the sessions it imports from other machines. Only one collector should own a given native source at a time, including on shared home directories. You can generate an AI review on another machine while its source session keeps growing.

## Upgrade an existing Git archive

Back up the entire directory, including ignored files and hidden metadata. Keep the source checkout outside the archive. Use a standalone Git checkout on branch `main` with a matching private `origin` and a clean staging area. Save any hand-edited reading views separately. Run these commands on the first machine.

```sh
ctx archive status
ctx archive migrate       # Local commit only. Keeps the parent and all live journals.
ctx archive restore       # Offline verification and local view reconstruction
```

Migration checks the committed log prefix and projects complete JSONL records into a fresh Git tree. An interruption during the branch transition can be recovered by rerunning `ctx archive migrate`. The previous commit remains available with the original local paths. To inspect that version, use a separate clone. Avoid switching branches, cleaning ignored files or pulling an upgrade into a running legacy archive. Its ignored files include unsent events.

## Join an existing v2 archive

On each additional machine, set `private_repository` to the URL of the private archive repository. Clone into a new directory. Use a separate clone for an offline restore test.

```sh
git clone "$private_repository" ~/ContextArchives/work
ctx --archive ~/ContextArchives/work archive restore
ctx archive use ~/ContextArchives/work
```

For offline browsing, stop here. Copy the optional [language profile](archive.md#personalize-archive-output) separately.

## Connect and sync

Verify the selected archive with `ctx archive status`. In that archive, check that `origin` fetches from and pushes to the intended private repository on `main`. Readers of that repository will have access to archived content and Git history.

When ready to transfer data, run `ctx sync --connect` once on each machine. It pins the remote and archive ID locally and **syncs immediately**. Use `ctx sync` for later transfers. To move recording to another machine, sync the old one and then the new one before continuing work.

## What gets synced

The root `.contexts.json` keeps its existing ID and local reader contract. `portable/format.json` marks the Git format as version 2. Git tracks the following projection along with the archive identity and repository documentation.

| Path under `portable/` | Content |
| --- | --- |
| `sessions/<context>/<session>/events/` | Manifest and numbered JSONL segments preserving exact bytes, IDs and sequence numbers |
| `contexts/<context>/` | Context Markdown and optional Claude session tree |
| `threads/<thread>/metadata.json` | Codex title, creation time, parent and turn ownership |
| `threads/<thread>/review/` | Saved session, task, stage and subagent reviews and incremental workflow receipt |
| `featured.json` | Optional curated snapshot and story |

Segments target 4 MiB. A single event can occupy a standalone segment up to 64 MiB. Only the last segment may grow. Each manifest records inclusive event ranges, sizes and SHA-256 digests for segments and the whole journal. The [live archive paths](archive.md#archive-layout-and-durability) remain available for plugins, evidence links and the viewer. Reading Markdown and indexes can be rebuilt locally. The export excludes the local checkpoint, locks and service state. It does not redact secrets from archived content. AI reviews require an explicit command or confirmation in the Viewer.

## Sync and recovery

`ctx sync` fetches the remote tip, validates the archive identity and paths, imports longer exact journal prefixes and merges sidecars against the last synced hashes. Changes are staged in a temporary directory with an isolated Git index. A racing push triggers a fresh fetch and replay, up to four attempts. Publication uses ordinary fast-forward pushes. Local working journals stay writable during publication. A successful push confirms delivery to the remote. Other machines see the data on their next sync.

If histories diverge or a review is edited on two machines, sync stops and preserves both versions. Inspect the live file and its counterpart in `portable/` and reconcile them before retrying. For a remote change to a review that you want to keep, first back up your local version, then copy the selected remote version to the live path. Deletions require separate manual handling. Use `ctx sync --verify` for a full online check or `ctx archive restore` for an offline check. Neither generates AI summaries.

## Background operation

The daemon captures **all local Codex sessions across projects**, including archived threads and subagents. To limit capture to selected threads, use the [follower](capture.md#follow-all-codex-sessions) instead. Stop a previous standalone follower before switching. Persistent installation uses macOS launchd or Linux systemd user services. Use a trusted host where persistent services are appropriate.

| Goal | Command |
| --- | --- |
| Capture once without Git | `ctx daemon once --no-sync` |
| Install a persistent capture-only service | `ctx daemon install --no-sync` |
| Capture and sync once | `ctx daemon once` |
| Capture and sync in the foreground | `ctx daemon run --interval 2 --sync-interval 300` |
| Install a persistent service with Git sync | `ctx daemon install` |
| Check the service | `ctx daemon status` |
| Remove the service | `ctx daemon uninstall` |

By default the service polls native logs every two seconds and syncs every five minutes using noninteractive Git access. It retries failed syncs with backoff while recording continues locally.

Only run one daemon per archive directory. Provide `--codex-home` when the source lives outside the default Codex directory. Claude Code archives imported with `ctx import-claude` participate in Git sync. Automatic discovery currently follows Codex.

For a shared filesystem, verify that the mount supports cross-host advisory locks on regular files. The daemon and Git sync each hold a separate process lock. In `daemon status`, `host` identifies the reporting machine, `running` reflects the process lock, and `installed` refers to a launchd or systemd unit on the current machine. A daemon started through a cluster scheduler can be running with `installed: false`.

If a local native log no longer extends its recorded journal, the daemon preserves the journal and writes a separate normalized snapshot to `.contexts-local/conflicts/<session-id>/<sha256>.jsonl`. These snapshots stay on that machine. The daemon reports them under `capture.quarantined` separately from successful checks, retries when either file changes, and continues syncing the canonical archive. `daemon once` returns a nonzero exit code while conflicts remain. Back up both histories before manual reconciliation. Replacing existing events may invalidate review references.
