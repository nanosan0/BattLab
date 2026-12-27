"""跨平台电池数据采集。

策略：
  Windows : ctypes 直连 kernel32 / powrprof（亚毫秒级，每次采样都用），
            WMI 仅在需要时查询（设计容量、循环次数、温度、电压，结果缓存）。
  Linux   : 读取 /sys/class/power_supply。
  macOS   : 解析 ioreg -rn AppleSmartBattery。

对外统一输出 Reading（符号约定见 readings.py）。
"""
from __future__ import annotations

import ctypes
import json
import os
import platform
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

from .readings import Reading

# 化学类型枚举（Windows BATTERY_CHEMISTRY）
_CHEMISTRY = {
    0: "未知",
    1: "其他",
    2: "铅酸",
    3: "镍镉",
    4: "镍氢",
    5: "锂离子 (Li-ion)",
    6: "锂聚合物 (Li-Po)",
    7: "磷酸铁锂 (LiFePO4)",
}

# WMI 查询的最大等待时间（秒），避免卡死采样循环
_PS_TIMEOUT = 20.0


# --------------------------------------------------------------------------
# 基类
# --------------------------------------------------------------------------
class BatteryProvider:
    """电池数据源基类。"""

    source = "generic"
    wmi_interval = 15.0  # 慢速信息（电压/温度）刷新间隔

    def read(self) -> Reading:  # pragma: no cover - 抽象
        raise NotImplementedError

    def static_info(self) -> Dict[str, Any]:
        return {
            "design_wh": None, "full_charge_wh": None, "cycle_count": None,
            "manufacturer": None, "model": None, "chemistry": None,
            "chemistry_desc": None,
        }


class NullProvider(BatteryProvider):
    """无法识别的平台 / 无可用接口时的空实现。"""

    source = "null"

    def read(self) -> Reading:
        return Reading(ts=time.time(), present=False, source=self.source, ac_online=None)


# --------------------------------------------------------------------------
# Windows
# --------------------------------------------------------------------------
class _SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_byte),
        ("BatteryFlag", ctypes.c_byte),
        ("BatteryLifePercent", ctypes.c_byte),
        ("SystemStatusFlag", ctypes.c_byte),
        ("BatteryLifeTime", ctypes.c_ulong),
        ("BatteryFullLifeTime", ctypes.c_ulong),
    ]


class _SYSTEM_BATTERY_STATE(ctypes.Structure):
    # 注意：Tag 是 BYTE（1 字节），不是 ULONG。此前误写成 c_ulong 导致
    # MaxCapacity/RemainingCapacity/Rate/EstimatedTime 全部偏移 3 字节，
    # Surface 等设备上功率读成 0、剩余容量异常。
    _fields_ = [
        ("AcOnLine", ctypes.c_ubyte),
        ("BatteryPresent", ctypes.c_ubyte),
        ("Charging", ctypes.c_ubyte),
        ("Discharging", ctypes.c_ubyte),
        ("Spare1", ctypes.c_ubyte * 3),
        ("Tag", ctypes.c_ubyte),
        ("MaxCapacity", ctypes.c_ulong),
        ("RemainingCapacity", ctypes.c_ulong),
        ("Rate", ctypes.c_long),
        ("EstimatedTime", ctypes.c_ulong),
        ("DefaultAlert1", ctypes.c_ulong),
        ("DefaultAlert2", ctypes.c_ulong),
    ]


