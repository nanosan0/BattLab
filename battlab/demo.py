"""生成逼真的模拟放电数据。

用途：
  * 没有电池（台式机 / 虚拟机）时预览完整报告效果；
  * 自动化测试里对“分析 → 报告”整条链路做端到端校验。

模拟一台：设计容量 62 Wh、满充 50.8 Wh（健康度约 82%）、循环 214 次的
笔记本，在“办公”负载下从 100% 放电到 8% 左右。
"""
from __future__ import annotations

import math
import random
import time
from typing import List, Tuple

from .readings import Reading


def make_demo_readings(seed: int = 7, interval: float = 10.0) -> Tuple[List[Reading], dict]:
    rng = random.Random(seed)
    design_wh = 62.0
    full_wh = 50.8
    cycles = 214

    percent = 100.0
    remaining = full_wh * percent / 100.0
    t = 0.0
    start = time.time() - 4.2 * 3600
    readings: List[Reading] = []

    while percent > 8.0:
        # 基础功率约 11.2W：缓慢起伏 + 噪声 + 每 25 分钟一次 1 分钟的“突发”
        base = 11.2 + 1.3 * math.sin(t / 1400.0) + rng.gauss(0.0, 0.28)
        if (t % 1500.0) < 60.0:
            base += 3.4
        p = max(5.5, base)

        remaining -= p * interval / 3600.0
        remaining = max(0.0, remaining)
        percent = remaining / full_wh * 100.0

        volt = 11.55 - 0.0015 * (100.0 - percent) + rng.gauss(0.0, 0.012)
        temp = 34.0 + 2.0 * math.sin(t / 2000.0) + rng.gauss(0.0, 0.25)

        readings.append(Reading(
            ts=start + t,
            percent=round(percent, 2),
            ac_online=False,
            charging=False,
            discharging=True,
            power_w=round(p, 3),
            voltage_v=round(volt, 3),
            current_a=round(p / volt, 3),
            remaining_wh=round(remaining, 3),
            full_charge_wh=full_wh,
            design_wh=design_wh,
            cycle_count=cycles,
            temp_c=round(temp, 2),
            present=True,
            source="demo",
        ))
        t += interval

    meta = {
        "name": "演示数据 · 办公负载",
        "profile": "office",
        "profile_label": "办公（演示）",
        "interval": interval,
        "note": "这是一份模拟生成的演示数据，用于预览报告效果，不代表任何真实设备。",
        "demo": True,
        "manufacturer": "BattLab",
        "model": "DemoCell 5080",
        "chemistry_desc": "锂离子 (Li-ion)",
        "design_wh": design_wh,
        "full_charge_wh": full_wh,
    }
    return readings, meta
