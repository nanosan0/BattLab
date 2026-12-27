"""统一数据模型 + CSV 持久化。

单位与符号约定（全项目统一，勿改）：
  percent          0-100
  power_w          电池端净功率：正值 = 正在放电（整机耗电），负值 = 正在充电
  current_a        正值 = 放电，负值 = 充电
  voltage_v        伏
  *_wh             瓦时
  temp_c           摄氏度
"""
from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List, Optional

CSV_FIELDS = [
    "ts", "elapsed", "percent", "ac_online", "charging", "discharging",
    "power_w", "voltage_v", "current_a", "remaining_wh", "full_charge_wh",
    "design_wh", "cycle_count", "temp_c", "present", "source",
]
_INT_FIELDS = {"cycle_count"}


@dataclass
class Reading:
    """一次采样得到的电池状态快照。"""

    ts: float = 0.0
    percent: Optional[float] = None
    ac_online: Optional[bool] = None
    charging: Optional[bool] = None
    discharging: Optional[bool] = None
    power_w: Optional[float] = None
    voltage_v: Optional[float] = None
    current_a: Optional[float] = None
    remaining_wh: Optional[float] = None
    full_charge_wh: Optional[float] = None
    design_wh: Optional[float] = None
    cycle_count: Optional[int] = None
    temp_c: Optional[float] = None
    estimated_time_min: Optional[float] = None  # 系统预估剩余续航（分钟）
    present: Optional[bool] = None
    source: str = ""

    # ---- CSV 序列化 ----
    def row(self, start_ts: Optional[float] = None) -> dict:
        out = {}
        for key in CSV_FIELDS:
            if key == "elapsed":
                base = self.ts if start_ts is None else start_ts
                out[key] = f"{self.ts - base:.1f}"
                continue
            if key == "ts":
                out[key] = f"{self.ts:.3f}"
                continue
            val = getattr(self, key)
            if val is None:
                out[key] = ""
            elif isinstance(val, bool):
                out[key] = "1" if val else "0"
            elif isinstance(val, float):
                out[key] = f"{val:.4f}"
            else:
                out[key] = str(val)
        return out

    @classmethod
    def from_row(cls, row: dict) -> "Reading":
        def to_float(key: str) -> Optional[float]:
            raw = (row.get(key) or "").strip()
            if raw == "":
                return None
            try:
                return float(raw)
            except ValueError:
                return None

        def to_bool(key: str) -> Optional[bool]:
            raw = (row.get(key) or "").strip()
            if raw == "":
                return None
            return raw in ("1", "True", "true")

        cycles = to_float("cycle_count")
        return cls(
            ts=to_float("ts") or 0.0,
            percent=to_float("percent"),
            ac_online=to_bool("ac_online"),
            charging=to_bool("charging"),
            discharging=to_bool("discharging"),
            power_w=to_float("power_w"),
            voltage_v=to_float("voltage_v"),
            current_a=to_float("current_a"),
            remaining_wh=to_float("remaining_wh"),
            full_charge_wh=to_float("full_charge_wh"),
            design_wh=to_float("design_wh"),
            cycle_count=int(round(cycles)) if cycles is not None else None,
            temp_c=to_float("temp_c"),
            present=to_bool("present"),
            source=row.get("source", "") or "",
        )


def write_csv(path, readings: Iterable[Reading], start_ts: Optional[float] = None) -> Path:
    """把读数写入 CSV（含表头）。返回写入路径。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_FIELDS)
        writer.writeheader()
        for reading in readings:
            writer.writerow(reading.row(start_ts))
    return path


def read_csv(path) -> List[Reading]:
    """读取 CSV 为 Reading 列表（按时间升序）。"""
    path = Path(path)
    with path.open("r", newline="", encoding="utf-8-sig") as fh:
        return [Reading.from_row(row) for row in csv.DictReader(fh)]
