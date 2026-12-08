"""Minimal Source/Minecraft RCON client (no dependencies).

Protocol: little-endian int32 length, int32 request id, int32 type, ASCII body, two NUL bytes.
Types: 3 = login, 2 = command, 0 = response. A failed login answers with request id -1.
"""
from __future__ import annotations

import itertools
import socket
import struct

LOGIN, COMMAND, RESPONSE = 3, 2, 0
MAX_COMMAND_BYTES = 1446  # vanilla servers reject longer RCON payloads


class RconError(Exception):
    pass


class Rcon:
    def __init__(self, host: str, port: int, password: str, timeout: float = 10.0):
        self.host, self.port, self.password, self.timeout = host, port, password, timeout
        self._sock: socket.socket | None = None
        self._ids = itertools.count(1)

    def __enter__(self) -> "Rcon":
        self.connect()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def connect(self) -> None:
        self._sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        rid = self._send(LOGIN, self.password)
        got_id, _, _ = self._recv()
        if got_id == -1 or got_id != rid:
            self.close()
            raise RconError("RCON login failed: check rcon.password in server.properties")

    def close(self) -> None:
        if self._sock:
            try:
                self._sock.close()
            finally:
                self._sock = None

    def command(self, cmd: str) -> str:
        cmd = cmd.strip().lstrip("/")
        if len(cmd.encode("utf-8")) > MAX_COMMAND_BYTES:
            raise RconError(f"command longer than {MAX_COMMAND_BYTES} bytes")
        rid = self._send(COMMAND, cmd)
        got_id, _, body = self._recv()
        if got_id != rid:
            raise RconError(f"unexpected RCON response id {got_id} (wanted {rid})")
        return body

    # -- wire -------------------------------------------------------------------------------------
    def _send(self, ptype: int, body: str) -> int:
        if not self._sock:
            raise RconError("not connected")
        rid = next(self._ids)
        payload = struct.pack("<ii", rid, ptype) + body.encode("utf-8") + b"\x00\x00"
        self._sock.sendall(struct.pack("<i", len(payload)) + payload)
        return rid

    def _recv(self) -> tuple[int, int, str]:
        (length,) = struct.unpack("<i", self._read_exact(4))
        if length < 10 or length > 1_048_576:
            raise RconError(f"bad RCON packet length {length}")
        data = self._read_exact(length)
        rid, ptype = struct.unpack("<ii", data[:8])
        return rid, ptype, data[8:-2].decode("utf-8", errors="replace")

    def _read_exact(self, n: int) -> bytes:
        assert self._sock
        buf = b""
        while len(buf) < n:
            chunk = self._sock.recv(n - len(buf))
            if not chunk:
                raise RconError("RCON connection closed by server")
            buf += chunk
        return buf
