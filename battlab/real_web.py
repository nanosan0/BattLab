"""真实浏览器引擎负载：系统 Edge + DevTools 协议打开指定网页，模拟浏览 / 播放。

默认打开 B 站（https://www.bilibili.com/），通过 CDP 驱动真实页面：
  * 用系统自带的 Microsoft Edge（Chromium）以可见窗口启动（有头模式），独立临时
    user-data-dir + 本地随机调试端口，测试时能亲眼看到页面；
  * 通过纯标准库实现的 WebSocket 客户端连接 DevTools 协议（CDP）；
  * mode="scroll"：在主页循环向下 / 向上滑动滚动条，模拟日常浏览信息流；
  * mode="video"：打开视频页，尝试点击播放按钮开始播放，并持续滚动 / 保持渲染；
  * 定时 `Runtime.evaluate` 读取页面滚动高度与帧统计，写入 detail 供界面显示；
  * 停止时 Browser.close → 失败再 taskkill 进程树，并清理临时配置目录。

不可用时（非 Windows / 找不到 Edge / 网络不通）error 记录原因，上层降级。
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional

from .real_common import BaseRealLoad, find_edge, kill_tree, rmtree_retry
from ._ws import WSClient

DEFAULT_HOME_URL = "https://www.bilibili.com/"
DEFAULT_VIDEO_URL = (
    "https://www.bilibili.com/video/BV1qsU3zvEBr/"
    "?spm_id_from=333.337.search-card.all.click&vd_source=2a29da24683386b2fd1811f648d87018"
)


def _free_port() -> int:
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])
    finally:
        s.close()


class _CDP:
    """极简 CDP 客户端：按 id 匹配请求 / 响应，忽略事件。"""

    def __init__(self, ws: WSClient) -> None:
        self.ws = ws
        self.next_id = 0

    def call(self, method: str, timeout: float = 6.0, **params: Any) -> Dict[str, Any]:
        self.next_id += 1
        mid = self.next_id
        self.ws.send_text(json.dumps({"id": mid, "method": method, "params": params}, ensure_ascii=False))
        deadline = time.time() + timeout
        while time.time() < deadline:
            raw = self.ws.recv_text(timeout=max(0.2, deadline - time.time()))
            if raw is None:
                continue
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if msg.get("id") == mid:
                if msg.get("error"):
                    raise RuntimeError(str(msg["error"].get("message") or msg["error"]))
                return msg.get("result") or {}
        raise TimeoutError(f"CDP 调用超时：{method}")

    def evaluate(self, expr: str, timeout: float = 8.0) -> Any:
        res = self.call("Runtime.evaluate", timeout=timeout, expression=expr,
                        returnByValue=True, awaitPromise=False)
        if (res.get("exceptionDetails") or {}).get("text"):
            raise RuntimeError(str(res["exceptionDetails"]["text"]))
        return (res.get("result") or {}).get("value")


class BrowserLoad(BaseRealLoad):
    """真实浏览器负载（Edge 打开指定网页，模拟浏览 / 视频播放）。"""

    kind = "web"
    label = "真实浏览器"
    desc = "Edge 可见窗口打开 B 站主页 · 滑动模拟浏览"

    def __init__(self, url: Optional[str] = None, mode: str = "scroll",
                 window_size: tuple = (1600, 960)) -> None:
        super().__init__()
        self.url = url or DEFAULT_HOME_URL
        self.mode = mode if mode in ("scroll", "video") else "scroll"
        self.window_size = window_size
        self._proc: Optional[subprocess.Popen] = None
        self._profile: Optional[str] = None
        self._ws: Optional[WSClient] = None
        self._cdp: Optional[_CDP] = None
        self.frames: int = 0
        self.scroll: int = 0
        self._scroll_y: float = 0.0
        self._doc_height: float = 0.0
        self._renderer: str = ""
        self._navigated = threading.Event()
        self._title: str = ""
        self._playing: bool = False
        self._vid_time: float = 0.0
        self._vid_dur: float = 0.0

    # ---- 可用性 ----
    @classmethod
    def available(cls):
        edge = find_edge()
        if edge is None:
            return False, "未找到 Microsoft Edge"
        return True, str(edge)

    @property
    def detail(self) -> str:
        bits = []
        if self.mode == "video":
            bits.append("B 站视频播放")
            if self._playing:
                bits.append(f"播放中 {self._vid_time:.0f}s/{self._vid_dur:.0f}s")
            elif self.frames:
                bits.append("等待播放")
        else:
            bits.append("B 站主页浏览")
            if self._title:
                bits.append(self._title[:20])
            if self._doc_height > 0:
                pct = min(100.0, self._scroll_y / self._doc_height * 100.0)
                bits.append(f"已滚动 {pct:.0f}%")
            if self.frames:
                bits.append(f"已交互 {self.frames} 次")
        if not bits:
            bits.append("加载中")
        return " · ".join(bits)

    # ---- 启动 ----
    def start(self) -> "BrowserLoad":
        ok, why = self.available()
        if not ok:
            self.error = why
            return self
        self.error = None
        self._stop.clear()
        self._navigated.clear()
        self._title = ""
        self.frames = 0
        self._thread = threading.Thread(target=self._run, name="battlab-real-web", daemon=True)
        self._thread.start()
        # 等待页面导航成功（或失败）
        deadline = time.time() + 25.0
        while time.time() < deadline and self.error is None:
            if self._navigated.is_set():
                break
            if self._thread is not None and not self._thread.is_alive():
                break
            time.sleep(0.1)
        if self.error is None and not self._navigated.is_set():
            self.error = "浏览器页面在 25 秒内未完成加载（可能网络不通或 Edge 异常）"
            self.stop()
        return self

    def stop(self) -> None:
        self._stop.set()
        try:
            if self._cdp is not None:
                self._cdp.call("Browser.close", timeout=1.5)
        except Exception:
            pass
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout=6.0)
        self._cleanup()

    def _cleanup(self) -> None:
        try:
            if self._ws is not None:
                self._ws.close()
        except Exception:
            pass
        self._ws = None
        self._cdp = None
        proc = self._proc
        if proc is not None:
            if proc.poll() is None:
                try:
                    proc.wait(timeout=1.2)
                except Exception:
                    pass
            kill_tree(proc.pid)
            try:
                proc.wait(timeout=2.0)
            except Exception:
                pass
        self._proc = None
        prof = self._profile
        self._profile = None
        if prof:
            rmtree_retry(prof)
        self._thread = None

    # ---- 线程主体 ----
    def _run(self) -> None:
        try:
            edge = find_edge()
            if edge is None:
                self.error = "未找到 Microsoft Edge"
                return
            port = _free_port()
            self._profile = tempfile.mkdtemp(prefix="battlab-web-")
            args = [
                str(edge),
                # 有头模式：弹出可见的 Edge 窗口，测试时能亲眼看到页面
                f"--remote-debugging-port={port}",
                f"--user-data-dir={self._profile}",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-background-mode",
                "--disable-extensions",
                f"--window-size={self.window_size[0]},{self.window_size[1]}",
                "--force-device-scale-factor=1",
                "--disable-background-timer-throttling",
                "--disable-renderer-backgrounding",
                "--disable-backgrounding-occluded-windows",
                "--disable-features=CalculateNativeWinOcclusion,Translate,msEdgeTranslate",
                # 允许自动播放（视频模式需要）
                "--autoplay-policy=no-user-gesture-required",
                "about:blank",
            ]
            self._proc = subprocess.Popen(
                args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            target = self._wait_target(port, self._stop, timeout=12.0)
            if target is None:
                self.error = "Edge 调试端口未就绪"
                return
            self._ws = WSClient(target, timeout=4.0)
            self._cdp = _CDP(self._ws)
            self._cdp.call("Page.navigate", timeout=12.0, url=self.url)
            # 等待页面 document 就绪（body 存在且标题非空）
            deadline = time.time() + 20.0
            while time.time() < deadline and not self._stop.is_set():
                try:
                    title = self._cdp.evaluate("document.title || ''", timeout=3.0)
                    if title:
                        self._title = str(title)
                        self._navigated.set()
                        break
                except Exception:
                    pass
                time.sleep(0.4)
            self._loop()
        except Exception as exc:  # noqa: BLE001
            self.error = str(exc) or type(exc).__name__

    def _loop(self) -> None:
        """周期性驱动页面：滚动浏览 / 视频播放，并回读统计。"""
        direction = 1
        while not self._stop.is_set():
            try:
                if self.mode == "video":
                    self._drive_video()
                else:
                    self._do_scroll(direction)
                    # 回读页面状态
                    st = self._read_state()
                    if st:
                        self._scroll_y = float(st.get("scrollY") or 0.0)
                        self._doc_height = float(st.get("docHeight") or 0.0)
                        self.frames += 1
                        if self._doc_height > 0 and self._scroll_y >= self._doc_height - 900:
                            direction = -1
                        elif self._scroll_y <= 0:
                            direction = 1
            except Exception:
                pass
            self._stop.wait(0.8)

    def _drive_video(self) -> None:
        """视频模式：只触发并保持播放，不滚动。"""
        st = self._ensure_video_playing()
        if st:
            self.frames += 1
            self._playing = bool(st.get("playing"))
            self._vid_time = float(st.get("time") or 0.0)
            self._vid_dur = float(st.get("dur") or 0.0)
            self._title = self._title or "B 站视频"

    def _do_scroll(self, direction: int) -> None:
        # 按可视高度自适应步长，避免固定值在页面较高时滑动过慢
        js = (
            "(() => {"
            f"  const step = Math.max(400, (window.innerHeight || 900) * 0.8);"
            f"  const d = {direction} * step;"
            "  window.scrollBy({top: d, left: 0, behavior: 'smooth'});"
            "  return window.scrollY;"
            "})()"
        )
        self._cdp.call("Runtime.evaluate", timeout=5.0, expression=js,
                       returnByValue=True, awaitPromise=False)

    def _ensure_video_playing(self) -> Optional[Dict[str, Any]]:
        """尝试点击播放按钮 / 触发自动播放（B 站视频页），返回播放状态。"""
        js = (
            "(() => {"
            "  const v = document.querySelector('video');"
            "  if (v) {"
            "    v.muted = true;"
            "    if (v.paused) { v.play().catch(() => {}); }"
            "    return {playing: !v.paused, time: v.currentTime, dur: v.duration};"
            "  }"
            "  const b = document.querySelector('.bpx-player-ctrl-play, .video-start');"
            "  if (b) { b.click(); return {clicked: true}; }"
            "  return null;"
            "})()"
        )
        try:
            raw = self._cdp.call("Runtime.evaluate", timeout=5.0, expression=js,
                                 returnByValue=True, awaitPromise=False)
            inner = raw.get("result") if isinstance(raw, dict) else None
            val = inner.get("value") if isinstance(inner, dict) else None
            return val if isinstance(val, dict) else None
        except Exception:
            return None

    def _read_state(self) -> Optional[Dict[str, Any]]:
        js = (
            "(() => ({"
            "  scrollY: window.scrollY,"
            "  docHeight: Math.max(document.body.scrollHeight, document.documentElement.scrollHeight)"
            "}))()"
        )
        raw = self._cdp.call("Runtime.evaluate", timeout=5.0, expression=js,
                             returnByValue=True, awaitPromise=False)
        # call 返回的是 CDP result（含 {"result": {"type","value"}}）
        inner = raw.get("result") if isinstance(raw, dict) else None
        val = inner.get("value") if isinstance(inner, dict) else None
        return val if isinstance(val, dict) else None

    def _wait_target(self, port: int, stop: threading.Event, timeout: float = 12.0) -> Optional[str]:
        deadline = time.time() + timeout
        while time.time() < deadline and not stop.is_set():
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=1.0) as r:
                    items = json.loads(r.read().decode("utf-8", "replace"))
                pages = [t for t in items if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]
                if pages:
                    return str(pages[0]["webSocketDebuggerUrl"])
            except Exception:
                pass
            time.sleep(0.2)
        return None


class BrowserVideoLoad(BrowserLoad):
    """真实浏览器视频播放负载：在 Edge 里打开 B 站视频页并播放。"""

    kind = "video"
    label = "真实浏览器视频"
    desc = "Edge 可见窗口打开 B 站视频页 · 浏览器播放"

    def __init__(self, url: Optional[str] = None, window_size: tuple = (1600, 960)) -> None:
        super().__init__(url=url or DEFAULT_VIDEO_URL, mode="video", window_size=window_size)
