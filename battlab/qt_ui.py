"""BattLab 图形界面（PyQt6，单进程原生窗口，深色主题）。

布局参考同类桌面工具（测试控制 / 电池状态 / 测试状态 / 实时曲线 / 测试日志）。
界面数据直接来自同进程的 GuiApi（battlab.gui），不走任何浏览器 / 网络服务。

入口：main_gui.py → main()
"""
from __future__ import annotations

import ctypes
import math
import os
import sys
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from PyQt6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QBrush, QColor, QFont, QIcon, QLinearGradient, QPainter, QPainterPath, QPalette, QPen, QPixmap,
)
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMessageBox, QPlainTextEdit,
    QProgressBar, QPushButton, QScrollArea, QSizePolicy, QSpinBox, QVBoxLayout, QWidget,
)

from . import __version__
from .cpu_power import CpuPower
from .gfx import PROFILE_GFX, gfx_desc, resolve_level
from .gpu import GpuUsage
from .gui import GuiApi, _res_path
from .monitor import get_brightness
from .sysinfo import CpuFrequency, screen_refresh_hz
from .real import REAL_INFO, REAL_PROFILE, REAL_PROFILES, REAL_SINGLE_PROFILES, probe_real
from .real_web import DEFAULT_HOME_URL, DEFAULT_VIDEO_URL
from .scenario import (
    DEFAULT_ROUND_MINUTES, DEFAULT_SEGMENT_MINUTES, DEFAULT_SEGMENT_MINUTES_MAP,
    SIM_PROFILE, real_scenario_brief, scenario_brief,
)
from .util import CHART_MAX_SPAN, CHART_MIN_SPAN, clamp_view, fit_range, window_points, zoom_window

# --------------------------------------------------------------------------
# 配色
# --------------------------------------------------------------------------
C_BG = "#0b1220"
C_PANEL = "#121d33"
C_EDGE = "#223354"
C_TEXT = "#dbe6ff"
C_MUTED = "#8ea3c6"
C_FAINT = "#5d7297"
C_BLUE = "#3b82f6"
C_GREEN = "#22c55e"
C_ORANGE = "#f59e0b"
C_RED = "#ef4444"
C_CYAN = "#22d3ee"

PROFILES = [
    ("real", "真实应用 · 混合日常（Office / 浏览器 / 视频 / 网络）"),
]
PROFILE_DESC = {
    "real": "真实混合场景（按轮次切换，不可用项自动降级）：办公（Office 自动化）→ 网页（自定义网址）→ "
            "视频（自定义视频）→ 网络（真实流量）。",
    "real_video": f"{REAL_INFO['video']['desc']}。{REAL_INFO['video']['hint']}。",
    "real_web": f"{REAL_INFO['web']['desc']}。{REAL_INFO['web']['hint']}。",
    "real_office": f"{REAL_INFO['office']['desc']}。{REAL_INFO['office']['hint']}。",
    "real_net": f"{REAL_INFO['net']['desc']}。{REAL_INFO['net']['hint']}。",
}

# --------------------------------------------------------------------------
# 主题：明亮 / 黑暗
# --------------------------------------------------------------------------
_THEMES: Dict[str, Dict[str, str]] = {
    "dark": {
        "bg": "#0b1220", "panel": "#121d33", "edge": "#223354",
        "text": "#dbe6ff", "muted": "#8ea3c6", "faint": "#5d7297",
        "input": "#0d1830", "input_focus": "#3b82f6", "hover": "#1a2947",
        "btn": "#1a2947", "btn_edge": "#2b3f66", "btn_hover": "#22355b",
        "btn_pressed": "#16233e", "item": "#14213c", "sel": "#1d4ed8",
        "grid": "#182848", "grid2": "#16243f", "logbg": "#0a1426",
        "logtxt": "#b9c9e6", "dialog": "#121d33",
        "cell_bg": "#0f1a33", "cell_edge": "#1e2f4f", "bigtime": "#f59e0b",
        "dis_start_bg": "#123326", "dis_start_edge": "#163d2c", "dis_start_fg": "#4c7a63",
        "dis_stop_bg": "#2a2418", "dis_stop_edge": "#3a3020", "dis_stop_fg": "#7a6a4a",
        "dis_reset_bg": "#2a1a1c", "dis_reset_edge": "#3a2326", "dis_reset_fg": "#7a5559",
    },
    "light": {
        "bg": "#f4f6fb", "panel": "#ffffff", "edge": "#d7dce8",
        "text": "#1f2937", "muted": "#5b6b84", "faint": "#8a97ad",
        "input": "#ffffff", "input_focus": "#3b82f6", "hover": "#eef2fb",
        "btn": "#e8edf7", "btn_edge": "#cfd8e8", "btn_hover": "#dbe4f2",
        "btn_pressed": "#c8d3e6", "item": "#ffffff", "sel": "#3b82f6",
        "grid": "#e6ebf4", "grid2": "#edf1f8", "logbg": "#fbfcfe",
        "logtxt": "#334155", "dialog": "#ffffff",
        "cell_bg": "#f8fafc", "cell_edge": "#e2e8f0", "bigtime": "#d97706",
        "dis_start_bg": "#dcfce7", "dis_start_edge": "#86efac", "dis_start_fg": "#15803d",
        "dis_stop_bg": "#fef3c7", "dis_stop_edge": "#fcd34d", "dis_stop_fg": "#b45309",
        "dis_reset_bg": "#fee2e2", "dis_reset_edge": "#fca5a5", "dis_reset_fg": "#b91c1c",
    },
}

# 文字强调色（随主题切换；明亮主题用更深一档的颜色保证白底可读性）
_ACCENTS: Dict[str, Dict[str, str]] = {
    "dark": {
        "blue": "#3b82f6", "green": "#22c55e", "orange": "#f59e0b",
        "red": "#ef4444", "cyan": "#22d3ee", "muted": "#8ea3c6",
        "faint": "#5d7297", "text": "#dbe6ff",
    },
    "light": {
        "blue": "#2563eb", "green": "#15803d", "orange": "#c2410c",
        "red": "#dc2626", "cyan": "#0e7490", "muted": "#5b6b84",
        "faint": "#8a97ad", "text": "#1f2937",
    },
}

# 自绘控件（电池圆环 / 曲线）调色板，随主题切换
_PAINT_THEMES: Dict[str, Dict[str, str]] = {
    "dark": {
        "chart_bg": "#0b1426", "grid": "#182848", "grid2": "#16243f",
        "axis": "#6f84a8", "legend": "#8ea3c6", "badge": "#8fa6c8",
        "empty": "#5d7297", "dot_edge": "#ffffff",
        "gauge_track": "#1b2a47", "gauge_text": "#dbe6ff",
        "gauge_dim": "#5d7297", "gauge_sub": "#8ea3c6",
    },
    "light": {
        "chart_bg": "#ffffff", "grid": "#e2e8f0", "grid2": "#edf1f8",
        "axis": "#64748b", "legend": "#475569", "badge": "#64748b",
        "empty": "#8a97ad", "dot_edge": "#ffffff",
        "gauge_track": "#e2e8f0", "gauge_text": "#1f2937",
        "gauge_dim": "#8a97ad", "gauge_sub": "#5b6b84",
    },
}


def _acc(name: str) -> str:
    """当前主题下某个强调色的色值（用于内联样式 / 自绘文字）。"""
    pal = _ACCENTS.get(_CURRENT_THEME, _ACCENTS["light"])
    return pal.get(name, pal["text"])


def _paint_theme() -> Dict[str, str]:
    return _PAINT_THEMES.get(_CURRENT_THEME, _PAINT_THEMES["light"])


def _qss(theme: str) -> str:
    c = _THEMES.get(theme, _THEMES["light"])
    return f"""
QMainWindow, QWidget#root {{ background: {c['bg']}; }}
QLabel {{ color: {c['text']}; background: transparent; }}
QFrame#card {{ background: {c['panel']}; border: 1px solid {c['edge']}; border-radius: 10px; }}
QFrame#cell {{ background: {c['cell_bg']}; border: 1px solid {c['cell_edge']}; border-radius: 8px; }}
QLabel[cls="h1"] {{ font-size: 20px; font-weight: 700; }}
QLabel[cls="sub"] {{ color: {c['muted']}; font-size: 12px; }}
QLabel[cls="cardtitle"] {{ font-size: 14px; font-weight: 700; }}
QLabel[cls="field"] {{ color: {c['muted']}; font-size: 13px; }}
QLabel[cls="hint"] {{ color: {c['faint']}; font-size: 12px; }}
QLabel[cls="muted"] {{ color: {c['muted']}; font-size: 13px; }}
QLabel[cls="kv"] {{ font-size: 14px; font-weight: 600; }}
QLabel[cls="statk"] {{ color: {c['faint']}; font-size: 12px; }}
QLabel[cls="bigtime"] {{ color: {c['bigtime']}; font-size: 36px; font-weight: 700; }}
QLabel[cls="bigval"] {{ color: {c['text']}; font-size: 22px; font-weight: 700; }}

QPushButton {{ background: {c['btn']}; color: {c['text']}; border: 1px solid {c['btn_edge']}; border-radius: 7px;
              padding: 7px 12px; font-size: 13px; }}
QPushButton:hover {{ background: {c['btn_hover']}; }}
QPushButton:pressed {{ background: {c['btn_pressed']}; }}
QPushButton:disabled {{ color: {c['faint']}; background: {c['bg']}; border-color: {c['edge']}; }}
QPushButton[kind="start"] {{ background: #15803d; border-color: #16a34a; color: #ffffff; font-weight: 700; font-size: 14px; }}
QPushButton[kind="start"]:hover {{ background: #16a34a; }}
QPushButton[kind="start"]:disabled {{ background: {c['dis_start_bg']}; border-color: {c['dis_start_edge']}; color: {c['dis_start_fg']}; }}
QPushButton[kind="stop"] {{ background: #b45309; border-color: #d97706; color: #ffffff; font-weight: 600; }}
QPushButton[kind="stop"]:hover {{ background: #d97706; }}
QPushButton[kind="stop"]:disabled {{ background: {c['dis_stop_bg']}; border-color: {c['dis_stop_edge']}; color: {c['dis_stop_fg']}; }}
QPushButton[kind="reset"] {{ background: #991b1b; border-color: #b91c1c; color: #ffffff; font-weight: 600; }}
QPushButton[kind="reset"]:hover {{ background: #b91c1c; }}
QPushButton[kind="reset"]:disabled {{ background: {c['dis_reset_bg']}; border-color: {c['dis_reset_edge']}; color: {c['dis_reset_fg']}; }}
QPushButton[kind="flat"] {{ background: transparent; border: 1px solid transparent; color: {c['muted']};
                           padding: 5px 8px; font-size: 12px; }}
QPushButton[kind="flat"]:hover {{ background: {c['hover']}; color: {c['text']}; }}
QPushButton[kind="tab"] {{ background: {c['bg']}; border: 1px solid {c['edge']}; color: {c['muted']};
                          border-radius: 6px; padding: 4px 12px; font-size: 12px; }}
QPushButton[kind="tab"]:checked {{ background: #1d4ed8; border-color: #3b82f6; color: #ffffff; font-weight: 600; }}

QLineEdit, QComboBox {{ background: {c['input']}; border: 1px solid {c['edge']}; border-radius: 6px;
                       padding: 6px 8px; color: {c['text']}; font-size: 13px; min-height: 18px; }}
QLineEdit:focus, QComboBox:focus {{ border-color: {c['input_focus']}; }}
QComboBox QAbstractItemView {{ background: {c['item']}; color: {c['text']}; border: 1px solid {c['btn_edge']};
                              selection-background-color: {c['sel']}; outline: 0; }}
QComboBox::drop-down {{ border: none; width: 20px; }}

QPlainTextEdit {{ background: {c['logbg']}; border: 1px solid {c['edge']}; border-radius: 6px;
                 color: {c['logtxt']}; font-size: 11px; padding: 4px;
                 font-family: "Cascadia Mono", "Consolas", "Microsoft YaHei UI"; }}

QListWidget {{ background: {c['input']}; border: 1px solid {c['edge']}; border-radius: 8px;
              color: {c['text']}; font-size: 12px; outline: 0; }}
QListWidget::item {{ padding: 7px 8px; border-bottom: 1px solid {c['grid2']}; }}
QListWidget::item:selected {{ background: #1d3a6e; color: #ffffff; }}

QProgressBar {{ background: {c['input']}; border: 1px solid {c['edge']}; border-radius: 5px; text-align: center; }}
QProgressBar::chunk {{ background: #22c55e; border-radius: 4px; }}

QScrollBar:vertical {{ background: transparent; width: 8px; margin: 0; }}
QScrollBar::handle:vertical {{ background: {c['btn_edge']}; border-radius: 4px; min-height: 24px; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}

QDialog, QMessageBox {{ background: {c['dialog']}; }}
QMessageBox QLabel {{ color: {c['text']}; }}

QCheckBox {{ color: {c['text']}; font-size: 13px; spacing: 7px; }}
QCheckBox::indicator {{ width: 14px; height: 14px; border-radius: 3px;
                       border: 1px solid {c['btn_edge']}; background: {c['input']}; }}
QCheckBox::indicator:hover {{ border-color: {c['input_focus']}; }}
QCheckBox::indicator:checked {{ background: #3b82f6; border-color: #60a5fa; }}
"""


