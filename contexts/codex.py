"""Capture a new, explicitly launched Codex app-server turn over stdio."""

import json
import os
import re
import selectors
import signal
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path


HANDSHAKE_TIMEOUT = 60
TURN_IDLE_TIMEOUT = 1800


class ProtocolError(Exception):
    pass


# Select public ThreadItem fields; complete protocol envelopes can contain
# private reasoning, account information, or application-only metadata.
_ITEM_FIELDS = {
    "agentMessage": ("text", "phase", "questions"),
    "plan": ("text",),
    "commandExecution": ("command", "cwd", "status", "aggregatedOutput", "exitCode", "durationMs"),
    "fileChange": ("changes", "status"),
    "mcpToolCall": ("server", "tool", "arguments", "status", "result", "error", "durationMs"),
    "dynamicToolCall": ("namespace", "tool", "arguments", "status", "contentItems", "success", "durationMs"),
    "functionCallOutput": ("namespace", "name", "output"),
    "webSearch": ("query", "action", "results"),
    "imageView": ("path",),
    "imageGeneration": ("status", "revisedPrompt", "savedPath"),
    "collabAgentToolCall": ("tool", "status", "prompt", "receiverThreadIds"),
    "collabToolCall": ("tool", "status", "prompt", "receiverThreadIds"),
    "subAgentActivity": ("kind", "agentThreadId", "agentPath"),
    "enteredReviewMode": ("review",),
    "exitedReviewMode": ("review",),
    "sleep": ("durationMs", "status"),
    "contextCompaction": (),
}
_SKIP_KEYS = {
    "_meta", "metadata", "annotations", "encryptedcontent", "systemprompt", "developerinstructions",
    "authorization", "accesstoken", "refreshtoken", "apikey", "password", "cookie", "setcookie",
    "accountid", "accountemail",
    "reasoning", "thinking", "redactedthinking", "analysis", "signature", "environment", "env",
}


def _public_value(value):
    if isinstance(value, list):
        return [_public_value(entry) for entry in value]
    if isinstance(value, dict):
        if value.get("channel") == "analysis" or value.get("type") in ("reasoning", "thinking", "redacted_thinking"):
            return {"omitted": "private block"}
        return {
            key: _public_value(entry) for key, entry in value.items()
            if key != "_meta" and key.replace("_", "").replace("-", "").lower() not in _SKIP_KEYS
        }
    return value


def _public_item(item):
    if not isinstance(item, dict) or not isinstance(item.get("id"), str):
        return None
    kind = item.get("type")
    if kind not in _ITEM_FIELDS:
        return None
    result = {"id": item["id"], "type": kind}
    for field in _ITEM_FIELDS[kind]:
        if field not in item:
            continue
        value = item[field]
        if kind == "mcpToolCall" and field == "result" and isinstance(value, dict):
            value = {k: value[k] for k in ("content", "structuredContent", "isError") if k in value}
        if kind == "mcpToolCall" and field == "error" and isinstance(value, dict):
            value = {"message": value.get("message", "")}
        result[field] = _public_value(value)
    return result


def _error_category(error):
    """Report protocol categories without logging raw diagnostics or auth data."""
    if isinstance(error, dict):
        category = error.get("codexErrorInfo")
        if isinstance(category, dict) and len(category) == 1:
            category = next(iter(category))
        if isinstance(category, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9]{0,63}", category):
            return category
        code = error.get("code")
        if type(code) is int:
            return "RPC " + str(code)
    return "no error code"


class _Pipe:
    def __init__(self, process):
        self.process = process
        self.buffer = bytearray()
        self.selector = selectors.DefaultSelector()
        self.selector.register(process.stdout, selectors.EVENT_READ)

    def send(self, message):
        try:
            self.process.stdin.write((json.dumps(message, ensure_ascii=False) + "\n").encode())
            self.process.stdin.flush()
        except OSError as exc:
            raise ProtocolError("app-server input pipe closed") from exc

    def receive(self, deadline):
        offset = 0
        while True:
            newline = self.buffer.find(b"\n", offset)
            if newline != -1:
                line = self.buffer[:newline]
                del self.buffer[:newline + 1]
                try:
                    message = json.loads(line)
                except (ValueError, UnicodeError, RecursionError) as exc:
                    raise ProtocolError("invalid app-server JSONL frame") from exc
                if not isinstance(message, dict):
                    raise ProtocolError("invalid app-server JSON-RPC envelope")
                return message
            offset = len(self.buffer)
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not self.selector.select(remaining):
                raise ProtocolError("app-server timed out waiting for a protocol message")
            chunk = os.read(self.process.stdout.fileno(), 65536)
            if not chunk:
                raise ProtocolError("app-server closed stdout before completion")
            self.buffer.extend(chunk)


