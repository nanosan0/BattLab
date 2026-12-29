"""真实应用混合场景：按轮次轮换日常使用场景，动态切换真实应用负载。

把一次续航测试拆成若干「日常使用」场景循环执行（办公 → 网页 → 视频 → 社交 / 会议），
每段自动启动对应的真实应用负载，并按段 / 轮记录电量、功率、时长，结束后汇总场景统计，
让续航数字更接近真实混合使用，而不是单一负载一直压到底。

默认每个模块的运行时长为 办公 5 / 网页 5 / 视频 5 / 网络流量 1 分钟（可逐项自定义）；
也可只给每轮总时长 round_minutes，按 4:3:4:2 等比缩放。

只使用真实应用负载：某段对应的真实负载不可用时（未装 Office / 网络不通 / 页面或视频
资源缺失 / 启动异常），不使用任何合成负载替代，而是记录原因并跳过该段，继续执行其余
场景（跳过的段不施加负载、不占时长、不计入场景统计）；若连续一轮内所有场景都不可用，
则标记 fatal 并由上层（CLI / GUI）终止测试并提示原因。
"""
from __future__ import annotations

import csv
from pathlib import Path
from typing import Any, Dict, List, Optional

from .readings import Reading
from .real import REAL_INFO, REAL_SEGMENT_KINDS, make_real_load

DEFAULT_ROUND_MINUTES = 13.0

# 真实应用混合场景：每个模块独立运行时间（分钟），默认 办公 5 / 网页 5 / 视频 5 / 网络流量 1
DEFAULT_SEGMENT_MINUTES = 10.0
DEFAULT_SEGMENT_MINUTES_MAP: Dict[str, float] = {
    "office": 5.0, "web": 5.0, "video": 5.0, "chat": 1.0,
}
REAL_SEGMENT_KEYS = ("office", "web", "video", "chat")

# 混合场景的四个模块（minutes 为默认每轮 13 分钟里的基准时长，round_minutes 会按比例缩放）
BASE_SEGMENTS: List[Dict[str, Any]] = [
    {
        "key": "office", "label": "办公生产力", "desc": "文档 / 表格 / 演示文稿处理",
        "minutes": 4.0,
    },
    {
        "key": "web", "label": "网页浏览", "desc": "浏览器打开网页并滑动浏览",
        "minutes": 3.0,
    },
    {
        "key": "video", "label": "视频播放", "desc": "浏览器播放在线视频",
        "minutes": 4.0,
    },
    {
        "key": "chat", "label": "社交 / 会议", "desc": "即时通讯消息与语音 / 视频会议（真实网络流量）",
        "minutes": 2.0,
    },
]

ROUNDS_FIELDS = [
    "round", "segment_index", "scenario", "label", "planned_s", "actual_s",
    "start_percent", "end_percent", "drop_percent", "avg_power_w", "started_elapsed_s",
]


def fmt_span(minutes: float) -> str:
    """把分钟数格式化成易读的时长：≥1 分钟显示“4 分钟”，否则显示“30 秒”。"""
    try:
        m = float(minutes)
    except (TypeError, ValueError):
        return "—"
    if abs(m) >= 1.0:
        return f"{m:g} 分钟"
    return f"{m * 60:.0f} 秒"


def real_segments(round_minutes: float = DEFAULT_ROUND_MINUTES,
                  minutes_map: Optional[Dict[str, float]] = None) -> List[Dict[str, Any]]:
    """真实应用混合场景列表：每段附带对应的真实负载类型 real。

    若提供 minutes_map（如 {"office": 5, "web": 5, "video": 5, "chat": 1}），
    则各段时长直接取该映射（不再按比例缩放），支持每个模块独立自定义运行时间；
    映射中缺省的键按该模块默认时长（DEFAULT_SEGMENT_MINUTES_MAP）补齐。
    否则按 round_minutes 以 4:3:4:2 的比例等比缩放。
    """
    try:
        rm = float(round_minutes)
    except (TypeError, ValueError):
        rm = DEFAULT_ROUND_MINUTES
    rm = max(0.02, min(240.0, rm))
    base_total = sum(float(s["minutes"]) for s in BASE_SEGMENTS)
    out: List[Dict[str, Any]] = []
    for s in BASE_SEGMENTS:
        key = str(s["key"])
        d: Dict[str, Any] = {
            "key": key, "label": s["label"], "desc": s["desc"],
            "real": REAL_SEGMENT_KINDS.get(key, "office"),
        }
        if minutes_map:
            default_min = float(DEFAULT_SEGMENT_MINUTES_MAP.get(key, DEFAULT_SEGMENT_MINUTES))
            try:
                mins = float(minutes_map.get(key, default_min))
            except (TypeError, ValueError):
                mins = default_min
        else:
            mins = rm * float(s["minutes"]) / base_total
        mins = max(0.02, min(240.0, mins))
        d["minutes"] = round(mins, 4)
        d["seconds"] = round(mins * 60.0, 3)
        out.append(d)
    return out