# --------------------------------------------------------------------------
# 小工具
# --------------------------------------------------------------------------
def _lbl(text: str = "", cls: Optional[str] = None) -> QLabel:
    w = QLabel(text)
    if cls:
        w.setProperty("cls", cls)
    return w


def _clock(sec: Optional[float]) -> str:
    s = int(max(0.0, float(sec or 0)))
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def _hm(minutes: Optional[float]) -> str:
    if minutes is None:
        return "--"
    tot = int(round(minutes))
    h, m = divmod(tot, 60)
    return f"{h} 小时 {m:02d} 分" if h else f"{m} 分钟"


def _ymd(ts: Optional[float]) -> str:
    if not ts:
        return "--"
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def _fnum(v, nd: int = 1, suffix: str = "") -> str:
    if v is None:
        return "--"
    try:
        return f"{float(v):.{nd}f}{suffix}"
    except (TypeError, ValueError):
        return "--"


def _nice_step(raw: float) -> float:
    if not (raw > 0):
        return 1.0
    mag = 10 ** math.floor(math.log10(raw))
    for m in (1.0, 2.0, 2.5, 5.0, 10.0):
        if m * mag >= raw:
            return m * mag
    return 10.0 * mag


# --------------------------------------------------------------------------
# 系统监控（CPU / 内存，纯 ctypes）
# --------------------------------------------------------------------------
class _FILETIME(ctypes.Structure):
    _fields_ = [("lo", ctypes.c_uint32), ("hi", ctypes.c_uint32)]

    def value(self) -> int:
        return (self.hi << 32) | self.lo


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


class SysMeter:
    """CPU 使用率 / 内存占用（Windows；其它平台返回 0）。"""

    def __init__(self) -> None:
        self._prev: Optional[Tuple[int, int, int]] = None

    @staticmethod
    def _times() -> Optional[Tuple[int, int, int]]:
        try:
            k32 = ctypes.windll.kernel32
            i, k, u = _FILETIME(), _FILETIME(), _FILETIME()
            if not k32.GetSystemTimes(ctypes.byref(i), ctypes.byref(k), ctypes.byref(u)):
                return None
            return i.value(), k.value(), u.value()
        except Exception:
            return None

    def cpu_percent(self) -> float:
        cur = self._times()
        if cur is None:
            return 0.0
        prev, self._prev = self._prev, cur
        if prev is None:
            return 0.0
        di, dk, du = cur[0] - prev[0], cur[1] - prev[1], cur[2] - prev[2]
        total = dk + du
        if total <= 0:
            return 0.0
        return max(0.0, min(100.0, (1.0 - di / total) * 100.0))

    @staticmethod
    def mem_percent() -> float:
        try:
            m = _MEMORYSTATUSEX()
            m.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
                return float(m.dwMemoryLoad)
        except Exception:
            pass
        return 0.0


# --------------------------------------------------------------------------
# 电池状态圆环
# --------------------------------------------------------------------------
class GaugeWidget(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.percent: Optional[float] = None
        self.present = False
        self.state = "等待数据"
        self.setMinimumSize(180, 190)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def set_state(self, percent: Optional[float], present: bool, state: str) -> None:
        if (percent, present, state) != (self.percent, self.present, self.state):
            self.percent, self.present, self.state = percent, present, state
            self.update()

    def paintEvent(self, _ev) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        side = min(w, h) - 26
        if side < 60:
            p.end()
            return
        cx, cy = w / 2.0, h / 2.0 - 4
        rect = QRectF(cx - side / 2.0, cy - side / 2.0, side, side)
        penw = max(10, int(side * 0.085))
        pt = _paint_theme()

        # 底环
        pen = QPen(QColor(pt["gauge_track"]), penw)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawArc(rect, 0, 360 * 16)

        # 电量弧
        pct = self.percent if (self.present and self.percent is not None) else None
        if pct is not None and pct > 0:
            color = QColor(C_BLUE)
            if pct <= 20:
                color = QColor(C_RED)
            elif pct <= 50:
                color = QColor(C_ORANGE)
            pen = QPen(color, penw)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            span = int(-360 * 16 * min(100.0, pct) / 100.0)
            p.drawArc(rect, 90 * 16, span)

        # 中心数值
        f = QFont("Microsoft YaHei UI")
        f.setPixelSize(max(28, int(side * 0.205)))
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor(pt["gauge_text"]) if pct is not None else QColor(pt["gauge_dim"]))
        txt = f"{pct:.0f}%" if pct is not None else "--"
        p.drawText(QRectF(rect.left(), cy - side * 0.20, side, side * 0.30),
                   Qt.AlignmentFlag.AlignCenter, txt)

        # 状态文字
        f2 = QFont("Microsoft YaHei UI")
        f2.setPixelSize(12)
        p.setFont(f2)
        p.setPen(QColor(pt["gauge_sub"]))
        st = self.state if self.present else "未检测到电池"
        p.drawText(QRectF(rect.left(), cy + side * 0.155, side, 22),
                   Qt.AlignmentFlag.AlignCenter, st)
        p.end()


# --------------------------------------------------------------------------
# 实时曲线（QPainter 自绘）
# --------------------------------------------------------------------------
# 指标定义：key -> (列索引, 标签, 单位, 颜色, 是否百分比 0-100)
_METRICS = {
    "overview": None,                          # 综合：多条曲线叠加
    "percent": (1, "电池电量", "%", C_BLUE, True),
    "power": (2, "放电功率", "W", C_ORANGE, False),
    "cpu": (3, "CPU 使用率", "%", C_GREEN, True),
    "cpu_power": (4, "CPU 功耗", "W", C_RED, False),
    "mem": (5, "内存占用", "%", C_CYAN, True),
}
_OVERVIEW_SERIES = [
    ("percent", 1, "电量", C_BLUE),
    ("power", 2, "功率", C_ORANGE),
    ("cpu", 3, "CPU", C_GREEN),
    ("cpu_power", 4, "CPU功耗", C_RED),
    ("mem", 5, "内存", C_CYAN),
]
# 实时曲线滑动时间窗口（秒）：默认显示最近约 7 分钟，可用滚轮/按钮缩放时间轴。
# 窗口化在绘制前统一完成（按最新时间戳取窗口并平移到 0 起点），
# 不依赖调用方裁剪/归零时间戳，所以曲线永远填满图宽、持续右移滚动。
CHART_WINDOW_SECONDS = 420.0
# 时间轴缩放上下限（与 util.CHART_MIN_SPAN / CHART_MAX_SPAN 一致，这里导出给界面按钮用）
_ZOOM_STEP_IN = 0.8
_ZOOM_STEP_OUT = 1.25


def _fmt_window(seconds: float) -> str:
    """把窗口长度格式化成“7 分钟 / 1.5 分钟 / 45 秒”。"""
    s = max(0.0, float(seconds))
    if s < 60:
        return f"{s:.0f} 秒"
    m = s / 60.0
    if abs(m - round(m)) < 0.05:
        return f"{m:.0f} 分钟"
    return f"{m:.1f} 分钟"


class _AutoScrollArea(QScrollArea):
    """纵向滚动区：sizeHint 取内部控件的自然高度，父布局在空间足够时按内容给足高度；
    空间不足时（小屏 / 矮窗口）可被压缩并出现滚动条，而不是把子控件压扁、文字重叠。"""

    def sizeHint(self) -> QSize:
        w = self.widget()
        if w is not None:
            return w.sizeHint()
        return super().sizeHint()

    def minimumSizeHint(self) -> QSize:
        return QSize(160, 100)


