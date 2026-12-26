"""极简 WebSocket 客户端（纯标准库），用于通过 DevTools 协议控制真实 Edge 负载。

只实现本项目需要的功能：文本帧发送 / 接收、ping-pong、分片重组。
"""
from __future__ import annotations

import base64
import os
import socket
import struct
import threading
import urllib.parse
from typing import Optional


class WSClient:
    """单连接 WebSocket 客户端（客户端帧掩码，符合 RFC 6455）。"""

    def __init__(self, url: str, timeout: float = 5.0) -> None:
        u = urllib.parse.urlparse(url)
        if u.scheme != "ws":
            raise ValueError(f"仅支持 ws:// 地址：{url}")
        host = u.hostname or "127.0.0.1"
        port = u.port or 80
        path = u.path or "/"
        if u.query:
            path += "?" + u.query
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode("ascii"))
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                self.close()
                raise ConnectionError("WebSocket 握手失败：连接被关闭")
            buf += chunk
        head, _, rest = buf.partition(b"\r\n\r\n")
        status = head.split(b"\r\n", 1)[0]
        if b" 101 " not in status:
            self.close()
            raise ConnectionError(f"WebSocket 握手失败：{status.decode('latin1', 'replace')}")
        self._buf = bytearray(rest)
        self._send_lock = threading.Lock()
        self.closed = False

    # ---- 底层读写 ----
    def _read_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(max(4096, n - len(self._buf)))
            if not chunk:
                raise EOFError("连接已关闭")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        header = bytearray([0x80 | (opcode & 0x0F)])
        n = len(payload)
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack(">H", n))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack(">Q", n))
        mask = os.urandom(4)
        header.extend(mask)
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        with self._send_lock:
            self.sock.sendall(bytes(header) + masked)

    # ---- 公共接口 ----
    def send_text(self, text: str) -> None:
        self._send_frame(0x1, text.encode("utf-8"))

    def recv_text(self, timeout: float = 5.0) -> Optional[str]:
        """接收一条完整文本消息。超时返回 None，连接关闭抛 EOFError。"""
        if self.closed:
            raise EOFError("连接已关闭")
        self.sock.settimeout(timeout)
        fragments = []
        try:
            while True:
                h = self._read_exact(2)
                b0, b1 = h[0], h[1]
                fin = bool(b0 & 0x80)
                opcode = b0 & 0x0F
                masked = bool(b1 & 0x80)
                length = b1 & 0x7F
                if length == 126:
                    length = struct.unpack(">H", self._read_exact(2))[0]
                elif length == 127:
                    length = struct.unpack(">Q", self._read_exact(8))[0]
                mask = self._read_exact(4) if masked else None
                payload = self._read_exact(length) if length else b""
                if mask:
                    payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
                if opcode == 0x9:            # ping → pong
                    self._send_frame(0xA, payload)
                    continue
                if opcode == 0xA:            # pong
                    continue
                if opcode == 0x8:            # close
                    self.closed = True
                    raise EOFError("对端关闭连接")
                if opcode in (0x1, 0x2, 0x0):
                    fragments.append(payload)
                    if fin:
                        return b"".join(fragments).decode("utf-8", "replace")
        except socket.timeout:
            return None
        except (ConnectionError, OSError) as exc:
            self.closed = True
            raise EOFError(str(exc)) from exc

    def close(self) -> None:
        self.closed = True
        try:
            self.sock.close()
        except OSError:
            pass
