"""小型格式化辅助。"""
from __future__ import annotations

from typing import Any, List, Optional, Sequence


def fmt_duration(seconds: Optional[float]) -> str:
    """把秒数格式化成“X 小时 Y 分”风格。"""
    if seconds is None:
        return "--"
    seconds = max(0.0, float(seconds))
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    if h > 0:
        return f"{h} 小时 {m:02d} 分"
    if m > 0:
        return f"{m} 分 {s:02d} 秒"
    return f"{s} 秒"


def fmt_hm(minutes: Optional[float]) -> str:
    """把分钟格式化成“X 小时 YY 分”。"""
    if minutes is None:
        return "--"
    minutes = max(0.0, float(minutes))
    h = int(minutes // 60)
    m = int(round(minutes % 60))
    if m == 60:
        h += 1
        m = 0
    if h > 0:
        return f"{h} 小时 {m:02d} 分"
    return f"{m} 分钟"


def fmt_hours(minutes: Optional[float]) -> str:
    """把分钟转成小时字符串，例如 4.45 h。"""
    if minutes is None:
        return "--"
    return f"{float(minutes) / 60.0:.2f} h"


def num(value, digits: int = 1, unit: str = "") -> str:
    """安全格式化数字；None 显示为 --。"""
    if value is None:
        return "--"
    try:
        text = f"{float(value):.{digits}f}"
    except (TypeError, ValueError):
        return "--"
    return text + (f" {unit}" if unit else "")


def window_points(points: Sequence[Any], window: float) -> List[Any]:
    """滑动时间窗口：只保留最近 ``window`` 秒内的点，并把时间戳平移到 0 起点。

    实时曲线用。数据行第 0 列是时间（秒，可以是相对起点持续累加的绝对秒数）。
    绘制前统一做窗口化——按最新时间戳取 ``[t_max - window, t_max]`` 再减去
    ``t_max - window``，于是曲线永远填满整个图宽、新点从右侧进入、老点从左侧
    滚出，不依赖调用方裁剪或归零时间戳（避免删头后时间仍从 110s 起导致左侧
    整段空白的 bug）。
    """
    rows = []
    for row in points or []:
        try:
            t = float(row[0])
        except (TypeError, ValueError, IndexError):
            continue
        rows.append((t, row))
    if not rows:
        return []
    t_max = max(t for t, _ in rows)
    t_lo = max(0.0, t_max - float(window))
    out: List[Any] = []
    for t, row in rows:
        if t < t_lo - 1e-9:
            continue
        r2 = list(row)
        r2[0] = round(t - t_lo, 2)
        out.append(r2)
    return out


# 实时曲线时间轴缩放范围（秒）
CHART_MIN_SPAN = 20.0
CHART_MAX_SPAN = 3600.0


def clamp_view(t_first: float, t_last: float, span: float,
               x_end: Optional[float] = None, follow: bool = True) -> tuple:
    """计算可见时间窗口：返回 (t_start, t_end, eff_span)。

    ``span`` 是希望的窗口长度（秒），``follow=True`` 时右边缘跟随最新点；
    否则右边缘为 ``x_end``（会夹在 [t_first, t_last] 内）。``eff_span`` 是实际
    可见跨度 = min(span, 数据总跨度)，数据不足一个窗口时自动缩小到全部数据。
    """
    total = max(0.0, float(t_last) - float(t_first))
    span = max(1e-6, float(span))
    eff = min(span, total) if total > 0 else span
    if follow or x_end is None:
        t_end = float(t_last)
    else:
        t_end = min(max(float(x_end), float(t_first)), float(t_last))
    t_start = t_end - eff
    if t_start < t_first:
        t_start = float(t_first)
        t_end = min(float(t_last), t_start + eff)
    return t_start, t_end, eff


def zoom_window(span: float, factor: float, anchor_frac: float,
                t_first: float, t_last: float, follow: bool,
                x_end: Optional[float]) -> tuple:
    """以 ``anchor_frac``（0=窗口左边缘，1=右边缘）为锚点缩放时间轴。

    返回 ``(new_span, new_follow, new_x_end)``：新窗口长度、是否跟随最新点、
    非跟随时的新右边缘。窗口长度限制在 [CHART_MIN_SPAN, CHART_MAX_SPAN] 且
    不超过数据总跨度；右边缘到达最新点时自动恢复跟随。
    """
    t_start, t_end, eff = clamp_view(t_first, t_last, span, x_end, follow)
    total = max(0.0, float(t_last) - float(t_first))
    if eff <= 0 or total <= 0:
        return float(span), follow, x_end
    anchor_frac = min(1.0, max(0.0, float(anchor_frac)))
    anchor_t = t_start + anchor_frac * eff
    lo = min(CHART_MIN_SPAN, total)
    hi = min(CHART_MAX_SPAN, total)
    new_eff = min(hi, max(lo, eff * float(factor)))
    new_start = anchor_t - anchor_frac * new_eff
    new_start = min(max(new_start, float(t_first)), max(float(t_first), float(t_last) - new_eff))
    new_end = new_start + new_eff
    if new_end >= float(t_last) - 1e-9:
        return new_eff, True, None
    return new_eff, False, new_end