class ChartWidget(QWidget):
    """实时曲线：滑动时间窗口 + 轴缩放。

    交互：滚轮缩放时间轴（以鼠标位置为锚点）、Ctrl+滚轮缩放数值轴、
    左键拖动平移时间轴、双击复位；也可用卡片上的 ＋/－/⟲ 按钮。
    """

    view_changed = pyqtSignal()

    # 绘图区边距（左、右、上、下）
    ML, MR, MT, MB = 46, 14, 12, 24

    def __init__(self) -> None:
        super().__init__()
        self._raw: List[Any] = []            # 原始点（时间戳单调递增）
        self.points: List[Any] = []          # 当前可见窗口内的点（时间已平移到 0 起点）
        self.metric = "overview"   # overview | percent | power | cpu | cpu_power | mem
        self._span = CHART_WINDOW_SECONDS    # 当前时间窗口长度（秒）
        self._follow = True                  # 是否跟随最新数据（右边缘 = 最新点）
        self._x_end: Optional[float] = None  # 非跟随时窗口右边缘的原始时间戳
        self._y_range: Optional[Tuple[float, float]] = None       # 手动数值轴范围（None=自动）
        self._view: Optional[Tuple[float, float, float, float, float]] = None  # (t_first, t_last, t_start, t_end, eff)
        self._xmax = 30.0
        self._drag: Optional[Tuple[float, float, float]] = None   # (按下 x, 当时窗口起点, 可见跨度)
        self.setMinimumHeight(210)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setToolTip("滚轮：缩放时间轴 · Ctrl+滚轮：缩放数值轴 · 拖动：平移 · 双击：复位")

    # ---- 数据与视图 ----
    def set_data(self, points: List[Any], metric: str) -> None:
        metric = metric if metric in _METRICS else "overview"
        if metric != self.metric:
            self._y_range = None          # 切换指标后恢复自动数值轴
        self.metric = metric
        self._raw = list(points or [])
        self._apply_view()

    def set_metric(self, metric: str) -> None:
        self.metric = metric if metric in _METRICS else "overview"
        self._y_range = None
        self._apply_view()

    def _rows(self) -> List[Tuple[float, Any]]:
        rows: List[Tuple[float, Any]] = []
        for row in self._raw:
            try:
                rows.append((float(row[0]), row))
            except (TypeError, ValueError, IndexError):
                continue
        return rows

    def _apply_view(self) -> None:
        """按当前窗口长度 / 跟随状态 / 右边缘，裁剪出可见点并平移到 0 起点。"""
        rows = self._rows()
        if not rows:
            self.points = []
            self._view = None
            self._xmax = 30.0
            self.update()
            return
        t_first, t_last = rows[0][0], rows[-1][0]
        t_start, t_end, eff = clamp_view(t_first, t_last, self._span, self._x_end, self._follow)
        self._view = (t_first, t_last, t_start, t_end, eff)
        self._xmax = max(eff, 30.0)
        out: List[Any] = []
        for t, row in rows:
            if t < t_start - 1e-6 or t > t_end + 1e-6:
                continue
            r2 = list(row)
            r2[0] = round(t - t_start, 2)
            out.append(r2)
        self.points = out
        self.update()

    def _series(self, idx: int) -> List[Tuple[float, float]]:
        pts: List[Tuple[float, float]] = []
        for row in self.points:
            try:
                if len(row) > idx and row[idx] is not None:
                    pts.append((float(row[0]), float(row[idx])))
            except (TypeError, ValueError, IndexError):
                continue
        return pts

    # ---- 缩放 / 平移 ----
    def _frac_x(self, x: float) -> float:
        pw = max(1, self.width() - self.ML - self.MR)
        return min(1.0, max(0.0, (x - self.ML) / pw))

    def _frac_y(self, y: float) -> float:
        ph = max(1, self.height() - self.MT - self.MB)
        return min(1.0, max(0.0, 1.0 - (y - self.MT) / ph))

    def zoom_x(self, factor: float, anchor_frac: float = 1.0) -> None:
        """缩放时间轴：anchor_frac=1 以右边缘为锚点（按钮），否则以鼠标位置为锚点。"""
        if not self._view:
            return
        t_first, t_last = self._view[0], self._view[1]
        self._span, self._follow, self._x_end = zoom_window(
            self._span, factor, anchor_frac, t_first, t_last, self._follow, self._x_end)
        self._apply_view()
        self.view_changed.emit()

    def _overview_norms(self) -> Dict[str, float]:
        """综合图瓦特类指标（功率 / CPU功耗）各自的归一化基准。

        取可见窗口内最大值的 1.15 倍：归一化后曲线峰值约在 87（而不是顶到 100），
        顶部留一点余量，避免曲线贴在图框上边缘或超出后被裁掉。
        """
        norms: Dict[str, float] = {}
        for key, idx, _lbl, _c in _OVERVIEW_SERIES:
            if key in ("power", "cpu_power"):
                pts = self._series(idx)
                mx = max((v for _, v in pts), default=1.0)
                norms[key] = max(1.0, mx) * 1.15
        return norms

    def _auto_y_range(self) -> Tuple[float, float]:
        """当前指标在当前可见窗口内的自动数值轴范围 (y0, y1)。"""
        if self.metric == "overview":
            # 综合图所有曲线都画在 0-100 归一化空间：百分比类直接取值，
            # 功率 / CPU功耗 按各自可见最大值归一化到 0-100。
            # 纵轴必须覆盖「全部曲线」的实际范围（含归一化后的瓦特曲线），
            # 否则 y1 < 100 时功率 / CPU功耗 曲线会被裁到图外（表现为红线消失）。
            norms = self._overview_norms()
            vals: List[float] = []
            for key, idx, _lbl, _c in _OVERVIEW_SERIES:
                pts = self._series(idx)
                if len(pts) < 2:
                    continue
                if key in norms:
                    norm = norms[key]
                    vals.extend(v / norm * 100.0 for _, v in pts)
                else:
                    vals.extend(v for _, v in pts)
            return fit_range(vals) if vals else (0.0, 100.0)
        idx, _label, _unit, _color, is_pct = _METRICS[self.metric]
        if is_pct:
            return 0.0, 100.0
        pts = self._series(idx)
        top = max([v for _, v in pts], default=0.0) * 1.2 or 10.0
        step = _nice_step(top / 4.0)
        return 0.0, step * (int(top / step) + 1)

    def zoom_y(self, factor: float, frac_b: float = 0.5) -> None:
        """缩放数值轴：frac_b 为鼠标位置距底部的高度比例（0=底部, 1=顶部）。"""
        auto = self._auto_y_range()
        y0, y1 = self._y_range if self._y_range is not None else auto
        span = (y1 - y0) * float(factor)
        auto_span = max(1e-6, auto[1] - auto[0])
        if span >= auto_span * 0.999:
            self._y_range = None          # 缩小到自动范围即恢复自适应
        else:
            v = y0 + frac_b * (y1 - y0)
            ny0 = v - frac_b * span
            ny0 = max(auto[0], min(ny0, auto[1] - span))
            self._y_range = (ny0, ny0 + span)
        self.update()
        self.view_changed.emit()

    def zoom_in(self) -> None:
        self.zoom_x(_ZOOM_STEP_IN, 1.0)

    def zoom_out(self) -> None:
        self.zoom_x(_ZOOM_STEP_OUT, 1.0)

    def reset_view(self) -> None:
        """复位：时间窗口回到默认 7 分钟并跟随最新数据，数值轴恢复自动。"""
        self._span = CHART_WINDOW_SECONDS
        self._follow = True
        self._x_end = None
        self._y_range = None
        self._apply_view()
        self.view_changed.emit()

    def visible_span(self) -> float:
        return self._view[4] if self._view else 0.0

    def span_setting(self) -> float:
        """当前设置的时间窗口长度（秒，未按数据跨度收缩）。"""
        return self._span

    def set_span(self, span: float) -> None:
        """设置时间窗口长度（秒），并恢复跟随最新数据（对应「时间窗口」下拉框）。"""
        span = min(CHART_MAX_SPAN, max(CHART_MIN_SPAN, float(span)))
        self._span = span
        self._follow = True
        self._x_end = None
        self._apply_view()
        self.view_changed.emit()

    def y_zoom_factor(self) -> float:
        """当前数值轴相对自动范围的放大倍数（1.0 = 自动）。"""
        auto = self._auto_y_range()
        a_span = max(1e-6, auto[1] - auto[0])
        if self._y_range is None:
            return 1.0
        return a_span / max(1e-6, self._y_range[1] - self._y_range[0])

    def set_y_zoom(self, factor: float) -> None:
        """按倍数放大数值轴（<=1 恢复自动）；以自动范围中心为锚点（对应「数值轴」下拉框）。"""
        auto = self._auto_y_range()
        a_span = max(1e-6, auto[1] - auto[0])
        if factor <= 1.0:
            self._y_range = None
        else:
            span = a_span / float(factor)
            half = span / 2.0
            c = (auto[0] + auto[1]) / 2.0
            c = min(max(c, auto[0] + half), auto[1] - half)
            self._y_range = (c - half, c + half)
        self.update()
        self.view_changed.emit()

    def _pan_to(self, new_start: float) -> None:
        """把窗口起点平移到 new_start（原始时间戳），越界自动夹紧并恢复跟随。"""
        if not self._view:
            return
        t_first, t_last, _, _, eff = self._view
        if eff <= 0 or t_last - t_first <= eff:
            return
        new_start = min(max(new_start, t_first), t_last - eff)
        new_end = new_start + eff
        if new_end >= t_last - 1e-9:
            self._follow, self._x_end = True, None
        else:
            self._follow, self._x_end = False, new_end
        self._apply_view()
        self.view_changed.emit()

    # ---- 鼠标交互 ----
    def wheelEvent(self, ev) -> None:
        if not self._view:
            ev.ignore()
            return
        dy = ev.angleDelta().y()
        if not dy:
            ev.ignore()
            return
        factor = _ZOOM_STEP_IN if dy > 0 else _ZOOM_STEP_OUT
        mods = ev.modifiers()
        pos = ev.position()
        if mods & Qt.KeyboardModifier.ControlModifier:
            self.zoom_y(factor, self._frac_y(pos.y()))
        elif mods & Qt.KeyboardModifier.ShiftModifier:
            t_start, eff = self._view[2], self._view[4]
            self._pan_to(t_start - (0.15 if dy > 0 else -0.15) * eff)
        else:
            self.zoom_x(factor, self._frac_x(pos.x()))
        ev.accept()

    def mousePressEvent(self, ev) -> None:
        if ev.button() == Qt.MouseButton.LeftButton and self._view:
            t_first, t_last, t_start, _t_end, eff = self._view
            if eff > 0 and t_last - t_first > eff:
                self._drag = (ev.position().x(), t_start, eff)
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                ev.accept()
                return
        super().mousePressEvent(ev)

    def mouseMoveEvent(self, ev) -> None:
        if self._drag and self._view:
            x0, t_start0, eff = self._drag
            pw = max(1, self.width() - self.ML - self.MR)
            dt = -(ev.position().x() - x0) / pw * eff
            self._pan_to(t_start0 + dt)
            ev.accept()
            return
        super().mouseMoveEvent(ev)

    def mouseReleaseEvent(self, ev) -> None:
        if self._drag is not None:
            self._drag = None
            self.setCursor(Qt.CursorShape.CrossCursor)
            ev.accept()
            return
        super().mouseReleaseEvent(ev)

    def mouseDoubleClickEvent(self, ev) -> None:
        if ev.button() == Qt.MouseButton.LeftButton:
            self.reset_view()
            ev.accept()
            return
        super().mouseDoubleClickEvent(ev)

    def paintEvent(self, _ev) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        p.fillRect(self.rect(), QColor(_paint_theme()["chart_bg"]))

        ml, mr, mt, mb = self.ML, self.MR, self.MT, self.MB
        pw, ph = w - ml - mr, h - mt - mb
        if pw < 40 or ph < 40:
            p.end()
            return

        if self.metric == "overview":
            self._paint_overview(p, ml, mt, pw, ph)
        else:
            self._paint_single(p, ml, mt, pw, ph)
        self._draw_zoom_badge(p, ml, mt, pw)
        p.end()

    # ---- 缩放状态角标 ----
    def _draw_zoom_badge(self, p: QPainter, ml: int, mt: int, pw: int) -> None:
        if not self._view:
            return
        eff = self._view[4]
        zoomed = (self._y_range is not None
                  or eff < CHART_WINDOW_SECONDS - 0.5
                  or not self._follow)
        if not zoomed:
            return
        f = QFont("Microsoft YaHei UI")
        f.setPixelSize(10)
        p.setFont(f)
        p.setPen(QColor(_paint_theme()["badge"]))
        parts = [f"窗口 {_fmt_window(eff)}"]
        if self._y_range is not None:
            parts.append("数值轴已缩放")
        if not self._follow:
            parts.append("已平移")
        parts.append("双击复位")
        p.drawText(QRectF(ml, mt + 2, pw - 6, 14),
                   Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   " · ".join(parts))

    # ---- 单指标 ----
    def _paint_single(self, p: QPainter, ml: int, mt: int, pw: int, ph: int) -> None:
        idx, label, unit, color, is_pct = _METRICS[self.metric]
        pts = self._series(idx)

        if self._y_range is not None:
            y0, y1 = self._y_range
            step = _nice_step(max(1e-6, (y1 - y0) / 4.0))
        elif is_pct:
            y0, y1, step = 0.0, 100.0, 20.0
        else:
            top = max([v for _, v in pts], default=0.0) * 1.2 or 10.0
            step = _nice_step(top / 4.0)
            y0 = 0.0
            y1 = step * (int(top / step) + 1)
        xmax = max(self._xmax, 30.0)
        xstep = _nice_step(xmax / 5.0)

        f = QFont("Microsoft YaHei UI")
        f.setPixelSize(10)
        p.setFont(f)
        self._draw_grid(p, ml, mt, pw, ph, y0, y1, step, xmax, xstep, self.width())

        if len(pts) < 2:
            self._draw_empty(p, ml, mt, pw, ph)
            return

        c = QColor(color)

        def px(t: float, val: float) -> QPointF:
            return QPointF(ml + (t / xmax) * pw, mt + ph - (val - y0) / (y1 - y0) * ph)

        self._draw_filled_line(p, pts, c, px, mt, ph)

    # ---- 综合：多指标叠加（各自归一化到 0-100，纵轴自适应） ----
    def _paint_overview(self, p: QPainter, ml: int, mt: int, pw: int, ph: int) -> None:
        xmax = max(self._xmax, 30.0)
        any_pts = False
        for _, idx, _lbl, _c in _OVERVIEW_SERIES:
            if self._series(idx):
                any_pts = True
        xstep = _nice_step(xmax / 5.0)

        if not any_pts:
            self._draw_empty(p, ml, mt, pw, ph)
            return

        # 归一化：percent/cpu/mem 直接用 0-100；power / cpu_power 各自归一化到可见窗口内最大值的百分比
        norms = self._overview_norms()

        # 先算出每条曲线的归一化坐标（0-100 空间）
        series_norm: List[Tuple[str, List[Tuple[float, float]], QColor]] = []
        for key, idx, lbl, color in _OVERVIEW_SERIES:
            pts = self._series(idx)
            if len(pts) < 2:
                continue
            norm = norms.get(key, 100.0)
            np_ = [(t, val / norm * 100.0) for t, val in pts]
            series_norm.append((lbl, np_, QColor(color)))

        if not series_norm:
            self._draw_empty(p, ml, mt, pw, ph)
            return

        # 纵轴范围：自动（基于百分比类指标）或手动缩放后的范围
        y0, y1 = self._auto_y_range()
        if self._y_range is not None:
            y0, y1 = self._y_range

        f = QFont("Microsoft YaHei UI")
        f.setPixelSize(10)
        p.setFont(f)
        self._draw_grid(p, ml, mt, pw, ph, y0, y1, (y1 - y0) / 4.0, xmax, xstep, self.width())

        for _lbl, np_, c in series_norm:
            def px(t: float, val: float) -> QPointF:
                return QPointF(ml + (t / xmax) * pw, mt + ph - (val - y0) / (y1 - y0) * ph)
            self._draw_line(p, np_, c, px)

        # 图例
        self._draw_legend(p, ml, mt, pw)

    # ---- 绘制辅助 ----
    def _draw_grid(self, p: QPainter, ml: int, mt: int, pw: int, ph: int,
                   y0: float, y1: float, step: float, xmax: float, xstep: float,
                   width: int) -> None:
        v = y0
        guard = 0
        pt = _paint_theme()
        while v <= y1 + 1e-9 and guard < 30:
            y = mt + ph - (v - y0) / (y1 - y0) * ph
            p.setPen(QPen(QColor(pt["grid"]), 1))
            p.drawLine(QPointF(ml, y), QPointF(ml + pw, y))
            p.setPen(QColor(pt["axis"]))
            p.drawText(QRectF(2, y - 8, ml - 8, 16),
                       Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                       f"{v:.0f}")
            v += step
            guard += 1

        v = 0.0
        guard = 0
        while v <= xmax + 1e-9 and guard < 30:
            x = ml + (v / xmax) * pw
            p.setPen(QPen(QColor(pt["grid2"]), 1))
            p.drawLine(QPointF(x, mt), QPointF(x, mt + ph))
            p.setPen(QColor(pt["axis"]))
            p.drawText(QRectF(x - 24, mt + ph + 4, 48, 14),
                       Qt.AlignmentFlag.AlignCenter, f"{v:.0f}")
            v += xstep
            guard += 1

        p.setPen(QColor(pt["axis"]))
        p.drawText(QRectF(ml, mt + ph + 16, pw, 12), Qt.AlignmentFlag.AlignRight, "时间（秒）")

    def _draw_empty(self, p: QPainter, ml: int, mt: int, pw: int, ph: int) -> None:
        f2 = QFont("Microsoft YaHei UI")
        f2.setPixelSize(13)
        p.setFont(f2)
        p.setPen(QColor(_paint_theme()["empty"]))
        p.drawText(QRectF(ml, mt, pw, ph), Qt.AlignmentFlag.AlignCenter, "等待采样数据…")

    def _draw_filled_line(self, p: QPainter, pts: List[Tuple[float, float]],
                          color: QColor, px, mt: int, ph: int) -> None:
        area = QPainterPath()
        first = px(*pts[0])
        area.moveTo(first.x(), mt + ph)
        area.lineTo(first)
        for t, val in pts[1:]:
            area.lineTo(px(t, val))
        last = px(*pts[-1])
        area.lineTo(last.x(), mt + ph)
        area.closeSubpath()
        grad = QLinearGradient(0, mt, 0, mt + ph)
        c1 = QColor(color)
        c1.setAlpha(70)
        c2 = QColor(color)
        c2.setAlpha(0)
        grad.setColorAt(0.0, c1)
        grad.setColorAt(1.0, c2)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(grad))
        p.drawPath(area)
        self._draw_line(p, pts, color, px)

    def _draw_line(self, p: QPainter, pts: List[Tuple[float, float]],
                   color: QColor, px) -> None:
        line = QPainterPath()
        line.moveTo(px(*pts[0]))
        for t, val in pts[1:]:
            line.lineTo(px(t, val))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(color, 2))
        p.drawPath(line)
        p.setPen(QPen(QColor(_paint_theme()["dot_edge"]), 1.5))
        p.setBrush(QBrush(color))
        p.drawEllipse(px(*pts[-1]), 3.0, 3.0)

    def _draw_legend(self, p: QPainter, ml: int, mt: int, pw: int) -> None:
        x = ml + 6
        y = mt + 4
        for key, idx, lbl, color in _OVERVIEW_SERIES:
            if len(self._series(idx)) < 2:
                continue
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(QColor(color)))
            p.drawRect(QRectF(x, y, 10, 3))
            p.setPen(QColor(_paint_theme()["legend"]))
            f = QFont("Microsoft YaHei UI")
            f.setPixelSize(10)
            p.setFont(f)
            p.drawText(QRectF(x + 14, y - 5, 46, 14), Qt.AlignmentFlag.AlignLeft, lbl)
            x += 64


