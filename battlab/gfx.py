"""图形 / GPU 负载（Windows + OpenGL，纯 ctypes，不依赖 Qt 或第三方库）。

续航测试除了 CPU 负载，日常使用还包含显卡工作：
视频播放、网页 / 窗口动画合成、3D 渲染等。本模块在后台线程里创建
**隐藏窗口 + WGL OpenGL 上下文**，按目标帧率持续渲染一屏模拟场景：

  * 全屏渐变底图（模拟桌面 / 视频画面，多遍半透明混合，吃填充率）
  * 中央视频播放区（流动色带，模拟在线视频 / 会议画面叠加）
  * 滚动“页面行”（模拟网页滚动 / 列表重绘）
  * 若干半透明面板（模拟窗口动画、UI 合成）

实现要点：所有图元预先打包成顶点 / 颜色数组，每帧只调用两次
`glDrawArrays(GL_QUADS, ...)`（背景层 + 场景层），再用模型视图矩阵做缓慢
平移 / 旋转动画 —— Python 侧每帧开销 < 1ms，负载真正落在 GPU 上。

档位（level）：
  off     不加载
  light   轻度：文档 / 网页浏览
  medium  中度：办公 / 视频会议 / 在线视频
  heavy   重度：3D 渲染 / 游戏

降级：非 Windows、找不到 opengl32、驱动不支持 WGL 或上下文创建失败时，
      自动跳过图形负载（enabled 为 False，error 记录原因），不影响其它负载。
"""
from __future__ import annotations

import ctypes
import math
import os
import random
import threading
import time
from ctypes import wintypes
from typing import Any, Dict, List, Optional, Tuple

# 档位参数：width/height 为渲染分辨率，fps 为目标帧率，
# passes 为全屏底图混合遍数（主要决定填充率 / GPU 占用），layers 为半透明面板数，
# video 为视频区色带数。
# 参数按 RTX 4060 实测校准（见 README「图形负载」）；弱显卡上会自动更吃满 / 帧率更低。
GFX_LEVELS: Dict[str, Dict[str, Any]] = {
    "off": {"label": "关闭", "scene": "不加载图形负载", "width": 0, "height": 0,
            "fps": 0, "layers": 0, "passes": 0, "video": 0},
    "light": {"label": "轻度", "scene": "文档 / 网页浏览", "width": 1280, "height": 720,
              "fps": 30, "layers": 16, "passes": 70, "video": 6},
    "medium": {"label": "中度", "scene": "办公 / 视频播放", "width": 1600, "height": 900,
               "fps": 45, "layers": 48, "passes": 250, "video": 14},
    "heavy": {"label": "重度", "scene": "3D 渲染 / 游戏", "width": 1920, "height": 1080,
              "fps": 60, "layers": 180, "passes": 720, "video": 28},
}
GFX_ORDER = ["off", "light", "medium", "heavy"]

# 各负载档位默认的图形负载（未显式指定时）
PROFILE_GFX = {"idle": "off", "light": "light", "office": "medium", "heavy": "heavy", "custom": "off"}

# OpenGL 常量
GL_COLOR_BUFFER_BIT = 0x4000
GL_BLEND = 0x0BE2
GL_SRC_ALPHA = 0x0302
GL_ONE_MINUS_SRC_ALPHA = 0x0303
GL_PROJECTION = 0x1701
GL_MODELVIEW = 0x1700
GL_QUADS = 0x0007
GL_FLOAT = 0x1406
GL_VERTEX_ARRAY = 0x8074
GL_COLOR_ARRAY = 0x8076
GL_RENDERER = 0x1F01


def gfx_label(level: str) -> str:
    return GFX_LEVELS.get(level, GFX_LEVELS["off"])["label"]


def gfx_desc(level: str) -> str:
    """一行描述，如：中度 · 1600×900 @45 fps（办公 / 视频播放）。"""
    c = GFX_LEVELS.get(level, GFX_LEVELS["off"])
    if level not in GFX_LEVELS or level == "off":
        return "关闭（不加载图形负载）"
    return f"{c['label']} · {c['width']}×{c['height']} @{c['fps']} fps（{c['scene']}）"


