"""Read the local paginated-history projection in a single read-only WAL snapshot."""

from contextlib import contextmanager
from collections import Counter
from datetime import datetime, timezone
from heapq import merge
import json
from pathlib import Path
import sqlite3

from .codex import _ITEM_FIELDS, _public_item
from .rollout_decode import _block_text, is_history_access, safe_tool


def _count(stats, name, n=1):
    stats[name] = stats.get(name, 0) + n


def _timestamp(value, divisor):
    return datetime.fromtimestamp(value / divisor, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class ThreadHistory:
    def __init__(self, connection):
        self._db = connection

    def threads(self):
        if self._db is None:
            return ()
        query = """SELECT thread_id FROM thread_history_projection_state
                   UNION SELECT thread_id FROM thread_turns
                   UNION SELECT thread_id FROM thread_items ORDER BY thread_id"""
        return (r[0] for r in self._db.execute(query))

    def projection(self, thread_id):
        """Next source byte and ordinal at snapshot time, or None if unknown."""
        if self._db is None:
            return None
        return self._db.execute(
            "SELECT next_rollout_byte_offset, next_rollout_ordinal "
            "FROM thread_history_projection_state WHERE thread_id = ?", (thread_id,),
        ).fetchone()

    def _turns(self, thread_id):
        # For completed/failed turns start and end often surround many items.
        # Keep two independently sorted cursors rather than buffering a thread.
        fields = (
            ("turn.started", "rollout_ordinal", "started_at", 0),
            ("turn.completed", "rollout_end_ordinal", "completed_at", 2),
        )
        def boundaries(kind, ordinal, timestamp, priority):
            sql = f"""SELECT turn_id, {ordinal}, {timestamp}, status FROM thread_turns
                      WHERE thread_id = ? AND {ordinal} IS NOT NULL AND {timestamp} IS NOT NULL
                      ORDER BY {ordinal}, turn_id"""
            for turn, position, when, status in self._db.execute(sql, (thread_id,)):
                payload = {"turn_id": turn}
                if kind == "turn.completed":
                    if status not in ("completed", "failed", "interrupted"):
                        continue
                    payload["status"] = status
                record = (f"db:{kind}:{turn}", _timestamp(when, 1), kind, payload)
                yield (position, priority), record
        return merge(*(boundaries(*spec) for spec in fields), key=lambda rec: rec[0])

    def _items(self, thread_id, stats):
        kinds = tuple(_ITEM_FIELDS) + ("userMessage",)
        placeholders = ",".join("?" for _ in kinds)
        unknown = self._db.execute(
            f"SELECT COUNT(*) FROM thread_items WHERE thread_id = ? AND item_type NOT IN ({placeholders})",
            (thread_id, *kinds),
        ).fetchone()[0]
        _count(stats, "db_nonpublic_or_unknown_items_skipped", unknown)
        # Reasoning, hook prompts, system/developer instructions and unknown item
        # types are excluded by indexed type before fetching any item bodies.
        # JSON is projected a second time by the public protocol allowlist.
        sql = f"""SELECT turn_id, item_id, rollout_ordinal, created_at_ms, item_type,
                         CASE WHEN NOT json_valid(item_json) THEN NULL
                              WHEN json_extract(item_json,'$.type') <> item_type
                                OR json_extract(item_json,'$.role') IN ('system','developer')
                                OR json_extract(item_json,'$.channel') IN ('analysis','summary')
                                OR (item_type = 'agentMessage' AND json_extract(item_json,'$.phase')
                                    NOT IN ('commentary','partial_answer','final_answer'))
                              THEN json_object('type',item_type,'id',item_id,'_skip_nonpublic',1)
                              WHEN item_type IN ('commandExecution','mcpToolCall','dynamicToolCall','functionCallOutput')
                               AND history_access(json_extract(item_json,'$.command'),
                                   json_extract(item_json,'$.tool'), json_extract(item_json,'$.arguments'),
                                   json_extract(item_json,'$.name'))
                              THEN json_object('type',item_type,'id',item_id,'status',json_extract(item_json,'$.status'),
                                               'content_omitted','history access')
                              ELSE item_json END,
                         started_at_ms, completed_at_ms
                  FROM thread_items WHERE thread_id = ? AND item_type IN ({placeholders})
                  ORDER BY rollout_ordinal, turn_id, item_id"""
        for turn, iid, pos, created, kind, encoded, started, finished in self._db.execute(sql, (thread_id, *kinds)):
            try:
                data = json.loads(encoded)
            except (ValueError, TypeError, RecursionError):
                _count(stats, "db_invalid_items")
                continue
            if not isinstance(data, dict) or data.get("id") != iid or data.get("type") != kind:
                _count(stats, "db_invalid_items")
                continue
            if data.get("_skip_nonpublic"):
                _count(stats, "db_nonpublic_or_unknown_items_skipped")
                continue
            record = _normalized_item(data, turn, created, started, finished, stats)
            if record:
                yield (pos, 1), record

    def events(self, thread_id, stats):
        """Yield (stable key, original UTC timestamp, event kind, public payload)."""
        if self._db is None:
            return
        counts = Counter()
        has_content = False
        has_text = False
        try:
            for _, record in merge(self._turns(thread_id), self._items(thread_id, counts), key=lambda row: row[0]):
                if record[2] in ("user.message", "item.started", "item.completed"):
                    has_content = True
                if record[2] == "user.message" or record[3].get("item", {}).get("text"):
                    has_text = True
                yield record
            if not has_content:
                counts["db_threads_without_public_items"] += 1
            if not has_text:
                counts["db_threads_without_public_text"] += 1
        finally:
            for name, value in counts.items():
                _count(stats, name, value)


def _normalized_item(data, turn, created, started, finished, stats):
    kind, iid = data["type"], data["id"]
    key = f"db:item:{turn}:{iid}"
    if kind == "userMessage":
        blocks = data.get("content")
        if not isinstance(blocks, list):
            _count(stats, "db_invalid_items")
            return None
        # v2 calls its local image "localImage"; rollout UserInput calls it
        # "LocalImage". Import the attachment position without accessing a path
        # or copying image bytes, using the same projection in both formats.
        public_blocks = [
            {"type": "local_image"} if block.get("type") == "localImage" else block
            for block in blocks if isinstance(block, dict)
            and block.get("role") not in ("system", "developer")
        ]
        text = _block_text(public_blocks, stats, user=True)
        if not text:
            _count(stats, "db_user_items_without_text")
            return None
        return key, _timestamp(created, 1000), "user.message", {"turn_id": turn, "text": text}
    # MCP annotations are projected away downstream. Drop explicitly model-only
    # content before doing that, so stripping the annotation cannot expose it.
    if kind == "mcpToolCall" and isinstance(data.get("result"), dict):
        blocks = data["result"].get("content")
        if isinstance(blocks, list):
            def user_visible(block):
                annotations = block.get("annotations") if isinstance(block, dict) else None
                audience = annotations.get("audience") if isinstance(annotations, dict) else None
                return not audience or "user" in audience
            data["result"]["content"] = [block for block in blocks if user_visible(block)]
    public = _public_item(data)
    if public is None:
        return None
    if data.get("content_omitted") == "history access":
        public["content_omitted"] = "native transcript access"
        _count(stats, "db_history_tool_payloads_omitted")
    else:
        public = {key: safe_tool(value, stats) for key, value in public.items()}
    # Historical projections can predate per-item completion timestamps.
    # Preserve a known open state; never manufacture a separate start event.
    status = data.get("status")
    pending = status in ("inProgress", "pending", "running") or (
        started is not None and finished is None and status is None and kind != "agentMessage")
    event_kind = "item.started" if pending else "item.completed"
    timestamp = finished if finished is not None else created
    return key, _timestamp(timestamp, 1000), event_kind, {"turn_id": turn, "item": public}


def _history_access(*args):
    return int(any(is_history_access(arg) or isinstance(arg, str) and (
        "thread_history_" in arg.lower() or "/auth.json" in arg.lower()
    ) for arg in args))


@contextmanager
def open_history(codex_home):
    """Open this known schema without creating a database or discarding its WAL."""
    path = Path(codex_home).expanduser().absolute() / "thread_history_1.sqlite"
    if not path.exists():
        yield ThreadHistory(None)
        return
    if path.is_symlink() or not path.is_file():
        raise ValueError("thread_history_1.sqlite must be a regular file")
    connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, isolation_level=None, timeout=10)
    try:
        connection.execute("PRAGMA query_only=ON")
        connection.create_function("history_access", 4, _history_access, deterministic=True)
        connection.execute("BEGIN")
        # BEGIN alone is deferred. First actual read pins the WAL snapshot here.
        connection.execute("SELECT count(*) FROM sqlite_master").fetchone()
        yield ThreadHistory(connection)
    finally:
        connection.close()
