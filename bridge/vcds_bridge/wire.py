"""The client end of the daemon connection, without multiprocessing.

Importing multiprocessing.connection costs about 300 ms on Windows, more than half of every CLI call. The
client needs only this: open the pipe or socket, frame messages the way multiprocessing.Connection does (the
daemon still uses it), and the key check. Both ends run the key check below, so it does not depend on which
Python version made either end.
"""
from __future__ import annotations

import hmac
import os
import pickle
import struct
import time

IS_WINDOWS = os.name == "nt"
CHALLENGE, WELCOME, FAILURE = b"#VCDS-BRIDGE-CHALLENGE#", b"#VCDS-BRIDGE-WELCOME#", b"#VCDS-BRIDGE-FAILURE#"
_NONCE = 32
_ERROR_MORE_DATA = 234


class AuthError(Exception):
    pass


def _digest(key: bytes, nonce: bytes) -> bytes:
    return hmac.new(key, nonce, "sha256").digest()


def deliver_challenge(conn, key: bytes) -> None:
    """Ask the other end to prove it holds the key."""
    nonce = os.urandom(_NONCE)
    conn.send_bytes(CHALLENGE + nonce)
    reply = conn.recv_bytes(256)
    if not hmac.compare_digest(reply or b"", _digest(key, nonce)):
        conn.send_bytes(FAILURE)
        raise AuthError("wrong key")
    conn.send_bytes(WELCOME)


def answer_challenge(conn, key: bytes) -> None:
    """Prove that this end holds the key."""
    msg = conn.recv_bytes(256) or b""
    if not msg.startswith(CHALLENGE) or len(msg) != len(CHALLENGE) + _NONCE:
        raise AuthError("not a vcds-bridge daemon")
    conn.send_bytes(_digest(key, msg[len(CHALLENGE):]))
    if conn.recv_bytes(256) != WELCOME:
        raise AuthError("wrong key")


def server_handshake(conn, key: bytes) -> None:
    deliver_challenge(conn, key)
    answer_challenge(conn, key)


def client_handshake(conn, key: bytes) -> None:
    answer_challenge(conn, key)
    deliver_challenge(conn, key)


class _Conn:
    """send/recv/poll/close, the part of multiprocessing.Connection the bridge's clients use."""

    def send(self, obj) -> None:
        self.send_bytes(pickle.dumps(obj, protocol=pickle.HIGHEST_PROTOCOL))

    def recv(self):
        data = self.recv_bytes()
        if data is None:
            raise EOFError
        return pickle.loads(data)


if IS_WINDOWS:
    import _winapi

    class PipeConn(_Conn):
        def __init__(self, handle):
            self._h = handle

        def send_bytes(self, data: bytes) -> None:
            _winapi.WriteFile(self._h, data)  # message mode: one write is one message

        def recv_bytes(self, maxlength: int | None = None) -> bytes | None:
            parts = []
            while True:
                try:
                    chunk, err = _winapi.ReadFile(self._h, 65536)
                except OSError as e:  # broken pipe: the daemon hung up
                    raise EOFError from e
                parts.append(chunk)
                if err != _ERROR_MORE_DATA:
                    break
            data = b"".join(parts)
            return None if maxlength is not None and len(data) > maxlength else data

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
        _winapi.SetNamedPipeHandleState(h, _winapi.PIPE_READMODE_MESSAGE, None, None)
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
            data = self._read(size)
            return None if maxlength is not None and size > maxlength else data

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
