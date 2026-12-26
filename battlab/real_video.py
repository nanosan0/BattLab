"""真实本地视频硬解负载：Windows Media Foundation（MFPlay）循环播放 H.264 视频。

不是 OpenGL 画的色带，而是真正的视频播放链路：
  解码（GPU 硬解 MFT / DXVA）→ EVR 渲染 → 窗口显示。测试时会在屏幕中间打开
  一个小播放窗口循环播放随程序分发的本地 H.264 测试短片（离线、可复现）；
  可用性能计数器 `\\GPU Engine(*)\\Utilization Percentage` 的 VideoDecode 引擎看到占用。

实现：纯 ctypes 调用 mfplay.dll 的 MFPCreateMediaPlayer + IMFPMediaPlayer 虚表
（顺序与 Windows SDK mfplay.h 一致），独立线程里建窗口、跑消息泵、循环重播，
停止时 Stop → Shutdown → Release → DestroyWindow，不残留进程。

不可用时（非 Windows / 缺少视频资源 / 无法创建播放器）error 记录原因，上层降级。
"""
from __future__ import annotations

import ctypes
import os
import threading
import time
from ctypes import wintypes
from pathlib import Path
from typing import Optional

from .real_common import BaseRealLoad, asset_path

_GL_WNDPROC = None
_CLASS_NAME = "BattLabVideoDecodeWindow"
_CLASS_ATOM = None

_WM_CLOSE = 0x0010
_WS_OVERLAPPEDWINDOW = 0x00CF0000
_SW_SHOW = 5

# IMFPMediaPlayer vtable（QueryInterface..Shutdown = 39 项，见 SDK mfplay.h）
_VT_PLAY = 3
_VT_STOP = 5
_VT_GETSTATE = 13
_VT_RELEASE = 2
_VT_SHUTDOWN = 38

_MFP_STATE_PLAYING = 2
_MFP_STATE_STOPPED = 1


def _ensure_class(user32, hinst) -> bool:
    global _GL_WNDPROC, _CLASS_ATOM
    if _GL_WNDPROC is not None:
        return True
    WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
                                 wintypes.WPARAM, wintypes.LPARAM)
    user32.DefWindowProcW.restype = ctypes.c_ssize_t
    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]

    def _wndproc(hwnd, msg, wp, lp):
        if msg == _WM_CLOSE:
            return 0  # 测试期间忽略关闭：避免误点关闭中断视频负载
        return user32.DefWindowProcW(hwnd, msg, wp, lp)

    _GL_WNDPROC = WNDPROC(_wndproc)

    class _WC(ctypes.Structure):
        _fields_ = [
            ("style", wintypes.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON), ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH), ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
        ]

    wc = _WC()
    wc.style = 0x0020  # CS_OWNDC
    wc.lpfnWndProc = _GL_WNDPROC
    wc.hInstance = hinst
    wc.lpszClassName = _CLASS_NAME
    user32.RegisterClassW.argtypes = [ctypes.POINTER(_WC)]
    user32.RegisterClassW.restype = wintypes.ATOM
    _CLASS_ATOM = user32.RegisterClassW(ctypes.byref(wc))
    return bool(_CLASS_ATOM) or True  # 已注册过也算成功


