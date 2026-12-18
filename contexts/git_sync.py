"""Git-only peer transport. Live journals never participate in a Git checkout."""

from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from . import archive, portable
from .store import _DIRECTORY, _encode, _prepare_root


_IGNORE = b"""# Private archive. Track only the managed portable projection.
*
!/.contexts.json
!/.gitignore
!/.gitattributes
!/README.md
!/portable/
!/portable/**
"""
_BASE = {".contexts.json", ".gitignore", ".gitattributes", "README.md"}
_BRANCH = "refs/heads/main"
_FETCH = "refs/remotes/origin/main"


class GitError(RuntimeError):
    """Do not log remote URLs, auth prompts or transcript text."""


def _git(root, *args, overlay=None, raw=False):
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", LC_ALL="C")
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY"):
        env.pop(key, None)
    if overlay is not None:
        env.update(GIT_DIR=str(root / ".git"), GIT_WORK_TREE=str(overlay),
                   GIT_INDEX_FILE=str(overlay.parent / "index"))
    try:
        r = subprocess.run(["git", *args], input=b"", capture_output=True, env=env,
                           cwd=overlay or root, timeout=300)
    except subprocess.TimeoutExpired:
        raise GitError(f"Git {args[0]} timed out. Local records retained.") from None
    if r.returncode:
        raise GitError(f"Git {args[0]} failed ({r.returncode}). Check the branch, permissions and connection.")
    return r.stdout if raw else r.stdout.decode().rstrip("\n")


def _local(root):
    path = root / ".contexts-local"
    if path.is_symlink() or not (root / ".git").is_dir() or (root / ".git").is_symlink():
        raise ValueError("Select a standalone Git checkout with an initialized archive")
    return path


@contextmanager
def _transaction(root, *, migrating=False):
    folder = _local(root)
    _prepare_root(folder)
    fd = os.open(folder, _DIRECTORY)
    lock = None
    try:
        try:
            lock = archive._process_lock(fd)
        except BlockingIOError:
            raise ValueError("Another archive sync is in progress") from None
        if _git(root, "symbolic-ref", "HEAD") != _BRANCH:
            raise ValueError("Select the archive's main branch")
        pending = archive._read(folder / "migration.json")
        if pending and not migrating:
            raise ValueError("Finish the interrupted 'ctx archive migrate' first")
        if pending and migrating and _head(root) == pending.get("commit"):
            if _git(root, "write-tree") not in {_git(root, "rev-parse", ref + "^{tree}")
                                               for ref in ("HEAD", "HEAD^")}:
                raise ValueError("Index changed during migration")
        elif _git(root, "diff", "--cached", "--name-only", "-z"):
            raise ValueError("Archive has staged user changes, refusing to update its index")
        if not archive._identity(root):
            raise ValueError("Select an initialized archive")
        yield folder
    finally:
        if lock is not None:
            os.close(lock)
        os.close(fd)


def _binding(root):
    # Bind both URLs so changing a remote does not silently redirect private logs.
    fetch = _git(root, "remote", "get-url", "--all", "origin")
    push = _git(root, "remote", "get-url", "--push", "--all", "origin")
    if not fetch or fetch != push or "\n" in push:
        raise ValueError("Use a single matching origin for fetch and push")
    return dict(id=archive._identity(root), origin=sha256(fetch.encode()).hexdigest())


def check_config(root):
    saved = archive._read(_local(root) / "sync.json")
    if not saved or saved != _binding(root):
        raise ValueError("Git sync is not configured for this archive and origin. Review origin, then use 'ctx sync --connect'.")
    return saved


def _head(root):
    return _git(root, "rev-parse", "HEAD")


def _clean(root):
    if _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all"):
        raise ValueError("The managed Git tree has edits. Save or resolve them before sync.")


def _validate_tree(root, revision):
    names = set()
    for entry in _git(root, "ls-tree", "-rz", revision).split("\0"):
        if entry:
            meta, name = entry.split("\t", 1)
            if not meta.startswith("100644 blob ") or (name not in _BASE and
                    not (name.startswith("portable/") and portable.allowed(name[9:]))):
                raise ValueError("Unexpected entry in the remote archive. No checkout performed.")
            names.add(name)
    if not {".contexts.json", "portable/format.json"} <= names:
        raise ValueError("Remote archive needs migration")
    if json.loads(_git(root, "show", revision + ":.contexts.json")) != json.loads(portable._bytes(root / ".contexts.json")):
        raise ValueError("Archive identity mismatch")


def _advance(root, before, after):
    if before == after:
        return
    if _git(root, "merge-base", before, after) != before:
        raise ValueError("Archive histories diverged. Local data retained, manual reconciliation required.")
    _validate_tree(root, after)
    if _git(root, "diff", "--name-only", "--diff-filter=D", "--no-renames", before, after, "--", "portable/"):
        raise ValueError("Remote deletion blocked, verify the affected archive before continuing")
    _clean(root)
    _git(root, "merge", "--ff-only", "--no-edit", after)


def _candidate(root, overlay, base, *, migrate=False):
    """Construct a commit from explicitly exported files in a private index."""
    _git(root, "read-tree", "--empty" if migrate else base, overlay=overlay)
    if any(overlay.iterdir()):
        _git(root, "add", "--ignore-removal", "--force", "--", ".", overlay=overlay)
    tree = _git(root, "write-tree", overlay=overlay)
    if tree == _git(root, "rev-parse", base + "^{tree}"):
        return base
    msg = "Migrate to segmented Contexts archive v2" if migrate else "Sync archived sessions and reviews"
    return _git(root, "commit-tree", tree, "-p", base, "-m", msg)


