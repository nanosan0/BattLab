"""真实网络流量负载：持续下载 / 上传，真实占用 Wi-Fi / 网卡。

* 下载线程：流式 GET 大文件并丢弃数据（支持按目标速率限速，0 = 不限速）；
* 上传线程：POST 固定大小数据块（可选，上传端点不可用时自动只跑下载）；
* 下载端点候选（按顺序探测）：Cloudflare Speedtest、阿里云 Ubuntu 镜像；
* 需要联网，结果受带宽 / 路由器 / 信号影响，复现性不如离线负载——界面和文档会明确标注。

统计字段：down_bytes / up_bytes / down_mbps / up_mbps / errors / endpoint。
纯标准库（urllib + threading），非 Windows 也可运行。
"""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from .real_common import BaseRealLoad

DEFAULT_DOWNLOAD_MBPS = 25.0
DEFAULT_UPLOAD_MBPS = 5.0

# (名称, URL) 下载候选
DEFAULT_DOWN_URLS: List[Tuple[str, str]] = [
    ("Cloudflare Speedtest", "https://speed.cloudflare.com/__down?bytes=100000000"),
    ("阿里云 Ubuntu 镜像", "https://mirrors.aliyun.com/ubuntu/ls-lR.gz"),
]
DEFAULT_UP_URL = "https://speed.cloudflare.com/__up"

_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) BattLab/1.4"
_CHUNK = 64 * 1024
_UP_CHUNK = 256 * 1024