class WindowsProvider(BatteryProvider):
    """Windows 电池数据源。

    说明：
      * powrprof!CallNtPowerInformation(5) 返回整机电池状态（mWh / mW），
        是最轻量的“容量+功率”来源，每次采样直接调用。
      * WMI root\\WMI 的 BatteryStaticData / BatteryFullChargedCapacity /
        BatteryCycleCount / BatteryStatus / BatteryTemperature 通过
        PowerShell 查询（约 100~300ms），只在初始化与每 15 秒调用一次。
    """

    source = "windows"

    def __init__(self) -> None:
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        try:
            self._powrprof = ctypes.WinDLL("powrprof", use_last_error=True)
        except OSError:  # pragma: no cover - 极少数精简系统
            self._powrprof = None
        self._ps = shutil.which("powershell") or shutil.which("pwsh")
        self._ms = _SYSTEM_POWER_STATUS()
        self._bs = _SYSTEM_BATTERY_STATE()
        self._static: Optional[Dict[str, Any]] = None
        self._wmi: Dict[str, Any] = {}
        self._wmi_ts = 0.0
        # 容量差分功率估算（Surface 等 Rate 字段不可靠时的最终兜底）
        self._last_pct: Optional[float] = None
        self._last_pct_ts: float = 0.0

    # ---- 每次采样 ----
    def read(self) -> Reading:
        now = time.time()
        r = Reading(ts=now, source=self.source)

        ms = self._ms
        if not self._kernel32.GetSystemPowerStatus(ctypes.byref(ms)):
            return r
        if ms.ACLineStatus in (0, 1):
            r.ac_online = bool(ms.ACLineStatus)
        if 0 <= ms.BatteryLifePercent <= 100:
            r.percent = float(ms.BatteryLifePercent)
        # 系统预估剩余续航（秒）——Surface 等设备上 Rate 不可靠时的重要兜底
        if ms.BatteryLifeTime != 0xFFFFFFFF and ms.BatteryLifeTime != 0:
            r.estimated_time_min = ms.BatteryLifeTime / 60.0

        # 主数据源：powrprof
        if self._powrprof is not None:
            bs = self._bs
            bs.Tag = 0
            try:
                ret = self._powrprof.CallNtPowerInformation(
                    5, None, 0, ctypes.byref(bs), ctypes.sizeof(bs)
                )
            except OSError:  # pragma: no cover
                ret = -1
            if ret == 0:
                r.present = bool(bs.BatteryPresent)
                if bs.BatteryPresent:
                    r.ac_online = bool(bs.AcOnLine)
                    r.charging = bool(bs.Charging)
                    r.discharging = bool(bs.Discharging)
                    if 0 < bs.MaxCapacity < 300_000:
                        r.full_charge_wh = bs.MaxCapacity / 1000.0
                    if 0 < bs.RemainingCapacity <= 300_000:
                        r.remaining_wh = bs.RemainingCapacity / 1000.0
                    if bs.Rate != 0 and abs(bs.Rate) < 1_000_000:
                        # powrprof: 正=充电，负=放电；本项目约定 放电为正
                        r.power_w = -bs.Rate / 1000.0
                    # powrprof 的预估剩余时间（秒），比 GetSystemPowerStatus 更细
                    if bs.EstimatedTime != 0xFFFFFFFF and bs.EstimatedTime != 0:
                        r.estimated_time_min = bs.EstimatedTime / 60.0

        # 兜底：用 kernel32 的 BatteryFlag 判断电池是否存在
        if r.present is None:
            if ms.BatteryFlag in (128, 255):
                r.present = False
            elif 0 <= ms.BatteryLifePercent <= 100:
                r.present = True

        if not r.present:
            # 无电池：只保留供电状态
            r.percent = None
            return r

        if r.percent is None and r.remaining_wh is not None and r.full_charge_wh:
            r.percent = max(0.0, min(100.0, r.remaining_wh / r.full_charge_wh * 100.0))

        # 慢速信息（电压 / 温度 / 兜底功率），按间隔刷新
        if self._ps and now - self._wmi_ts >= self.wmi_interval:
            self._wmi_ts = now
            info = self._query_wmi_dynamic()
            if info is not None:
                self._wmi = info
        w = self._wmi
        if w:
            if w.get("voltage_v"):
                r.voltage_v = w["voltage_v"]
            if w.get("temp_c") is not None:
                r.temp_c = w["temp_c"]
            if r.power_w is None and w.get("power_w") is not None:
                r.power_w = w["power_w"]
            # 容量 / 电量兜底（Win32_Battery，Surface 等设备 root\\WMI 类可能缺失）
            if r.full_charge_wh is None and w.get("full_wh") is not None:
                r.full_charge_wh = w["full_wh"]
            if r.design_wh is None and w.get("design_wh") is not None:
                r.design_wh = w["design_wh"]
            if r.percent is None and w.get("remain_pct") is not None:
                pct = w["remain_pct"]
                if 0 <= pct <= 100:
                    r.percent = float(pct)
        if r.current_a is None and r.power_w is not None and r.voltage_v:
            r.current_a = r.power_w / r.voltage_v

        # 最终兜底：容量差分法估算放电功率。
        # Surface 等设备的 powrprof.Rate 与 WMI DischargeRate 常返回 0，
        # 但电量百分比可靠，用 Δ(电量% × 满充容量) / Δt 估算功率。
        discharging_like = bool(r.discharging) or (r.ac_online is False)
        if r.power_w in (None, 0.0) and discharging_like and r.percent is not None \
                and r.full_charge_wh and self._last_pct is not None:
            dt = now - self._last_pct_ts
            if dt >= 2.0:  # 至少 2 秒间隔，避免噪声
                d_wh = (self._last_pct - r.percent) / 100.0 * r.full_charge_wh
                if d_wh > 0:
                    est_w = d_wh / (dt / 3600.0)  # Wh → W
                    if 0.05 < est_w < 200.0:
                        r.power_w = est_w
        # 更新差分基准
        if r.percent is not None:
            if self._last_pct is None or abs(r.percent - self._last_pct) >= 0.1 \
                    or now - self._last_pct_ts >= 5.0:
                self._last_pct = r.percent
                self._last_pct_ts = now

        return r

    # ---- 静态信息（只查一次） ----
    def static_info(self) -> Dict[str, Any]:
        if self._static is not None:
            return self._static
        info: Dict[str, Any] = {
            "design_wh": None, "full_charge_wh": None, "cycle_count": None,
            "manufacturer": None, "model": None, "chemistry": None,
            "chemistry_desc": None,
        }
        if self._ps:
            script = (
                "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
                "$ErrorActionPreference='SilentlyContinue';"
                "$o=@{};"
                "$sd=Get-CimInstance -Namespace root/WMI -ClassName BatteryStaticData | Select-Object -First 1;"
                "if($sd){$o.design_mwh=[double]$sd.DesignedCapacity;"
                "$o.model=$sd.DeviceName;$o.manufacturer=$sd.ManufactureName;"
                "$o.chemistry=[int]$sd.Chemistry};"
                "$fc=Get-CimInstance -Namespace root/WMI -ClassName BatteryFullChargedCapacity | Select-Object -First 1;"
                "if($fc){$o.full_mwh=[double]$fc.FullChargedCapacity};"
                "$cc=Get-CimInstance -Namespace root/WMI -ClassName BatteryCycleCount | Select-Object -First 1;"
                "if($cc){$o.cycle_count=[int]$cc.CycleCount};"
                # 兜底：root\\cimv2\\Win32_Battery（Surface 等设备 root\\WMI 类可能缺失）
                "if(-not $o.design_mwh -or -not $o.full_mwh){"
                "$w=Get-CimInstance -Namespace root/cimv2 -ClassName Win32_Battery | Select-Object -First 1;"
                "if($w){"
                "if(-not $o.design_mwh -and $w.DesignCapacity){$o.design_mwh=[double]$w.DesignCapacity};"
                "if(-not $o.full_mwh -and $w.FullChargeCapacity){$o.full_mwh=[double]$w.FullChargeCapacity};"
                "if(-not $o.model -and $w.Name){$o.model=[string]$w.Name};"
                "if(-not $o.manufacturer -and $w.Manufacturer){$o.manufacturer=[string]$w.Manufacturer}}};"
                "$o|ConvertTo-Json -Compress"
            )
            data = self._run_ps_json(script) or {}
            if (data.get("design_mwh") or 0) > 0:
                info["design_wh"] = float(data["design_mwh"]) / 1000.0
            if (data.get("full_mwh") or 0) > 0:
                info["full_charge_wh"] = float(data["full_mwh"]) / 1000.0
            if data.get("cycle_count") is not None:
                info["cycle_count"] = int(data["cycle_count"])
            if data.get("manufacturer"):
                info["manufacturer"] = str(data["manufacturer"]).strip()
            if data.get("model"):
                info["model"] = str(data["model"]).strip()
            chem = data.get("chemistry")
            if chem is not None:
                try:
                    chem_i = int(chem)
                except (TypeError, ValueError):
                    chem_i = None
                if chem_i is not None:
                    info["chemistry"] = chem_i
                    info["chemistry_desc"] = _CHEMISTRY.get(chem_i, f"未知({chem_i})")
        # Surface 等设备：root\\WMI 与 Win32_Battery 都可能读不到设计容量，
        # 回退到 powercfg /batteryreport 官方报告解析（兼容性最好）。
        if info["design_wh"] is None or info["full_charge_wh"] is None:
            pc = self._powercfg_battery_report()
            if pc.get("design_wh") and info["design_wh"] is None:
                info["design_wh"] = pc["design_wh"]
            if pc.get("full_charge_wh") and info["full_charge_wh"] is None:
                info["full_charge_wh"] = pc["full_charge_wh"]
            if pc.get("cycle_count") is not None and info["cycle_count"] is None:
                info["cycle_count"] = pc["cycle_count"]
        self._static = info
        return info

    def _powercfg_battery_report(self) -> Dict[str, Any]:
        """用 powercfg /batteryreport 解析设计容量/满充容量/循环次数。

        WMI 底层接口在 Surface 等设备上可能缺失或单位异常，powercfg 是
        Windows 官方工具、兼容性最好，作为最后兜底。仅在此处按需调用一次。
        """
        out: Dict[str, Any] = {"design_wh": None, "full_charge_wh": None, "cycle_count": None}
        if os.name != "nt":
            return out
        try:
            import tempfile
            report = Path(tempfile.gettempdir()) / f"battlab_batteryreport_{os.getpid()}.html"
            proc = subprocess.run(
                ["powercfg", "/batteryreport", "/output", str(report)],
                capture_output=True, timeout=30,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if proc.returncode != 0 or not report.exists():
                return out
            html = report.read_text(encoding="utf-8", errors="replace")
            try:
                report.unlink()
            except OSError:
                pass
        except Exception:
            return out

        def _find_capacity(label: str) -> Optional[float]:
            # 匹配 "DESIGN CAPACITY ... 48,870 mWh" 结构，兼容两种 HTML：
            #   1) <td class="label">DESIGN CAPACITY</td><td>48,870 mWh</td>
            #   2) <td><span>DESIGN CAPACITY</span></td><td>48,870 mWh</td>
            m = re.search(
                rf"{label}</(?:span|td)>.*?<td[^>]*>\s*([\d,]+(?:\.\d+)?)\s*(mWh|mAh)\s*</td>",
                html, re.IGNORECASE | re.DOTALL,
            )
            if not m:
                return None
            try:
                value = float(m.group(1).replace(",", ""))
            except ValueError:
                return None
            unit = m.group(2).lower()
            if unit == "mah":
                # mAh 需要电压换算成 Wh；拿不到电压就按 11.1V 估算（锂电标称）
                volt = 11.1
                vm = re.search(r"([\d.]+)\s*V\b", html)
                if vm:
                    try:
                        volt = float(vm.group(1))
                    except ValueError:
                        volt = 11.1
                value = value * volt / 1000.0
            else:
                value = value / 1000.0  # mWh -> Wh
            return value

        # powercfg 报告的 Installed batteries 表格里，DESIGN/FULL CHARGE CAPACITY
        # 通常成对出现；容量历史表里也有，但历史值可能为空，故先取 Installed batteries。
        design = _find_capacity("DESIGN CAPACITY")
        full = _find_capacity("FULL CHARGE CAPACITY")
        if design:
            out["design_wh"] = round(design, 2)
        if full:
            out["full_charge_wh"] = round(full, 2)
        cm = re.search(r"CYCLE COUNT</(?:span|td)>.*?<td[^>]*>\s*([\d,]+)", html, re.IGNORECASE | re.DOTALL)
        if cm:
            try:
                out["cycle_count"] = int(cm.group(1).replace(",", ""))
            except ValueError:
                pass
        return out

    # ---- PowerShell 辅助 ----
    def _query_wmi_dynamic(self) -> Optional[Dict[str, Any]]:
        script = (
            "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
            "$ErrorActionPreference='SilentlyContinue';"
            "$o=@{};"
            "$b=Get-CimInstance -Namespace root/WMI -ClassName BatteryStatus | "
            "Where-Object {$_.Voltage -gt 0} | Select-Object -First 1;"
            "if($b){$o.voltage_mv=[double]$b.Voltage;"
            "if($b.DischargeRate -gt 0){$o.discharge_mw=[double]$b.DischargeRate};"
            "if($b.ChargeRate -gt 0){$o.charge_mw=[double]$b.ChargeRate}};"
            "$t=Get-CimInstance -Namespace root/WMI -ClassName BatteryTemperature | Select-Object -First 1;"
            "if($t){$o.temp_dk=[double]$t.Temperature};"
            # 兜底：root\\cimv2\\Win32_Battery（Surface 等设备兼容性更好，提供容量/状态）
            "$w=Get-CimInstance -Namespace root/cimv2 -ClassName Win32_Battery | Select-Object -First 1;"
            "if($w){"
            "if(-not $o.voltage_mv -and $w.DesignVoltage){$o.voltage_mv=[double]$w.DesignVoltage};"
            "if($w.DesignCapacity){$o.design_mwh=[double]$w.DesignCapacity};"
            "if($w.FullChargeCapacity){$o.full_mwh=[double]$w.FullChargeCapacity};"
            "if($w.EstimatedChargeRemaining -ne $null -and $w.EstimatedChargeRemaining -gt 0){$o.remain_pct=[double]$w.EstimatedChargeRemaining}};"
            "if($o.Count -gt 0){$o|ConvertTo-Json -Compress}"
        )
        data = self._run_ps_json(script)
        if not data:
            return None
        out: Dict[str, Any] = {}
        try:
            if data.get("voltage_mv"):
                out["voltage_v"] = float(data["voltage_mv"]) / 1000.0
            if data.get("discharge_mw"):
                out["power_w"] = float(data["discharge_mw"]) / 1000.0
            elif data.get("charge_mw"):
                out["power_w"] = -float(data["charge_mw"]) / 1000.0
            if data.get("temp_dk") is not None:
                temp_c = float(data["temp_dk"]) / 10.0 - 273.15
                if -30.0 < temp_c < 130.0:
                    out["temp_c"] = temp_c
            # 容量兜底（Win32_Battery，单位 mWh）
            if data.get("design_mwh"):
                out["design_wh"] = float(data["design_mwh"]) / 1000.0
            if data.get("full_mwh"):
                out["full_wh"] = float(data["full_mwh"]) / 1000.0
            if data.get("remain_pct") is not None:
                out["remain_pct"] = float(data["remain_pct"])
        except (TypeError, ValueError):
            return None
        return out

    def _run_ps_json(self, script: str, timeout: float = _PS_TIMEOUT) -> Optional[Dict[str, Any]]:
        if not self._ps:
            return None
        try:
            proc = subprocess.run(
                [self._ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                 "-Command", script],
                capture_output=True,
                timeout=timeout,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        text = (proc.stdout or b"").decode("utf-8", errors="replace").lstrip("\ufeff").strip()
        if not text:
            return None
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            # 容忍 PowerShell 混入的告警行：取最后一段 {...}
            start, end = text.find("{"), text.rfind("}")
            if start < 0 or end <= start:
                return None
            try:
                data = json.loads(text[start:end + 1])
            except json.JSONDecodeError:
                return None
        return data if isinstance(data, dict) else None


# --------------------------------------------------------------------------
# Linux
# --------------------------------------------------------------------------
class LinuxProvider(BatteryProvider):
    """Linux sysfs 数据源。"""

    source = "linux"

    def __init__(self) -> None:
        self.bat_dir: Optional[str] = None
        self.ac_dir: Optional[str] = None
        base = "/sys/class/power_supply"
        if os.path.isdir(base):
            for name in sorted(os.listdir(base)):
                path = os.path.join(base, name)
                kind = self._read(os.path.join(path, "type"), str)
                if kind == "Battery" and self.bat_dir is None:
                    self.bat_dir = path
                elif kind == "Mains" and self.ac_dir is None:
                    self.ac_dir = path
                elif (name.upper().startswith("AC") or name.upper().startswith("ADP")) and self.ac_dir is None:
                    self.ac_dir = path

    @staticmethod
    def _read(path: str, cast=float):
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                raw = fh.read().strip()
            if raw == "":
                return None
            return cast(raw)
        except (OSError, ValueError):
            return None

    def read(self) -> Reading:
        now = time.time()
        if not self.bat_dir:
            return Reading(ts=now, present=False, source=self.source)
        p = self.bat_dir
        r = Reading(ts=now, source=self.source, present=True)

        r.percent = self._read(f"{p}/capacity")
        status = self._read(f"{p}/status", str)
        if status:
            st = status.lower()
            r.charging = st == "charging"
            r.discharging = st == "discharging"
            r.ac_online = st in ("charging", "full", "not charging")

        volt_uv = self._read(f"{p}/voltage_now")           # µV
        v = volt_uv / 1e6 if volt_uv else None
        r.voltage_v = v

        e_full = self._read(f"{p}/energy_full")            # µWh
        e_design = self._read(f"{p}/energy_full_design")   # µWh
        e_now = self._read(f"{p}/energy_now")              # µWh
        if e_full is not None:
            r.full_charge_wh = e_full / 1e6
        if e_design is not None:
            r.design_wh = e_design / 1e6
        if e_now is not None:
            r.remaining_wh = e_now / 1e6

        # 部分设备只暴露 charge_*（µAh），用电压换算成 Wh
        if r.full_charge_wh is None:
            c_full = self._read(f"{p}/charge_full")
            if c_full and v:
                r.full_charge_wh = c_full * v / 1e6
        if r.design_wh is None:
            c_design = self._read(f"{p}/charge_full_design")
            if c_design and v:
                r.design_wh = c_design * v / 1e6
        if r.remaining_wh is None:
            c_now = self._read(f"{p}/charge_now")
            if c_now and v:
                r.remaining_wh = c_now * v / 1e6

        power_uw = self._read(f"{p}/power_now")            # µW（放电为正）
        if power_uw is not None:
            r.power_w = power_uw / 1e6
        else:
            cur_ua = self._read(f"{p}/current_now")        # µA（放电为正）
            if cur_ua is not None:
                r.current_a = cur_ua / 1e6
                if v:
                    r.power_w = r.current_a * v
        if r.current_a is None and r.power_w is not None and v:
            r.current_a = r.power_w / v

        temp = self._read(f"{p}/temp")                     # 0.1 °C
        if temp is not None:
            r.temp_c = temp / 10.0
        cycles = self._read(f"{p}/cycle_count")
        if cycles is not None:
            r.cycle_count = int(cycles)

        if self.ac_dir:
            online = self._read(f"{self.ac_dir}/online")
            if online is not None:
                r.ac_online = bool(online)

        if r.percent is None and r.remaining_wh is not None and r.full_charge_wh:
            r.percent = r.remaining_wh / r.full_charge_wh * 100.0
        return r

    def static_info(self) -> Dict[str, Any]:
        info: Dict[str, Any] = {
            "design_wh": None, "full_charge_wh": None, "cycle_count": None,
            "manufacturer": None, "model": None, "chemistry": None,
            "chemistry_desc": None,
        }
        if not self.bat_dir:
            return info
        p = self.bat_dir
        d = self._read(f"{p}/energy_full_design")
        if d is not None:
            info["design_wh"] = d / 1e6
        f = self._read(f"{p}/energy_full")
        if f is not None:
            info["full_charge_wh"] = f / 1e6
        c = self._read(f"{p}/cycle_count")
        if c is not None:
            info["cycle_count"] = int(c)
        info["manufacturer"] = self._read(f"{p}/manufacturer", str)
        info["model"] = self._read(f"{p}/model_name", str)
        info["chemistry_desc"] = self._read(f"{p}/technology", str)
        return info


# --------------------------------------------------------------------------
# macOS
# --------------------------------------------------------------------------
class DarwinProvider(BatteryProvider):
    """macOS ioreg 数据源。"""

    source = "macos"

    def __init__(self) -> None:
        self._static: Optional[Dict[str, Any]] = None

    def _ioreg_values(self) -> Dict[str, str]:
        try:
            proc = subprocess.run(
                ["ioreg", "-rn", "AppleSmartBattery", "-w0"],
                capture_output=True, timeout=10,
            )
        except (OSError, subprocess.TimeoutExpired):
            return {}
        text = (proc.stdout or b"").decode("utf-8", errors="replace")
        vals: Dict[str, str] = {}
        for key, raw in re.findall(r'"([^"]+)"\s*=\s*([^\n]+)', text):
            vals[key] = raw.strip()
        return vals

    @staticmethod
    def _int(vals: Dict[str, str], key: str) -> Optional[int]:
        raw = vals.get(key)
        if raw is None:
            return None
        raw = raw.strip().strip('"')
        try:
            return int(raw)
        except ValueError:
            return None

    @staticmethod
    def _bool(vals: Dict[str, str], key: str) -> Optional[bool]:
        raw = vals.get(key)
        if raw is None:
            return None
        raw = raw.strip().lower()
        return raw in ("yes", "true", "1")

    def read(self) -> Reading:
        now = time.time()
        vals = self._ioreg_values()
        if not vals:
            return Reading(ts=now, present=False, source=self.source)
        r = Reading(ts=now, source=self.source, present=True)

        raw_now = self._int(vals, "AppleRawCurrentCapacity") or self._int(vals, "CurrentCapacity")
        raw_max = self._int(vals, "AppleRawMaxCapacity") or self._int(vals, "MaxCapacity")
        design = self._int(vals, "DesignCapacity")
        volt_mv = self._int(vals, "AppleRawBatteryVoltage") or self._int(vals, "Voltage")
        amp_ma = self._int(vals, "Amperage")
        v = volt_mv / 1000.0 if volt_mv else None
        r.voltage_v = v

        if raw_now is not None and raw_max:
            if raw_max > 100:  # 真实 mAh
                r.percent = raw_now / raw_max * 100.0
            else:              # 有些机型 MaxCapacity 直接是百分比基数
                r.percent = float(raw_now)
            if v:
                r.full_charge_wh = raw_max * v / 1000.0
                r.remaining_wh = raw_now * v / 1000.0
        if design and v:
            r.design_wh = design * v / 1000.0

        if amp_ma is not None:
            # ioreg Amperage: 负=放电 → 本约定放电为正
            r.current_a = -amp_ma / 1000.0
            if v:
                r.power_w = r.current_a * v

        r.ac_online = self._bool(vals, "ExternalConnected")
        r.charging = self._bool(vals, "IsCharging")
        if r.ac_online is False:
            r.discharging = True
        elif r.ac_online and r.charging:
            r.discharging = False

        temp = self._int(vals, "Temperature")  # 0.1 K
        if temp is not None:
            tc = temp / 10.0 - 273.15
            if -30.0 < tc < 130.0:
                r.temp_c = tc
        cycles = self._int(vals, "CycleCount")
        if cycles is not None:
            r.cycle_count = cycles
        return r

    def static_info(self) -> Dict[str, Any]:
        if self._static is not None:
            return self._static
        info: Dict[str, Any] = {
            "design_wh": None, "full_charge_wh": None, "cycle_count": None,
            "manufacturer": None, "model": None, "chemistry": None,
            "chemistry_desc": "锂离子",
        }
        vals = self._ioreg_values()
        design = self._int(vals, "DesignCapacity")
        raw_max = self._int(vals, "AppleRawMaxCapacity") or self._int(vals, "MaxCapacity")
        volt_mv = self._int(vals, "AppleRawBatteryVoltage") or self._int(vals, "Voltage")
        v = volt_mv / 1000.0 if volt_mv else None
        if design and v:
            info["design_wh"] = design * v / 1000.0
        if raw_max and raw_max > 100 and v:
            info["full_charge_wh"] = raw_max * v / 1000.0
        info["cycle_count"] = self._int(vals, "CycleCount")
        info["manufacturer"] = "Apple"
        info["model"] = self._int(vals, "BatterySerialNumber") and str(self._int(vals, "BatterySerialNumber"))
        self._static = info
        return info


# --------------------------------------------------------------------------
# 虚拟电池（无电池时跳过检测，跑通测试流程）
# --------------------------------------------------------------------------
class _FILETIME64(ctypes.Structure):
    _fields_ = [("lo", ctypes.c_uint32), ("hi", ctypes.c_uint32)]

    def value(self) -> int:
        return (self.hi << 32) | self.lo


class _CpuSampler:
    """CPU 总占用率采样（0~1）。Windows 用 GetSystemTimes，其它平台给估算值。"""

    def __init__(self) -> None:
        self._prev: Optional[tuple] = None

    def fraction(self) -> float:
        if os.name != "nt":
            return 0.15
        try:
            k32 = ctypes.windll.kernel32
            idle, kern, user = _FILETIME64(), _FILETIME64(), _FILETIME64()
            if not k32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kern), ctypes.byref(user)):
                return 0.15
            cur = (idle.value(), kern.value(), user.value())
        except Exception:
            return 0.15
        prev, self._prev = self._prev, cur
        if prev is None:
            return 0.15
        di, dk, du = cur[0] - prev[0], cur[1] - prev[1], cur[2] - prev[2]
        total = dk + du
        if total <= 0:
            return 0.15
        return max(0.0, min(1.0, 1.0 - di / total))


