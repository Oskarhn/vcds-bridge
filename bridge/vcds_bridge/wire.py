"""The client end of the daemon connection, without multiprocessing.

Importing multiprocessing.connection costs about 300 ms on Windows, more than half of every CLI call. The
client needs only this: open the pipe or socket, frame messages the way multiprocessing.Connection does (the
daemon still uses it), and the key check. Both ends run the key check below, so it does not depend on which
Python version made either end.
"""
from __future__ import annotations

import hmac
import json
import os
import struct
import time

IS_WINDOWS = os.name == "nt"
CHALLENGE, WELCOME, FAILURE = b"#VCDS-BRIDGE-CHALLENGE#", b"#VCDS-BRIDGE-WELCOME#", b"#VCDS-BRIDGE-FAILURE#"
_NONCE = 32
_ERROR_MORE_DATA = 234


MAX_REQUEST = 1 << 20  # a request is a few hundred bytes; set_text with a long text stays far below this
MAX_REPLY = 64 << 20  # a large inspect or Auto-Scan is well under 1 MiB


class AuthError(Exception):
    pass


def encode(obj) -> bytes:
    """Messages are JSON, never pickle: a message that is only data cannot run code at the other end, whoever
    sent it."""
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")


def decode_request(data: bytes | None) -> dict:
    """A client's request, checked for shape. ValueError for anything that is not {op, args, client}."""
    if data is None or len(data) > MAX_REQUEST:
        raise ValueError("request too large")  # the daemon reads with MAX_REQUEST, so this is a second guard
    req = json.loads(data.decode("utf-8"))
    if not isinstance(req, dict) or not isinstance(req.get("op", ""), str):
        raise ValueError("request must be an object with a string op")
    if not isinstance(req.get("args") or {}, dict) or not isinstance(req.get("client", "anon"), str):
        raise ValueError("args must be an object and client a string")
    return req


def _digest(key: bytes, nonce: bytes) -> bytes:
    return hmac.new(key, nonce, "sha256").digest()


def _await(conn, timeout: float | None) -> None:
    if timeout is not None and not conn.poll(timeout):
        raise AuthError("no answer to the key check")


def deliver_challenge(conn, key: bytes, timeout: float | None = None) -> None:
    """Ask the other end to prove it holds the key."""
    nonce = os.urandom(_NONCE)
    conn.send_bytes(CHALLENGE + nonce)
    _await(conn, timeout)
    reply = conn.recv_bytes(256)
    if not hmac.compare_digest(reply or b"", _digest(key, nonce)):
        conn.send_bytes(FAILURE)
        raise AuthError("wrong key")
    conn.send_bytes(WELCOME)


def answer_challenge(conn, key: bytes, timeout: float | None = None) -> None:
    """Prove that this end holds the key."""
    _await(conn, timeout)
    msg = conn.recv_bytes(256) or b""
    if not msg.startswith(CHALLENGE) or len(msg) != len(CHALLENGE) + _NONCE:
        raise AuthError("not a vcds-bridge daemon")
    conn.send_bytes(_digest(key, msg[len(CHALLENGE):]))
    _await(conn, timeout)
    if conn.recv_bytes(256) != WELCOME:
        raise AuthError("wrong key")


def server_handshake(conn, key: bytes, timeout: float | None = None) -> None:
    deliver_challenge(conn, key, timeout)
    answer_challenge(conn, key, timeout)


def client_handshake(conn, key: bytes) -> None:
    answer_challenge(conn, key)
    deliver_challenge(conn, key)


class _Conn:
    """send/recv/poll/close, the part of multiprocessing.Connection the bridge's clients use."""

    def send(self, obj) -> None:
        self.send_bytes(encode(obj))

    def recv(self):
        data = self.recv_bytes(MAX_REPLY)
        if data is None:
            raise EOFError
        try:
            return json.loads(data.decode("utf-8"))
        except (ValueError, RecursionError) as e:  # not the daemon talking: treat like a hang-up
            raise EOFError(f"unreadable reply: {type(e).__name__}") from None


