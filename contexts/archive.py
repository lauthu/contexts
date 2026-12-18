"""Resolve a user-selected archive without consulting the product checkout."""

from dataclasses import dataclass
import fcntl
import json
import os
from pathlib import Path
import stat
from typing import Optional
import uuid

from .store import _DIRECTORY, _prepare_root, replace_text


_MANIFEST = ".contexts.json"


def _process_lock(directory, *, create=True):
    """Keep the local directory lock and also lock a writable file across NFS hosts.

    The caller owns both descriptors until the operation completes. A status
    probe can inspect an older archive without creating any local state.
    """
    mode = fcntl.LOCK_EX | fcntl.LOCK_NB
    fcntl.flock(directory, mode)
    flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(".process.lock", flags | (os.O_CREAT if create else 0), 0o600, dir_fd=directory)
    except FileNotFoundError:
        if not create:
            return None
        raise
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Invalid archive process lock")
        fcntl.flock(fd, mode)
        return fd
    except BaseException:
        os.close(fd)
        raise


def _xdg(name, fallback):
    path = Path(os.environ.get(name, ""))
    return path if path.is_absolute() else Path.home() / fallback


def _config():
    return _xdg("XDG_CONFIG_HOME", ".config") / "contexts" / "active.json"


def _read(path, limit=16384):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError(f"Expected a regular file: {path}")
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError(f"Oversized file: {path}")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f"Expected a JSON object: {path}")
    return data


def _write(directory, name, value):
    replace_text(directory, name, json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    os.fsync(directory)


def _identity(root):
    doc = _read(root / _MANIFEST)
    if doc is None:
        return None
    identifier = doc.get("id")
    if (doc.get("format") != "contexts" or type(doc.get("version")) is not int
            or doc["version"] != 1 or not isinstance(identifier, str)
            or str(uuid.UUID(identifier)) != identifier):
        raise ValueError(f"Unsupported or invalid archive manifest in {root}")
    return identifier


@dataclass(frozen=True)
class Archive:
    root: Path
    source: str
    identifier: Optional[str] = None

    def needs_initialization(self):
        # Populated legacy directories are only adopted by archive init.
        return not self.identifier and (self.source == "default" or not self.root.exists()
                                        or not any(self.root.iterdir()))

    def check_identity(self):
        if self.identifier and (self.root.is_symlink() or _identity(self.root) != self.identifier):
            raise ValueError(f"Selected archive unavailable or replaced: {self.root}. Run 'ctx archive use PATH'.")

    def status(self):
        return {"root": str(self.root), "source": self.source, "id": self.identifier,
                "portable_version": 2 if (self.root / "portable" / "format.json").is_file() else None,
                "sync_configured": (self.root / ".contexts-local" / "sync.json").is_file(),
                "exists": self.root.is_dir(), "codex_metadata": (self.root / ".codex-metadata.json").is_file()}


def resolve_archive(path=None):
    """Only the user setting pins an ID. Explicit paths also accept legacy records."""
    if path is not None:
        source = "argument"
    elif os.environ.get("CONTEXTS_ROOT"):
        source, path = "CONTEXTS_ROOT", os.environ["CONTEXTS_ROOT"]
    else:
        config = _read(_config())
        if config is not None:
            path = config.get("root")
            if not isinstance(path, str) or not Path(path).is_absolute() or not config.get("id"):
                raise ValueError(f"Invalid archive selection in {_config()}")
            archive = Archive(Path(path), "config", config["id"])
            archive.check_identity()
            return archive
        source = "default"
        path = _xdg("XDG_DATA_HOME", ".local/share") / "contexts" / "default"
    root = Path(path).expanduser().resolve()
    if root.exists() and not root.is_dir():
        raise ValueError(f"Not an archive directory: {root}")
    return Archive(root, source, _identity(root))


def initialize(root):
    """Create a portable ID, or adopt an existing records directory in place."""
    _prepare_root(root)
    directory = os.open(root, _DIRECTORY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        identifier = _identity(root)
        if identifier is None:
            entries = [p for p in root.iterdir() if p.name not in {".git", ".gitignore", ".DS_Store"}]
            if entries and not any(not p.is_symlink() and p.is_dir() and (p / "context.md").is_file()
                                   for p in entries):
                raise ValueError(f"Choose an empty directory or an existing Contexts archive: {root}")
            identifier = str(uuid.uuid4())
            _write(directory, _MANIFEST, {"format": "contexts", "version": 1, "id": identifier})
        return identifier
    finally:
        os.close(directory)


def select_archive(path, *, create=False):
    root = Path(path).expanduser().resolve()
    identifier = initialize(root) if create else _identity(root)
    if identifier is None:
        raise ValueError("No archive manifest. Run 'ctx archive init PATH' to initialize or adopt this directory.")
    config = _config()
    _prepare_root(config.parent)
    directory = os.open(config.parent, _DIRECTORY)
    try:
        _write(directory, config.name, {"root": str(root), "id": identifier})
    finally:
        os.close(directory)
    return Archive(root, "config", identifier)


def featured_review(root):
    """The optional curated review is data, never a reference to a host file."""
    doc = _read(root / ".featured.json", limit=8 * 1024 * 1024)
    if doc is None:
        return None, None, None
    story, snapshot = doc.get("story"), doc.get("snapshot")
    if (not isinstance(story, dict) or not isinstance(snapshot, dict)
            or not isinstance(snapshot.get("root"), str) or not snapshot["root"]):
        raise ValueError("Invalid .featured.json, expected story and snapshot objects.")
    return snapshot["root"], story, snapshot
