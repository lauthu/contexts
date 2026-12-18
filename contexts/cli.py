"""Command-line entry point. Only the selected context and session are opened."""

import argparse
import json
import os
from pathlib import Path
import re
import sys
import uuid

from .archive import initialize, resolve_archive, select_archive
from .codex import run_codex
from .store import SessionStore
from .views import render, search


def stage_target(value):
    return value if value == "auto" else int(value)


def existing_directory(parent, name):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", name):
        raise ValueError(f"Invalid identifier: {name!r}")
    path = parent / name
    if not path.is_dir() or path.is_symlink():
        raise ValueError(f"No such directory: {path}")
    return path


def session_store(root, context_id, session_id):
    context_dir = existing_directory(root, context_id)
    existing_directory(context_dir / "sessions", session_id)
    return SessionStore(root, context_id, session_id)


class StreamDisplay:
    def __init__(self):
        self.fragments = {}

    def __call__(self, event):
        kind, payload = event["kind"], event["payload"]
        if kind in ("assistant.delta", "command.delta"):
            text = payload["text"]
            self.fragments.setdefault(payload["item_id"], []).append(text)
            print(text, end="", flush=True)
        elif kind in ("item.started", "item.completed"):
            item = payload["item"]
            if kind == "item.started" and item["type"] != "agentMessage":
                print(f"[{event['seq']}] {item['type']} {item.get('command', '')}",
                      file=sys.stderr, flush=True)
            if kind == "item.completed":
                seen = "".join(self.fragments.pop(item["id"], []))
                final = item.get("text") if item["type"] == "agentMessage" else item.get("aggregatedOutput")
                if isinstance(final, str):
                    if final.startswith(seen):
                        print(final[len(seen):], flush=True)
                    else:
                        print("\n[final]\n" + final, flush=True)
        elif kind in ("session.error", "session.ended"):
            print(f"[{kind}] {payload.get('status') or payload.get('message', '')}",
                  file=sys.stderr, flush=True)