def resolve_level(level: Optional[str], profile: str) -> str:
    """把 None / "auto" 解析为该负载档位的默认图形负载。"""
    if level is None or level == "" or level == "auto":
        return PROFILE_GFX.get(profile, "off")
    return level if level in GFX_LEVELS else PROFILE_GFX.get(profile, "off")


# --------------------------------------------------------------------------
# Win32 / WGL 绑定
# --------------------------------------------------------------------------
class _PIXELFORMATDESCRIPTOR(ctypes.Structure):
    _fields_ = [
        ("nSize", wintypes.WORD), ("nVersion", wintypes.WORD), ("dwFlags", wintypes.DWORD),
        ("iPixelType", ctypes.c_byte), ("cColorBits", ctypes.c_byte), ("cRedBits", ctypes.c_byte),
        ("cRedShift", ctypes.c_byte), ("cGreenBits", ctypes.c_byte), ("cGreenShift", ctypes.c_byte),
        ("cBlueBits", ctypes.c_byte), ("cBlueShift", ctypes.c_byte), ("cAlphaBits", ctypes.c_byte),
        ("cAlphaShift", ctypes.c_byte), ("cAccumBits", ctypes.c_byte), ("cAccumRedBits", ctypes.c_byte),
        ("cAccumGreenBits", ctypes.c_byte), ("cAccumBlueBits", ctypes.c_byte),
        ("cAccumAlphaBits", ctypes.c_byte), ("cDepthBits", ctypes.c_byte),
        ("cStencilBits", ctypes.c_byte), ("cAuxBuffers", ctypes.c_byte),
        ("iLayerType", ctypes.c_byte), ("bReserved", ctypes.c_byte),
        ("dwLayerMask", wintypes.DWORD), ("dwVisibleMask", wintypes.DWORD),
        ("dwDamageMask", wintypes.DWORD),
    ]


_WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
                              wintypes.WPARAM, wintypes.LPARAM)


class _WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT), ("lpfnWndProc", _WNDPROC), ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON), ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH), ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


_GL_CLASS = "BattLabGfxHiddenWindow"
_gl_lock = threading.Lock()
_gl_wndproc = None


def _bind_gl(gl) -> None:
    """给一个 opengl32 WinDLL 实例设置全部函数签名（每个实例需各自设置）。"""
    gl.glViewport.argtypes = [ctypes.c_int] * 4
    gl.glMatrixMode.argtypes = [wintypes.UINT]
    gl.glLoadIdentity.argtypes = []
    gl.glOrtho.argtypes = [ctypes.c_double] * 6
    gl.glClearColor.argtypes = [ctypes.c_float] * 4
    gl.glClear.argtypes = [wintypes.UINT]
    gl.glEnable.argtypes = [wintypes.UINT]
    gl.glDisable.argtypes = [wintypes.UINT]
    gl.glBlendFunc.argtypes = [wintypes.UINT, wintypes.UINT]
    gl.glPushMatrix.argtypes = []
    gl.glPopMatrix.argtypes = []
    gl.glTranslatef.argtypes = [ctypes.c_float] * 3
    gl.glRotatef.argtypes = [ctypes.c_float] * 4
    gl.glFinish.argtypes = []
    gl.glFlush.argtypes = []
    gl.glGetString.argtypes = [wintypes.UINT]
    gl.glGetString.restype = ctypes.c_char_p
    gl.glEnableClientState.argtypes = [wintypes.UINT]
    gl.glDisableClientState.argtypes = [wintypes.UINT]
    gl.glVertexPointer.argtypes = [ctypes.c_int, wintypes.UINT, ctypes.c_int, ctypes.c_void_p]
    gl.glColorPointer.argtypes = [ctypes.c_int, wintypes.UINT, ctypes.c_int, ctypes.c_void_p]
    gl.glDrawArrays.argtypes = [wintypes.UINT, ctypes.c_int, ctypes.c_int]
    gl.wglCreateContext.argtypes = [wintypes.HDC]
    gl.wglCreateContext.restype = wintypes.HANDLE
    gl.wglMakeCurrent.argtypes = [wintypes.HDC, wintypes.HANDLE]
    gl.wglDeleteContext.argtypes = [wintypes.HANDLE]


