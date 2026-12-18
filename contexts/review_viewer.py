"""Open a verified native/latest task review in a local Contexts viewer."""

from hashlib import sha256
from http.client import HTTPConnection, HTTPException
import os
from pathlib import Path
import select
import subprocess
import sys
from urllib.parse import urlencode, urlsplit
import webbrowser

from .archive_metadata import _UUID
from .semantic_store import _selection
from .store import _encode


def archive_digest(root):
    """Identify the local directory without publishing the archive path."""
    stat = os.stat(root)
    return sha256(_encode([stat.st_dev, stat.st_ino])).hexdigest()


def review_digest(review):
    # More journal rows may have arrived since the review finished.
    return sha256(_encode({k: v for k, v in review.items() if k != "newEventCount"})).hexdigest()


def _probe(port, query="", timeout=2):
    """Use direct loopback HTTP with no proxy, redirects or large response bodies."""
    conn = HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request("GET", "/api/review" + query)
        response = conn.getresponse()
        if response.status == 200:
            return response.read(256)
    except ConnectionRefusedError:
        return None
    except (OSError, HTTPException):
        pass
    finally:
        conn.close()
    return b""


def _start(root, port):
    # The CLI prints its actual URL once the socket has been bound. Port 0 lets the
    # OS pick a free port without a check-then-bind race.
    cmd = [sys.executable, "-c", "from contexts.cli import main; raise SystemExit(main())",
           "--archive", str(Path(root).resolve()), "viewer", "--port", str(port)]
    child = subprocess.Popen(cmd, cwd=Path(__file__).resolve().parents[1], start_new_session=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        with child.stdout as stream:
            if select.select([stream], [], [], 15)[0]:
                url = urlsplit(stream.readline(128).decode("ascii").strip())
                if url.hostname == "127.0.0.1" and url.port:
                    return child, url.port
        raise RuntimeError("Could not start the local Contexts viewer")
    except BaseException:
        child.terminate()
        child.wait()
        raise


def open_review(root, sid, review, *, port=8765, open_browser=True):
    """Reuse only a viewer serving this archive and the expected cited review."""
    if not _UUID.fullmatch(sid) or not review or not 0 <= port <= 65535:
        raise ValueError("Invalid review target or viewer port")
    archive = archive_digest(root)
    expected = _encode({"archive": archive})
    # Use a repeatable fallback for a busy preferred port. Repeated invocations
    # should reuse the same viewer even when another archive owns the default.
    fallback = 49152 + int(archive[:4], 16) % 16384
    child = None
    for candidate in dict.fromkeys((port, fallback, 0)):
        marker = _probe(candidate) if candidate else None
        if marker is None:
            try:
                child, port = _start(root, candidate)
                break
            except RuntimeError:
                # A concurrent invocation may have bound this port since the probe.
                marker = _probe(candidate) if candidate else None
                if marker is None:
                    raise
        if marker == expected:
            port = candidate
            break

    query = "?" + urlencode(_selection(sid))
    try:
        # Never send thread identifiers to an unrelated service on a busy port.
        if child and _probe(port) != expected:
            raise RuntimeError("Could not verify the viewer archive")
        if _probe(port, query, timeout=120) != _encode({"review": review_digest(review)}):
            raise RuntimeError("The viewer could not verify the saved task and stage summaries")
    except BaseException:
        if child:
            child.terminate()
            child.wait()
        raise
    url = f"http://127.0.0.1:{port}/{query}#tasks"
    try:
        opened = open_browser and webbrowser.open(url, new=2)
    except (OSError, subprocess.SubprocessError, webbrowser.Error):
        opened = False
    return dict(url=url, opened=bool(opened), started=child is not None)