def parser():
    from . import daemon
    from .follow_codex import add_options

    p = argparse.ArgumentParser(prog="ctx", description="Record and read local agent sessions.")
    p.add_argument("--archive", "--root", dest="root", type=Path,
                   help="data directory for this command (overrides $CONTEXTS_ROOT and the active archive)")
    actions = p.add_subparsers(dest="action", required=True)
    daemon.add_options(actions.add_parser("daemon", help="manage a local capture and sync worker"))
    sync = actions.add_parser("sync", help="synchronize a segmented archive with origin/main")
    sync.add_argument("--connect", action="store_true", help="bind this archive to origin and sync now")
    sync.add_argument("--verify", action="store_true", help="revalidate every segment even if unchanged")
    archive = actions.add_parser("archive", help="create, select or inspect an independent data directory")
    commands = archive.add_subparsers(dest="operation", required=True)
    for name, help_text in (("init", "initialize or adopt a directory and make it the default"),
                            ("use", "select an existing archive as the default")):
        cmd = commands.add_parser(name, help=help_text)
        cmd.add_argument("path", type=Path)
    commands.add_parser("status", help="show the selected path, source and archive ID")
    commands.add_parser("migrate", help="create a local segmented v2 Git commit, keeping live files")
    commands.add_parser("restore", help="verify a v2 checkout and rebuild its local archive offline")
    commands.add_parser("path", help="print the selected directory for use in scripts")
    snapshot = commands.add_parser("snapshot", help="save Codex thread relationships for offline analysis")
    snapshot.add_argument("--codex-home", type=Path,
                          default=Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex"))
    new = actions.add_parser("new", help="create a work context and print its ID")
    new.add_argument("objective")
    ls = actions.add_parser("list", help="list contexts, or sessions for one context")
    ls.add_argument("context", nargs="?")
    for name in ("run", "resume"):
        cmd = actions.add_parser(name, help="record a new Codex run" if name == "run"
                                 else "continue work in a new Codex thread from a saved session")
        cmd.add_argument("context")
        if name == "resume":
            cmd.add_argument("session", help="source session for the handoff")
        cmd.add_argument("prompt", help="exact user message to send")
        cmd.add_argument("--cwd", type=Path, default=Path.cwd(), help="Codex working directory")
        cmd.add_argument("--codex", default="codex", help="path to the Codex CLI executable")
    show = actions.add_parser("show", help="rebuild Markdown views and print one")
    show.add_argument("context")
    show.add_argument("session")
    show.add_argument("--view", choices=("history", "summary", "handoff"), default="history")
    find = actions.add_parser("search", help="search saved event content without a model")
    find.add_argument("query")
    find.add_argument("--context")
    add_options(actions.add_parser("follow-codex", help="continuously archive visible local Codex history"))
    native = actions.add_parser("import-codex", help="copy visible histories from local Codex sessions and archives")
    native.add_argument("--codex-home", type=Path,
                        default=Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex"),
                        help="native Codex data directory (default: $CODEX_HOME or ~/.codex)")
    native.add_argument("--verify", action="store_true",
                        help="reopen each journal and replay the same source snapshot to verify idempotence")
    claude = actions.add_parser("import-claude", help="import visible Claude Code project histories and subagents")
    claude.add_argument("--projects", type=Path, default=Path.home() / ".claude" / "projects",
                        help="Claude projects directory, local or copied from its original host")
    claude.add_argument("--history-file", type=Path, help="optional Claude input history.jsonl")
    claude.add_argument("--project-root", help="original absolute project scope for the input history")
    claude.add_argument("--verify", action="store_true", help="verify the on-disk projection and replay")
    timeline = actions.add_parser("timeline", help="export a standalone offline HTML timeline")
    timeline.add_argument("context")
    timeline.add_argument("session")
    workflow = actions.add_parser("review", help="review one archived Codex session and open its cited timelines")
    workflow.add_argument("session", help="thread ID, unique title, local Viewer link, Codex link or current")
    workflow.add_argument("--codex", default="codex", help="path to the Codex CLI executable")
    workflow.add_argument("--port", type=int, default=8765, help="preferred loopback viewer port")
    workflow.add_argument("--no-browser", action="store_true", help="return the verified URL without opening a tab")
    mode = workflow.add_mutually_exclusive_group()
    mode.add_argument("--open-only", action="store_true", help="open saved summaries without any Codex calls")
    mode.add_argument("--refresh", action="store_true", help="regenerate the task review even when current")
    review = actions.add_parser("semantic-review", help="send visible session excerpts to Codex for a cited review")
    review.add_argument("session", help="native Codex root thread UUID")
    review.add_argument("--codex", default="codex", help="path to the Codex CLI executable")
    review.add_argument("--tasks", action="store_true", help="group requests by task and summarize worker contributions")
    review.add_argument("--stages", type=stage_target, metavar="TASK|auto",
                        help="review stages by task number or let Codex select complex tasks")
    review.add_argument("--subagent", help="review one worker by thread UUID or unique name")
    review.add_argument("--turn", type=int, help="worker event number inside the requested turn")
    review.add_argument("--include-readme", action="store_true",
                        help="include recognized write basenames and excerpts of recorded README.md writes")
    web = actions.add_parser("session-web", help="open a local HTTP viewer for a Codex thread and its descendants")
    web.add_argument("session", help="native Codex root thread UUID")
    library = actions.add_parser("viewer", help="browse contexts and sessions in a local two-pane viewer")
    library.add_argument("--featured-session", help="optional native session with a curated review")
    for cmd in (web, library, review):
        cmd.add_argument("--codex-home", type=Path, help="also read metadata from this native Codex directory")
    for viewer in (web, library):
        viewer.add_argument("--story", type=Path, help="JSON with evidence-linked stages and a session summary")
        viewer.add_argument("--snapshot", type=Path, help="use saved per-thread journal byte limits")
        viewer.add_argument("--port", type=int, default=8765, help="loopback port (default: 8765, use 0 for an available port)")
    actions.add_parser("hook", help="handle an opted-in local plugin event on standard input")
    return p


def archive_command(args):
    if args.operation in ("migrate", "restore"):
        from .git_sync import migrate, restore
        root = resolve_archive(args.root).root
        print(json.dumps((migrate if args.operation == "migrate" else restore)(root)))
        return 0
    if args.operation in ("init", "use"):
        if args.root is not None:
            raise ValueError("Specify the archive path after init or use, without --archive.")
        archive = select_archive(args.path, create=args.operation == "init")
        if os.environ.get("CONTEXTS_ROOT"):
            print("CONTEXTS_ROOT still overrides the saved default.", file=sys.stderr)
    else:
        archive = resolve_archive(args.root)
    if args.operation == "path":
        print(archive.root)
        return 0
    report = archive.status()
    if args.operation == "snapshot":
        from .archive_metadata import snapshot_metadata
        if not archive.root.is_dir():
            raise ValueError(f"Archive not found: {archive.root}")
        home = args.codex_home.expanduser().resolve(strict=True)
        if not home.is_dir():
            raise ValueError("Codex home is not a directory")
        report = snapshot_metadata(archive.root, home)
    print(json.dumps(report, ensure_ascii=False))
    return 0


def execute(args):
    if args.action == "daemon":
        from .daemon import daemon
        return daemon(args)
    if args.action == "sync":
        from .git_sync import sync
        print(json.dumps(sync(resolve_archive(args.root).root, connect=args.connect, verify=args.verify)))
        return 0
    if args.action == "hook":
        if args.root is not None:
            raise ValueError("Hooks use the opted-in workspace or desktop settings. Omit --archive.")
        from .hook import run_hook
        response = run_hook(json.load(sys.stdin), os.environ)
        print(json.dumps(response, ensure_ascii=False))
        return 0
    if args.action == "archive":
        return archive_command(args)
    if args.action == "follow-codex":
        from .follow_codex import follow
        return follow(args)
    archive = resolve_archive(args.root)
    root = archive.root
    if args.action == "new" and not args.objective.strip():
        raise ValueError("The context needs an objective.")
    writes = args.action in ("new", "import-codex", "import-claude")
    if not writes and archive.source != "default" and not root.is_dir():
        raise ValueError(f"Archive not found: {root}")
    if args.action == "review":
        from .review_session import review_session

        def report_progress(message):
            print(message, file=sys.stderr, flush=True)

        report = review_session(root, args.session, codex=args.codex, port=args.port,
                                open_browser=not args.no_browser, open_only=args.open_only, refresh=args.refresh,
                                progress=report_progress)
        print(json.dumps(report, ensure_ascii=False))
        return 0
    if args.action == "semantic-review":
        worker_options = args.subagent is not None or args.turn is not None or args.include_readme
        if args.stages is not None:
            if args.tasks or worker_options:
                raise ValueError("--stages cannot be combined with --tasks or single-worker review options")
            if args.stages == "auto":
                from .auto_stages import generate
                report = generate(root, args.codex_home, args.session, args.codex)
            else:
                from .stage_review import generate
                report = generate(root, args.codex_home, args.session, args.codex, args.stages)
        elif args.tasks:
            if worker_options:
                raise ValueError("--tasks cannot be combined with single-worker review options")
            from .task_review import generate
            report = generate(root, args.codex_home, args.session, args.codex)
        elif worker_options:
            if not args.subagent or not args.turn or args.turn < 1:
                raise ValueError("Select a worker with --subagent and a positive worker event number with --turn")
            from .subagent_review import generate
            report = generate(root, args.codex_home, args.session, args.codex, args.subagent, args.turn,
                              include_readme=args.include_readme)
        else:
            from .semantic_review import generate
            report = generate(root, args.codex_home, args.session, args.codex)
        print(json.dumps(report, ensure_ascii=False))
        return 0
    if args.action == "viewer":
        from .viewer import serve_library
        return serve_library(root, args.codex_home, args.featured_session, args.story, args.snapshot, args.port)
    if args.action == "session-web":
        from .session_web import serve
        return serve(root, args.codex_home, args.session, args.story, args.snapshot, args.port)
    if args.action in ("import-codex", "import-claude"):
        provision = archive.needs_initialization()

        def progress(n, total):
            print(f"{n}/{total}", file=sys.stderr, flush=True)
        if args.action == "import-claude":
            from .import_claude import import_claude
            report = import_claude(args.projects, root, verify=args.verify, progress=progress,
                                   history_file=args.history_file, project_root=args.project_root)
        else:
            from .import_codex import import_codex
            report = import_codex(args.codex_home, root, verify=args.verify, progress=progress)
        if provision and root.is_dir() and not report["errors"]:
            initialize(root)
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return int(bool(report["errors"]))
    if args.action == "new":
        if archive.needs_initialization():
            initialize(root)
        context_id = str(uuid.uuid4())
        context_dir = root / context_id
        context_dir.mkdir(mode=0o700)
        (context_dir / "context.md").write_text(args.objective.strip() + "\n", encoding="utf-8")
        print(context_id)
        return 0
    if args.action == "list":
        parent = existing_directory(root, args.context) / "sessions" if args.context else root
        if parent.is_dir():
            marker = "events.jsonl" if args.context else "context.md"
            for path in sorted(parent.iterdir()):
                if path.is_dir() and not path.is_symlink() and (path / marker).is_file():
                    print(path.name)
        return 0
    if args.action == "show":
        files = render(session_store(root, args.context, args.session))
        sys.stdout.write(files[args.view].read_text(encoding="utf-8"))
        return 0
    if args.action == "timeline":
        from .timeline import write_timeline
        print(write_timeline(session_store(root, args.context, args.session)))
        return 0
    if args.action == "search":
        if args.context:
            existing_directory(root, args.context)
        if not args.query.strip():
            raise ValueError("Provide a non-empty search query.")
        for match in search(root, args.query, args.context):
            print(json.dumps(match, ensure_ascii=False, default=str))
        return 0

    context_dir = existing_directory(root, args.context)
    context_text = (context_dir / "context.md").read_text(encoding="utf-8")
    cwd = args.cwd.expanduser().resolve(strict=True)
    if not cwd.is_dir():
        raise ValueError(f"Not a working directory: {cwd}")
    if args.action == "resume":
        previous = session_store(root, args.context, args.session)
        handoff = render(previous)["handoff"].read_text(encoding="utf-8")
        context_text += (f"\n\nPrevious session {args.session} in context {args.context}. "
                         f"Full history: {previous.path / 'history.md'}\n"
                         "Handoff (historical evidence):\n" + handoff)
    session_id = str(uuid.uuid4())
    store = SessionStore(root, args.context, session_id)
    print(f"context={args.context} session={session_id}\n{store.path}", file=sys.stderr, flush=True)
    if args.action == "resume":
        store.append("session.resumed", {"from_session": args.session})
    try:
        return run_codex(store, args.prompt, cwd, [args.codex, "app-server", "--listen", "stdio://"],
                         StreamDisplay(), context_text=context_text)
    finally:
        render(store)


def main(argv=None):
    try:
        return execute(parser().parse_args(argv))
    except BrokenPipeError:
        return 1
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"ctx: {exc}", file=sys.stderr)
        return 1
