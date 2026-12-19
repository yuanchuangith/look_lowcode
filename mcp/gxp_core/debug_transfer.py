"""One-use, local Windows transport for debug snapshots. No pickle or files."""
from __future__ import annotations

import base64
import ctypes
import json
import os
import secrets
import threading
import time
from multiprocessing import AuthenticationError
from multiprocessing.connection import answer_challenge, deliver_challenge

if os.name == "nt":
    import _winapi as win
    from multiprocessing.connection import PipeConnection


MAX_BYTES = 64 * 1024 * 1024
_PREFIX = r"\\.\pipe\gxp-debug-v1-"


class TransferError(ValueError):
    pass


class _Blob(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.c_void_p)]


def _protect(raw, *, decrypt=False):
    if os.name != "nt":
        raise TransferError("本机调试传输需要 Windows。")
    source = ctypes.create_string_buffer(raw)
    data = _Blob(len(raw), ctypes.addressof(source))
    out = _Blob()
    crypto = ctypes.windll.crypt32
    operation = crypto.CryptUnprotectData if decrypt else crypto.CryptProtectData
    # Current-user DPAPI, no UI and no machine-wide scope.
    if not operation(ctypes.byref(data), None, None, None, None, 1, ctypes.byref(out)):
        raise TransferError("调试票据无效或不属于本机用户。")
    try:
        return ctypes.string_at(out.data, out.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(out.data))


def _decode(ticket, kind):
    try:
        if kind not in ("look", "write") or not isinstance(ticket, str) or not 1 <= len(ticket) <= 2048:
            raise ValueError
        raw = base64.b64decode(ticket, altchars=b"-_", validate=True)
        data = _protect(raw, decrypt=True)
        if len(data) != 60 or data[:4] != kind.encode()[:4]:
            raise ValueError
        end = int.from_bytes(data[4:12], "big")
        if not 0 < end - time.time() <= 601:
            raise ValueError
        return _PREFIX + data[12:28].hex(), data[28:], end
    except (ValueError, TypeError):
        raise TransferError("请使用当前用户、当前来源尚未过期的一次性调试票据。") from None


class _Channel:
    def __init__(self, pipe, end, cancelled=None):
        self.pipe, self.end, self.cancelled = pipe, end, cancelled

    def recv_bytes(self, maxlength):
        while time.time() < self.end and not (self.cancelled and self.cancelled.is_set()):
            if self.pipe.poll(0.1):
                return self.pipe.recv_bytes(maxlength)
        raise TransferError("本次调试传输已结束。")

    def send_bytes(self, data):
        self.pipe.send_bytes(data)


class Receiver:
    """Issue one source-specific ticket; receive() consumes the snapshot once."""

    def __init__(self, kind, ttl=120):
        if os.name != "nt" or kind not in ("look", "write") or not 1 <= ttl <= 600:
            raise TransferError("需使用本机 Windows 的 Look / Write 短期接收通道。")
        name, secret = secrets.token_bytes(16), secrets.token_bytes(32)
        self._end = int(time.time() + ttl + 1)
        self._stop, self._ready = threading.Event(), threading.Event()
        self._payload = None
        self._lock = threading.Lock()
        token = kind[:4].encode() + self._end.to_bytes(8, "big") + name + secret
        self.ticket = base64.urlsafe_b64encode(_protect(token)).decode("ascii")
        handle = win.CreateNamedPipe(
            _PREFIX + name.hex(), win.PIPE_ACCESS_DUPLEX | win.FILE_FLAG_OVERLAPPED | win.FILE_FLAG_FIRST_PIPE_INSTANCE,
            win.PIPE_TYPE_MESSAGE | win.PIPE_READMODE_MESSAGE | 0x08,  # PIPE_REJECT_REMOTE_CLIENTS
            1, 65536, 65536, 0, win.NULL,
        )
        threading.Thread(target=self._listen, args=(handle, secret), daemon=True).start()

    def _listen(self, handle, secret):
        try:
            with PipeConnection(handle) as pipe:
                pending = win.ConnectNamedPipe(handle, overlapped=True)
                while win.WaitForSingleObject(pending.event, 100) == win.WAIT_TIMEOUT:
                    if self._stop.is_set() or time.time() >= self._end:
                        pending.cancel()
                        pending.GetOverlappedResult(True)
                        return
                _, error = pending.GetOverlappedResult(True)
                if error:
                    return
                channel = _Channel(pipe, self._end, self._stop)
                deliver_challenge(channel, secret)
                answer_challenge(channel, secret)
                payload = json.loads(channel.recv_bytes(MAX_BYTES))
                if not isinstance(payload, dict):
                    return
                with self._lock:
                    if self._stop.is_set():
                        return
                    self._payload = payload
                channel.send_bytes(b"received")
        except (OSError, EOFError, ValueError, RuntimeError, AssertionError, AuthenticationError):
            pass
        finally:
            self._ready.set()
            if self._payload is not None and not self._stop.wait(max(0, self._end - time.time())):
                self.close()

    def receive(self, timeout=0.1):
        if not self._ready.wait(timeout):
            raise TimeoutError("等待本机调试快照。")
        with self._lock:
            if self._payload is None or self._end <= time.time():
                self._payload = None
                raise TransferError("调试通道已失效或快照已取走。")
            payload, self._payload = self._payload, None
            self._stop.set()
            return payload

    def close(self):
        self._stop.set()
        with self._lock:
            self._payload = None
        self._ready.set()


def send_snapshot(ticket, kind, collect):
    """Authenticate the local listener before accessing any source data."""
    address, secret, end = _decode(ticket, kind)
    try:
        # SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION: a listener may not
        # impersonate Look/Write's account, even during the initial handshake.
        flags = win.FILE_FLAG_OVERLAPPED | 0x00100000 | 0x00010000
        handle = win.CreateFile(address, win.GENERIC_READ | win.GENERIC_WRITE, 0, win.NULL,
                                win.OPEN_EXISTING, flags, win.NULL)
        with PipeConnection(handle) as pipe:
            win.SetNamedPipeHandleState(handle, win.PIPE_READMODE_MESSAGE, None, None)
            channel = _Channel(pipe, end)
            answer_challenge(channel, secret)
            deliver_challenge(channel, secret)
            payload = collect()
            data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
            if len(data) > MAX_BYTES or time.time() >= end:
                raise TransferError("调试快照超限或票据已过期，请缩小范围后重新取样。")
            channel.send_bytes(data)
            if channel.recv_bytes(32) != b"received":
                raise TransferError("调试快照没有确认收据。")
            return payload
    except (OSError, EOFError, AssertionError, AuthenticationError):
        raise TransferError("调试接收端不可用，请重新申请一次性票据。") from None