class NetworkLoad(BaseRealLoad):
    """真实网络流量负载（下载 + 上传线程）。"""

    kind = "net"
    label = "真实网络流量"
    desc = "持续下载 / 上传 · 真实网卡流量（需联网）"

    def __init__(self, download_mbps: float = DEFAULT_DOWNLOAD_MBPS,
                 upload_mbps: float = DEFAULT_UPLOAD_MBPS,
                 download_urls: Optional[List[Tuple[str, str]]] = None,
                 upload_url: Optional[str] = None,
                 probe_timeout: float = 5.0) -> None:
        super().__init__()
        self.download_mbps = max(0.0, float(download_mbps))
        self.upload_mbps = max(0.0, float(upload_mbps))
        self.download_urls = list(download_urls) if download_urls else list(DEFAULT_DOWN_URLS)
        self.upload_url = upload_url or DEFAULT_UP_URL
        self.probe_timeout = float(probe_timeout)

        self.down_bytes = 0
        self.up_bytes = 0
        self.down_mbps = 0.0
        self.up_mbps = 0.0
        self.errors = 0
        self.endpoint: str = ""
        self.upload_ok: Optional[bool] = None
        self._down_worker: Optional[threading.Thread] = None
        self._up_worker: Optional[threading.Thread] = None
        self._ready = threading.Event()

    # ---- 可用性 / 描述 ----
    @classmethod
    def available(cls):
        try:
            import ssl  # noqa: F401
            import urllib.request  # noqa: F401
        except Exception as exc:  # pragma: no cover
            return False, f"网络组件不可用：{exc}"
        return True, ""

    @property
    def active(self) -> bool:
        return bool(self._thread is not None and self._thread.is_alive() and not self.error)

    @property
    def detail(self) -> str:
        if not self.endpoint:
            return "连接测试端点中…"
        host = urlparse(self.endpoint).hostname or "—"
        if self.down_mbps > 0.05:
            down = f"下载 {self.down_mbps:.1f} Mbps"
        elif self.down_bytes:
            down = f"下载中（已 {self.down_bytes / 1e6:.1f} MB）"
        else:
            down = "下载中…"
        if not self.upload_ok:
            up = "上传端点不可用（仅下载）"
        elif self.up_mbps > 0.05:
            up = f"上传 {self.up_mbps:.1f} Mbps"
        elif self.up_bytes:
            up = f"上传中（已 {self.up_bytes / 1e6:.2f} MB）"
        else:
            up = "上传中…"
        bits = [down, up, f"端点 {host}"]
        if self.errors:
            bits.append(f"重试 {self.errors} 次")
        return " · ".join(bits)

    # ---- 启停 ----
    def start(self) -> "NetworkLoad":
        ok, why = self.available()
        if not ok:
            self.error = why
            return self
        self.error = None
        self._stop.clear()
        self._ready.clear()
        self.down_bytes = self.up_bytes = 0
        self.down_mbps = self.up_mbps = 0.0
        self.errors = 0
        self.endpoint = ""
        self.upload_ok = None
        self._thread = threading.Thread(target=self._run, name="battlab-real-net", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=self.probe_timeout * 2 + 4.0)
        if self.error:
            self.stop()
        return self

    def stop(self) -> None:
        self._stop.set()
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout=6.0)
        self._thread = None
        self.down_mbps = 0.0
        self.up_mbps = 0.0

    # ---- 线程主体 ----
    def _run(self) -> None:
        try:
            # 1) 探测可用下载端点
            down_url = None
            for _name, url in self.download_urls:
                if self._probe_download(url):
                    down_url = url
                    break
            if not down_url:
                self.error = "网络不可达：下载测试端点全部连接失败"
                self._ready.set()
                return
            self.endpoint = down_url
            # 2) 探测上传端点（失败不致命）
            self.upload_ok = self._probe_upload(self.upload_url)
            self._ready.set()

            self._down_worker = threading.Thread(
                target=self._download_loop, args=(down_url,), name="battlab-net-down", daemon=True)
            self._down_worker.start()
            if self.upload_ok:
                self._up_worker = threading.Thread(
                    target=self._upload_loop, args=(self.upload_url,), name="battlab-net-up", daemon=True)
                self._up_worker.start()
            # 等待停止，并维持每秒刷新速率
            last_t = time.time()
            last_down, last_up = self.down_bytes, self.up_bytes
            while not self._stop.is_set():
                self._stop.wait(0.5)
                now = time.time()
                dt = now - last_t
                if dt >= 0.9:
                    self.down_mbps = round((self.down_bytes - last_down) * 8.0 / 1e6 / dt, 2)
                    self.up_mbps = round((self.up_bytes - last_up) * 8.0 / 1e6 / dt, 2)
                    last_t, last_down, last_up = now, self.down_bytes, self.up_bytes
            for w in (self._down_worker, self._up_worker):
                if w is not None:
                    w.join(timeout=3.0)
        except Exception as exc:  # noqa: BLE001
            self.error = str(exc) or type(exc).__name__
        finally:
            self._ready.set()
            self.down_mbps = 0.0
            self.up_mbps = 0.0

    def _probe_download(self, url: str) -> bool:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": _UA})
            with urllib.request.urlopen(req, timeout=self.probe_timeout) as resp:
                resp.read(32 * 1024)
            return True
        except Exception:
            return False

    def _probe_upload(self, url: str) -> bool:
        try:
            req = urllib.request.Request(
                url, data=b"x" * 16384, method="POST",
                headers={"Content-Type": "application/octet-stream", "User-Agent": _UA})
            with urllib.request.urlopen(req, timeout=max(self.probe_timeout, 8.0)) as resp:
                resp.read(256)
                return 200 <= getattr(resp, "status", 200) < 400
        except Exception:
            return False

    def _download_loop(self, url: str) -> None:
        target_bps = self.download_mbps * 1e6 / 8.0 if self.download_mbps > 0 else 0.0
        next_t = time.monotonic()
        backoff = 0.2
        while not self._stop.is_set():
            try:
                req = urllib.request.Request(url, headers={"User-Agent": _UA})
                with urllib.request.urlopen(req, timeout=8.0) as resp:
                    backoff = 0.2
                    while not self._stop.is_set():
                        chunk = resp.read(_CHUNK)
                        if not chunk:
                            break
                        self.down_bytes += len(chunk)
                        if target_bps > 0:
                            now = time.monotonic()
                            next_t = max(next_t, now) + len(chunk) / target_bps
                            delay = next_t - now
                            if delay > 0.002:
                                if self._stop.wait(delay):
                                    return
            except Exception:
                self.errors += 1
                if self._stop.wait(backoff):
                    return
                backoff = min(2.0, backoff * 1.8)

    def _upload_loop(self, url: str) -> None:
        target_bps = self.upload_mbps * 1e6 / 8.0 if self.upload_mbps > 0 else 0.0
        payload = b"x" * _UP_CHUNK
        next_t = time.monotonic()
        backoff = 0.2
        while not self._stop.is_set():
            try:
                req = urllib.request.Request(
                    url, data=payload, method="POST",
                    headers={"Content-Type": "application/octet-stream", "User-Agent": _UA})
                with urllib.request.urlopen(req, timeout=8.0) as resp:
                    resp.read(256)
                self.up_bytes += len(payload)
                backoff = 0.2
                if target_bps > 0:
                    now = time.monotonic()
                    next_t = max(next_t, now) + len(payload) / target_bps
                    delay = next_t - now
                    if delay > 0.002:
                        if self._stop.wait(delay):
                            return
            except Exception:
                self.errors += 1
                if self._stop.wait(backoff):
                    return
                backoff = min(2.0, backoff * 1.8)
