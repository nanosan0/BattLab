"""小型格式化辅助。"""
from __future__ import annotations

from typing import Optional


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
