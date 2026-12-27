"""仿真运行 / 真实应用混合场景：按轮次轮换日常使用场景，动态切换负载。

参考 LaptopBatteryTest 的场景化测试思路：把一次续航测试拆成若干「日常使用」场景循环执行，
每段自动切换对应的负载，并按段 / 轮记录电量、功率、时长，结束后汇总场景统计，
让续航数字更接近真实混合使用，而不是单一负载一直压到底。

默认每轮 13 分钟（可用 round_minutes 等比缩放）：
  办公生产力   4 分钟   —— 文档 / 表格 / 演示文稿处理
  网页浏览     3 分钟   —— 多标签页面加载 / 滚动 / 资讯
  视频播放     4 分钟   —— 在线视频画面播放
  社交 / 会议  2 分钟   —— 消息提示 / 语音视频会议窗口

两种模式：
  * 仿真模式（profile=sim，ScenarioLoad）：场景由本机 CPU + OpenGL 图形负载合成，
    不打开真实应用、不联网；图形负载不可用时自动降级为仅 CPU 负载。
  * 真实应用模式（profile=real，RealScenarioLoad）：每段改用真实负载 ——
    办公→Office 自动化（PowerPoint/Excel/Word）、网页→浏览器打开 B 站主页滑动浏览、
    视频→浏览器播放 B 站视频、社交/会议→真实网络流量（默认每模块 5 / 5 / 5 / 1 分钟）；
    某段真实负载不可用时自动降级为对应的合成负载。
"""
from __future__ import annotations

import csv
from pathlib import Path
from typing import Any, Dict, List, Optional

from .gfx import GraphicsLoad, gfx_desc, gfx_label
from .readings import Reading
from .real import REAL_INFO, REAL_SEGMENT_KINDS, make_real_load
from .stress import LoadGenerator

SIM_PROFILE = "sim"
SIM_LABEL = "仿真 · 混合日常场景"
DEFAULT_ROUND_MINUTES = 13.0

# 真实应用混合场景：每个模块独立运行时间（分钟），默认 办公 5 / 网页 5 / 视频 5 / 网络流量 1
DEFAULT_SEGMENT_MINUTES = 10.0
DEFAULT_SEGMENT_MINUTES_MAP: Dict[str, float] = {
    "office": 5.0, "web": 5.0, "video": 5.0, "chat": 1.0,
}
REAL_SEGMENT_KEYS = ("office", "web", "video", "chat")

# minutes 为默认每轮里的时长（各段之和 = 13），round_minutes 会按比例缩放
SIM_SEGMENTS: List[Dict[str, Any]] = [
    {
        "key": "office", "label": "办公生产力", "desc": "文档 / 表格 / 演示文稿处理（含输入与删除编辑）",
        "minutes": 4.0, "cpu": {"profile": "office"}, "gfx": "medium",
    },
    {
        "key": "web", "label": "网页浏览", "desc": "多标签网页加载、滚动与图文资讯",
        "minutes": 3.0, "cpu": {"profile": "light"}, "gfx": "light",
    },
    {
        "key": "video", "label": "视频播放", "desc": "在线视频画面播放",
        "minutes": 4.0, "cpu": {"profile": "custom", "threads": 1, "duty": 0.06}, "gfx": "heavy",
    },
    {
        "key": "chat", "label": "社交 / 会议", "desc": "即时通讯消息与语音 / 视频会议",
        "minutes": 2.0, "cpu": {"profile": "light"}, "gfx": "medium",
    },
]

ROUNDS_FIELDS = [
    "round", "segment_index", "scenario", "label", "planned_s", "actual_s",
    "start_percent", "end_percent", "drop_percent", "avg_power_w", "started_elapsed_s",
]


def sim_segments(round_minutes: float = DEFAULT_ROUND_MINUTES) -> List[Dict[str, Any]]:
    """按每轮总时长（分钟）等比缩放，返回带 seconds / minutes 的场景列表（副本）。"""
    try:
        rm = float(round_minutes)
    except (TypeError, ValueError):
        rm = DEFAULT_ROUND_MINUTES
    rm = max(0.02, min(240.0, rm))
    base = sum(float(s["minutes"]) for s in SIM_SEGMENTS)
    out: List[Dict[str, Any]] = []
    for s in SIM_SEGMENTS:
        d = dict(s)
        d["cpu"] = dict(s["cpu"])
        mins = rm * float(s["minutes"]) / base
        d["minutes"] = round(mins, 4)
        d["seconds"] = round(mins * 60.0, 3)
        out.append(d)
    return out


