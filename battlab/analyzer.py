"""续航数据分析。

核心思路（参考 PCMark / BatteryMon 的做法）：
  1. 只取“连续放电”的那段数据作为有效区间（中途插电、唤醒瞬间等噪声被剔除）；
  2. 对 电量% ~ 时间 做最小二乘线性回归，得到平均每 1% 电量的耗时；
  3. 由此外推 100% → 0%（理论总续航）与 100% → 5%（PCMark 口径的可用续航）；
  4. 同时用 满充容量 / 平均放电功率 交叉验证；
  5. 结合 满充容量 / 设计容量 给出电池健康度。
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence

from .readings import Reading


# --------------------------------------------------------------------------
# 基础工具
# --------------------------------------------------------------------------
def linear_fit(xs: Sequence[float], ys: Sequence[float]) -> Optional[Dict[str, float]]:
    """最小二乘线性回归 y = a + b·x，返回 slope / intercept / r2。"""
    n = len(xs)
    if n < 3 or n != len(ys):
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx <= 0:
        return None
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    slope = sxy / sxx
    intercept = my - slope * mx
    ss_tot = sum((y - my) ** 2 for y in ys)
    ss_res = sum((y - (slope * x + intercept)) ** 2 for x, y in zip(xs, ys))
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else 1.0
    return {"slope": slope, "intercept": intercept, "r2": r2, "n": n}


def _mean(vals: Sequence[float]) -> Optional[float]:
    return sum(vals) / len(vals) if vals else None


def _median(vals: Sequence[float]) -> Optional[float]:
    if not vals:
        return None
    s = sorted(vals)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2.0


def _power_stats(vals: Sequence[float]) -> Optional[Dict[str, float]]:
    if not vals:
        return None
    n = len(vals)
    mean = sum(vals) / n
    var = sum((v - mean) ** 2 for v in vals) / (n - 1) if n > 1 else 0.0
    s = sorted(vals)
    return {
        "avg_w": mean,
        "median_w": _median(vals),
        "min_w": s[0],
        "max_w": s[-1],
        "stdev_w": math.sqrt(max(0.0, var)),
        "n": n,
    }


def _is_discharge(r: Reading) -> bool:
    """判断该采样点是否处于“电池供电”状态。"""
    if r.percent is None or r.percent < 0:
        return False
    if r.discharging is True:
        return True
    if r.ac_online is False and (r.discharging is None or r.discharging is True):
        return True
    if r.power_w is not None and r.power_w > 0.05 and r.ac_online is not True:
        return True
    return False


def _longest_discharge_segment(readings: Sequence[Reading]) -> List[Reading]:
    """找出时间跨度最长的连续放电区间。"""
    best: List[Reading] = []
    cur: List[Reading] = []

    def span(seg: List[Reading]) -> float:
        return seg[-1].ts - seg[0].ts if len(seg) >= 2 else 0.0

    for r in readings:
        if _is_discharge(r):
            cur.append(r)
        else:
            if len(cur) >= 2 and span(cur) > span(best):
                best = cur
            cur = []
    if len(cur) >= 2 and span(cur) > span(best):
        best = cur
    return best


# --------------------------------------------------------------------------
# 主分析
# --------------------------------------------------------------------------
def analyze(readings: Sequence[Reading], meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    meta = meta or {}
    readings = sorted(readings, key=lambda r: r.ts)
    valid = [r for r in readings if r.percent is not None]

    result: Dict[str, Any] = {
        "ok": False,
        "reason": None,
        "samples": len(readings),
        "valid_samples": len(valid),
        "notes": [],
    }

    if not valid:
        result["reason"] = "no_battery_data"
        result["notes"].append("没有采到有效的电量数据（未检测到电池，或系统未提供电量信息）。")
        return result

    seg = _longest_discharge_segment(valid)
    if len(seg) < 3:
        result["reason"] = "no_discharge_segment"
        result["notes"].append("未找到足够长的连续放电区间，无法计算续航。请确认测试期间已拔掉电源。")
        return result

    t0, t_end = seg[0].ts, seg[-1].ts
    duration_s = t_end - t0
    if duration_s <= 0:
        result["reason"] = "too_short"
        result["notes"].append("有效采样时间过短。")
        return result

    p_start = float(seg[0].percent)
    p_end = float(seg[-1].percent)
    dropped = max(0.0, p_start - p_end)

    # ---- 功率 ----
    powers = [float(r.power_w) for r in seg if r.power_w is not None and r.power_w > 0.05]
    power = _power_stats(powers)

    # ---- 容量 / 健康度 ----
    full_vals = [float(r.full_charge_wh) for r in seg if r.full_charge_wh and r.full_charge_wh > 0]
    design_vals = [float(r.design_wh) for r in seg if r.design_wh and r.design_wh > 0]
    full_wh = full_vals[-1] if full_vals else None
    design_wh = design_vals[-1] if design_vals else None
    health_pct = None
    if full_wh and design_wh:
        health_pct = full_wh / design_wh * 100.0

    cycles = [r.cycle_count for r in seg if r.cycle_count is not None]
    cycle_count = cycles[-1] if cycles else None

    # ---- 消耗能量 ----
    rem_vals = [float(r.remaining_wh) for r in seg if r.remaining_wh is not None]
    energy_used_wh: Optional[float] = None
    if len(rem_vals) >= 2 and rem_vals[0] > rem_vals[-1]:
        energy_used_wh = rem_vals[0] - rem_vals[-1]
    elif full_wh and dropped > 0:
        energy_used_wh = full_wh * dropped / 100.0

    # ---- 线性回归 电量 ~ 时间（分钟） ----
    xs = [(r.ts - t0) / 60.0 for r in seg]
    ys = [float(r.percent) for r in seg]
    fit = linear_fit(xs, ys)

    minutes_per_percent: Optional[float] = None
    ext_full_min: Optional[float] = None
    ext_95_min: Optional[float] = None
    regression: Dict[str, Any] = {}

    if fit and fit["slope"] < 0:
        minutes_per_percent = -1.0 / fit["slope"]
        ext_full_min = minutes_per_percent * 100.0          # 100% → 0%
        ext_95_min = minutes_per_percent * 95.0             # 100% → 5%（PCMark 口径）
        regression = {
            "slope_pct_per_min": fit["slope"],
            "intercept": fit["intercept"],
            "r2": fit["r2"],
            "minutes_per_percent": minutes_per_percent,
            "fit_at_start_pct": fit["intercept"],
            "fit_at_end_pct": fit["intercept"] + fit["slope"] * xs[-1],
        }

    # ---- 其它口径 ----
    scaled_min = (duration_s / dropped * 100.0 / 60.0) if dropped > 0.05 else None
    wh_based_min = None
    if full_wh and power and power["avg_w"] > 0.1:
        wh_based_min = full_wh / power["avg_w"] * 60.0

    # 推荐值：回归优先（线性度足够好时），其次 Wh 估算，最后按实测比例缩放
    recommended: Dict[str, Any] = {"minutes": None, "method": None}
    if ext_full_min and fit and fit["r2"] >= 0.5:
        recommended = {"minutes": ext_full_min, "method": "线性回归外推"}
    elif wh_based_min:
        recommended = {"minutes": wh_based_min, "method": "满充容量 ÷ 平均功耗"}
    elif scaled_min:
        recommended = {"minutes": scaled_min, "method": "实测区间等比缩放"}

    # ---- 分段统计（每 10% 一档） ----
    buckets: Dict[int, Dict[str, Any]] = {i: {"seconds": 0.0, "power": []} for i in range(10)}
    for a, b in zip(seg, seg[1:]):
        dt = b.ts - a.ts
        if dt <= 0 or dt > 900:      # 跳过异常间隔（休眠 / 卡顿）
            continue
        p = float(b.percent) if b.percent is not None else float(a.percent)
        idx = min(9, max(0, int(p // 10)))
        buckets[idx]["seconds"] += dt
        if b.power_w is not None and b.power_w > 0.05:
            buckets[idx]["power"].append(float(b.power_w))
    segments = []
    for i in range(10):
        info = buckets[i]
        if info["seconds"] <= 0:
            continue
        segments.append({
            "bucket": i,
            "label": f"{i * 10}–{i * 10 + 10}%",
            "minutes": info["seconds"] / 60.0,
            "avg_power_w": _mean(info["power"]),
        })

    # ---- 温度 ----
    temps = [float(r.temp_c) for r in seg if r.temp_c is not None]
    temp_avg = _mean(temps)
    temp_max = max(temps) if temps else None

    # ---- 数据质量 ----
    rises = 0
    for a, b in zip(seg, seg[1:]):
        if b.percent is not None and a.percent is not None and b.percent > a.percent + 0.5:
            rises += 1

    notes: List[str] = []
    if fit and fit["r2"] < 0.75 and minutes_per_percent:
        notes.append(f"电量下降线性度一般（R²={fit['r2']:.2f}），测试期间负载可能有波动，结果仅供参考。")
    if rises > 0:
        notes.append(f"有效区间内检测到 {rises} 次电量回升（可能是瞬时电流波动或系统读数误差），已按线性拟合平滑。")
    if health_pct is not None and health_pct < 80:
        notes.append(f"电池健康度仅 {health_pct:.1f}%（低于 80%），续航偏短属正常现象。")

    result.update({
        "ok": True,
        "segment": {
            "start_ts": t0,
            "end_ts": t_end,
            "duration_s": duration_s,
            "start_percent": p_start,
            "end_percent": p_end,
            "dropped_percent": dropped,
            "points": len(seg),
            "avg_interval_s": duration_s / max(1, len(seg) - 1),
        },
        "power": power or {},
        "energy_used_wh": energy_used_wh,
        "battery": {
            "design_wh": design_wh,
            "full_wh": full_wh,
            "health_pct": health_pct,
            "cycle_count": cycle_count,
            "temp_avg_c": temp_avg,
            "temp_max_c": temp_max,
        },
        "regression": regression,
        "estimates": {
            "extrapolated_100_0_min": ext_full_min,
            "extrapolated_100_5_min": ext_95_min,
            "scaled_from_measured_min": scaled_min,
            "wh_based_min": wh_based_min,
            "recommended_min": recommended["minutes"],
            "recommended_method": recommended["method"],
        },
        "segments": segments,
        "quality": {"non_monotonic_rises": rises, "valid_ratio": len(valid) / max(1, len(readings))},
        "notes": notes,
    })
    return result