def _setup_gl() -> bool:
    """准备 WndProc 并确认 opengl32 可用（只做一次）。"""
    global _gl_wndproc
    if _gl_wndproc is not None:
        return True
    try:
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        u32.DefWindowProcW.restype = ctypes.c_ssize_t
        u32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT,
                                       wintypes.WPARAM, wintypes.LPARAM]
        _gl_wndproc = _WNDPROC(lambda h, m, w, l: u32.DefWindowProcW(h, m, w, l))
        _bind_gl(ctypes.WinDLL("opengl32", use_last_error=True))
        return True
    except Exception:
        return False


class _WglWindow:
    """隐藏窗口 + OpenGL 上下文（必须在使用的线程里创建和销毁）。"""

    def __init__(self, width: int, height: int) -> None:
        if os.name != "nt":
            raise OSError("仅 Windows 支持 OpenGL 图形负载")
        if not _setup_gl():
            raise OSError("无法加载 opengl32")
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        self._gl = ctypes.WinDLL("opengl32", use_last_error=True)
        _bind_gl(self._gl)
        self.hwnd = None
        self.hdc = None
        self.hglrc = None
        self.renderer = ""
        self.width = int(width)
        self.height = int(height)

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetModuleHandleW.restype = wintypes.HMODULE
        hinst = k32.GetModuleHandleW(None)

        u32, g32 = self._user32, self._gdi32
        with _gl_lock:
            u32.RegisterClassW.argtypes = [ctypes.POINTER(_WNDCLASSW)]
            u32.RegisterClassW.restype = wintypes.ATOM
            wc = _WNDCLASSW()
            wc.style = 0x0020  # CS_OWNDC
            wc.lpfnWndProc = _gl_wndproc
            wc.hInstance = hinst
            wc.lpszClassName = _GL_CLASS
            u32.RegisterClassW(ctypes.byref(wc))  # 重复注册会失败，忽略即可

        u32.CreateWindowExW.restype = wintypes.HWND
        u32.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
        ]
        # WS_POPUP，不显示；尺寸即渲染分辨率
        self.hwnd = u32.CreateWindowExW(0, _GL_CLASS, "battlab-gfx", 0x80000000,
                                        0, 0, self.width, self.height, None, None, hinst, None)
        if not self.hwnd:
            raise OSError("创建隐藏窗口失败")

        u32.GetDC.argtypes = [wintypes.HWND]
        u32.GetDC.restype = wintypes.HDC
        u32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        u32.DestroyWindow.argtypes = [wintypes.HWND]
        self.hdc = u32.GetDC(self.hwnd)
        if not self.hdc:
            self.close()
            raise OSError("GetDC 失败")

        g32.ChoosePixelFormat.argtypes = [wintypes.HDC, ctypes.POINTER(_PIXELFORMATDESCRIPTOR)]
        g32.ChoosePixelFormat.restype = ctypes.c_int
        g32.SetPixelFormat.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.POINTER(_PIXELFORMATDESCRIPTOR)]
        pfd = _PIXELFORMATDESCRIPTOR()
        pfd.nSize = ctypes.sizeof(_PIXELFORMATDESCRIPTOR)
        pfd.nVersion = 1
        pfd.dwFlags = 0x20 | 0x04 | 0x01          # SUPPORT_OPENGL | DRAW_TO_WINDOW | DOUBLEBUFFER
        pfd.iPixelType = 0                         # PFD_TYPE_RGBA
        pfd.cColorBits = 32
        pfd.iLayerType = 0                         # PFD_MAIN_PLANE
        pf = g32.ChoosePixelFormat(self.hdc, ctypes.byref(pfd))
        if not pf or not g32.SetPixelFormat(self.hdc, pf, ctypes.byref(pfd)):
            self.close()
            raise OSError("SetPixelFormat 失败")

        self.hglrc = self._gl.wglCreateContext(self.hdc)
        if not self.hglrc:
            self.close()
            raise OSError("wglCreateContext 失败（显卡驱动不支持 OpenGL）")
        if not self._gl.wglMakeCurrent(self.hdc, self.hglrc):
            self.close()
            raise OSError("wglMakeCurrent 失败")
        try:
            raw = self._gl.glGetString(GL_RENDERER)
            self.renderer = (raw or b"").decode("utf-8", "replace")
        except Exception:
            self.renderer = ""

    def close(self) -> None:
        try:
            if self.hglrc:
                self._gl.wglMakeCurrent(None, None)
                self._gl.wglDeleteContext(self.hglrc)
        except Exception:
            pass
        try:
            if self.hdc and self.hwnd:
                self._user32.ReleaseDC(self.hwnd, self.hdc)
        except Exception:
            pass
        try:
            if self.hwnd:
                self._user32.DestroyWindow(self.hwnd)
        except Exception:
            pass
        self.hglrc = self.hdc = self.hwnd = None