def fmt_span(minutes: float) -> str:
    """把分钟数格式化成易读的时长：≥1 分钟显示“4 分钟”，否则显示“30 秒”。"""
    try:
        m = float(minutes)
    except (TypeError, ValueError):
        return "—"
    if abs(m) >= 1.0:
        return f"{m:g} 分钟"
    return f"{m * 60:.0f} 秒"


def scenario_brief(round_minutes: float = DEFAULT_ROUND_MINUTES) -> str:
    """一行描述，如：每轮 13 分钟：办公生产力 4 分钟 → 网页浏览 3 分钟 → 视频播放 4 分钟 → 社交 / 会议 2 分钟。"""
    segs = sim_segments(round_minutes)
    rm = max(0.02, min(240.0, float(round_minutes or DEFAULT_ROUND_MINUTES)))
    return f"每轮 {fmt_span(rm)}：" + " → ".join(f"{s['label']} {fmt_span(s['minutes'])}" for s in segs)


def cpu_desc(cpu: Dict[str, Any]) -> str:
    p = str(cpu.get("profile") or "")
    if p == "office":
        return "办公（半核突发）"
    if p == "light":
        return "轻度（1/4 核低占空）"
    if p == "custom":
        duty = float(cpu.get("duty", 0.1) or 0.0) * 100.0
        return f"极低（{int(cpu.get('threads', 1))} 线程 · {duty:g}% 占空）"
    if p == "idle":
        return "空闲"
    return p or "未知"


def segment_line(seg: Dict[str, Any], round_no: Optional[int] = None,
                 index: Optional[int] = None, count: Optional[int] = None) -> str:
    head = ""
    if round_no is not None and index is not None and count is not None:
        head = f"第 {round_no} 轮 · {index}/{count} "
    return (f"{head}{seg['label']}（{fmt_span(seg['minutes'])}）："
            f"CPU {cpu_desc(seg['cpu'])} + 图形负载 {gfx_label(seg['gfx'])}")


class ScenarioLoad:
    """仿真运行：按轮次循环切换场景，动态启动 / 停止 CPU 线程池与图形负载。

    gfx 复用：相邻场景图形档位相同（如 社交/会议 → 办公生产力 都是 medium）时不重启图形负载。
    enable_gfx=False 时只跑 CPU 部分（单元测试 / 图形不可用时用）。
    """

    def __init__(self, round_minutes: float = DEFAULT_ROUND_MINUTES, enable_gfx: bool = True) -> None:
        self.round_minutes = round_minutes
        self.segments: List[Dict[str, Any]] = sim_segments(round_minutes)
        self.enable_gfx = bool(enable_gfx)
        self.index: int = -1          # 当前场景下标（0 起）
        self.round: int = 0           # 当前轮次（1 起）
        self._cpu = None              # LoadGenerator
        self._gfx = None              # GraphicsLoad
        self._gfx_level: Optional[str] = None
        self.error: Optional[str] = None

    # ---- 状态 ----
    @property
    def current(self) -> Optional[Dict[str, Any]]:
        return self.segments[self.index] if 0 <= self.index < len(self.segments) else None

    @property
    def gfx_level(self) -> str:
        seg = self.current
        return str(seg["gfx"]) if seg else "off"

    @property
    def gfx_active(self) -> bool:
        g = self._gfx
        return bool(g is not None and g._thread is not None and not g.error)

    @property
    def gfx_renderer(self) -> str:
        g = self._gfx
        return (g.renderer or "") if g is not None else ""

    # ---- 生命周期 ----
    def start(self) -> Dict[str, Any]:
        self.index = -1
        self.round = 1
        self.error = None
        return self.next_segment()

    def next_segment(self) -> Dict[str, Any]:
        """切到下一个场景（一轮结束自动进入下一轮）。返回新的当前场景。"""
        self.index += 1
        if self.index >= len(self.segments):
            self.index = 0
            self.round += 1
        seg = self.current
        assert seg is not None
        self._apply(seg)
        return seg

    def _apply(self, seg: Dict[str, Any]) -> None:
        # CPU 部分：按场景换一个 LoadGenerator（gfx 由本类统一管理）
        if self._cpu is not None:
            try:
                self._cpu.stop()
            except Exception:
                pass
        cpu = seg["cpu"]
        self._cpu = LoadGenerator(
            str(cpu.get("profile") or "light"),
            threads=cpu.get("threads"), duty=cpu.get("duty"), gfx="off",
        )
        self._cpu.start()

        # 图形负载：同一档位沿用，否则重启
        if not self.enable_gfx:
            return
        level = str(seg["gfx"])
        if self._gfx is not None and self._gfx_level == level and self.gfx_active:
            return
        if self._gfx is not None:
            try:
                self._gfx.stop()
            except Exception:
                pass
        self._gfx = GraphicsLoad(level)
        self._gfx.start()
        self._gfx_level = level
        if self._gfx.error and not self.error:
            self.error = self._gfx.error

    def stop(self) -> None:
        if self._cpu is not None:
            try:
                self._cpu.stop()
            except Exception:
                pass
            self._cpu = None
        if self._gfx is not None:
            try:
                self._gfx.stop()
            except Exception:
                pass
            self._gfx = None
            self._gfx_level = None

    def __enter__(self) -> "ScenarioLoad":
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.stop()


