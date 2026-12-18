"""Resolve one archived native Codex root without silently picking a recent match."""

import os
import re
from urllib.parse import parse_qs, urlsplit

from .archive_metadata import _UUID
from .viewer_catalog import catalog


def _selector(value):
    value = value.strip()
    if value == "current":
        value = os.environ.get("CODEX_THREAD_ID", "")
        if not _UUID.fullmatch(value):
            raise ValueError("The current Codex thread ID is unavailable. Supply a session ID.")
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", value):
        url = urlsplit(value)
        if url.scheme == "codex" and url.netloc == "threads":
            value = url.path.strip("/")
        elif url.scheme in ("http", "https") and url.hostname in ("127.0.0.1", "localhost", "::1"):
            query = parse_qs(url.query, keep_blank_values=True, max_num_fields=20)
            ids = query.get("session", [])
            if len(ids) != 1 or query.get("context", ["codex-" + ids[0]]) != ["codex-" + ids[0]]:
                raise ValueError("Expected one matching Codex context and session in the Viewer URL")
            value = ids[0]
        else:
            raise ValueError("Expected a Codex thread link or local Contexts Viewer link")
        if not _UUID.fullmatch(value.lower()):
            raise ValueError("Expected a native Codex thread ID in the link")
    if not value:
        raise ValueError("Specify a Codex session ID or title")
    return value.casefold()


def resolve_session(root, selector):
    needle = _selector(selector)
    key = needle.removeprefix("codex-")
    by_id = bool(_UUID.fullmatch(key) or re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9-]*)?", key))
    matches = []
    for context in catalog(root)["contexts"]:
        for session in context["sessions"]:
            sid = session["id"]
            if context["id"] != "codex-" + sid or "native" not in session["sources"]:
                continue
            if by_id:
                if not sid.startswith(key):
                    continue
                if context["parentContext"]:
                    if sid == key:
                        raise ValueError("This ID belongs to a subagent. Select its parent " + context["parentContext"])
                    continue
                exact = sid == key
            else:
                titles = (session["title"].casefold(), context["title"].casefold())
                if context["parentContext"] or not any(needle in t for t in titles):
                    continue
                exact = needle in titles
            matches.append((exact, session))
    choices = [s for exact, s in matches if exact] or [s for _, s in matches]
    if not choices:
        raise ValueError("No matching native Codex session in the selected archive")
    if len(choices) > 1:
        options = "\n".join(f'{s["id"]}  {s["updatedAt"]}  {s["title"]}' for s in choices[:5])
        raise ValueError(f"Ambiguous session ({len(choices)} matches). Choose a thread ID.\n{options}")
    return choices[0]["id"]
