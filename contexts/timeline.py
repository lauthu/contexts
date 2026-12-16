"""Generate an offline, self-contained timeline of observable session events."""

import os
from html import escape
from itertools import groupby

from .archive_text import for_archive
from .views import _HOOK_SCOPE, _count, _data, _facts, _hook_only, _item, _replace, _rows, _view_directory


_STYLE = """
:root { color-scheme: light dark; font: 16px/1.55 Inter, system-ui, sans-serif;
        --ink:#202a2c; --muted:#485d60; --line:#aeccca; --bg:#f8faf8; --accent:#1c6762; }
@media(prefers-color-scheme:dark) {
  :root { --ink:#e3eeeb; --muted:#adbfbe; --line:#446463; --bg:#162222; --accent:#9bd4c8; }
}
* { box-sizing:border-box; }
body { margin:0; background:var(--bg); color:var(--ink); }
main { max-width:62rem; padding:2rem clamp(1rem,5vw,4rem); margin:auto; }
h1 { margin-bottom:.3rem; }
header p { margin:.1rem 0 .5rem; overflow-wrap:anywhere; }
header { padding-bottom:1.25rem; border-bottom:1px solid var(--line); }
h2 { font-size:1.18rem; margin:1.6rem 0 .5rem; color:var(--accent); }
ol { padding:0 0 0 1rem; margin:0; border-left:2px solid var(--line); list-style:none; }
li { padding:.35rem 0; }
summary { cursor:pointer; overflow-wrap:anywhere; }
summary:focus-visible { outline:2px solid var(--accent); outline-offset:2px; }
small, time { color:var(--muted); }
pre { white-space:pre-wrap; overflow-wrap:anywhere; font: .88rem/1.5 "IBM Plex Mono", monospace;
      margin:.5rem 0; padding:.7rem; border:1px solid var(--line); border-radius:.3rem; }
"""


def _stage(row):
    kind = row.event["kind"]
    item_type = _item(row.event).get("type")
    if kind in {"session.started", "session.resumed", "session.bound", "context.loaded",
                "turn.started", "user.message"}:
        return "Session and input"
    if item_type == "plan":
        return "Plan"
    if kind == "assistant.delta" or item_type == "agentMessage":
        return "Assistant reply" if _item(row.event).get("phase") == "final_answer" else "Assistant message"
    if kind == "command.delta" or item_type:
        return "Tools and actions"
    if kind in {"session.error", "request.declined"} or "gap" in kind:
        return "Issues and gaps"
    if kind in {"session.ended", "turn.completed"}:
        return "Completion"
    return "Additional records"


def _entry(row):
    e = row.event
    anchors = "".join(f'<span id="event-{n}"></span>' for n in row.seqs)
    return (
        f'<li>{anchors}<details><summary>#{e["seq"]} · {escape(row.label)} '
        f'<small>· <time>{escape(e["ts"])}</time></small></summary>'
        f'<small>{escape(e["kind"])} · {escape(e["event_id"])}</small>'
        f'<pre>{escape(row.text)}</pre></details></li>'
    )


def write_timeline(store):
    """Return the path of a freshly rebuilt offline HTML session timeline."""
    with _view_directory(store) as directory:
        events = store.events()
        _, _, _, ended, _, active, _, _ = _facts(events)
        tr = for_archive(store.root)
        title = escape(tr("Session timeline"))
        status = str(_data(ended).get("status", tr("Unspecified"))) if ended else tr("No session end event")
        scope = f"<p>{escape(tr(_HOOK_SCOPE))}</p>" if _hook_only(events) else ""
        pending = tr("{items} without a completion event", items=_count(len(active), "item", tr))
        blocks = []
        for label, group in groupby(_rows(events, tr), key=_stage):
            entries = "".join(_entry(row) for row in group)
            blocks.append(f'<section><h2>{escape(tr(label))}</h2><ol>{entries}</ol></section>')
        document = (
            f'<!doctype html><html lang="{tr.lang}"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
            "style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'\">"
            f'<title>{title} · {escape(store.session_id)}</title><style>{_STYLE}</style></head>'
            f'<body><main><header><h1>{title}</h1>'
            f'<p>{escape(store.context_id)} / {escape(store.session_id)}</p>'
            f'<p>{escape(status)} · {escape(_count(len(events), "event", tr))} · '
            f'{escape(pending)}</p>{scope}</header>'
            + "".join(blocks) + '</main></body></html>\n'
        )
        _replace(directory, "timeline.html", document)
        os.fsync(directory)
    return store.path / "timeline.html"