def real_segments(round_minutes: float = DEFAULT_ROUND_MINUTES,
                  minutes_map: Optional[Dict[str, float]] = None) -> List[Dict[str, Any]]:
    """真实应用模式的场景列表：与仿真模式相同的时间分配，但每段附带真实负载类型 real。

    若提供 minutes_map（如 {"office": 5, "web": 5, "video": 5, "chat": 1}），
    则各段时长直接取该映射（不再按比例缩放），支持每个模块独立自定义运行时间；
    映射中缺省的键按该模块默认时长（DEFAULT_SEGMENT_MINUTES_MAP）补齐。
    """
    if minutes_map:
        base = SIM_SEGMENTS
        out: List[Dict[str, Any]] = []
        for s in base:
            d = dict(s)
            d["cpu"] = dict(s["cpu"])
            d["real"] = REAL_SEGMENT_KINDS.get(str(s["key"]), "office")
            key = str(s["key"])
            default_min = float(DEFAULT_SEGMENT_MINUTES_MAP.get(key, DEFAULT_SEGMENT_MINUTES))
            try:
                mins = float(minutes_map.get(key, default_min))
            except (TypeError, ValueError):
                mins = default_min
            mins = max(0.02, min(240.0, mins))
            d["minutes"] = round(mins, 4)
            d["seconds"] = round(mins * 60.0, 3)
            out.append(d)
        return out
    out = []
    for s in sim_segments(round_minutes):
        d = dict(s)
        d["cpu"] = dict(s["cpu"])
        d["real"] = REAL_SEGMENT_KINDS.get(str(s["key"]), "office")
        out.append(d)
    return out


def real_scenario_brief(round_minutes: float = DEFAULT_ROUND_MINUTES,
                        minutes_map: Optional[Dict[str, float]] = None) -> str:
    """真实应用模式一行描述，如：每轮 13 分钟：办公生产力 4 分（Office）→ 网页浏览 3 分（浏览器）→ ..."""
    rm = max(0.02, min(240.0, float(round_minutes or DEFAULT_ROUND_MINUTES)))
    segs = real_segments(rm, minutes_map)
    parts = []
    for s in segs:
        info = REAL_INFO.get(str(s["real"]), {})
        parts.append(f"{s['label']} {fmt_span(s['minutes'])}（{info.get('short', s['real'])}）")
    if minutes_map:
        mins_list = [float(s["minutes"]) for s in segs]
        if max(mins_list) - min(mins_list) < 1e-6:
            head = f"每模块 {fmt_span(mins_list[0])}"
        else:
            head = f"每轮 {fmt_span(sum(mins_list))}"
    else:
        head = f"每轮 {fmt_span(rm)}"
    return f"{head}：" + " → ".join(parts)


def real_segment_line(seg: Dict[str, Any], round_no: Optional[int] = None,
                      index: Optional[int] = None, count: Optional[int] = None) -> str:
    head = ""
    if round_no is not None and index is not None and count is not None:
        head = f"第 {round_no} 轮 · {index}/{count} "
    kind = str(seg.get("real") or "")
    info = REAL_INFO.get(kind, {})
    return f"{head}{seg['label']}（{fmt_span(seg['minutes'])}）：真实负载 {info.get('label', kind)} — {info.get('desc', '')}"