# --------------------------------------------------------------------------
# 测试报告对话框
# --------------------------------------------------------------------------
class ReportsDialog(QDialog):
    def __init__(self, api: GuiApi, parent=None) -> None:
        super().__init__(parent)
        self.api = api
        self.setWindowTitle("测试报告")
        self.resize(700, 500)
        v = QVBoxLayout(self)
        v.setContentsMargins(14, 12, 14, 12)
        v.setSpacing(8)

        v.addWidget(_lbl("历史测试记录", "cardtitle"))
        self.list = QListWidget()
        self.list.setMinimumHeight(170)
        v.addWidget(self.list, 1)

        v.addWidget(_lbl("摘要", "cardtitle"))
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setMinimumHeight(150)
        v.addWidget(self.detail, 1)

        row = QHBoxLayout()
        row.setSpacing(6)
        self.btn_demo = QPushButton("生成演示报告")
        self.btn_demo.setProperty("kind", "flat")
        self.btn_open = QPushButton("打开 HTML 报告")
        self.btn_folder = QPushButton("打开文件夹")
        self.btn_close = QPushButton("关闭")
        for b in (self.btn_demo, self.btn_open, self.btn_folder, self.btn_close):
            row.addWidget(b)
        row.addStretch(1)
        v.addLayout(row)

        self.list.currentItemChanged.connect(lambda cur, _prev: self._show(cur))
        self.btn_demo.clicked.connect(self._on_demo)
        self.btn_open.clicked.connect(self._on_open)
        self.btn_folder.clicked.connect(self._on_folder)
        self.btn_close.clicked.connect(self.accept)
        self.refresh()

    def refresh(self) -> None:
        self.list.clear()
        try:
            reports = self.api.list_reports()
        except Exception:
            reports = []
        for r in reports:
            est = _hm(r.get("estimate_min")) if r.get("ok") else "无法分析"
            tag = "  [演示]" if r.get("demo") else ("  [模拟]" if r.get("simulated") else "")
            item = QListWidgetItem(f"{r.get('name') or r.get('run_id')}{tag}    ·    {_ymd(r.get('started_at'))}    ·    {est}")
            item.setData(Qt.ItemDataRole.UserRole, r.get("run_id"))
            self.list.addItem(item)
        if self.list.count():
            self.list.setCurrentRow(0)
        else:
            self.detail.setPlainText("还没有报告。完成一次续航测试，或点「生成演示报告」看看效果。")

    def _current_id(self) -> Optional[str]:
        it = self.list.currentItem()
        return it.data(Qt.ItemDataRole.UserRole) if it else None

    def _show(self, item: Optional[QListWidgetItem]) -> None:
        if item is None:
            return
        rid = item.data(Qt.ItemDataRole.UserRole)
        try:
            d = self.api.report_detail(rid)
        except Exception as exc:
            self.detail.setPlainText(f"读取失败：{exc}")
            return
        if not d.get("ok"):
            self.detail.setPlainText(d.get("error") or "读取失败")
            return
        sm = d.get("summary") or {}
        meta = d.get("meta") or {}
        lines = [d.get("name") or "", ""]
        if meta.get("simulated"):
            lines.append("数据来源      ★ 虚拟电池（模拟数据，不代表真实电池）")
            lines.append("")
        lines.append(f"开始时间      {_ymd(meta.get('started_at'))}")
        lines.append(f"负载档位      {meta.get('profile_label') or '--'}")
        if sm.get("ok"):
            lines.append(f"预计续航      {_hm(sm.get('recommended_min'))}（100%→0%，{sm.get('method') or '--'}）")
            lines.append(f"100%→5%       {_hm(sm.get('ext95'))}")
            lines.append(f"Wh 口径       {_hm(sm.get('wh_based'))}")
            lines.append(f"实测区间      {_fnum(sm.get('start_percent'), 1)}% → {_fnum(sm.get('end_percent'), 1)}%   用时 {_hm((sm.get('duration_s') or 0) / 60.0)}")
            lines.append(f"平均放电功率  {_fnum(sm.get('avg_w'), 1, ' W')}（峰值 {_fnum(sm.get('max_w'), 1, ' W')}）")
            lines.append(f"电池健康度    {_fnum(sm.get('health_pct'), 1, '%')}")
            if sm.get("r2") is not None:
                lines.append(f"线性拟合      R² = {sm.get('r2'):.3f}")
        else:
            lines.append("未能分析：" + "；".join(sm.get("notes") or []))
        if meta.get("note"):
            lines.append("")
            lines.append(f"备注：{meta.get('note')}")
        self.detail.setPlainText("\n".join(lines))
        self.btn_open.setEnabled(bool(d.get("has_report")))
        self.btn_folder.setEnabled(True)

    def _on_demo(self) -> None:
        r = self.api.make_demo()
        if not (r or {}).get("ok"):
            QMessageBox.warning(self, "生成失败", (r or {}).get("error") or "未知错误")
            return
        self.refresh()

    def _on_open(self) -> None:
        rid = self._current_id()
        if rid:
            r = self.api.open_report(rid)
            if not (r or {}).get("ok"):
                QMessageBox.warning(self, "打开失败", (r or {}).get("error") or "未知错误")

    def _on_folder(self) -> None:
        rid = self._current_id()
        if rid:
            r = self.api.open_folder(rid)
            if not (r or {}).get("ok"):
                QMessageBox.warning(self, "打开失败", (r or {}).get("error") or "未知错误")