def _stop_process(process):
    # Allow a normal server to finish flushing on EOF. A separate process group
    # lets us also stop any owned wrapper or tool child that keeps a pipe open.
    try:
        process.stdin.close()
    except OSError:
        pass
    for sig in (None, signal.SIGTERM, signal.SIGKILL):
        if sig is not None:
            try:
                os.killpg(process.pid, sig)
            except ProcessLookupError:
                break
        try:
            process.wait(timeout=0.75)
            if sig is None:
                try:
                    os.killpg(process.pid, 0)
                except ProcessLookupError:
                    break
        except subprocess.TimeoutExpired:
            pass
    process.wait()
    process.stdout.close()


@contextmanager
def _handle_termination():
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def interrupt(_number, _frame):
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, interrupt)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


class _Conversation:
    def __init__(self, pipe, emit):
        self.pipe = pipe
        self.emit = emit
        self.thread = None
        self.turn = None
        self.completed_items = set()
        self.status = None

    def request(self, number, method, params):
        self.pipe.send({"id": number, "method": method, "params": params})
        deadline = time.monotonic() + HANDSHAKE_TIMEOUT
        while True:
            msg = self.pipe.receive(deadline)
            if msg.get("id") != number or "method" in msg:
                self.handle(msg)
                continue
            if "error" in msg:
                raise ProtocolError(f"{method} failed ({_error_category(msg['error'])})")
            if not isinstance(msg.get("result"), dict):
                raise ProtocolError(f"invalid {method} response")
            return msg["result"]

    def start(self, cwd, prompt, context_text):
        self.request(1, "initialize", {
            "clientInfo": {"name": "contexts", "title": "Contexts", "version": "0.1"},
        })
        self.pipe.send({"method": "initialized"})
        thread = self.request(2, "thread/start", {"cwd": cwd}).get("thread") or {}
        self.thread = thread.get("id")
        if not isinstance(self.thread, str) or not self.thread:
            raise ProtocolError("thread/start did not return a thread ID")
        self.emit("session.bound", {"thread_id": self.thread})
        inputs = []
        if context_text:
            inputs.append({"type": "text", "text": "Prior conversation supplied as reference material:\n" + context_text})
        inputs.append({"type": "text", "text": prompt})
        turn = self.request(3, "turn/start", {"threadId": self.thread, "input": inputs}).get("turn") or {}
        self.bind_turn(turn.get("id"))
        deadline = time.monotonic() + TURN_IDLE_TIMEOUT
        while self.status is None:
            if self.handle(self.pipe.receive(deadline)):
                deadline = time.monotonic() + TURN_IDLE_TIMEOUT
        return self.status

    def bind_turn(self, turn_id):
        if not isinstance(turn_id, str) or not turn_id:
            raise ProtocolError("turn/start did not return a turn ID")
        if self.turn is None:
            self.turn = turn_id
            self.emit("turn.started", {"turn_id": turn_id})
        elif self.turn != turn_id:
            raise ProtocolError("app-server returned inconsistent turn IDs")

    def server_request(self, msg, params):
        method = msg["method"]
        # This capture client offers no approval UI. Never grant permissions or
        # supply credentials, even if a server request arrives during handshake.
        replies = {
            "item/commandExecution/requestApproval": {"decision": "decline"},
            "item/fileChange/requestApproval": {"decision": "decline"},
            "item/permissions/requestApproval": {"permissions": {}, "scope": "turn"},
            "mcpServer/elicitation/request": {"action": "decline", "content": None},
        }
        reply = {"id": msg["id"]}
        if method in replies:
            reply["result"] = replies[method]
        else:
            reply["error"] = {"code": -32601, "message": "Contexts cannot handle this request"}
        if self.thread and params.get("threadId") == self.thread:
            label = method if method in replies else "unsupported"
            self.emit("request.declined", {"method": label})
        self.pipe.send(reply)

    def add_item(self, method, raw_item):
        item = _public_item(raw_item)
        if not item:
            # New protocol item types can carry internal data. Record only that
            # coverage is incomplete, never the unknown body.
            if isinstance(raw_item, dict) and raw_item.get("type") not in ("userMessage", "reasoning", "hookPrompt"):
                self.emit("capture.gap", {"message": "Unrecognized item omitted", "lifecycle": method})
            return
        if method == "item.completed":
            if item["id"] in self.completed_items:
                return
            self.completed_items.add(item["id"])
        self.emit(method, {"turn_id": self.turn, "item": item})

    def handle(self, msg):
        method = msg.get("method")
        params = msg.get("params") or {}
        if not isinstance(method, str) or not isinstance(params, dict):
            return False
        if "id" in msg:
            self.server_request(msg, params)
            return True
        if not self.thread or params.get("threadId") != self.thread:
            return False
        if method == "turn/started":
            self.bind_turn((params.get("turn") or {}).get("id"))
            return True
        if not self.turn:
            return False
        if method == "turn/completed":
            turn = params.get("turn") or {}
            if turn.get("id") != self.turn:
                return False
            for item in turn.get("items") or []:
                self.add_item("item.completed", item)
            status = turn.get("status")
            if status not in ("completed", "failed", "interrupted"):
                raise ProtocolError("turn/completed returned an unknown terminal state")
            if status == "failed":
                self.emit("session.error", {"message": f"turn failed ({_error_category(turn.get('error'))})"})
            self.status = status
            return True
        if params.get("turnId") != self.turn:
            return False
        if method in ("item/started", "item/completed"):
            self.add_item(method.replace("/", "."), params.get("item"))
        elif method in ("item/agentMessage/delta", "item/commandExecution/outputDelta"):
            text = params.get("delta")
            item_id = params.get("itemId")
            if isinstance(text, str) and isinstance(item_id, str):
                kind = "assistant.delta" if method == "item/agentMessage/delta" else "command.delta"
                self.emit(kind, {"turn_id": self.turn, "item_id": item_id, "text": text})
        elif method == "error":
            self.emit("session.error", {
                "message": "Codex reported " + _error_category(params.get("error")),
                "will_retry": params.get("willRetry") is True,
            })
        return True


