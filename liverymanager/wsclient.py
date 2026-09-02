"""A minimal WebSocket client, because the core takes no dependencies.

X-Plane 12.1.1+ publishes its datarefs over a WebSocket, and this is the
smallest thing that can read one: the RFC 6455 handshake, frame decoding, and
masked text frames going out. It speaks only what the sim's API uses - text
and binary data frames, ping/pong and close - and deliberately does not
negotiate any extension, so no compression state has to be tracked.

It is a client for a socket on localhost; it is not hardened for hostile
servers beyond refusing absurd frame sizes.
"""

from __future__ import annotations

import base64
import hashlib
import os
import socket
import struct
from urllib.parse import urlsplit

#: RFC 6455 §1.3 - the constant the server mixes into the key it echoes back.
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

OP_CONT, OP_TEXT, OP_BINARY = 0x0, 0x1, 0x2
OP_CLOSE, OP_PING, OP_PONG = 0x8, 0x9, 0xA

#: One dataref update is a few hundred bytes; anything near a megabyte means
#: we are out of sync with the stream, and continuing would just buffer junk.
MAX_FRAME = 8 * 1024 * 1024


class WebSocketError(Exception):
    pass


class WebSocket:
    """One client connection. Not safe to share between threads."""

    def __init__(self, url: str, timeout: float = 10.0) -> None:
        parts = urlsplit(url)
        if parts.scheme != "ws":
            raise WebSocketError(f"Unsupported scheme '{parts.scheme}' - only ws:// is spoken.")
        self.host = parts.hostname or "127.0.0.1"
        self.port = parts.port or 80
        self.path = parts.path or "/"
        if parts.query:
            self.path += "?" + parts.query
        self.timeout = timeout
        self.sock = socket.create_connection((self.host, self.port), timeout)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._buffer = b""
        self.closed = False
        try:
            self._handshake()
        except Exception:
            self.close()
            raise

    # --- setting up ----------------------------------------------------------

    def _handshake(self) -> None:
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        request = (
            f"GET {self.path} HTTP/1.1\r\n"
            f"Host: {self.host}:{self.port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(request.encode("ascii"))

        header = self._read_until(b"\r\n\r\n")
        status, _, rest = header.partition(b"\r\n")
        if b" 101" not in status:
            raise WebSocketError(f"Server refused the upgrade: {status.decode('latin-1').strip()}")

        headers = {}
        for line in rest.split(b"\r\n"):
            name, _, value = line.partition(b":")
            if name:
                headers[name.strip().lower()] = value.strip()
        expected = base64.b64encode(hashlib.sha1((key + GUID).encode("ascii")).digest())
        if headers.get(b"sec-websocket-accept") != expected:
            raise WebSocketError("Server's handshake key did not match.")

    def _read_until(self, marker: bytes) -> bytes:
        while marker not in self._buffer:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise WebSocketError("Connection closed during the handshake.")
            self._buffer += chunk
        head, _, self._buffer = self._buffer.partition(marker)
        return head

    # --- frames --------------------------------------------------------------

    def _read_exactly(self, count: int) -> bytes:
        while len(self._buffer) < count:
            chunk = self.sock.recv(max(4096, count - len(self._buffer)))
            if not chunk:
                raise WebSocketError("Connection closed.")
            self._buffer += chunk
        out, self._buffer = self._buffer[:count], self._buffer[count:]
        return out

    def _read_frame(self) -> tuple[int, bool, bytes]:
        first, second = self._read_exactly(2)
        fin = bool(first & 0x80)
        opcode = first & 0x0F
        length = second & 0x7F
        if length == 126:
            (length,) = struct.unpack("!H", self._read_exactly(2))
        elif length == 127:
            (length,) = struct.unpack("!Q", self._read_exactly(8))
        if length > MAX_FRAME:
            raise WebSocketError(f"Frame of {length} bytes is beyond anything this API sends.")
        # A server must not mask, but honour the bit rather than mangling data.
        mask = self._read_exactly(4) if second & 0x80 else None
        payload = self._read_exactly(length)
        if mask:
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        return opcode, fin, payload

    def send(self, data: str | bytes) -> None:
        """Send one text or binary frame. Client frames are always masked."""
        if self.closed:
            raise WebSocketError("Socket is closed.")
        opcode = OP_TEXT if isinstance(data, str) else OP_BINARY
        payload = data.encode("utf-8") if isinstance(data, str) else data
        self._send_frame(opcode, payload)

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        header = bytearray([0x80 | opcode])
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 1 << 16:
            header.append(0x80 | 126)
            header += struct.pack("!H", length)
        else:
            header.append(0x80 | 127)
            header += struct.pack("!Q", length)
        mask = os.urandom(4)
        header += mask
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def receive(self) -> str | bytes | None:
        """Next message, or None once the peer has closed.

        Control frames are answered here and never returned; a message split
        across continuation frames is reassembled before it is handed back.
        """
        chunks: list[bytes] = []
        message_op = None
        while True:
            opcode, fin, payload = self._read_frame()
            if opcode == OP_CLOSE:
                self.closed = True
                try:
                    self._send_frame(OP_CLOSE, payload[:2])
                except OSError:
                    pass
                return None
            if opcode == OP_PING:
                self._send_frame(OP_PONG, payload)
                continue
            if opcode == OP_PONG:
                continue
            if opcode in (OP_TEXT, OP_BINARY):
                message_op = opcode
                chunks = [payload]
            elif opcode == OP_CONT:
                chunks.append(payload)
            else:
                raise WebSocketError(f"Unknown opcode 0x{opcode:x}.")
            if fin:
                body = b"".join(chunks)
                return body.decode("utf-8", "replace") if message_op == OP_TEXT else body

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            try:
                self._send_frame(OP_CLOSE, struct.pack("!H", 1000))
            except OSError:
                pass
        try:
            self.sock.close()
        except OSError:
            pass