class VideoDecodeLoad(BaseRealLoad):
    """本地 H.264 视频循环播放（Media Foundation 硬解）。"""

    kind = "video"
    label = "真实视频硬解"
    desc = "Media Foundation 硬解 · 本地 H.264 1080p 循环播放"

    def __init__(self, video_path: Optional[Path] = None, width: int = 960, height: int = 540) -> None:
        super().__init__()
        self.video_path = Path(video_path) if video_path else asset_path("testvideo.mp4")
        self.width = int(width)
        self.height = int(height)
        self._ready = threading.Event()
        self._playing = threading.Event()
        self.state: int = 0
        self.loops: int = 0
        self._hwnd = None

    # ---- 可用性 ----
    @classmethod
    def available(cls):
        if os.name != "nt":
            return False, "仅 Windows 支持 Media Foundation 视频硬解"
        if not asset_path("testvideo.mp4").exists():
            return False, "缺少测试视频资源 testvideo.mp4"
        if not (Path(os.environ.get("WINDIR", r"C:\Windows")) / "System32" / "mfplay.dll").exists():
            return False, "系统缺少 Media Foundation（mfplay.dll）"
        return True, ""

    @property
    def active(self) -> bool:
        return bool(self._thread is not None and self._thread.is_alive() and not self.error and self._playing.is_set())

    @property
    def detail(self) -> str:
        bits = ["Media Foundation 硬解", "本地 H.264 1080p"]
        if self._playing.is_set():
            bits.append(f"循环播放中（第 {max(1, self.loops + 1)} 遍）")
        return " · ".join(bits)

    # ---- 启停 ----
    def start(self) -> "VideoDecodeLoad":
        ok, why = self.available()
        if not ok:
            self.error = why
            return self
        if not self.video_path.exists():
            self.error = f"测试视频不存在：{self.video_path}"
            return self
        self.error = None
        self._stop.clear()
        self._ready.clear()
        self._playing.clear()
        self.state = 0
        self.loops = 0
        self._thread = threading.Thread(target=self._run, name="battlab-real-video", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=6.0)
        if self.error is None:
            self._playing.wait(timeout=5.0)
        if self.error is None and not self._playing.is_set():
            self.error = "视频未能在 5 秒内开始播放"
        if self.error:
            self.stop()
        return self

    def stop(self) -> None:
        self._stop.set()
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout=5.0)
        self._thread = None
        self._playing.clear()

    # ---- 线程主体 ----
    def _run(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        ole32 = ctypes.WinDLL("ole32")
        msg = wintypes.MSG()
        hwnd = None
        player = None
        com_inited = False
        fns = None
        try:
            # STA：MFPlay 要求线程有 COM 套间
            hr = ole32.CoInitializeEx(None, 0x2)
            com_inited = hr in (0, 1)
            try:
                _ensure_class(user32, k32.GetModuleHandleW(None))
            except Exception:
                pass
            k32.GetModuleHandleW.restype = wintypes.HMODULE
            hinst = k32.GetModuleHandleW(None)
            user32.CreateWindowExW.restype = wintypes.HWND
            user32.CreateWindowExW.argtypes = [
                wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
            ]
            user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
            user32.DestroyWindow.argtypes = [wintypes.HWND]
            user32.IsWindow.argtypes = [wintypes.HWND]
            user32.PeekMessageW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT,
                                            wintypes.UINT, wintypes.UINT]
            user32.TranslateMessage.argtypes = [ctypes.c_void_p]
            user32.DispatchMessageW.argtypes = [ctypes.c_void_p]

            sw = user32.GetSystemMetrics(0)
            sh = user32.GetSystemMetrics(1)
            x = max(0, (sw - self.width) // 2)
            y = max(0, (sh - self.height) // 2)
            hwnd = user32.CreateWindowExW(
                0, _CLASS_NAME, "BattLab · 真实视频硬解负载（本地 H.264 循环播放）",
                _WS_OVERLAPPEDWINDOW, x, y, self.width + 16, self.height + 39,
                None, None, hinst, None,
            )
            if not hwnd:
                self.error = "创建视频窗口失败"
                return
            self._hwnd = hwnd
            user32.ShowWindow(hwnd, _SW_SHOW)

            mfplay = ctypes.WinDLL("mfplay")
            mfplay.MFPCreateMediaPlayer.argtypes = [
                wintypes.LPCWSTR, wintypes.BOOL, wintypes.UINT, ctypes.c_void_p,
                wintypes.HWND, ctypes.POINTER(ctypes.c_void_p),
            ]
            mfplay.MFPCreateMediaPlayer.restype = ctypes.c_long
            pl = ctypes.c_void_p()
            hr = mfplay.MFPCreateMediaPlayer(
                str(self.video_path.resolve()), True, 0, None, hwnd, ctypes.byref(pl))
            if hr != 0 or not pl:
                self.error = f"MFPCreateMediaPlayer 失败（HRESULT 0x{hr & 0xFFFFFFFF:08X}）"
                return
            player = pl
            vtbl = ctypes.cast(player, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            fns = {
                "play": ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(vtbl[_VT_PLAY]),
                "stop": ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(vtbl[_VT_STOP]),
                "state": ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int))(vtbl[_VT_GETSTATE]),
                "release": ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl[_VT_RELEASE]),
                "shutdown": ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(vtbl[_VT_SHUTDOWN]),
            }
            self._ready.set()

            # 消息泵 + 状态检查：播完自动重播
            st = ctypes.c_int(0)
            last_check = 0.0
            while not self._stop.is_set():
                while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                    user32.TranslateMessage(ctypes.byref(msg))
                    user32.DispatchMessageW(ctypes.byref(msg))
                now = time.perf_counter()
                if now - last_check >= 0.25:
                    last_check = now
                    if not user32.IsWindow(hwnd):
                        self.error = "视频窗口被关闭"
                        break
                    if fns["state"](player, ctypes.byref(st)) == 0:
                        self.state = st.value
                        if st.value == _MFP_STATE_PLAYING:
                            self._playing.set()
                        elif st.value == _MFP_STATE_STOPPED:
                            if fns["play"](player) == 0:
                                self.loops += 1
                time.sleep(0.004)
        except Exception as exc:  # noqa: BLE001
            self.error = str(exc) or type(exc).__name__
        finally:
            self._ready.set()
            self._playing.clear()
            if fns is not None and player is not None:
                try:
                    fns["stop"](player)
                except Exception:
                    pass
                for _ in range(10):
                    try:
                        while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                            user32.TranslateMessage(ctypes.byref(msg))
                            user32.DispatchMessageW(ctypes.byref(msg))
                    except Exception:
                        break
                    time.sleep(0.005)
                try:
                    fns["shutdown"](player)
                except Exception:
                    pass
                try:
                    fns["release"](player)
                except Exception:
                    pass
            if hwnd:
                try:
                    user32.DestroyWindow(hwnd)
                except Exception:
                    pass
            self._hwnd = None
            if com_inited:
                try:
                    ole32.CoUninitialize()
                except Exception:
                    pass
