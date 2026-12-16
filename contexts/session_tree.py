"""Build a bounded, body-free timeline of visible work in a Codex thread tree."""

from collections import Counter, defaultdict, deque
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re

from .archive_metadata import _UUID, read_metadata, turn_owners
from .viewer_detail import JournalIndex, _projection, open_detail_journal


_KINDS = ("user", "assistant", "tool", "lifecycle", "other")


def _date(value):
    value = re.sub(r"(\.\d+)(?=Z|[+-]\d\d:\d\d$)", lambda m: (m[1] + "000000")[:7], value)
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("event timestamp lacks timezone")
    return dt.astimezone(timezone.utc)


def _iso(dt):
    return dt.isoformat(timespec="milliseconds" if dt.microsecond % 1000 == 0 else "microseconds").replace("+00:00", "Z")


def _threads(threads, root, limits):
    children, parents, info = defaultdict(list), {}, {}
    for child, row in threads.items():
        if "parent" in row:
            parents[child] = row["parent"]
            children[row["parent"]].append(child)
    queue = deque([(root, None)])
    while queue:
        sid, parent = queue.popleft()
        if sid in info or (limits is not None and sid not in limits):
            continue
        if sid not in threads:
            raise ValueError("thread missing from Codex metadata: " + sid)
        row = threads[sid]
        created = (datetime.fromtimestamp(row["createdAtMs"] / 1000, timezone.utc)
                   if "createdAtMs" in row else None)
        info[sid] = parent, row.get("name") or sid, created
        queue.extend((child, sid) for child in sorted(children[sid]))
    return info, parents


def _metadata(root, sid, limit):
    rows = []
    if not limit:
        return rows
    with os.fdopen(open_detail_journal(root, "codex-" + sid, sid), "rb") as stream:
        if os.fstat(stream.fileno()).st_size < limit:
            raise ValueError("frozen journal is missing bytes")
        while stream.tell() < limit:
            offset = stream.tell()
            line = stream.readline(limit - offset)
            if not line.endswith(b"\n"):
                break
            event = json.loads(line)
            if not isinstance(event, dict) or not isinstance(event.get("payload"), dict):
                continue
            source = event.get("source_id")
            if not isinstance(source, str) or not source.startswith("native-import:"):
                continue
            kind = _projection(event)
            # Hidden boundary rows may delimit an inherited fork prefix. They
            # participate in ownership checks but never enter the public index.
            if kind is None and event.get("kind") not in ("session.started", "turn.started", "turn.completed"):
                continue
            turn = event["payload"].get("turn_id")
            if kind is None:
                # No public timestamp or sequence is required for a hidden
                # delimiter. Its unique byte position suffices for this pass.
                seq, at = -1 - offset, datetime.min.replace(tzinfo=timezone.utc)
            else:
                seq, at = event["seq"], _date(event["ts"])
            rows.append((seq, at, kind, event["kind"], turn if isinstance(turn, str) else None,
                         offset, len(line), sha256(line).digest()))
    return rows


def _own(rows, owned, ancestors, created):
    # A fork can re-stamp the entire copied prefix with its own creation
    # time, and a compacted copy may lack the beginning of the parent's turn.
    # Bind by turn ID and session headers; wall clock is only a fallback.
    headers = [r[0] for r in rows if r[3] == "session.started"]
    has_copy = len(headers) > 1 or any(r[4] in ancestors for r in rows if r[4])
    active = not has_copy
    for row in rows:
        seq, at, _, kind, turn, _, _, _ = row
        if kind == "session.started":
            if seq == headers[0]:
                yield row
            else:
                active = False
            continue
        if turn in ancestors and turn not in owned:
            active = False
        elif kind == "turn.started" and turn:
            # Index projections can lag a running turn. A unique turn after
            # the known parent turns also establishes a child-owned suffix.
            if turn in owned or (ancestors and (created is None or at >= created)):
                active = True
        if active and (created is None or at >= created or turn in owned):
            yield row


def _agent(sid, parent, name, rows, owned, ancestors, created):
    events, index, own_turns, minutes = [], JournalIndex(), set(owned), defaultdict(Counter)
    for seq, at, category, kind, turn, offset, length, digest in _own(rows, owned, ancestors, created):
        if kind in ("turn.started", "turn.completed") and turn:
            own_turns.add(turn)
        if category is None:
            continue
        index.add(seq, offset, length, digest)
        events.append((at, seq, category))
        minutes[at.replace(second=0, microsecond=0)][category] += 1
    events.sort()
    trace = [{"seq": seq, "at": _iso(at), "kind": kind} for at, seq, kind in events]
    bins = [{"start": _iso(start), "end": _iso(start + timedelta(minutes=1)),
             "count": sum(counts.values()), "kinds": {k: counts[k] for k in _KINDS}}
            for start, counts in sorted(minutes.items())]
    return ({"id": sid, "parent": parent, "name": name, "count": len(events),
             "first": trace[0]["at"] if trace else None, "last": trace[-1]["at"] if trace else None,
             "events": trace, "bins": bins, "excludedCount": sum(row[2] is not None for row in rows) - len(events)},
            index, own_turns)


def build_tree(records_root, codex_home, sid, *, snapshot=None):
    """Return model and {thread: {canonical_seq: (byte_offset, line_length)}}.

    Snapshot limits are byte lengths of canonical events.jsonl files. The
    index references only thread-owned visible records within complete lines.
    Empty threads have no first/last time, events or bins.
    """
    if not isinstance(sid, str) or not _UUID.fullmatch(sid):
        raise ValueError("invalid root thread UUID")
    root = Path(records_root)
    if snapshot is None:
        limits, captured = None, _iso(datetime.now(timezone.utc))
    else:
        limits, captured = snapshot["limits"], snapshot["capturedAt"]
        if snapshot["root"] != sid or not isinstance(limits, dict) or sid not in limits:
            raise ValueError("frozen snapshot does not contain the requested root")
        _date(captured)
    threads = read_metadata(root, codex_home)
    info, parents = _threads(threads, sid, limits)
    if limits is None:
        limits = {}
        for thread in info:
            try:
                with os.fdopen(open_detail_journal(root, "codex-" + thread, thread), "rb") as stream:
                    limits[thread] = os.fstat(stream.fileno()).st_size
            except FileNotFoundError:
                limits[thread] = 0
    # Also recognize ancestor turns if the requested root itself is a fork.
    external = set()
    parent = parents.get(sid)
    while parent and parent not in external and parent not in info:
        external.add(parent)
        parent = parents.get(parent)
    db_turns = turn_owners(threads, set(info) | external, codex_home)
    inherited = set().union(*(db_turns.get(t, set()) for t in external))
    lineage, agents, indexes = {}, [], {}
    for thread, (parent, name, created) in info.items():
        size = limits[thread]
        if type(size) is not int or size < 0:
            raise ValueError("invalid frozen journal byte limit")
        rows = _metadata(root, thread, size)
        ancestors = lineage[parent] if parent else inherited
        agent, indexes[thread], own = _agent(thread, parent, name, rows, db_turns.get(thread, set()),
                                              ancestors, created)
        agents.append(agent)
        lineage[thread] = ancestors | own
    first = min((_date(a["first"]) for a in agents if a["first"]), default=None)
    last = max((_date(a["last"]) for a in agents if a["last"]), default=None)
    return ({"root": sid, "capturedAt": captured, "start": _iso(first) if first else None,
             "end": _iso(last) if last else None, "agents": agents, "eventCount": sum(a["count"] for a in agents)},
            indexes)
