"""Loopback-only, read-only viewer for one captured Codex session tree."""

from contextlib import ExitStack
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit

from .viewer_detail import describe_tree, open_detail_journal, public_evidence_text, write_target

_ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/library.js": ("library.js", "text/javascript; charset=utf-8"),
    "/worklog.js": ("worklog.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}
_CSP = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "connect-src 'self'; img-src 'self' data:; font-src 'self'; frame-ancestors 'none'; "
        "base-uri 'none'; form-action 'none'")
_EVIDENCE = re.compile(r"/api/evidence/([a-f0-9-]{36})/([1-9][0-9]{0,9})\Z")


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def _date(text):
    when = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if when.tzinfo is None:
        raise ValueError("phase timestamps must include a time zone")
    return when


def _story(model, index, document):
    if not isinstance(document, dict):
        raise ValueError("story must be a JSON object")
    for key in ("title", "subtitle"):
        if not isinstance(document.get(key), str):
            raise ValueError(f"story requires a string {key}")
    previous = None
    for group, heading in (("summary", "heading"), ("phases", "title")):
        if not isinstance(document.get(group), list) or not document[group]:
            raise ValueError(f"story requires a non-empty {group} list")
        for item in document[group]:
            if not isinstance(item, dict) or not all(isinstance(item.get(k), str) for k in (heading, "text")):
                raise ValueError(f"invalid {group} entry")
            refs = item.get("refs")
            if not isinstance(refs, list) or not refs:
                raise ValueError("each written conclusion needs an evidence reference")
            for ref in refs:
                if (not isinstance(ref, dict) or not isinstance(ref.get("session"), str)
                        or type(ref.get("seq")) is not int or ref["seq"] not in index.get(ref["session"], {})):
                    raise ValueError(f"unknown evidence reference in {item[heading]}")
            if group == "phases":
                if not isinstance(item.get("start"), str):
                    raise ValueError("phase start must be a timestamp")
                start = _date(item["start"])
                if not model["end"] or (previous is not None and start <= previous) or start > _date(model["end"]):
                    raise ValueError("phase starts must increase within the session range")
                if previous is not None and start <= _date(model["start"]):
                    raise ValueError("overlapping phases before the first event")
                previous = start
    # Session setup can precede the first user request by a few seconds.
    document["phases"][0] = {**document["phases"][0], "start": model["start"]}
    document["mode"] = "curated"
    return document


def _open_journal(root, sid):
    return open_detail_journal(root, "codex-" + sid, sid)


def evidence_data(record, sid, seq, *, target_only=False):
    if target_only:
        return {"target": write_target(record)}
    return {"session": sid, "seq": seq, "at": record["ts"], "kind": record["kind"],
            "text": public_evidence_text(record), "eventId": record["event_id"]}


class RequestError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def read_assets():
    root = Path(__file__).with_name("web_assets")
    return {url: (mime, (root / name).read_bytes()) for url, (name, mime) in _ASSETS.items()}


def http_handler(assets, route):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, status, content_type, data):
            self.send_response(status)
            for key, value in (("Content-Type", content_type), ("Content-Length", str(len(data))),
                               ("Cache-Control", "no-store"), ("Content-Security-Policy", _CSP),
                               ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer")):
                self.send_header(key, value)
            try:
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                # A navigation may cancel a pending session or event response.
                pass

        def do_GET(self):
            port = self.server.server_port
            if self.headers.get("Host", "") not in {f"127.0.0.1:{port}", f"localhost:{port}"}:
                return self._send(403, "text/plain", b"Loopback host required")
            try:
                url = urlsplit(self.path)
            except ValueError:
                return self._send(400, "text/plain", b"Invalid URL")
            path = url.path
            if path in assets:
                content_type, data = assets[path]
                return self._send(200, content_type, data)
            if self.headers.get("Sec-Fetch-Site") == "cross-site":
                return self._send(403, "text/plain", b"Same-origin API")
            try:
                data = route(path, url.query)
            except RequestError as exc:
                return self._send(exc.status, "text/plain; charset=utf-8", str(exc).encode())
            if data is None:
                return self._send(404, "text/plain", b"Not found")
            self._send(200, "application/json; charset=utf-8", data)

        do_HEAD = do_GET

        def log_message(self, *args):
            pass

    return Handler


def make_handler(model, index, journals, assets):
    session = _json(model)

    def route(path, query):
        if path == "/api/session":
            return session
        match = _EVIDENCE.fullmatch(path)
        if match:
            sid, seq = match[1], int(match[2])
            if seq in index.get(sid, {}):
                try:
                    record = index[sid].read(journals[sid], seq)
                    return _json(evidence_data(record, sid, seq, target_only=query == "field=target"))
                except (OSError, ValueError, IndexError, KeyError):
                    raise RequestError(409, "Snapshot event unavailable") from None
        return None

    return http_handler(assets, route)


def run_server(handler, port):
    if not 0 <= port <= 65535:
        raise ValueError("invalid port")
    with ThreadingHTTPServer(("127.0.0.1", port), handler) as server:
        print(f"http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


def serve(records, home, sid, story_path=None, snapshot_path=None, port=8765):
    from .session_tree import build_tree
    if not 0 <= port <= 65535:
        raise ValueError("invalid port")
    def load(path):
        return json.loads(Path(path).expanduser().read_bytes()) if path else None
    model, index = build_tree(records, home, sid, snapshot=load(snapshot_path))
    curated = _story(model, index, load(story_path)) if story_path else None
    title = next(agent["name"] for agent in model["agents"] if agent["id"] == sid)
    model["story"] = describe_tree(records, model, index, title=title, curated=curated)
    assets = read_assets()
    with ExitStack() as stack:
        journals = {}
        for key, entries in index.items():
            if entries:
                journals[key] = _open_journal(records, key)
                stack.callback(os.close, journals[key])
        return run_server(make_handler(model, index, journals, assets), port)
