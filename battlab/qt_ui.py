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
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer
from PyQt6.QtGui import (
    QBrush, QColor, QFont, QIcon, QLinearGradient, QPainter, QPainterPath, QPalette, QPen, QPixmap,
)
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMessageBox, QPlainTextEdit,
    QProgressBar, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from . import __version__
from .gfx import PROFILE_GFX, gfx_desc, resolve_level
from .gpu import GpuUsage
from .gui import GuiApi, _res_path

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
    ("office", "办公 · 半核周期性突发负载"),
    ("heavy", "重度 · 全核满载"),
    ("light", "轻度 · 低占空比"),
    ("idle", "空闲 · 不额外加负载"),
]
PROFILE_DESC = {
    "office": "半核线程、10 秒忙 / 10 秒闲的周期性突发负载，近似办公软件 / 视频会议。",
    "heavy": "全部核心满载，近似渲染 / 编译 / 游戏，功耗最高。",
    "light": "少量线程 + 低占空比，近似文档 / 网页浏览。",
    "idle": "不施加任何额外负载，测空载续航上限。",
}

_QSS = """
QMainWindow, QWidget#root { background: #0b1220; }
QLabel { color: #dbe6ff; background: transparent; }
QFrame#card { background: #121d33; border: 1px solid #223354; border-radius: 10px; }
QLabel[cls="h1"] { font-size: 20px; font-weight: 700; }
QLabel[cls="sub"] { color: #8ea3c6; font-size: 11px; }
QLabel[cls="cardtitle"] { font-size: 13px; font-weight: 700; }
QLabel[cls="field"] { color: #8ea3c6; font-size: 12px; }
QLabel[cls="hint"] { color: #6f84a8; font-size: 11px; }
QLabel[cls="muted"] { color: #8ea3c6; font-size: 12px; }
QLabel[cls="kv"] { font-size: 13px; font-weight: 600; }
QLabel[cls="statk"] { color: #6f84a8; font-size: 11px; }
QLabel[cls="bigtime"] { color: #f59e0b; font-size: 36px; font-weight: 700; }

QPushButton { background: #1a2947; color: #dbe6ff; border: 1px solid #2b3f66; border-radius: 7px;
              padding: 7px 12px; font-size: 13px; }
QPushButton:hover { background: #22355b; }
QPushButton:pressed { background: #16233e; }
QPushButton:disabled { color: #54688c; background: #141f38; border-color: #1d2c49; }
QPushButton[kind="start"] { background: #15803d; border-color: #16a34a; color: #ffffff; font-weight: 700; font-size: 14px; }
QPushButton[kind="start"]:hover { background: #16a34a; }
QPushButton[kind="start"]:disabled { background: #123326; border-color: #163d2c; color: #4c7a63; }
QPushButton[kind="stop"] { background: #b45309; border-color: #d97706; color: #ffffff; font-weight: 600; }
QPushButton[kind="stop"]:hover { background: #d97706; }
QPushButton[kind="stop"]:disabled { background: #2a2418; border-color: #3a3020; color: #7a6a4a; }
QPushButton[kind="reset"] { background: #991b1b; border-color: #b91c1c; color: #ffffff; font-weight: 600; }
QPushButton[kind="reset"]:hover { background: #b91c1c; }
QPushButton[kind="reset"]:disabled { background: #2a1a1c; border-color: #3a2326; color: #7a5559; }
QPushButton[kind="flat"] { background: transparent; border: 1px solid transparent; color: #8ea3c6;
                           padding: 5px 8px; font-size: 12px; }
QPushButton[kind="flat"]:hover { background: #1a2947; color: #dbe6ff; }
QPushButton[kind="tab"] { background: #0e1930; border: 1px solid #223354; color: #8ea3c6;
                          border-radius: 6px; padding: 4px 12px; font-size: 12px; }
QPushButton[kind="tab"]:checked { background: #1d4ed8; border-color: #3b82f6; color: #ffffff; font-weight: 600; }

QLineEdit, QComboBox { background: #0d1830; border: 1px solid #223354; border-radius: 6px;
                       padding: 6px 8px; color: #dbe6ff; font-size: 12px; min-height: 16px; }
QLineEdit:focus, QComboBox:focus { border-color: #3b82f6; }
QComboBox QAbstractItemView { background: #14213c; color: #dbe6ff; border: 1px solid #2b3f66;
                              selection-background-color: #1d4ed8; outline: 0; }
QComboBox::drop-down { border: none; width: 20px; }

QPlainTextEdit { background: #0a1426; border: 1px solid #1c2c49; border-radius: 6px;
                 color: #b9c9e6; font-size: 11px; padding: 4px;
                 font-family: "Cascadia Mono", "Consolas", "Microsoft YaHei UI"; }

QListWidget { background: #0d1830; border: 1px solid #223354; border-radius: 8px;
              color: #dbe6ff; font-size: 12px; outline: 0; }
QListWidget::item { padding: 7px 8px; border-bottom: 1px solid #16233e; }
QListWidget::item:selected { background: #1d3a6e; color: #ffffff; }

QProgressBar { background: #0d1830; border: 1px solid #223354; border-radius: 5px; text-align: center; }
QProgressBar::chunk { background: #22c55e; border-radius: 4px; }

QScrollBar:vertical { background: transparent; width: 8px; margin: 0; }
QScrollBar::handle:vertical { background: #2b3f66; border-radius: 4px; min-height: 24px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }

QDialog, QMessageBox { background: #121d33; }
QMessageBox QLabel { color: #dbe6ff; }

QCheckBox { color: #dbe6ff; font-size: 12px; spacing: 7px; }
QCheckBox::indicator { width: 14px; height: 14px; border-radius: 3px;
                       border: 1px solid #2b3f66; background: #0d1830; }
QCheckBox::indicator:hover { border-color: #3b82f6; }
QCheckBox::indicator:checked { background: #3b82f6; border-color: #60a5fa; }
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

        # 底环
        pen = QPen(QColor("#1b2a47"), penw)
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
        p.setPen(QColor(C_TEXT) if pct is not None else QColor(C_FAINT))
        txt = f"{pct:.0f}%" if pct is not None else "--"
        p.drawText(QRectF(rect.left(), cy - side * 0.20, side, side * 0.30),
                   Qt.AlignmentFlag.AlignCenter, txt)

        # 状态文字
        f2 = QFont("Microsoft YaHei UI")
        f2.setPixelSize(12)
        p.setFont(f2)
        p.setPen(QColor(C_MUTED))
        st = self.state if self.present else "未检测到电池"
        p.drawText(QRectF(rect.left(), cy + side * 0.155, side, 22),
                   Qt.AlignmentFlag.AlignCenter, st)
        p.end()


# --------------------------------------------------------------------------
# 实时曲线（QPainter 自绘）
# --------------------------------------------------------------------------
class ChartWidget(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.points: List[Any] = []
        self.metric = "percent"     # percent | power
        self.setMinimumHeight(210)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def set_data(self, points: List[Any], metric: str) -> None:
        self.points = points or []
        self.metric = metric
        self.update()

    def paintEvent(self, _ev) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        p.fillRect(self.rect(), QColor("#0b1426"))

        ml, mr, mt, mb = 44, 14, 12, 24
        pw, ph = w - ml - mr, h - mt - mb
        if pw < 40 or ph < 40:
            p.end()
            return

        idx = 1 if self.metric == "percent" else 2
        pts: List[Tuple[float, float]] = []
        for row in self.points:
            try:
                if len(row) > idx and row[idx] is not None:
                    pts.append((float(row[0]), float(row[idx])))
            except (TypeError, ValueError, IndexError):
                continue

        # y 范围
        if self.metric == "percent":
            y0, y1, step = 0.0, 100.0, 20.0
        else:
            top = max([v for _, v in pts], default=0.0) * 1.2 or 10.0
            step = _nice_step(top / 4.0)
            y1 = step * (int(top / step) + 1)
            y0 = 0.0
        xmax = max([t for t, _ in pts], default=30.0)
        xmax = max(xmax, 30.0)
        xstep = _nice_step(xmax / 5.0)

        f = QFont("Microsoft YaHei UI")
        f.setPixelSize(10)
        p.setFont(f)

        # 横向网格 + y 刻度
        v = y0
        guard = 0
        while v <= y1 + 1e-9 and guard < 30:
            y = mt + ph - (v - y0) / (y1 - y0) * ph
            p.setPen(QPen(QColor("#182848"), 1))
            p.drawLine(QPointF(ml, y), QPointF(ml + pw, y))
            p.setPen(QColor("#6f84a8"))
            p.drawText(QRectF(2, y - 8, ml - 8, 16),
                       Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                       f"{v:.0f}")
            v += step
            guard += 1

        # 纵向网格 + x 刻度
        v = 0.0
        guard = 0
        while v <= xmax + 1e-9 and guard < 30:
            x = ml + (v / xmax) * pw
            p.setPen(QPen(QColor("#16243f"), 1))
            p.drawLine(QPointF(x, mt), QPointF(x, mt + ph))
            p.setPen(QColor("#6f84a8"))
            p.drawText(QRectF(x - 24, mt + ph + 4, 48, 14),
                       Qt.AlignmentFlag.AlignCenter, f"{v:.0f}")
            v += xstep
            guard += 1

        p.setPen(QColor("#6f84a8"))
        p.drawText(QRectF(ml, h - 14, pw, 12), Qt.AlignmentFlag.AlignRight, "时间（秒）")

        if len(pts) < 2:
            f2 = QFont("Microsoft YaHei UI")
            f2.setPixelSize(13)
            p.setFont(f2)
            p.setPen(QColor(C_FAINT))
            p.drawText(QRectF(ml, mt, pw, ph), Qt.AlignmentFlag.AlignCenter, "等待采样数据…")
            p.end()
            return

        color = QColor(C_BLUE if self.metric == "percent" else C_ORANGE)

        def px(t: float, val: float) -> QPointF:
            return QPointF(ml + (t / xmax) * pw, mt + ph - (val - y0) / (y1 - y0) * ph)

        # 面积渐变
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

        # 折线
        line = QPainterPath()
        line.moveTo(px(*pts[0]))
        for t, val in pts[1:]:
            line.lineTo(px(t, val))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(color, 2))
        p.drawPath(line)

        # 最新点
        p.setPen(QPen(QColor("#ffffff"), 1.5))
        p.setBrush(QBrush(color))
        p.drawEllipse(last, 3.5, 3.5)
        p.end()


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
        self._log_index = 0
        self._metric = "percent"
        self._last_status = "idle"
        self._reports_dialog: Optional[ReportsDialog] = None

        self.setWindowTitle("BattLab · 笔记本电池健康与续航测试")
        self.resize(1290, 870)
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
        body.addWidget(self._build_control_card(), 30)
        body.addWidget(self._build_battery_card(), 24)
        body.addWidget(self._build_status_card(), 30)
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

        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self._tick)
        self.timer.start()
        self._tick()

    # ---------------- UI 构建 ----------------
    def _card(self, title: Optional[str] = "") -> Tuple[QFrame, QVBoxLayout]:
        card = QFrame()
        card.setObjectName("card")
        v = QVBoxLayout(card)
        v.setContentsMargins(14, 12, 14, 12)
        v.setSpacing(8)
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
            ic.setStyleSheet(f"color: {C_BLUE}; font-size: 20px;")
        h.addWidget(ic)
        col = QVBoxLayout()
        col.setSpacing(0)
        col.addWidget(_lbl("笔记本电池健康与续航测试", "h1"))
        col.addWidget(_lbl(f"BattLab v{__version__} · 电量 / 功率 / 健康度 / 续航评测", "sub"))
        h.addLayout(col)
        h.addStretch(1)
        self.lbl_pill = QLabel("● 就绪")
        self.lbl_pill.setStyleSheet(f"color: {C_MUTED}; font-size: 13px; font-weight: 600;")
        h.addWidget(self.lbl_pill)
        return h

    def _build_control_card(self) -> QFrame:
        card, v = self._card("测试控制")

        v.addWidget(_lbl("测试场景", "field"))
        self.cb_profile = QComboBox()
        for key, label in PROFILES:
            self.cb_profile.addItem(label, key)
        self.cb_profile.currentIndexChanged.connect(self._on_profile_changed)
        v.addWidget(self.cb_profile)
        self.lbl_desc = _lbl(PROFILE_DESC["office"], "hint")
        self.lbl_desc.setWordWrap(True)
        v.addWidget(self.lbl_desc)

        self.chk_virtual = QCheckBox("跳过电池检测（无电池时用虚拟电池）")
        self.chk_virtual.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chk_virtual.setToolTip(
            "本机没有电池时，跳过电池检测：用模拟电池跑通完整测试流程。\n"
            "数据为模拟值（60× 加速），仅用于体验流程 / 演示，不代表真实电池。"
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
        self.lbl_gfx = _lbl("", "hint")
        self.lbl_gfx.setWordWrap(True)
        v.addWidget(self.lbl_gfx)

        v.addWidget(_lbl("测试名称（可选）", "field"))
        self.ed_name = QLineEdit()
        self.ed_name.setPlaceholderText("例如：会议室办公续航")
        v.addWidget(self.ed_name)
        v.addWidget(_lbl("备注（可选）", "field"))
        self.ed_note = QLineEdit()
        self.ed_note.setPlaceholderText("例如：50% 亮度、Wi-Fi 关闭")
        v.addWidget(self.ed_note)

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
        self.v_cpu = self._cell(grid, 0, 0, "CPU 使用率", "--", C_BLUE)
        self.v_mem = self._cell(grid, 0, 1, "内存使用率", "--", C_CYAN)
        self.v_power = self._cell(grid, 1, 0, "电池放电功率", "N/A", C_ORANGE)
        self.v_temp = self._cell(grid, 1, 1, "电池温度", "--", C_RED)
        v.addLayout(grid)

        grid2 = QGridLayout()
        grid2.setSpacing(6)
        self.v_avg = self._cell(grid2, 0, 0, "平均功率", "--", C_GREEN)
        self.v_samples = self._cell(grid2, 0, 1, "采样点", "0", C_BLUE)
        self.v_gpu = self._cell(grid2, 0, 2, "GPU 使用率", "--", C_CYAN)
        self.v_state = self._cell(grid2, 0, 3, "测试状态", "空闲", C_MUTED)
        v.addLayout(grid2)
        v.addStretch(1)
        return card

    def _cell(self, grid: QGridLayout, r: int, c: int, key: str, val: str, color: str) -> QLabel:
        cell = QFrame()
        cell.setObjectName("cell")
        cell.setStyleSheet(
            "QFrame#cell { background: #0f1a33; border: 1px solid #1e2f4f; border-radius: 8px; }"
        )
        v = QVBoxLayout(cell)
        v.setContentsMargins(8, 6, 8, 6)
        v.setSpacing(1)
        k = _lbl(key, "statk")
        k.setAlignment(Qt.AlignmentFlag.AlignCenter)
        v.addWidget(k)
        lab = QLabel(val)
        lab.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lab.setStyleSheet(f"font-size: 17px; font-weight: 700; color: {color};")
        v.addWidget(lab)
        grid.addWidget(cell, r, c)
        return lab

    def _build_chart_card(self) -> QFrame:
        card, v = self._card(None)
        head = QHBoxLayout()
        head.setSpacing(6)
        head.addWidget(_lbl("实时曲线", "cardtitle"))
        head.addSpacing(8)
        self.btn_tab_pct = QPushButton("电池电量")
        self.btn_tab_power = QPushButton("放电功率")
        for b in (self.btn_tab_pct, self.btn_tab_power):
            b.setProperty("kind", "tab")
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_tab_pct.setChecked(True)
        head.addWidget(self.btn_tab_pct)
        head.addWidget(self.btn_tab_power)
        head.addStretch(1)
        self.lbl_chart_latest = _lbl("", "muted")
        head.addWidget(self.lbl_chart_latest)
        v.addLayout(head)

        self.chart = ChartWidget()
        v.addWidget(self.chart, 1)

        self.btn_tab_pct.clicked.connect(lambda: self._set_metric("percent"))
        self.btn_tab_power.clicked.connect(lambda: self._set_metric("power"))
        return card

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
        self.lbl_desc.setText(PROFILE_DESC.get(key, ""))
        self._sync_gfx_hint()

    def _on_gfx_changed(self, _idx: int) -> None:
        self._sync_gfx_hint()

    def _sync_gfx_hint(self) -> None:
        """根据场景 + 图形负载下拉更新提示文字。"""
        key = self.cb_profile.currentData() or "office"
        choice = self.cb_gfx.currentData() or "auto"
        level = resolve_level(choice, key)
        if level == "off":
            self.lbl_gfx.setText("图形负载：关闭（只施加 CPU 负载）")
            self.lbl_gfx.setStyleSheet("")
        else:
            prefix = "自动 → " if choice == "auto" else ""
            self.lbl_gfx.setText(f"图形负载：{prefix}{gfx_desc(level)}")
            self.lbl_gfx.setStyleSheet(f"color: {C_CYAN}; font-size: 11px;")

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

    def _sync_virtual_label(self) -> None:
        if self.chk_virtual.isChecked():
            self.lbl_virtual.setText(
                "已跳过电池检测：使用虚拟电池（模拟数据 · 60× 加速），复位可重新充满"
            )
            self.lbl_virtual.setStyleSheet(f"color: {C_CYAN}; font-size: 11px;")
        else:
            self.lbl_virtual.setText("未开启：使用真实电池数据（无电池时无法开始测试）")
            self.lbl_virtual.setStyleSheet("")

    def _set_metric(self, metric: str) -> None:
        self._metric = metric
        self.btn_tab_pct.setChecked(metric == "percent")
        self.btn_tab_power.setChecked(metric == "power")
        self.chart.metric = metric
        self.chart.update()

    def _on_start(self) -> None:
        cfg = {
            "profile": self.cb_profile.currentData() or "office",
            "gfx": self.cb_gfx.currentData() or "auto",
            "stop_at": float(self.cb_stop.currentData() or 5),
            "interval": float(self.cb_interval.currentData() or 5),
            "max_hours": 12.0,
            "name": self.ed_name.text().strip(),
            "note": self.ed_note.text().strip(),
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
            txt, col = ("● 测试中 · 虚拟电池" if virtual else "● 测试中"), C_GREEN
        elif not b.get("present"):
            txt, col = "● 未检测到电池", C_ORANGE
        elif virtual:
            txt, col = "● 虚拟电池（模拟）", C_CYAN
        elif b.get("status") == "charging":
            txt, col = "● 充电中", C_ORANGE
        elif b.get("status") == "discharging":
            txt, col = "● 放电中", C_GREEN
        else:
            txt, col = "● 就绪", C_MUTED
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
        self.v_cpu.setText(f"{self.meter.cpu_percent():.0f}%")
        self.v_mem.setText(f"{self.meter.mem_percent():.0f}%")
        pw = t.get("power_w") if st != "idle" else b.get("power_w")
        self.v_power.setText(f"{abs(pw):.1f} W" if pw is not None else "N/A")
        self.v_temp.setText(f"{temp:.1f} °C" if temp is not None else "--")

        pts = (s.get("monitor") or {}).get("points") or []
        pws = [p[2] for p in pts if len(p) > 2 and p[2] is not None and p[2] > 0]
        self.v_avg.setText(f"{sum(pws) / len(pws):.1f} W" if pws else "--")
        self.v_samples.setText(str(t.get("samples") or 0))
        gv = self.gpu.read()
        self.v_gpu.setText(f"{gv:.0f}%" if gv is not None else "--")
        self.v_state.setText({"idle": "空闲", "running": "测试中", "done": "已完成"}.get(st, st))

        # 进度
        if st == "running" and t.get("percent") is not None:
            start = t.get("start_percent") if t.get("start_percent") is not None else 100.0
            stop = t.get("stop_at") if t.get("stop_at") is not None else 5.0
            frac = (start - t["percent"]) / max(1e-6, start - stop)
            frac = max(0.0, min(1.0, frac))
            self.progress.setValue(int(frac * 100))
            self.lbl_progress.setText(
                f"电量 {t['percent']:.1f}% · 目标 {stop:.0f}% · 已采样 {t.get('samples') or 0} 点"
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
        val = None
        if pts:
            row = pts[-1]
            if self._metric == "percent" and len(row) > 1:
                val = (row[1], "%")
            elif self._metric == "power" and len(row) > 2:
                val = (row[2], "W")
        if val and val[0] is not None:
            self.lbl_chart_latest.setText(f"最新 {val[0]:.1f} {val[1]}")
        else:
            self.lbl_chart_latest.setText("")

        # 完成提示（只提示一次）
        if st == "done" and self._last_status == "running":
            res = t.get("result") or {}
            if res.get("run_id"):
                self.txt_log.appendPlainText(f"[{datetime.now().strftime('%H:%M:%S')}]  报告已生成：{res.get('run_id')}  （点「历史报告」查看）")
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
        ev.accept()


# --------------------------------------------------------------------------
# 入口
# --------------------------------------------------------------------------
def main(api: Optional[GuiApi] = None) -> int:
    try:
        app = QApplication.instance() or QApplication(sys.argv)
    except Exception as exc:  # pragma: no cover
        sys.stderr.write(f"无法初始化 Qt：{exc}\n")
        return 1

    app.setStyle("Fusion")
    app.setFont(QFont("Microsoft YaHei UI", 9))
    icon = _res_path("assets", "battlab.ico")
    if icon.exists():
        app.setWindowIcon(QIcon(str(icon)))

    pal = app.palette()
    pal.setColor(QPalette.ColorRole.Window, QColor(C_BG))
    pal.setColor(QPalette.ColorRole.WindowText, QColor(C_TEXT))
    pal.setColor(QPalette.ColorRole.Base, QColor("#0d1830"))
    pal.setColor(QPalette.ColorRole.Text, QColor(C_TEXT))
    pal.setColor(QPalette.ColorRole.Button, QColor("#1a2947"))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor(C_TEXT))
    pal.setColor(QPalette.ColorRole.Highlight, QColor("#1d4ed8"))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#ffffff"))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor(C_FAINT))
    app.setPalette(pal)
    app.setStyleSheet(_QSS)

    api = api or GuiApi()
    if os.environ.get("BATTLAB_VIRTUAL") == "1" and not api.use_virtual:
        api.set_virtual_battery(True)     # 开发 / 自检：强制虚拟电池模式
    api.start_poller()
    win = MainWindow(api)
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
