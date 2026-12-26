"""Local diagnostics: only process metadata and code locations, never payloads."""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import traceback
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from time import monotonic

_ROOT = Path(__file__).resolve().parents[2]
_PLUGIN = "look"
_LIMIT = 1024 * 1024
_SLOW_SECONDS = 30
_CURRENT = ContextVar("gxp_incident_activity", default=None)
_LOCK = threading.Lock()
_WAKE = threading.Condition()
_LIVE = set()
_watcher = None


def _log_dir():
    from .cpm_config import cpm_runtime_root
    return cpm_runtime_root() / "logs"


@lru_cache(maxsize=1)
def _version():
    try:
        manifest = json.loads((_ROOT / ".codex-plugin" / "plugin.json").read_text(encoding="utf-8"))
        return _symbol(manifest["version"])
    except (OSError, KeyError, TypeError, ValueError):
        return "unknown"


def _symbol(value):
    return value if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_.+-]{1,96}", value) else "unknown"


def _locations(frames):
    # Never format a traceback: exception text, source lines, locals and absolute
    # paths can all contain credentials, user input or generated business code.
    result = []
    for frame, line in frames:
        code = frame.f_code
        path = Path(code.co_filename)
        if path.is_relative_to(_ROOT) and path.suffix == ".py" and path.name != "incidents.py":
            result.append(f"{_symbol(path.name)}:{line}:{_symbol(code.co_name)}")
    return result[-8:]


def _write(event):
    data = (json.dumps(event, ensure_ascii=True, separators=(",", ":")) + "\n").encode("ascii")
    with _LOCK:
        folder = _log_dir()
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = folder / "incidents.jsonl"
        if path.exists() and path.stat().st_size + len(data) > _LIMIT:
            path.replace(folder / "incidents.1.jsonl")
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
        # One append per record. Do not keep a file open across independent
        # MCP and approval processes (in particular, during Windows rotation).
        fd = os.open(path, flags, 0o600)
        try:
            os.write(fd, data)
        finally:
            os.close(fd)


class _Activity:
    def __init__(self, operation, trace_id, timeout):
        self.operation = self.phase = self.last = _symbol(operation)
        self.trace_id = trace_id
        self.timeout = timeout
        self.started = monotonic()
        self.thread = threading.get_ident()
        self.stalled = False
        self.failed_at = None

    def emit(self, event, *, error=None, stack=None):
        try:
            phase = self.last if event == "returned_error" else self.phase
            if event == "exception" and self.failed_at:
                phase = self.failed_at
            row = {"time": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                   "plugin": _PLUGIN, "version": _version(), "pid": os.getpid(),
                   "trace_id": self.trace_id, "event": event, "operation": self.operation,
                   "stage": phase,
                   "elapsed_ms": round((monotonic() - self.started) * 1000)}
            if isinstance(error, BaseException):
                row["exception"] = _symbol(type(error).__name__)
                stack = traceback.walk_tb(error.__traceback__)
            if stack is not None:
                row["locations"] = _locations(stack)
            _write(row)
        except Exception:
            # Diagnostics must never change a tool result or an approval decision.
            pass


def _watch():
    while True:
        with _WAKE:
            pending = [item for item in _LIVE if not item.stalled]
            if not pending:
                _WAKE.wait()
                continue
            item = min(pending, key=lambda x: x.started + x.timeout)
            delay = item.started + item.timeout - monotonic()
            if delay > 0:
                _WAKE.wait(delay)
                continue
            item.stalled = True
        # This runs outside the tool/UI thread and before the operation returns.
        try:
            frame = sys._current_frames().get(item.thread)
            item.emit("stalled", stack=reversed(list(traceback.walk_stack(frame))) if frame else None)
            del frame
        except Exception:
            item.emit("stalled")


@contextmanager
def watch_operation(operation, trace_id=None, *, timeout=None):
    """Use a single lazy watchdog for all concurrent requests; never cancel one."""
    global _watcher
    item = _Activity(operation, trace_id or uuid.uuid4().hex, timeout or _SLOW_SECONDS)
    token = _CURRENT.set(item)
    try:
        with _WAKE:
            if _watcher is None or not _watcher.is_alive():
                _watcher = threading.Thread(target=_watch, name="gxp-incident-watch", daemon=True)
                try:
                    _watcher.start()
                except RuntimeError:
                    # A process with no free thread can still report synchronous errors.
                    _watcher = None
            _LIVE.add(item)
            _WAKE.notify()
        try:
            yield item
        except Exception as exc:
            item.emit("exception", error=exc)
            raise
    finally:
        _CURRENT.reset(token)
        with _WAKE:
            _LIVE.discard(item)
            _WAKE.notify()
        if item.stalled:
            item.emit("resumed")


@contextmanager
def activity_stage(name):
    item = _CURRENT.get()
    if not item:
        yield
        return
    previous = item.phase
    item.failed_at = None
    item.phase = item.last = _symbol(name)
    try:
        yield
    except Exception:
        if item.failed_at is None:
            item.failed_at = item.phase
        raise
    finally:
        item.phase = previous


def process_error(operation, error):
    """Record failures escaping a transport; idle servers are not active calls."""
    _Activity(operation, uuid.uuid4().hex, _SLOW_SECONDS).emit("exception", error=error)