class RealScenarioLoad:
    """真实应用混合场景：按轮次循环切换真实负载（Office → 浏览器 → 视频 → 网络流量）。

    某段对应的真实负载不可用时（未装 Office / 网络不通 / 页面或视频资源缺失），
    该段自动降级为原来的合成负载（CPU + OpenGL），并把原因记在 fallback_reason，
    不影响测试继续。
    """

    def __init__(self, round_minutes: float = DEFAULT_ROUND_MINUTES,
                 web_url: Optional[str] = None, video_url: Optional[str] = None,
                 minutes_map: Optional[Dict[str, float]] = None) -> None:
        self.round_minutes = round_minutes
        self.minutes_map = minutes_map
        self.segments: List[Dict[str, Any]] = real_segments(round_minutes, minutes_map)
        self.web_url = web_url
        self.video_url = video_url
        self.index: int = -1
        self.round: int = 0
        self.fallback_reason: Optional[str] = None
        self.segment_mode: str = ""        # "real" | "fallback"
        self.error: Optional[str] = None
        self._real = None
        self._cpu = None
        self._gfx: Optional[GraphicsLoad] = None

    # ---- 状态 ----
    @property
    def current(self) -> Optional[Dict[str, Any]]:
        return self.segments[self.index] if 0 <= self.index < len(self.segments) else None

    @property
    def detail(self) -> str:
        if self.segment_mode == "real" and self._real is not None:
            return self._real.detail
        if self.segment_mode == "fallback":
            seg = self.current
            level = str(seg["gfx"]) if seg else "off"
            return f"合成降级负载（CPU + 图形 {gfx_label(level)}）"
        return ""

    @property
    def active(self) -> bool:
        if self.segment_mode == "real" and self._real is not None:
            return bool(self._real.active)
        if self.segment_mode == "fallback":
            return self._cpu is not None or self._gfx is not None
        return False

    @property
    def gfx_active(self) -> bool:
        g = self._gfx
        return bool(g is not None and g._thread is not None and not g.error)

    @property
    def gfx_renderer(self) -> str:
        g = self._gfx
        return (g.renderer or "") if g is not None else ""

    # ---- 生命周期 ----
    def start(self) -> Dict[str, Any]:
        self.index = -1
        self.round = 1
        self.error = None
        return self.next_segment()

    def next_segment(self) -> Dict[str, Any]:
        self.index += 1
        if self.index >= len(self.segments):
            self.index = 0
            self.round += 1
        seg = self.current
        assert seg is not None
        self._apply(seg)
        return seg

    def _stop_current(self) -> None:
        for attr in ("_real", "_cpu", "_gfx"):
            obj = getattr(self, attr, None)
            if obj is not None:
                try:
                    obj.stop()
                except Exception:
                    pass
                setattr(self, attr, None)

    def _apply(self, seg: Dict[str, Any]) -> None:
        self._stop_current()
        self.fallback_reason = None
        kind = str(seg.get("real") or "office")
        real = None
        try:
            kwargs: Dict[str, Any] = {}
            if kind == "web" and self.web_url:
                kwargs["url"] = self.web_url
            elif kind == "video" and self.video_url:
                kwargs["url"] = self.video_url
            real = make_real_load(kind, **kwargs)
            real.start()
        except Exception as exc:  # noqa: BLE001
            if real is not None:
                real.error = str(exc) or type(exc).__name__
            else:
                self.fallback_reason = f"{REAL_INFO.get(kind, {}).get('label', kind)}启动异常：{exc}"
        if real is not None and real.error:
            self.fallback_reason = (f"{REAL_INFO.get(kind, {}).get('label', kind)}不可用"
                                    f"（{real.error}），已降级为合成负载")
        if real is not None and not real.error:
            self._real = real
            self.segment_mode = "real"
            return
        if real is not None:
            try:
                real.stop()
            except Exception:
                pass
        if not self.fallback_reason:
            self.fallback_reason = f"{kind} 不可用，已降级为合成负载"
        cpu = seg["cpu"]
        self._cpu = LoadGenerator(
            str(cpu.get("profile") or "light"),
            threads=cpu.get("threads"), duty=cpu.get("duty"), gfx="off",
        )
        self._cpu.start()
        self._gfx = GraphicsLoad(str(seg["gfx"]))
        self._gfx.start()
        self.segment_mode = "fallback"

    def stop(self) -> None:
        self._stop_current()

    def __enter__(self) -> "RealScenarioLoad":
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.stop()