def run_codex(store, prompt, cwd, command, display, context_text=None):
    """Run one new Codex turn. Every displayed event has been appended first."""
    def emit(kind, payload):
        display(store.append(kind, payload))

    cwd = str(Path(cwd).resolve())
    emit("session.started", {"cwd": cwd})
    if context_text:
        emit("context.loaded", {"text": context_text})
    emit("user.message", {"text": prompt})
    process = None
    pipe = None
    conversation = None
    status = "failed"
    with _handle_termination():
        try:
            process = subprocess.Popen(
                list(command), cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, start_new_session=True,
                # An installed passive hook must not create a second journal
                # for this explicitly recorded thread.
                env={k: v for k, v in os.environ.items() if k != "CONTEXTS_ID"},
            )
            pipe = _Pipe(process)
            conversation = _Conversation(pipe, emit)
            status = conversation.start(cwd, prompt, context_text)
        except KeyboardInterrupt:
            status = "interrupted"
            if conversation and conversation.thread and conversation.turn:
                try:
                    pipe.send({"id": 4, "method": "turn/interrupt", "params": {
                        "threadId": conversation.thread, "turnId": conversation.turn,
                    }})
                except ProtocolError:
                    pass
        except ProtocolError as exc:
            emit("session.error", {"message": str(exc)})
        except OSError as exc:
            emit("session.error", {"message": f"local I/O failed (errno {exc.errno})"})
        finally:
            if pipe:
                pipe.selector.close()
            if process:
                _stop_process(process)
    emit("session.ended", {"status": status})
    return {"completed": 0, "interrupted": 130}.get(status, 1)