class VirtualBattery(BatteryProvider):
    """虚拟电池：本机没有电池时，跳过检测用它跑通完整测试流程。

    * 初始 100%，满充 54 Wh / 设计 60 Wh（健康度 90%），循环 186 次
    * 放电功率 = 基础功耗 + CPU 占用率 × 增量（约 5 W ~ 27 W）
    * 按真实时间 1:1 放电（不加速），与真实电池放电节奏一致
    数据全部是模拟值，仅用于体验流程 / 演示，不代表任何真实电池。
    """

    source = "virtual"
    owns_ts = True          # Reading.ts 为虚拟时钟，Recorder 不再覆盖

    DESIGN_WH = 60.0
    FULL_WH = 54.0
    CYCLE_COUNT = 186
    BASE_W = 5.0            # CPU 几乎空闲时的整机功耗
    MAX_W = 27.0            # CPU 满载时的整机功耗
    SPEED = 1.0             # 时间倍率：1 秒真实时间 = 1 秒虚拟时间（不加速）

    def __init__(self, start_percent: float = 100.0) -> None:
        self._lock = threading.Lock()
        self._cpu = _CpuSampler()
        self._cpu_frac = 0.12
        pct = max(0.0, min(100.0, float(start_percent)))
        self._remaining_wh = self.FULL_WH * pct / 100.0
        self.held = False           # True 时暂停放电（界面空闲态用；测试开始时恢复放电）
        self._last_real = time.time()
        self._vts = self._last_real
        self._static: Dict[str, Any] = {
            "design_wh": self.DESIGN_WH,
            "full_charge_wh": self.FULL_WH,
            "cycle_count": self.CYCLE_COUNT,
            "manufacturer": "BattLab",
            "model": "虚拟电池（模拟）",
            "chemistry": 5,
            "chemistry_desc": "锂离子 (Li-ion)",
        }

    def _power(self) -> float:
        return self.BASE_W + self._cpu_frac * (self.MAX_W - self.BASE_W)

    def read(self) -> Reading:
        with self._lock:
            now = time.time()
            dt = max(0.0, min(5.0, now - self._last_real))
            self._last_real = now
            self._cpu_frac = self._cpu_frac * 0.65 + self._cpu.fraction() * 0.35
            power = self._power()
            self._vts += dt * self.SPEED
            if not self.held:
                # 按虚拟时间（SPEED 倍）消耗能量；held 时暂停放电
                self._remaining_wh = max(0.0, self._remaining_wh - power * self.SPEED * dt / 3600.0)
            pct = self._remaining_wh / self.FULL_WH * 100.0
            volt = 10.8 + 1.5 * pct / 100.0            # 3 串锂电 10.8 ~ 12.3 V
            temp = 31.0 + self._cpu_frac * 16.0
            return Reading(
                ts=self._vts,
                percent=round(pct, 2),
                ac_online=False,
                charging=False,
                discharging=True,
                power_w=round(power, 2),
                voltage_v=round(volt, 2),
                current_a=round(power / volt, 3),
                remaining_wh=round(self._remaining_wh, 3),
                full_charge_wh=self.FULL_WH,
                design_wh=self.DESIGN_WH,
                cycle_count=self.CYCLE_COUNT,
                temp_c=round(temp, 1),
                present=True,
                source=self.source,
            )

    def static_info(self) -> Dict[str, Any]:
        return dict(self._static)


# --------------------------------------------------------------------------
# 工厂
# --------------------------------------------------------------------------
def create_provider() -> BatteryProvider:
    """按当前操作系统创建对应数据源；失败时退回 NullProvider。"""
    system = platform.system()
    try:
        if system == "Windows":
            return WindowsProvider()
        if system == "Linux":
            return LinuxProvider()
        if system == "Darwin":
            return DarwinProvider()
    except Exception:  # pragma: no cover - 环境异常兜底
        pass
    return NullProvider()