class ScenarioTracker:
    """按场景段累计读数，生成 rounds.csv 与场景汇总统计。"""

    def __init__(self, csv_path: Optional[Any] = None) -> None:
        self.csv_path = Path(csv_path) if csv_path else None
        self.records: List[Dict[str, Any]] = []
        self._cur: Optional[Dict[str, Any]] = None
        self._t0: float = 0.0
        self._started_elapsed: float = 0.0
        self._start_pct: Optional[float] = None
        self._end_pct: Optional[float] = None
        self._powers: List[float] = []

    # ---- 记录 ----
    def begin(self, round_no: int, index: int, count: int, seg: Dict[str, Any],
              ts: float, started_elapsed: float) -> None:
        self._cur = {
            "round": int(round_no),
            "segment_index": int(index),
            "scenario": str(seg["key"]),
            "label": str(seg["label"]),
            "planned_s": round(float(seg["seconds"]), 1),
        }
        self._t0 = float(ts)
        self._started_elapsed = max(0.0, float(started_elapsed))
        self._start_pct = None
        self._end_pct = None
        self._powers = []

    def sample(self, r: Reading) -> None:
        if self._cur is None:
            return
        if r.percent is not None:
            pct = float(r.percent)
            if self._start_pct is None:
                self._start_pct = pct
            self._end_pct = pct
        if r.power_w is not None and r.power_w > 0.05:
            self._powers.append(float(r.power_w))

    def end_segment(self, ts_end: float) -> Optional[Dict[str, Any]]:
        """结束当前场景段并写入一条记录；时长为 0 的段忽略。"""
        if self._cur is None:
            return None
        cur = self._cur
        self._cur = None
        actual = max(0.0, float(ts_end) - self._t0)
        if actual <= 0:
            return None
        row: Dict[str, Any] = dict(cur)
        row["actual_s"] = round(actual, 1)
        row["start_percent"] = round(self._start_pct, 2) if self._start_pct is not None else None
        row["end_percent"] = round(self._end_pct, 2) if self._end_pct is not None else None
        if self._start_pct is not None and self._end_pct is not None:
            row["drop_percent"] = round(self._start_pct - self._end_pct, 2)
        else:
            row["drop_percent"] = None
        row["avg_power_w"] = round(sum(self._powers) / len(self._powers), 2) if self._powers else None
        row["started_elapsed_s"] = round(self._started_elapsed, 1)
        self.records.append(row)
        self.flush_csv()
        return row

    def flush_csv(self) -> None:
        if self.csv_path is None:
            return
        self.csv_path.parent.mkdir(parents=True, exist_ok=True)
        with self.csv_path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=ROUNDS_FIELDS)
            writer.writeheader()
            for row in self.records:
                writer.writerow({k: ("" if row.get(k) is None else row.get(k)) for k in ROUNDS_FIELDS})

    # ---- 汇总 ----
    def stats(self) -> List[Dict[str, Any]]:
        """按场景汇总：段数、累计时长、时长加权平均功率、累计电量消耗。"""
        order: List[str] = []
        groups: Dict[str, List[Dict[str, Any]]] = {}
        for rec in self.records:
            key = rec["scenario"]
            if key not in groups:
                groups[key] = []
                order.append(key)
            groups[key].append(rec)
        out: List[Dict[str, Any]] = []
        for key in order:
            rows = groups[key]
            total_s = sum(float(r["actual_s"] or 0.0) for r in rows)
            wsum = sum(float(r["avg_power_w"] or 0.0) * float(r["actual_s"] or 0.0) for r in rows)
            avg_w = (wsum / total_s) if total_s > 0 else None
            drops = [float(r["drop_percent"]) for r in rows if r.get("drop_percent") is not None]
            out.append({
                "key": key,
                "label": rows[0]["label"],
                "segments": len(rows),
                "total_s": round(total_s, 1),
                "avg_power_w": round(avg_w, 2) if avg_w is not None else None,
                "drop_percent": round(sum(drops), 2) if drops else None,
            })
        return out