# --------------------------------------------------------------------------
# 主窗口
# --------------------------------------------------------------------------
class MainWindow(QMainWindow):
    def __init__(self, api: GuiApi) -> None:
        super().__init__()
        self.api = api
        self.meter = SysMeter()
        self.gpu = GpuUsage()
        self.cpu_power = CpuPower()
        self.cpu_freq = CpuFrequency()
        self._refresh_hz: Optional[int] = None
        self._refresh_ts = 0.0
        self._screen_brightness: Optional[int] = None
        self._log_index = 0
        self._metric = "overview"
        self._last_status = "idle"
        self._reports_dialog: Optional[ReportsDialog] = None
        self._history: List[List[Any]] = []   # [时间秒, 电量%, 功率W, cpu%, cpu功耗W, 内存%]
        self._hist_t0: Optional[float] = None
        self._accent_labels: List[Tuple[QLabel, str]] = []   # 随主题刷新颜色的数值标签

        self.setWindowTitle("BattLab · 笔记本电池健康与续航测试")
        self.resize(1290, 980)
        self.setMinimumSize(1100, 720)

        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(14, 12, 14, 10)
        outer.setSpacing(10)

        outer.addLayout(self._build_header())

        body = QHBoxLayout()
        body.setSpacing(10)
        body.addWidget(self._build_control_card(), 34)
        body.addWidget(self._build_battery_card(), 22)
        body.addWidget(self._build_status_card(), 28)
        outer.addLayout(body)

        bottom = QHBoxLayout()
        bottom.setSpacing(10)
        bottom.addWidget(self._build_chart_card(), 62)
        bottom.addWidget(self._build_log_card(), 38)
        outer.addLayout(bottom, 1)

        if self.api.use_virtual:
            self.chk_virtual.blockSignals(True)
            self.chk_virtual.setChecked(True)
            self.chk_virtual.blockSignals(False)
            self._sync_virtual_label()
        self._sync_gfx_hint()
        self._sync_low_stop_ui()

        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self._tick)
        self.timer.start()
        threading.Thread(target=self._load_brightness, name="battlab-bright", daemon=True).start()
        self._tick()

    # ---------------- UI 构建 ----------------
    def _card(self, title: Optional[str] = "") -> Tuple[QFrame, QVBoxLayout]:
        card = QFrame()
        card.setObjectName("card")
        v = QVBoxLayout(card)
        v.setContentsMargins(14, 12, 14, 12)
        v.setSpacing(9)
        if title:
            v.addWidget(_lbl(title, "cardtitle"))
        return card, v

    def _build_header(self) -> QHBoxLayout:
        h = QHBoxLayout()
        h.setSpacing(10)
        ic = QLabel()
        png = _res_path("assets", "battlab-icon.png")
        if png.exists():
            ic.setPixmap(QPixmap(str(png)).scaled(30, 30, Qt.AspectRatioMode.KeepAspectRatio,
                                                   Qt.TransformationMode.SmoothTransformation))
        else:
            ic.setText("●")
            ic.setStyleSheet(f"color: {_acc('blue')}; font-size: 20px;")
        h.addWidget(ic)
        col = QVBoxLayout()
        col.setSpacing(0)
        col.addWidget(_lbl("笔记本电池健康与续航测试", "h1"))
        col.addWidget(_lbl(f"BattLab v{__version__} · 电量 / 功率 / 健康度 / 续航评测", "sub"))
        h.addLayout(col)
        h.addStretch(1)
        self.btn_theme = QPushButton("🌙 黑暗" if _CURRENT_THEME == "light" else "☀ 明亮")
        self.btn_theme.setProperty("kind", "flat")
        self.btn_theme.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_theme.setToolTip("切换界面明亮 / 黑暗主题")
        self.btn_theme.clicked.connect(self._on_toggle_theme)
        h.addWidget(self.btn_theme)
        self.lbl_pill = QLabel("● 就绪")
        self.lbl_pill.setStyleSheet(f"color: {_acc('muted')}; font-size: 13px; font-weight: 600;")
        h.addWidget(self.lbl_pill)
        return h

    def _on_toggle_theme(self) -> None:
        """切换明亮 / 黑暗主题。"""
        app = QApplication.instance()
        if not app:
            return
        new_theme = "light" if _CURRENT_THEME == "dark" else "dark"
        _apply_theme(app, new_theme)
        self.btn_theme.setText("🌙 黑暗" if new_theme == "light" else "☀ 明亮")
        # 刷新内联样式的强调色 / 状态文字
        self._refresh_accents()
        try:
            self._sync_low_stop_ui()
            self._sync_gfx_hint()
            self._sync_virtual_label()
            self._tick()
        except Exception:
            pass
        # 让图表跟随主题刷新（曲线 / 电池环背景）
        for w in (self.chart, self.meter):
            try:
                w.update()
            except Exception:
                pass

    def _build_control_card(self) -> QFrame:
        card, card_v = self._card("测试控制")
        card_v.setContentsMargins(14, 10, 14, 10)
        card_v.setSpacing(6)
        # 内容放进滚动区：窗口较矮（如 1366×768 / 小屏缩放）时左侧参数面板可滚动，
        # 不会因为垂直空间不足把控件压扁、文字重叠（滚动条仅内容超出时出现）
        scroll = _AutoScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        # 注意：必须带选择器限定只作用于 viewport 本身，否则无选择器的
        # background: transparent 会级联到内部按钮/输入框，覆盖它们的 QSS 背景
        # （明亮主题下「开始测试」按钮会变成白底白字）
        scroll.viewport().setObjectName("ctrlViewport")
        scroll.viewport().setStyleSheet("QWidget#ctrlViewport { background: transparent; }")
        card_v.addWidget(scroll, 1)

        inner = QWidget()
        inner.setObjectName("ctrlInner")
        inner.setStyleSheet("QWidget#ctrlInner { background: transparent; }")
        scroll.setWidget(inner)
        v = QVBoxLayout(inner)
        v.setContentsMargins(0, 0, 4, 0)
        v.setSpacing(4)

        v.addWidget(_lbl("测试场景", "field"))
        self.cb_profile = QComboBox()
        for key, label in PROFILES:
            self.cb_profile.addItem(label, key)
        self.cb_profile.currentIndexChanged.connect(self._on_profile_changed)
        v.addWidget(self.cb_profile)
        self.lbl_desc = _lbl(PROFILE_DESC["real"], "hint")
        self.lbl_desc.setWordWrap(True)
        v.addWidget(self.lbl_desc)

        # 自定义浏览网址与视频地址（标签与输入框同行，节省纵向空间）
        row_web = QHBoxLayout()
        row_web.setSpacing(6)
        lb_web = _lbl("浏览网址", "field")
        lb_web.setFixedWidth(56)
        lb_web.setToolTip("网页浏览场景打开的网址")
        row_web.addWidget(lb_web)
        self.ed_web_url = QLineEdit()
        self.ed_web_url.setText(DEFAULT_HOME_URL)
        self.ed_web_url.setPlaceholderText("例如 https://www.bilibili.com/")
        self.ed_web_url.setToolTip("网页浏览场景打开的网址")
        self.ed_web_url.setFixedHeight(28)
        row_web.addWidget(self.ed_web_url, 1)
        v.addLayout(row_web)
        row_video = QHBoxLayout()
        row_video.setSpacing(6)
        lb_video = _lbl("视频地址", "field")
        lb_video.setFixedWidth(56)
        lb_video.setToolTip("视频播放场景打开的视频页地址")
        row_video.addWidget(lb_video)
        self.ed_video_url = QLineEdit()
        self.ed_video_url.setText(DEFAULT_VIDEO_URL)
        self.ed_video_url.setPlaceholderText("例如 https://www.bilibili.com/video/BV...")
        self.ed_video_url.setToolTip("视频播放场景打开的视频页地址")
        self.ed_video_url.setFixedHeight(28)
        row_video.addWidget(self.ed_video_url, 1)
        v.addLayout(row_video)

        # 各模块运行时间（分钟）
        v.addWidget(_lbl("各模块运行时间（分钟）", "field"))
        self._seg_spins: Dict[str, QSpinBox] = {}
        seg_meta = [
            ("office", "办公 Office"), ("web", "网页浏览器"),
            ("video", "视频播放"), ("chat", "网络流量"),
        ]
        for i in range(0, len(seg_meta), 2):
            row = QHBoxLayout()
            row.setSpacing(8)
            for key, label in seg_meta[i:i + 2]:
                box = QHBoxLayout()
                box.setSpacing(4)
                box.addWidget(_lbl(label, "hint"))
                sp = QSpinBox()
                sp.setRange(1, 240)
                sp.setValue(int(DEFAULT_SEGMENT_MINUTES_MAP.get(key, DEFAULT_SEGMENT_MINUTES)))
                sp.setSuffix(" 分")
                sp.setToolTip(f"{label}场景每次运行时长（分钟）")
                box.addWidget(sp)
                box.addStretch(1)
                self._seg_spins[key] = sp
                row.addLayout(box)
            v.addLayout(row)

        self.chk_virtual = QCheckBox("跳过电池检测（无电池时用虚拟电池）")
        self.chk_virtual.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chk_virtual.setToolTip(
            "本机没有电池时，跳过电池检测：用模拟电池跑通完整测试流程。\n"
            "数据为模拟值（按真实时间放电），仅用于体验流程 / 演示，不代表真实电池。"
        )
        self.chk_virtual.toggled.connect(self._on_virtual_toggled)
        v.addWidget(self.chk_virtual)
        self.lbl_virtual = _lbl("未开启：使用真实电池数据（无电池时无法开始测试）", "hint")
        self.lbl_virtual.setWordWrap(True)
        v.addWidget(self.lbl_virtual)

        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(4)
        grid.addWidget(_lbl("停止电量阈值", "field"), 0, 0)
        grid.addWidget(_lbl("采样间隔", "field"), 0, 1)
        grid.addWidget(_lbl("图形负载", "field"), 0, 2)
        self.cb_stop = QComboBox()
        for val in (5, 10, 20, 30):
            self.cb_stop.addItem(f"{val}%", val)
        self.cb_interval = QComboBox()
        for val in (2, 5, 10):
            self.cb_interval.addItem(f"{val} 秒", val)
        self.cb_interval.setCurrentIndex(1)
        self.cb_gfx = QComboBox()
        self.cb_gfx.addItem("自动", "auto")
        self.cb_gfx.addItem("关闭", "off")
        self.cb_gfx.addItem("轻度", "light")
        self.cb_gfx.addItem("中度", "medium")
        self.cb_gfx.addItem("重度", "heavy")
        self.cb_gfx.setToolTip(
            "图形 / GPU 负载（OpenGL 离屏渲染，模拟日常图形场景）：\n"
            "  自动：随测试场景（空闲→关闭、轻度→轻度、办公→中度、重度→重度）\n"
            "  关闭：只施加 CPU 负载\n"
            "  轻度：文档 / 网页浏览  · 中度：办公 / 视频播放  · 重度：3D 渲染 / 游戏"
        )
        self.cb_gfx.currentIndexChanged.connect(self._on_gfx_changed)
        grid.addWidget(self.cb_stop, 1, 0)
        grid.addWidget(self.cb_interval, 1, 1)
        grid.addWidget(self.cb_gfx, 1, 2)
        v.addLayout(grid)

        self.chk_keep_awake = QCheckBox("测试中阻止睡眠和黑屏")
        self.chk_keep_awake.setChecked(True)
        self.chk_keep_awake.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chk_keep_awake.setToolTip(
            "勾选（默认）：测试期间阻止系统自动睡眠和关闭显示器（黑屏），避免测试中途被打断。\n"
            "取消勾选：不干预系统电源设置，系统可能按电源计划自动睡眠 / 熄屏。"
        )
        v.addWidget(self.chk_keep_awake)

        row_bright = QHBoxLayout()
        row_bright.setSpacing(8)
        self.chk_fix_brightness = QCheckBox("测试中固定屏幕亮度")
        self.chk_fix_brightness.setChecked(True)
        self.chk_fix_brightness.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chk_fix_brightness.setToolTip(
            "勾选（默认）：测试期间把屏幕亮度固定为右侧设定值，并定期重申以抵消系统自适应亮度 / 节能调暗，\n"
            "测试结束后自动恢复原亮度。支持 DDC/CI（多数内屏与外接显示器）及 WMI 亮度控制；不支持时自动跳过。\n"
            "取消勾选：不调整屏幕亮度。"
        )
        self.chk_fix_brightness.toggled.connect(self._on_fix_brightness_toggled)
        self.spin_brightness = QSpinBox()
        self.spin_brightness.setRange(0, 100)
        self.spin_brightness.setValue(80)
        self.spin_brightness.setSuffix(" %")
        self.spin_brightness.setToolTip("测试期间固定的屏幕亮度（0-100，默认 80）")
        row_bright.addWidget(self.chk_fix_brightness)
        row_bright.addWidget(self.spin_brightness)
        row_bright.addStretch(1)
        v.addLayout(row_bright)

        row_low = QHBoxLayout()
        row_low.setSpacing(8)
        self.chk_low_stop = QCheckBox("低电量时自动结束测试")
        self.chk_low_stop.setChecked(True)
        self.chk_low_stop.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chk_low_stop.setToolTip(
            "勾选（默认）：电量降到「停止电量阈值」时自动停止测试并生成报告，避免低电量关机丢数据。\n"
            "取消勾选：不按阈值停止，一直测到手动停止、电量耗尽（0%）或达到最长时长（12 小时）。"
        )
        self.chk_low_stop.toggled.connect(self._on_low_stop_toggled)
        self.lbl_low_stop = _lbl("", "hint")
        row_low.addWidget(self.chk_low_stop)
        row_low.addWidget(self.lbl_low_stop)
        row_low.addStretch(1)
        v.addLayout(row_low)

        self.lbl_gfx = _lbl("", "hint")
        self.lbl_gfx.setWordWrap(True)
        v.addWidget(self.lbl_gfx)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.btn_start = QPushButton("▶ 开始测试")
        self.btn_start.setProperty("kind", "start")
        self.btn_stop = QPushButton("■ 停止")
        self.btn_stop.setProperty("kind", "stop")
        self.btn_reset = QPushButton("↺ 复位")
        self.btn_reset.setProperty("kind", "reset")
        for b in (self.btn_start, self.btn_stop, self.btn_reset):
            b.setMinimumHeight(34)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
        row.addWidget(self.btn_start, 2)
        row.addWidget(self.btn_stop, 1)
        row.addWidget(self.btn_reset, 1)
        v.addLayout(row)

        v.addWidget(_lbl("当前场景进度", "field"))
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(10)
        v.addWidget(self.progress)
        self.lbl_progress = _lbl("空闲 — 配置好左侧参数后点击「开始测试」", "hint")
        self.lbl_progress.setWordWrap(True)
        v.addWidget(self.lbl_progress)
        v.addStretch(1)

        self.btn_start.clicked.connect(self._on_start)
        self.btn_stop.clicked.connect(self._on_stop)
        self.btn_reset.clicked.connect(self._on_reset)
        return card

    def _build_battery_card(self) -> QFrame:
        card, v = self._card("电池状态")
        self.gauge = GaugeWidget()
        v.addWidget(self.gauge, 1)

        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(5)
        self.lbl_health = self._stat_row(grid, 0, "电池健康度")
        self.lbl_cap = self._stat_row(grid, 1, "满充 / 设计容量")
        self.lbl_cycles = self._stat_row(grid, 2, "循环次数")
        self.lbl_temp = self._stat_row(grid, 3, "电池温度")
        v.addLayout(grid)
        return card

    def _stat_row(self, grid: QGridLayout, row: int, key: str) -> QLabel:
        grid.addWidget(_lbl(key, "field"), row, 0)
        val = _lbl("--", "kv")
        val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        grid.addWidget(val, row, 1)
        return val

    def _build_status_card(self) -> QFrame:
        card, v = self._card("测试状态")
        t = _lbl("运行时间", "muted")
        t.setAlignment(Qt.AlignmentFlag.AlignCenter)
        v.addWidget(t)
        self.lbl_time = _lbl("00:00:00", "bigtime")
        self.lbl_time.setAlignment(Qt.AlignmentFlag.AlignCenter)
        v.addWidget(self.lbl_time)

        grid = QGridLayout()
        grid.setSpacing(8)
        self.v_cpu = self._cell(grid, 0, 0, "CPU 使用率", "--", "blue")
        self.v_mem = self._cell(grid, 0, 1, "内存使用率", "--", "cyan")
        self.v_cpu_power = self._cell(grid, 0, 2, "CPU 功耗", "--", "red")
        self.v_power = self._cell(grid, 1, 0, "电池放电功率", "N/A", "orange")
        self.v_temp = self._cell(grid, 1, 1, "电池温度", "--", "red")
        self.v_gpu = self._cell(grid, 1, 2, "GPU 使用率", "--", "cyan")
        self.v_cpu_freq = self._cell(grid, 2, 0, "CPU 频率", "--", "blue")
        self.v_refresh = self._cell(grid, 2, 1, "屏幕刷新率", "--", "cyan")
        self.v_brightness = self._cell(grid, 2, 2, "屏幕亮度", "--", "orange")
        v.addLayout(grid)

        grid2 = QGridLayout()
        grid2.setSpacing(6)
        self.v_avg = self._cell(grid2, 0, 0, "平均功率", "--", "green")
        self.v_samples = self._cell(grid2, 0, 1, "采样点", "0", "blue")
        self.v_est = self._cell(grid2, 0, 2, "预计续航", "--", "orange")
        self.v_state = self._cell(grid2, 0, 3, "测试状态", "空闲", "muted")
        v.addLayout(grid2)
        v.addStretch(1)
        return card

    def _cell(self, grid: QGridLayout, r: int, c: int, key: str, val: str, accent: str) -> QLabel:
        cell = QFrame()
        cell.setObjectName("cell")
        v = QVBoxLayout(cell)
        v.setContentsMargins(8, 6, 8, 6)
        v.setSpacing(1)
        k = _lbl(key, "statk")
        k.setAlignment(Qt.AlignmentFlag.AlignCenter)
        v.addWidget(k)
        lab = QLabel(val)
        lab.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lab.setStyleSheet(f"font-size: 17px; font-weight: 700; color: {_acc(accent)};")
        self._accent_labels.append((lab, accent))
        v.addWidget(lab)
        grid.addWidget(cell, r, c)
        return lab

    def _refresh_accents(self) -> None:
        """主题切换后刷新内联样式的强调色标签。"""
        for lab, accent in self._accent_labels:
            lab.setStyleSheet(f"font-size: 17px; font-weight: 700; color: {_acc(accent)};")

    def _build_chart_card(self) -> QFrame:
        card, v = self._card(None)
        head = QHBoxLayout()
        head.setSpacing(6)
        head.addWidget(_lbl("实时曲线", "cardtitle"))
        head.addSpacing(8)
        self._tab_btns: Dict[str, QPushButton] = {}
        tabs = [
            ("overview", "综合"),
            ("percent", "电池电量"),
            ("power", "放电功率"),
            ("cpu", "CPU 使用率"),
            ("cpu_power", "CPU 功耗"),
            ("mem", "内存占用"),
        ]
        for key, label in tabs:
            b = QPushButton(label)
            b.setProperty("kind", "tab")
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self._set_metric(k))
            self._tab_btns[key] = b
            head.addWidget(b)
        self._tab_btns["overview"].setChecked(True)
        head.addStretch(1)
        v.addLayout(head)

        # 第二行：轴缩放控件（时间窗口 / 数值轴下拉框 + ＋－⟲ 按钮）+ 最新值
        # 独立一行，避免挤在 tab 行被截断
        row2 = QHBoxLayout()
        row2.setSpacing(4)
        row2.addWidget(_lbl("时间窗口", "muted"))
        self.cb_chart_win = QComboBox()
        for label, secs in (("1 分钟", 60), ("3 分钟", 180), ("7 分钟", 420),
                            ("15 分钟", 900), ("30 分钟", 1800), ("60 分钟", 3600)):
            self.cb_chart_win.addItem(label, float(secs))
        self.cb_chart_win.addItem("自定义", -1.0)
        self.cb_chart_win.setToolTip("实时曲线显示的时间范围（也可在图上滚轮缩放）")
        self.cb_chart_win.activated.connect(self._on_chart_win_changed)
        row2.addWidget(self.cb_chart_win)
        # 轴缩放按钮：＋ 放大时间轴 / － 缩小 / ⟲ 复位（也可滚轮、Ctrl+滚轮、拖动、双击）
        self.btn_zoom_in = QPushButton("＋")
        self.btn_zoom_out = QPushButton("－")
        self.btn_zoom_reset = QPushButton("⟲")
        for b, tip in (
            (self.btn_zoom_in, "放大时间轴（滚轮上滚）"),
            (self.btn_zoom_out, "缩小时间轴（滚轮下滚）"),
            (self.btn_zoom_reset, "复位缩放（双击曲线）"),
        ):
            b.setProperty("kind", "flat")
            b.setFixedWidth(30)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setToolTip(tip)
            row2.addWidget(b)
        self.btn_zoom_in.clicked.connect(lambda _=False: self.chart.zoom_in())
        self.btn_zoom_out.clicked.connect(lambda _=False: self.chart.zoom_out())
        self.btn_zoom_reset.clicked.connect(lambda _=False: self.chart.reset_view())
        row2.addSpacing(6)
        row2.addWidget(_lbl("数值轴", "muted"))
        self.cb_chart_y = QComboBox()
        for label, k in (("自动", 1.0), ("放大 2×", 2.0), ("放大 4×", 4.0), ("放大 8×", 8.0)):
            self.cb_chart_y.addItem(label, float(k))
        self.cb_chart_y.addItem("自定义", -1.0)
        self.cb_chart_y.setToolTip("纵轴显示范围（也可在图上 Ctrl+滚轮 缩放）")
        self.cb_chart_y.activated.connect(self._on_chart_y_changed)
        row2.addWidget(self.cb_chart_y)
        self.lbl_chart_win = _lbl("", "muted")
        self.lbl_chart_win.setToolTip("实际显示的时间范围；滚轮缩放时间轴 · Ctrl+滚轮缩放数值轴 · 拖动平移 · 双击复位")
        row2.addWidget(self.lbl_chart_win)
        row2.addStretch(1)
        self.lbl_chart_latest = _lbl("", "muted")
        row2.addWidget(self.lbl_chart_latest)
        v.addLayout(row2)

        self.chart = ChartWidget()
        self.chart.view_changed.connect(self._update_chart_win_label)
        v.addWidget(self.chart, 1)
        self._update_chart_win_label()
        return card

    def _on_chart_win_changed(self, idx: int) -> None:
        secs = self.cb_chart_win.itemData(idx)
        if secs and secs > 0:
            self.chart.set_span(float(secs))

    def _on_chart_y_changed(self, idx: int) -> None:
        k = self.cb_chart_y.itemData(idx)
        if k and k > 0:
            self.chart.set_y_zoom(float(k))

    def _update_chart_win_label(self) -> None:
        span = self.chart.visible_span()
        self.lbl_chart_win.setText(f"窗口 {_fmt_window(span)}" if span > 0 else "")
        # 同步两个下拉框（不触发 activated 信号）：匹配预设则选中，否则显示「自定义」
        self.cb_chart_win.blockSignals(True)
        setting = self.chart.span_setting()
        idx = -1
        for i in range(self.cb_chart_win.count()):
            data = self.cb_chart_win.itemData(i)
            if data and data > 0 and abs(data - setting) / data < 0.01:
                idx = i
                break
        self.cb_chart_win.setCurrentIndex(idx if idx >= 0 else self.cb_chart_win.count() - 1)
        self.cb_chart_win.blockSignals(False)
        self.cb_chart_y.blockSignals(True)
        k = self.chart.y_zoom_factor()
        yidx = -1
        for i in range(self.cb_chart_y.count()):
            data = self.cb_chart_y.itemData(i)
            if data and data > 0 and abs(data - k) / data < 0.05:
                yidx = i
                break
        self.cb_chart_y.setCurrentIndex(yidx if yidx >= 0 else self.cb_chart_y.count() - 1)
        self.cb_chart_y.blockSignals(False)

    def _build_log_card(self) -> QFrame:
        card, v = self._card("测试日志")
        self.txt_log = QPlainTextEdit()
        self.txt_log.setReadOnly(True)
        self.txt_log.setMaximumBlockCount(600)
        v.addWidget(self.txt_log, 1)

        row = QHBoxLayout()
        row.setSpacing(4)
        self.btn_clear_log = QPushButton("清空日志")
        self.btn_reports = QPushButton("历史报告")
        self.btn_folder = QPushButton("打开结果目录")
        for b in (self.btn_clear_log, self.btn_reports, self.btn_folder):
            b.setProperty("kind", "flat")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            row.addWidget(b)
        row.addStretch(1)
        v.addLayout(row)

        self.btn_clear_log.clicked.connect(self._on_clear_log)
        self.btn_reports.clicked.connect(self._on_reports)
        self.btn_folder.clicked.connect(self._on_open_folder)
        return card

    # ---------------- 事件 ----------------
    def _on_profile_changed(self, _idx: int) -> None:
        key = self.cb_profile.currentData()
        desc = PROFILE_DESC.get(key, "")
        if key in REAL_PROFILES:
            try:
                pr = probe_real()
                kind = REAL_PROFILES[key].get("kind")
                if kind:
                    info = pr.get(kind) or {}
                    status = "本机可用" if info.get("available") else f"本机不可用：{info.get('reason')}"
                    desc = f"{desc}（{status}）"
                else:
                    bad = [f"{v['label']}：{v['reason']}" for v in pr.values() if not v.get("available")]
                    if bad:
                        desc = f"{desc}（本机不可用项：{'；'.join(bad)}）"
            except Exception:
                pass
        self.lbl_desc.setText(desc)
        self._sync_gfx_hint()

    def _on_gfx_changed(self, _idx: int) -> None:
        self._sync_gfx_hint()

    def _on_low_stop_toggled(self, _on: bool) -> None:
        self._sync_low_stop_ui()

    def _sync_low_stop_ui(self) -> None:
        """低电量自动停止开关：关闭时禁用阈值下拉并提示。"""
        on = self.chk_low_stop.isChecked()
        self.cb_stop.setEnabled(on)
        if on:
            self.lbl_low_stop.setText("到阈值自动停止并出报告")
            self.lbl_low_stop.setStyleSheet("")
        else:
            self.lbl_low_stop.setText("关闭：测到手动停止 / 电量耗尽")
            self.lbl_low_stop.setStyleSheet(f"color: {_acc('orange')}; font-size: 11px;")

    def _sync_gfx_hint(self) -> None:
        """根据场景 + 图形负载下拉更新提示文字。"""
        key = self.cb_profile.currentData() or "office"
        if key == SIM_PROFILE:
            # 仿真运行：图形负载随场景自动切换，手动下拉禁用
            self.cb_gfx.blockSignals(True)
            self.cb_gfx.setCurrentIndex(0)
            self.cb_gfx.blockSignals(False)
            self.cb_gfx.setEnabled(False)
            self.lbl_gfx.setText(
                f"仿真场景轮换：{scenario_brief(DEFAULT_ROUND_MINUTES)}"
                " · CPU 与图形负载随场景自动切换"
            )
            self.lbl_gfx.setStyleSheet(f"color: {_acc('cyan')}; font-size: 11px;")
            return
        if key in REAL_PROFILES:
            # 真实应用负载：不叠加合成的图形 / CPU 负载，下拉禁用
            self.cb_gfx.blockSignals(True)
            self.cb_gfx.setCurrentIndex(0)
            self.cb_gfx.blockSignals(False)
            self.cb_gfx.setEnabled(False)
            if key == REAL_PROFILE:
                text = (f"真实场景轮换：{real_scenario_brief(DEFAULT_ROUND_MINUTES)}"
                        " · 不叠加合成 CPU / 图形负载")
            else:
                kind = REAL_SINGLE_PROFILES.get(key, "")
                text = f"真实负载：{REAL_INFO.get(kind, {}).get('desc', '')}"
            self.lbl_gfx.setText(text)
            self.lbl_gfx.setStyleSheet(f"color: {_acc('cyan')}; font-size: 11px;")
            return
        self.cb_gfx.setEnabled(True)
        choice = self.cb_gfx.currentData() or "auto"
        level = resolve_level(choice, key)
        if level == "off":
            self.lbl_gfx.setText("图形负载：关闭（只施加 CPU 负载）")
            self.lbl_gfx.setStyleSheet("")
        else:
            prefix = "自动 → " if choice == "auto" else ""
            self.lbl_gfx.setText(f"图形负载：{prefix}{gfx_desc(level)}")
            self.lbl_gfx.setStyleSheet(f"color: {_acc('cyan')}; font-size: 11px;")

    def _on_virtual_toggled(self, on: bool) -> None:
        r = self.api.set_virtual_battery(on)
        if not (r or {}).get("ok"):
            self.chk_virtual.blockSignals(True)
            self.chk_virtual.setChecked(not on)
            self.chk_virtual.blockSignals(False)
            QMessageBox.warning(self, "无法切换虚拟电池", (r or {}).get("error") or "未知错误")
            return
        self._sync_virtual_label()
        self._tick()

    def _on_fix_brightness_toggled(self, on: bool) -> None:
        self.spin_brightness.setEnabled(bool(on))

    def _load_brightness(self) -> None:
        try:
            v = get_brightness()
        except Exception:
            v = None
        self._screen_brightness = v

    def _sync_virtual_label(self) -> None:
        if self.chk_virtual.isChecked():
            self.lbl_virtual.setText(
                "已跳过电池检测：使用虚拟电池（模拟数据 · 按真实时间放电），复位可重新充满"
            )
            self.lbl_virtual.setStyleSheet(f"color: {_acc('cyan')}; font-size: 11px;")
        else:
            self.lbl_virtual.setText("未开启：使用真实电池数据（无电池时无法开始测试）")
            self.lbl_virtual.setStyleSheet("")

    def _set_metric(self, metric: str) -> None:
        self._metric = metric
        for key, b in self._tab_btns.items():
            b.setChecked(key == metric)
        self.chart.set_metric(metric)

    def _on_start(self) -> None:
        seg_minutes = {k: float(sp.value()) for k, sp in self._seg_spins.items()}
        cfg = {
            "profile": self.cb_profile.currentData() or "real",
            "gfx": self.cb_gfx.currentData() or "auto",
            "stop_at": float(self.cb_stop.currentData() or 5),
            "low_batt_stop": self.chk_low_stop.isChecked(),
            "keep_awake": self.chk_keep_awake.isChecked(),
            "fix_brightness": self.chk_fix_brightness.isChecked(),
            "brightness": int(self.spin_brightness.value()),
            "interval": float(self.cb_interval.currentData() or 5),
            "max_hours": 12.0,
            "name": "",
            "note": "",
            "web_url": self.ed_web_url.text().strip(),
            "video_url": self.ed_video_url.text().strip(),
            "seg_minutes": seg_minutes,
        }
        r = self.api.test_start(cfg)
        if not (r or {}).get("ok"):
            QMessageBox.warning(self, "无法开始测试", (r or {}).get("error") or "未知错误")
        self._tick()

    def _on_stop(self) -> None:
        self.api.test_stop()
        self._tick()

    def _on_reset(self) -> None:
        r = self.api.test_reset()
        if not (r or {}).get("ok"):
            QMessageBox.information(self, "不能复位", (r or {}).get("error") or "")
        self.txt_log.clear()
        self._log_index = 0
        self._last_status = "idle"
        self.chart.reset_view()
        self._tick()

    def _on_clear_log(self) -> None:
        self.txt_log.clear()
        try:
            self._log_index = len(self.api.test.get("log") or [])
        except Exception:
            self._log_index = 0

    def _on_reports(self) -> None:
        dlg = ReportsDialog(self.api, self)
        self._reports_dialog = dlg
        dlg.exec()
        self._reports_dialog = None

    def _on_open_folder(self) -> None:
        try:
            info = self.api.app_info()
            folder = info.get("runs_dir") or ""
            if folder and os.path.isdir(folder):
                os.startfile(folder)  # type: ignore[attr-defined]
            else:
                QMessageBox.information(self, "结果目录", f"还没有数据目录：\n{folder}\n\n完成一次测试或生成演示报告后会创建。")
        except Exception as exc:
            QMessageBox.warning(self, "打开失败", str(exc))

    # ---------------- 每 0.5 秒刷新 ----------------
    def _tick(self) -> None:
        try:
            s = self.api.live()
        except Exception:
            return
        b = s.get("battery") or {}
        t = s.get("test") or {}
        st = t.get("status") or "idle"
        virtual = bool(s.get("virtual"))

        # 顶部状态
        if st == "running":
            txt, col = ("● 测试中 · 虚拟电池" if virtual else "● 测试中"), _acc("green")
        elif not b.get("present"):
            txt, col = "● 未检测到电池", _acc("orange")
        elif virtual:
            txt, col = "● 虚拟电池（模拟）", _acc("cyan")
        elif b.get("status") == "charging":
            txt, col = "● 充电中", _acc("orange")
        elif b.get("status") == "discharging":
            txt, col = "● 放电中", _acc("green")
        else:
            txt, col = "● 就绪", _acc("muted")
        self.lbl_pill.setText(txt)
        self.lbl_pill.setStyleSheet(f"color: {col}; font-size: 13px; font-weight: 600;")

        # 圆环 + 电池信息
        self.gauge.set_state(b.get("percent"), bool(b.get("present")), b.get("status_text") or "")
        hp = b.get("health_pct")
        self.lbl_health.setText(f"{hp:.1f}%" if hp is not None else "--")
        full, design = b.get("full_wh"), b.get("design_wh")
        self.lbl_cap.setText(f"{full:.1f} / {design:.1f} Wh" if (full is not None and design is not None) else "--")
        cyc = b.get("cycle_count")
        self.lbl_cycles.setText(f"{cyc} 次" if cyc is not None else "--")
        temp = b.get("temp_c")
        self.lbl_temp.setText(f"{temp:.1f} °C" if temp is not None else "--")

        # 右侧状态
        self.lbl_time.setText(_clock(t.get("elapsed")))
        pw = t.get("power_w") if st != "idle" else b.get("power_w")
        self.v_power.setText(f"{abs(pw):.1f} W" if pw is not None else "N/A")
        self.v_temp.setText(f"{temp:.1f} °C" if temp is not None else "--")

        # 采样 CPU / 内存 / CPU 功耗，构建完整指标历史（综合曲线用）
        cpu_now = self.meter.cpu_percent()
        mem_now = self.meter.mem_percent()
        cpu_pwr_now = self.cpu_power.read()
        pct_now = t.get("percent") if st != "idle" else b.get("percent")
        pwr_now = t.get("power_w") if st != "idle" else b.get("power_w")
        now = time.time()
        if self._hist_t0 is None:
            self._hist_t0 = now
        self._history.append([
            round(now - self._hist_t0, 1),
            round(pct_now, 1) if pct_now is not None else None,
            round(abs(pwr_now), 2) if pwr_now is not None else None,
            round(cpu_now, 1),
            round(cpu_pwr_now, 2) if cpu_pwr_now is not None else None,
            round(mem_now, 1),
        ])
        if len(self._history) > 900:
            # 0.5s 一点：保留约 450 秒（略多于 420s 的滑动窗口），窗口化由 ChartWidget 负责
            del self._history[:-900]

        pts = self._history
        pws = [p[2] for p in pts if len(p) > 2 and p[2] is not None and p[2] > 0]
        self.v_avg.setText(f"{sum(pws) / len(pws):.1f} W" if pws else "--")
        self.v_samples.setText(str(t.get("samples") or 0))
        self.v_cpu.setText(f"{cpu_now:.0f}%")
        self.v_mem.setText(f"{mem_now:.0f}%")
        self.v_cpu_power.setText(f"{cpu_pwr_now:.1f} W" if cpu_pwr_now is not None else "--")
        gv = self.gpu.read()
        self.v_gpu.setText(f"{gv:.0f}%" if gv is not None else "--")
        mhz = self.cpu_freq.read()
        self.v_cpu_freq.setText(f"{mhz / 1000.0:.2f} GHz" if mhz else "--")
        now_t = time.time()
        if self._refresh_hz is None or now_t - self._refresh_ts > 10.0:
            self._refresh_ts = now_t
            hz = screen_refresh_hz()
            if hz:
                self._refresh_hz = hz
        self.v_refresh.setText(f"{self._refresh_hz} Hz" if self._refresh_hz else "--")
        if st == "running" and t.get("fix_brightness") and t.get("brightness") is not None:
            br_now: Optional[int] = int(t["brightness"])
        else:
            br_now = self._screen_brightness
        self.v_brightness.setText(f"{br_now}%" if br_now is not None else "--")
        self.v_state.setText({"idle": "空闲", "running": "测试中", "done": "已完成"}.get(st, st))

        # 预计可用续航：优先用系统/后端的预估（remaining_wh÷功率 或系统 EstimatedTime），
        # 否则回退到 满充容量×电量% ÷ 放电功率 自算；都不行显示 --
        est_pw = (t.get("power_w") if st != "idle" else b.get("power_w"))
        full_wh = b.get("full_wh")
        pct_est = t.get("percent") if st != "idle" else b.get("percent")
        eta_min = b.get("eta_min")
        if eta_min is not None and eta_min > 0:
            self.v_est.setText(_hm(eta_min))
        elif (full_wh and pct_est is not None and est_pw and abs(est_pw) > 0.1):
            remain_wh = full_wh * (pct_est / 100.0)
            est_h = remain_wh / abs(est_pw)
            self.v_est.setText(_hm(est_h * 60.0))
        else:
            self.v_est.setText("--")

        # 进度
        if st == "running" and t.get("percent") is not None:
            low_stop = bool(t.get("low_batt_stop", True))
            start = t.get("start_percent") if t.get("start_percent") is not None else 100.0
            stop = t.get("stop_at") if t.get("stop_at") is not None else 5.0
            goal = stop if low_stop else 0.0
            frac = (start - t["percent"]) / max(1e-6, start - goal)
            frac = max(0.0, min(1.0, frac))
            self.progress.setValue(int(frac * 100))
            target_txt = f"目标 {stop:.0f}%" if low_stop else "目标 耗尽（低电量自动停止已关闭）"
            sim = t.get("sim") or {}
            real = t.get("real") or {}
            if sim:
                line = (f"第 {sim.get('round')} 轮 · {sim.get('index')}/{sim.get('count')} {sim.get('label')} · "
                        f"本段 {float(sim.get('elapsed') or 0):.0f}/{float(sim.get('total') or 0):.0f} 秒 · "
                        f"电量 {t['percent']:.1f}% · {target_txt}")
                if sim.get("detail"):
                    line += f"\n{sim.get('detail')}"
                self.lbl_progress.setText(line)
            elif real:
                self.lbl_progress.setText(
                    f"电量 {t['percent']:.1f}% · {target_txt} · 真实负载 {real.get('detail') or real.get('label') or ''}"
                )
            else:
                self.lbl_progress.setText(
                    f"电量 {t['percent']:.1f}% · {target_txt} · 已采样 {t.get('samples') or 0} 点"
                )
        elif st == "done":
            res = t.get("result") or {}
            sm = res.get("summary") or {}
            self.progress.setValue(100)
            if sm.get("ok"):
                self.lbl_progress.setText(f"已完成 · 预计续航 {_hm(sm.get('recommended_min'))}（{sm.get('method') or ''}）")
            else:
                self.lbl_progress.setText(f"已结束 · {res.get('stop_reason') or ''}")
        else:
            self.progress.setValue(0)
            self.lbl_progress.setText("空闲 — 配置好左侧参数后点击「开始测试」")

        # 按钮可用性
        running = st == "running"
        self.btn_start.setEnabled(not running)
        self.btn_stop.setEnabled(running)
        self.btn_reset.setEnabled(st == "done")

        # 日志增量
        try:
            log = self.api.test.get("log") or []
        except Exception:
            log = []
        if len(log) < self._log_index:
            self._log_index = 0
        if len(log) > self._log_index:
            for line in log[self._log_index:]:
                self.txt_log.appendPlainText(line)
            self._log_index = len(log)

        # 图表
        self.chart.set_data(pts, self._metric)
        self._update_chart_win_label()
        val = None
        if pts:
            row = pts[-1]
            col_map = {"percent": (1, "%"), "power": (2, "W"), "cpu": (3, "%"),
                       "cpu_power": (4, "W"), "mem": (5, "%")}
            if self._metric in col_map:
                idx, unit = col_map[self._metric]
                if len(row) > idx and row[idx] is not None:
                    val = (row[idx], unit)
            elif self._metric == "overview":
                # 综合：显示最新电量 / 功率 / CPU / 功耗 / 内存
                parts = []
                if len(row) > 1 and row[1] is not None:
                    parts.append(f"电量 {row[1]:.0f}%")
                if len(row) > 2 and row[2] is not None:
                    parts.append(f"功率 {row[2]:.1f}W")
                if len(row) > 3 and row[3] is not None:
                    parts.append(f"CPU {row[3]:.0f}%")
                if len(row) > 4 and row[4] is not None:
                    parts.append(f"CPU功耗 {row[4]:.1f}W")
                if len(row) > 5 and row[5] is not None:
                    parts.append(f"内存 {row[5]:.0f}%")
                self.lbl_chart_latest.setText(" · ".join(parts))
        if val and val[0] is not None:
            self.lbl_chart_latest.setText(f"最新 {val[0]:.1f} {val[1]}")

        # 完成提示（只提示一次）
        if st == "done" and self._last_status == "running":
            res = t.get("result") or {}
            if res.get("run_id"):
                self.txt_log.appendPlainText(f"[{datetime.now().strftime('%H:%M:%S')}]  报告已生成：{res.get('run_id')}  （点「历史报告」查看）")
            # 测试结束后亮度已恢复原值，后台重新读一次当前亮度
            threading.Thread(target=self._load_brightness, name="battlab-bright", daemon=True).start()
        self._last_status = st

    def closeEvent(self, ev) -> None:
        if self.api.test.get("status") == "running":
            r = QMessageBox.question(
                self, "退出", "测试正在进行，确定要停止并退出吗？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if r != QMessageBox.StandardButton.Yes:
                ev.ignore()
                return
            try:
                self.api.test_stop()
            except Exception:
                pass
        self.timer.stop()
        try:
            self.gpu.close()
        except Exception:
            pass
        try:
            self.cpu_power.close()
        except Exception:
            pass
        try:
            self.cpu_freq.close()
        except Exception:
            pass
        ev.accept()


# --------------------------------------------------------------------------
# 入口
# --------------------------------------------------------------------------
_CURRENT_THEME = "light"


def _apply_theme(app: QApplication, theme: str) -> None:
    """应用明亮 / 黑暗主题：更新 QPalette 与 QSS。"""
    global _CURRENT_THEME
    theme = theme if theme in _THEMES else "light"
    _CURRENT_THEME = theme
    c = _THEMES[theme]
    pal = app.palette()
    pal.setColor(QPalette.ColorRole.Window, QColor(c["bg"]))
    pal.setColor(QPalette.ColorRole.WindowText, QColor(c["text"]))
    pal.setColor(QPalette.ColorRole.Base, QColor(c["input"]))
    pal.setColor(QPalette.ColorRole.Text, QColor(c["text"]))
    pal.setColor(QPalette.ColorRole.Button, QColor(c["btn"]))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor(c["text"]))
    pal.setColor(QPalette.ColorRole.Highlight, QColor(c["sel"]))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#ffffff"))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor(c["faint"]))
    app.setPalette(pal)
    app.setStyleSheet(_qss(theme))


