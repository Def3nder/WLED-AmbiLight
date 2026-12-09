"""A tiny MQTT 3.1.1 broker for tests: CONNECT, PUBLISH (QoS 0/1), SUBSCRIBE, PING, DISCONNECT,
retained messages and last will. Not for real use."""

from __future__ import annotations

import socket
import struct
import threading
import time


def _matches(pattern: str, topic: str) -> bool:
    p, t = pattern.split("/"), topic.split("/")
    for i, part in enumerate(p):
        if part == "#":
            return True
        if i >= len(t) or (part != "+" and part != t[i]):
            return False
    return len(p) == len(t)


def _encode_len(n: int) -> bytes:
    out = bytearray()
    while True:
        b, n = n % 128, n // 128
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _str(s: str) -> bytes:
    b = s.encode()
    return struct.pack("!H", len(b)) + b


class _Conn:
    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self.subs: list[str] = []
        self.will: tuple[str, bytes, bool] | None = None
        self.clean_exit = False
        self.lock = threading.Lock()

    def send(self, data: bytes) -> None:
        with self.lock:
            try:
                self.sock.sendall(data)
            except OSError:
                pass


class FakeBroker(threading.Thread):
    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.server = socket.socket()
        self.server.bind(("127.0.0.1", 0))
        self.server.listen()
        self.port = self.server.getsockname()[1]
        self.published: list[tuple[str, str, bool]] = []
        self.retained: dict[str, str] = {}
        self.connects: list[dict] = []
        self.conns: list[_Conn] = []
        self.lock = threading.Lock()
        self.start()

    def run(self) -> None:
        while True:
            try:
                sock, _ = self.server.accept()
            except OSError:
                return
            c = _Conn(sock)
            with self.lock:
                self.conns.append(c)
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    def close(self) -> None:
        self.server.close()
        for c in list(self.conns):
            c.sock.close()

    # --- protocol ------------------------------------------------------------------------

    @staticmethod
    def _read(sock: socket.socket, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError
            buf += chunk
        return buf

    def _packet(self, sock):
        header = self._read(sock, 1)[0]
        mult, length = 1, 0
        while True:
            b = self._read(sock, 1)[0]
            length += (b & 0x7F) * mult
            mult *= 128
            if not b & 0x80:
                break
        return header, self._read(sock, length) if length else b""

    def _serve(self, c: _Conn) -> None:
        try:
            while True:
                header, body = self._packet(c.sock)
                kind = header >> 4
                if kind == 1:
                    self._on_connect(c, body)
                elif kind == 3:
                    self._on_publish(c, header, body)
                elif kind == 8:
                    self._on_subscribe(c, body)
                elif kind == 12:
                    c.send(b"\xd0\x00")
                elif kind == 14:
                    c.clean_exit = True
                    break
        except (ConnectionError, OSError):
            pass
        finally:
            c.sock.close()
            with self.lock:
                if c in self.conns:
                    self.conns.remove(c)
            if not c.clean_exit and c.will:
                topic, payload, retain = c.will
                self._deliver(topic, payload, retain)

    def _on_connect(self, c: _Conn, body: bytes) -> None:
        pos = 0

        def take_str():
            nonlocal pos
            n = struct.unpack_from("!H", body, pos)[0]
            pos += 2
            s = body[pos:pos + n]
            pos += n
            return s

        take_str()  # protocol name
        level, flags, _keepalive = body[pos], body[pos + 1], struct.unpack_from("!H", body, pos + 2)[0]
        pos += 4
        info = {"client_id": take_str().decode(), "level": level}
        if flags & 0x04:
            topic = take_str().decode()
            payload = take_str()
            c.will = (topic, payload, bool(flags & 0x20))
            info["will"] = (topic, payload.decode(), bool(flags & 0x20))
        if flags & 0x80:
            info["username"] = take_str().decode()
        if flags & 0x40:
            info["password"] = take_str().decode()
        self.connects.append(info)
        c.send(b"\x20\x02\x00\x00")

    def _on_publish(self, c: _Conn, header: int, body: bytes) -> None:
        qos, retain = (header >> 1) & 3, bool(header & 1)
        n = struct.unpack_from("!H", body, 0)[0]
        topic = body[2:2 + n].decode()
        pos = 2 + n
        if qos:
            pid = body[pos:pos + 2]
            pos += 2
            c.send(b"\x40\x02" + pid)
        self._deliver(topic, body[pos:], retain)

    def _deliver(self, topic: str, payload: bytes, retain: bool) -> None:
        text = payload.decode("utf-8", "replace")
        with self.lock:
            self.published.append((topic, text, retain))
            if retain:
                if payload:
                    self.retained[topic] = text
                else:
                    self.retained.pop(topic, None)
            targets = [c for c in self.conns if any(_matches(s, topic) for s in c.subs)]
        packet = _str(topic) + payload
        for c in targets:
            c.send(b"\x30" + _encode_len(len(packet)) + packet)

    def _on_subscribe(self, c: _Conn, body: bytes) -> None:
        pid, pos, granted, new = body[:2], 2, bytearray(), []
        while pos < len(body):
            n = struct.unpack_from("!H", body, pos)[0]
            new.append(body[pos + 2:pos + 2 + n].decode())
            pos += 2 + n + 1
            granted.append(0)
        c.subs.extend(new)
        payload = pid + bytes(granted)
        c.send(b"\x90" + _encode_len(len(payload)) + payload)
        # like a real broker: hand out retained messages that match the new subscriptions
        with self.lock:
            retained = [(t, p) for t, p in self.retained.items() if any(_matches(s, t) for s in new)]
        for topic, text in retained:
            packet = _str(topic) + text.encode()
            c.send(b"\x31" + _encode_len(len(packet)) + packet)

    # --- test helpers --------------------------------------------------------------------

    def inject(self, topic: str, payload: str) -> None:
        """Publish as if Home Assistant sent a command."""
        self._deliver(topic, payload.encode(), False)

    def wait_for(self, predicate, timeout: float = 5.0) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            with self.lock:
                if predicate(self):
                    return True
            time.sleep(0.02)
        return False

    def last(self, topic: str) -> str | None:
        with self.lock:
            for t, p, _ in reversed(self.published):
                if t == topic:
                    return p
        return None