def real_scenario_brief(round_minutes: float = DEFAULT_ROUND_MINUTES,
                        minutes_map: Optional[Dict[str, float]] = None) -> str:
    """真实应用模式一行描述，如：每轮 13 分钟：办公生产力 4 分钟（Office）→ 网页浏览 3 分钟（浏览器）→ ..."""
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

    只使用真实应用负载：某段不可用时（未装 Office / 网络不通 / 页面或视频资源缺失 / 启动异常），
    不降级为任何合成负载，而是记录原因（error / skipped）并跳过该段，由上层继续下一段；
    若连续一轮内所有场景都不可用，则置 fatal=True，由上层终止测试并提示。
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
        self.error: Optional[str] = None
        self.fatal: bool = False
        self.skipped: List[Dict[str, Any]] = []
        self._fail_streak: int = 0
        self.segment_mode: str = ""        # "real" | "unavailable"
        self._real = None

    # ---- 状态 ----
    @property
    def current(self) -> Optional[Dict[str, Any]]:
        return self.segments[self.index] if 0 <= self.index < len(self.segments) else None

    @property
    def detail(self) -> str:
        if self.segment_mode == "real" and self._real is not None:
            return self._real.detail
        return ""

    @property
    def active(self) -> bool:
        if self.segment_mode == "real" and self._real is not None:
            return bool(self._real.active)
        return False

    # ---- 生命周期 ----
    def start(self) -> Dict[str, Any]:
        self.index = -1
        self.round = 1
        self.error = None
        self.fatal = False
        self.skipped = []
        self._fail_streak = 0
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
        obj = getattr(self, "_real", None)
        if obj is not None:
            try:
                obj.stop()
            except Exception:
                pass
            self._real = None

    def _mark_unavailable(self, seg: Dict[str, Any], reason: str) -> None:
        """记录当前段不可用：累计失败计数，一轮内全部不可用时标记 fatal。"""
        self.segment_mode = "unavailable"
        self._fail_streak += 1
        self.skipped.append({
            "round": self.round,
            "index": self.index + 1,
            "key": seg["key"],
            "label": seg["label"],
            "reason": reason,
        })
        if self._fail_streak >= len(self.segments):
            self.fatal = True
            self.error = f"所有真实场景均不可用（{reason}）"
        else:
            self.fatal = False
            self.error = reason

    def _apply(self, seg: Dict[str, Any]) -> None:
        self._stop_current()
        self.error = None
        self.fatal = False
        kind = str(seg.get("real") or "office")
        label = REAL_INFO.get(kind, {}).get("label", kind)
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
                try:
                    real.stop()
                except Exception:
                    pass
            self._mark_unavailable(seg, f"{label}启动异常：{exc}")
            return
        if real.error:
            reason = str(real.error)
            try:
                real.stop()
            except Exception:
                pass
            self._mark_unavailable(seg, f"{label}不可用（{reason}）")
            return
        self._real = real
        self.segment_mode = "real"
        self._fail_streak = 0

    def stop(self) -> None:
        self._stop_current()

    def __enter__(self) -> "RealScenarioLoad":
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.stop()


def advance_available(load: RealScenarioLoad, on_skip=None) -> Optional[Dict[str, Any]]:
    """跳过不可用的真实负载段，返回当前可用段；全部场景不可用（fatal）时返回 None。

    on_skip(seg, reason) 会在每跳过一个不可用段时调用，便于上层打印日志。
    """
    seg = load.current
    while load.error:
        if on_skip is not None:
            on_skip(seg, load.error)
        if load.fatal:
            return None
        seg = load.next_segment()
    return seg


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