def main(api: Optional[GuiApi] = None) -> int:
    try:
        app = QApplication.instance() or QApplication(sys.argv)
    except Exception as exc:  # pragma: no cover
        sys.stderr.write(f"无法初始化 Qt：{exc}\n")
        return 1

    # 高分屏 / 缩放自适应：启用 Qt 自带的高 DPI 缩放，防止小屏字体挤压
    if hasattr(Qt, "AA_EnableHighDpiScaling"):
        QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    if hasattr(Qt, "AA_UseHighDpiPixmaps"):
        QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)

    app.setStyle("Fusion")
    app.setFont(QFont("Microsoft YaHei UI", 10))
    icon = _res_path("assets", "battlab.ico")
    if icon.exists():
        app.setWindowIcon(QIcon(str(icon)))

    _apply_theme(app, os.environ.get("BATTLAB_THEME", "light"))

    api = api or GuiApi()
    if os.environ.get("BATTLAB_VIRTUAL") == "1" and not api.use_virtual:
        api.set_virtual_battery(True)     # 开发 / 自检：强制虚拟电池模式
    api.start_poller()
    win = MainWindow(api)
    pre = os.environ.get("BATTLAB_UI_PROFILE")   # 开发 / 自检：预选测试场景（如 sim）
    if pre:
        idx = win.cb_profile.findData(pre)
        if idx >= 0:
            win.cb_profile.setCurrentIndex(idx)
    win.show()

    # 开发自检：设置 BATTLAB_SHOT=<png 路径> 时自动截一张窗口图并退出
    shot = os.environ.get("BATTLAB_SHOT")
    if shot:
        def _grab() -> None:
            try:
                win.grab().save(shot)
            except Exception:
                pass
            app.quit()
        QTimer.singleShot(2200, _grab)

    return app.exec()