if IS_WINDOWS:
    import _winapi

    class PipeConn(_Conn):
        def __init__(self, handle):
            self._h = handle

        def send_bytes(self, data: bytes) -> None:
            _winapi.WriteFile(self._h, data)  # message mode: one write is one message

        def recv_bytes(self, maxlength: int | None = None) -> bytes | None:
            parts, size = [], 0
            while True:
                try:
                    chunk, err = _winapi.ReadFile(self._h, 65536)
                except OSError as e:  # broken pipe: the daemon hung up
                    raise EOFError from e
                parts.append(chunk)
                size += len(chunk)
                if maxlength is not None and size > maxlength:
                    self.close()  # stop reading: whoever sends this much is not the daemon
                    return None
                if err != _ERROR_MORE_DATA:
                    break
            return b"".join(parts)

        def poll(self, timeout: float = 0.0) -> bool:
            deadline = time.monotonic() + timeout
            while True:
                try:
                    avail = _winapi.PeekNamedPipe(self._h, 0)[0]
                except OSError:
                    return True  # the other end hung up: a read now gives EOF
                if avail or time.monotonic() >= deadline:
                    return bool(avail)
                time.sleep(0.02)

        def close(self) -> None:
            if self._h is not None:
                _winapi.CloseHandle(self._h)
                self._h = None

        def __del__(self) -> None:  # a client that forgot to close must not leak the pipe handle
            try:
                self.close()
            except Exception:  # noqa: BLE001 - at interpreter exit the module may be gone
                pass

    def connect(address: str):
        deadline = time.monotonic() + 5
        while True:
            try:
                _winapi.WaitNamedPipe(address, 1000)
                h = _winapi.CreateFile(address, _winapi.GENERIC_READ | _winapi.GENERIC_WRITE, 0, _winapi.NULL,
                                       _winapi.OPEN_EXISTING, 0, _winapi.NULL)
                break
            except OSError as e:
                if e.winerror not in (_winapi.ERROR_SEM_TIMEOUT, _winapi.ERROR_PIPE_BUSY) \
                        or time.monotonic() > deadline:
                    raise
        try:
            _winapi.SetNamedPipeHandleState(h, _winapi.PIPE_READMODE_MESSAGE, None, None)
        except OSError:
            _winapi.CloseHandle(h)
            raise
        return PipeConn(h)
else:
    import select
    import socket

    class SockConn(_Conn):
        def __init__(self, sock):
            self._s = sock

        def _read(self, n: int) -> bytes:
            buf = bytearray()
            while len(buf) < n:
                chunk = self._s.recv(n - len(buf))
                if not chunk:
                    raise EOFError
                buf += chunk
            return bytes(buf)

        def send_bytes(self, data: bytes) -> None:
            n = len(data)
            head = struct.pack("!i", -1) + struct.pack("!Q", n) if n > 0x7FFFFFFF else struct.pack("!i", n)
            self._s.sendall(head + data)

        def recv_bytes(self, maxlength: int | None = None) -> bytes | None:
            size, = struct.unpack("!i", self._read(4))
            if size == -1:
                size, = struct.unpack("!Q", self._read(8))
            if size < 0:  # only -1 is a 64-bit length marker: any other negative size is a broken peer
                self.close()
                raise EOFError("bad frame size")
            if maxlength is not None and size > maxlength:
                self.close()
                return None  # never read (or allocate) an oversized message; the caller drops the connection
            return self._read(size)

        def poll(self, timeout: float = 0.0) -> bool:
            return bool(select.select([self._s], [], [], timeout)[0])

        def close(self) -> None:
            if self._s is not None:
                self._s.close()
                self._s = None

    def connect(address: str):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.connect(address)
        except OSError:
            s.close()
            raise
        return SockConn(s)