# --------------------------------------------------------------------------
# 场景：一次性打包成顶点数组
# --------------------------------------------------------------------------
# 一个四边形 = 4 个顶点 = (x, y) * 4；颜色 = (r, g, b, a) * 4
_QuadVerts = Tuple[float, float, float, float, float, float, float, float]
_QuadColors = Tuple[float, ...]   # 16 个 float


def _rot_quad(cx: float, cy: float, hw: float, hh: float, ang: float) -> _QuadVerts:
    ca, sa = math.cos(ang), math.sin(ang)
    pts = [(-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)]
    out: List[float] = []
    for px, py in pts:
        out.extend((cx + px * ca - py * sa, cy + px * sa + py * ca))
    return tuple(out)  # type: ignore[return-value]


def _solid(r: float, g: float, b: float, a: float) -> _QuadColors:
    return (r, g, b, a) * 4


def _grad(c0: Tuple[float, float, float, float], c1: Tuple[float, float, float, float],
          c2: Tuple[float, float, float, float], c3: Tuple[float, float, float, float]) -> _QuadColors:
    # 顶点顺序：左上、右上、右下、左下
    return tuple(c0) + tuple(c1) + tuple(c2) + tuple(c3)


class _Scene:
    """预打包的顶点 / 颜色数组：背景组（多次全屏混合）+ 场景组（视频 / 行 / 面板）。"""

    def __init__(self, cfg: Dict[str, Any], width: int, height: int) -> None:
        rng = random.Random(20261226)
        bg_v: List[float] = []
        bg_c: List[float] = []
        fg_v: List[float] = []
        fg_c: List[float] = []

        def add(vbuf: List[float], cbuf: List[float], verts: _QuadVerts, colors: _QuadColors) -> None:
            vbuf.extend(verts)
            cbuf.extend(colors)

        # 1) 全屏渐变底图：passes 遍半透明混合（主要填充率来源）
        passes = max(1, int(cfg.get("passes", 1)))
        w, h = float(width), float(height)
        for k in range(passes):
            ph = k * 1.37 + 0.5
            c0 = (0.06 + 0.05 * math.sin(ph), 0.12, 0.38 + 0.14 * math.cos(ph), 0.5)
            c1 = (0.52, 0.20 + 0.10 * math.cos(ph * 1.3), 0.24, 0.5)
            c2 = (0.10, 0.36, 0.50 + 0.10 * math.sin(ph), 0.5)
            c3 = (0.44, 0.12, 0.46 + 0.12 * math.cos(ph), 0.5)
            add(bg_v, bg_c, (0.0, 0.0, w, 0.0, w, h, 0.0, h), _grad(c0, c1, c2, c3))
        self.bg_quads = passes

        # 2) 中央“视频播放区”：流动色带（模拟在线视频 / 视频会议画面）
        vw, vh = width * 0.62, height * 0.52
        vx, vy = (width - vw) * 0.5, (height - vh) * 0.5
        video = max(0, int(cfg.get("video", 0)))
        for k in range(video):
            bx = vx + (k / max(1, video)) * vw
            bw = vw * (0.20 + 0.12 * rng.random())
            hf = 0.5 + 0.4 * rng.random()
            c0 = (0.95, 0.55, 0.35, 0.20)
            c1 = (0.25, 0.62, 0.95, 0.20)
            c2 = (0.85, 0.35, 0.72, 0.20)
            c3 = (0.30, 0.82, 0.55, 0.20)
            add(fg_v, fg_c, (bx, vy, bx + bw, vy, bx + bw, vy + vh * hf, bx, vy + vh * hf),
                _grad(c0, c1, c2, c3))

        # 3) 滚动“页面行”横条（模拟网页滚动 / 列表重绘）
        rows = 6
        for i in range(rows):
            y = (i + 0.25 * rng.random()) * (height / rows)
            x = width * (0.06 + 0.05 * rng.random())
            bw = width * (0.45 + 0.42 * rng.random())
            bh = max(3.0, height * 0.013)
            add(fg_v, fg_c, (x, y, x + bw, y, x + bw, y + bh, x, y + bh),
                _solid(0.78, 0.84, 0.95, 0.10))

        # 4) 半透明面板（模拟窗口动画、UI 合成）
        for _ in range(max(0, int(cfg.get("layers", 0)))):
            cx = rng.uniform(0, width)
            cy = rng.uniform(0, height)
            hw = rng.uniform(0.05, 0.14) * width
            hh = rng.uniform(0.035, 0.09) * height
            ang = rng.uniform(0, math.pi)
            r, g, b = rng.uniform(0.15, 0.95), rng.uniform(0.25, 0.85), rng.uniform(0.45, 1.0)
            a = rng.uniform(0.14, 0.30)
            add(fg_v, fg_c, _rot_quad(cx, cy, hw, hh, ang),
                _grad((r, g, b, a), (r * 0.6, g * 0.85, b, a), (min(1.0, r * 0.9), g * 0.7, b * 0.9, a),
                      (r * 0.7, g * 1.0, b * 0.8, a)))

        self.bg_verts = (ctypes.c_float * len(bg_v))(*bg_v)
        self.bg_colors = (ctypes.c_float * len(bg_c))(*bg_c)
        self.fg_verts = (ctypes.c_float * len(fg_v))(*fg_v)
        self.fg_colors = (ctypes.c_float * len(fg_c))(*fg_c)
        self.fg_quads = len(fg_v) // 8

    def draw(self, gl, width: int, height: int, t: float, sync: bool = False) -> None:
        gl.glClearColor(0.04, 0.06, 0.12, 1.0)
        gl.glClear(GL_COLOR_BUFFER_BIT)

        # 背景层：多次全屏混合
        gl.glVertexPointer(2, GL_FLOAT, 0, self.bg_verts)
        gl.glColorPointer(4, GL_FLOAT, 0, self.bg_colors)
        gl.glDrawArrays(GL_QUADS, 0, self.bg_quads * 4)

        # 场景层：视频色带 + 页面行 + 半透明面板，整体缓慢移动 / 旋转
        if self.fg_quads > 0:
            gl.glVertexPointer(2, GL_FLOAT, 0, self.fg_verts)
            gl.glColorPointer(4, GL_FLOAT, 0, self.fg_colors)
            gl.glPushMatrix()
            gl.glTranslatef(width * 0.02 * math.sin(t * 0.9),
                            height * 0.015 * math.cos(t * 1.1), 0.0)
            gl.glRotatef(3.0 * math.sin(t * 0.6), 0.0, 0.0, 1.0)
            gl.glDrawArrays(GL_QUADS, 0, self.fg_quads * 4)
            gl.glPopMatrix()

        # 平时只 flush（交给 GPU 异步执行，CPU 几乎零占用）；
        # 每 N 帧（sync=True）才 finish 同步一次，避免弱显卡上命令队列无限堆积。
        if sync:
            gl.glFinish()
        else:
            gl.glFlush()