def _migration_paths(root):
    modified = set(_git(root, "diff", "--name-only", "-z", "--", "*/sessions/*/events.jsonl").split("\0"))
    for key in _git(root, "ls-files", "-z").split("\0"):
        if not key:
            continue
        if (key not in _BASE | {".codex-metadata.json", ".featured.json", "codex-import-index.md"}
                and not re.fullmatch(r"[^/]+/(?:context\.md|\.claude-tree\.json|sessions/[^/]+/"
                                     r"(?:events\.jsonl|history\.md|handoff\.md|summary\.md|timeline\.html))", key)
                and not (key.startswith(".semantic/") and portable._REVIEW.fullmatch(key[10:]))):
            raise ValueError(f"Unrecognized tracked path: {key}. Migration stopped.")
        if not (root / key).is_file() or (root / key).is_symlink():
            raise ValueError(f"Missing or invalid archive path: {key}")
        if key in modified:
            original = _git(root, "cat-file", "blob", "HEAD:" + key, raw=True)
            with (root / key).open("rb") as stream:
                if original != stream.read(len(original)):
                    raise ValueError(f"Committed journal prefix differs: {key}")


def migrate(root):
    """Commit v2 locally, preserving the parent and all v1 files on disk."""
    with _transaction(root, migrating=True) as folder, tempfile.TemporaryDirectory(dir=folder) as tmp:
        pending = folder / "migration.json"
        if pending.exists():
            return _finish_migration(root, pending)
        _migration_paths(root)
        base = _head(root)
        overlay = Path(tmp) / "tree"
        report, current = portable.reconcile(root, overlay / "portable", migrate=True, verify=True)
        for key in _BASE - {".gitignore"}:
            raw = portable._bytes(root / key)
            if raw is not None:
                portable._put(overlay / key, raw)
        portable._put(overlay / ".gitignore", _IGNORE)
        if not (overlay / ".gitattributes").exists():
            portable._put(overlay / ".gitattributes", b"* -text\n")
        commit = _candidate(root, overlay, base, migrate=True)
        _validate_tree(root, commit)
        if _head(root) != base or _git(root, "diff", "--cached", "--name-only"):
            raise ValueError("Index or branch changed during migration")
        # Keep a recoverable intent before changing the index or branch.
        # No checkout of deleted v1 paths. They remain the active local journals.
        portable.save_checkpoint(root, current)
        portable._put(pending, _encode(dict(report, previous=base, commit=commit, published=False)))
        return _finish_migration(root, pending, overlay)


def _finish_migration(root, pending, overlay=None):
    report = archive._read(pending)
    commit, base = report["commit"], report["previous"]
    if (_head(root) not in (base, commit) or not re.fullmatch("[0-9a-f]{40,64}", commit)
            or _git(root, "rev-parse", commit + "^") != base):
        raise ValueError("Branch changed during migration. Check the local archive.")
    _validate_tree(root, commit)
    if overlay is not None:
        os.rename(overlay / "portable", root / "portable")
    elif not (root / "portable").exists():
        _git(root, "restore", "--source=" + commit, "--worktree", "--", "portable")
    portable._put(root / ".gitignore", _IGNORE)
    if not (root / ".gitattributes").exists():
        portable._put(root / ".gitattributes", b"* -text\n")
    if _head(root) != commit:
        _git(root, "update-ref", _BRANCH, commit, base)
    _git(root, "read-tree", commit)
    _clean(root)
    pending.unlink()
    return report


def restore(root):
    """Rebuild local views and verify committed journals without network access."""
    with _transaction(root):
        _clean(root)
        _validate_tree(root, "HEAD")
        report, current = portable.reconcile(root, verify=True)
        # Only exact/downloaded journals are cached. Sidecars use the hashes
        # from the Git tree, so offline verification cannot acknowledge local edits.
        portable.save_checkpoint(root, current)
        return report


def _fetch(root):
    _git(root, "fetch", "--no-tags", "origin", f"{_BRANCH}:{_FETCH}")
    return _git(root, "rev-parse", _FETCH)


def _publish(root, revision):
    _git(root, "push", "--porcelain", "origin", f"{revision}:{_BRANCH}")


def sync(root, *, connect=False, verify=False):
    """Fetch, reconcile and publish. On a racing push, replay against the winner."""
    with _transaction(root) as folder:
        _clean(root)
        _validate_tree(root, "HEAD")
        if connect:
            binding = _binding(root)
            remote = _fetch(root)
            if _git(root, "merge-base", remote, "HEAD") not in (remote, _head(root)):
                raise ValueError("Origin and local histories have diverged")
            if _git(root, "show", remote + ":.contexts.json") != _git(root, "show", "HEAD:.contexts.json"):
                raise ValueError("Origin archive ID does not match")
            portable._put(folder / "sync.json", _encode(binding) + b"\n")
        else:
            check_config(root)
            remote = _fetch(root)
        for attempt in range(4):
            local = _head(root)
            if local != remote and _git(root, "merge-base", local, remote) != remote:
                _advance(root, local, remote)
                local = remote
            with tempfile.TemporaryDirectory(dir=folder) as tmp:
                overlay = Path(tmp) / "tree"
                overlay.mkdir()
                report, current = portable.reconcile(root, overlay / "portable", verify=verify)
                commit = _candidate(root, overlay, local)
            if commit != remote:
                check_config(root)
                try:
                    _publish(root, commit)
                except GitError:
                    latest = _fetch(root)
                    if latest == remote or attempt == 3:
                        raise
                    remote = latest
                    continue
                _advance(root, local, commit)
            portable.save_checkpoint(root, current)
            return dict(report, commit=commit, published=commit != remote, retries=attempt)