# --------------------------------------------------------------------------
# 图形负载
# --------------------------------------------------------------------------
class GraphicsLoad:
    """后台线程持续渲染的图形 / GPU 负载。用法：g = GraphicsLoad("medium"); g.start(); ...; g.stop()。"""

    def __init__(self, level: str = "medium") -> None:
        if level not in GFX_LEVELS:
            level = "medium"
        self.level = level
        cfg = GFX_LEVELS[level]
        self.width: int = int(cfg["width"])
        self.height: int = int(cfg["height"])
        self.fps: int = int(cfg["fps"])
        self.layers: int = int(cfg["layers"])
        self.passes: int = int(cfg["passes"])
        self.video: int = int(cfg["video"])
        self.frames: int = 0
        self.measured_fps: float = 0.0
        self.renderer: str = ""
        self.error: Optional[str] = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._ready = threading.Event()

    @property
    def enabled(self) -> bool:
        return self.level != "off" and self.width > 0 and self.height > 0

    def start(self) -> "GraphicsLoad":
        if not self.enabled or self._thread is not None:
            return self
        self._stop.clear()
        self._ready.clear()
        self.error = None
        self._thread = threading.Thread(target=self._run, name="battlab-gfx", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=5.0)
        if self.error:
            # 图形负载不可用：不阻塞测试，只记录原因（上层会写日志）
            self._thread.join(timeout=2.0)
            self._thread = None
        return self

    def stop(self) -> None:
        self._stop.set()
        t = self._thread
        if t is not None:
            t.join(timeout=3.0)
            self._thread = None

    def __enter__(self) -> "GraphicsLoad":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()

    # ---- 线程主体 ----
    def _run(self) -> None:
        win = None
        winmm = None
        try:
            # 提升系统计时器精度到 1ms：否则 Windows 默认 15.6ms 粒度会把帧率拉低一半
            try:
                winmm = ctypes.WinDLL("winmm")
                winmm.timeBeginPeriod(1)
            except Exception:
                winmm = None
            win = _WglWindow(self.width, self.height)
            self.renderer = win.renderer
        except Exception as exc:
            if winmm is not None:
                try:
                    winmm.timeEndPeriod(1)
                except Exception:
                    pass
            self.error = str(exc) or type(exc).__name__
            self._ready.set()
            return

        try:
            gl = win._gl
            gl.glViewport(0, 0, self.width, self.height)
            gl.glMatrixMode(GL_PROJECTION)
            gl.glLoadIdentity()
            gl.glOrtho(0.0, float(self.width), float(self.height), 0.0, -1.0, 1.0)
            gl.glMatrixMode(GL_MODELVIEW)
            gl.glLoadIdentity()
            gl.glEnable(GL_BLEND)
            gl.glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA)
            gl.glEnableClientState(GL_VERTEX_ARRAY)
            gl.glEnableClientState(GL_COLOR_ARRAY)

            cfg = {"passes": self.passes, "layers": self.layers, "video": self.video}
            scene = _Scene(cfg, self.width, self.height)
            self._ready.set()

            target_dt = 1.0 / self.fps if self.fps > 0 else 0.0
            t = 0.0
            last = time.perf_counter()
            measure_t0 = last
            measure_frames = 0
            while not self._stop.is_set():
                frame_start = time.perf_counter()
                dt = min(0.1, frame_start - last)
                last = frame_start
                t += dt
                scene.draw(gl, self.width, self.height, t, sync=(self.frames % 30 == 0))
                self.frames += 1
                measure_frames += 1

                now = time.perf_counter()
                if now - measure_t0 >= 1.0:
                    self.measured_fps = measure_frames / (now - measure_t0)
                    measure_t0, measure_frames = now, 0

                if target_dt > 0:
                    # 等待唤醒不可靠（实测常晚 3~10ms，窗口隐藏时更明显）：
                    # 先睡到目标前 8ms，最后几毫秒自旋补齐，保证帧率稳定
                    remain = target_dt - (time.perf_counter() - frame_start)
                    if remain > 0.008:
                        self._stop.wait(remain - 0.008)
                    while not self._stop.is_set():
                        if time.perf_counter() - frame_start >= target_dt:
                            break
        except Exception as exc:
            self.error = str(exc) or type(exc).__name__
        finally:
            if win is not None:
                win.close()
            if winmm is not None:
                try:
                    winmm.timeEndPeriod(1)
                except Exception:
                    pass
            self._ready.set()
