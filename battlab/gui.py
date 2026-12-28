"""BattLab 图形界面后端（Qt 界面直接调用）。

GuiApi 供 battlab/qt_ui.py 在同进程内直接调用：
  live() / set_virtual_battery / test_start / test_stop / test_reset / list_reports /
  report_detail / open_report / open_folder / make_demo / app_info

虚拟电池：set_virtual_battery(True) 时用 VirtualBattery 代替真实数据源（“跳过电池检测”），
没有电池的机器也能跑通测试并出报告（模拟数据，按真实时间放电）。

线程模型：
  * poller 线程：每 1 秒读取一次电池，更新 latest，并把读数追加到滚动曲线缓冲。
  * test 线程：续航测试专用，自己用 Recorder 采样 + 负载，结束后分析并出报告。
  共享数据用 self.lock 保护；Qt 界面用 QTimer 定时取 live() 快照刷新。
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from . import __version__
from .analyzer import analyze
from .demo import make_demo_readings
from .gfx import GFX_LEVELS, gfx_desc, resolve_level
from .monitor import BrightnessLock, KeepAwake, Recorder, host_summary, save_summary, write_meta
from .providers import VirtualBattery, create_provider
from .readings import read_csv, write_csv
from .report import render_report
from .real import (
    REAL_INFO, REAL_LABEL, REAL_PROFILE, REAL_PROFILES, REAL_SINGLE_PROFILES, make_real_load,
)
from .real_web import DEFAULT_HOME_URL as DEFAULT_WEB_URL
from .real_web import DEFAULT_VIDEO_URL
from .scenario import (
    DEFAULT_ROUND_MINUTES, DEFAULT_SEGMENT_MINUTES, DEFAULT_SEGMENT_MINUTES_MAP, REAL_SEGMENT_KEYS,
    SIM_LABEL, SIM_PROFILE,
    RealScenarioLoad, ScenarioLoad, ScenarioTracker, real_scenario_brief, real_segments,
    real_segment_line, scenario_brief, segment_line, sim_segments,
)
from .stress import PROFILES, LoadGenerator
from .util import fmt_duration

APP_TITLE = "BattLab · 笔记本电池健康与续航测试"


# --------------------------------------------------------------------------
# 路径
# --------------------------------------------------------------------------
def _base_dir() -> Path:
    """exe 所在目录 / 项目根目录（报告与数据都写到这里）。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def _res_path(*parts: str) -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        cand = Path(sys._MEIPASS).joinpath(*parts)
        if cand.exists():
            return cand
    return _base_dir().joinpath(*parts)


# 运行目录（测试里可覆盖这个模块属性）
RUNS_DIR = _base_dir() / "runs"

_STATUS_TEXT = {
    "charging": "充电中",
    "discharging": "放电中（电池供电）",
    "ac": "已接通电源",
    "unknown": "状态未知",
    "nobattery": "未检测到电池",
}


# --------------------------------------------------------------------------
# 数据整形
# --------------------------------------------------------------------------
def _num(value, nd: int = 2) -> Optional[float]:
    """转成可 JSON 序列化的 float / None。"""
    if value is None:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if v != v:  # NaN
        return None
    return round(v, nd)


def _status_key(r) -> str:
    if r is None or not r.present:
        return "nobattery"
    if r.charging:
        return "charging"
    if r.discharging:
        return "discharging"
    if r.ac_online:
        return "ac"
    return "unknown"


def _battery_dict(r, st: Dict[str, Any]) -> Dict[str, Any]:
    if r is None or not r.present:
        return {
            "present": False, "percent": None, "status": "nobattery",
            "status_text": _STATUS_TEXT["nobattery"], "ac_online": (r.ac_online if r else None),
            "charging": None, "discharging": None, "power_w": None, "voltage_v": None,
            "current_a": None, "remaining_wh": None, "temp_c": None,
            "full_wh": None, "design_wh": None, "cycle_count": None,
            "health_pct": None, "eta_min": None, "simulated": False,
        }

    percent = _num(r.percent, 1)
    # power_w 已在 poller 里做过 30 秒窗口平滑（抗 Surface Rate 抖动），此处直接用
    power = _num(r.power_w, 2)
    full = _num(r.full_charge_wh if r.full_charge_wh is not None else st.get("full_charge_wh"), 2)
    design = _num(r.design_wh if r.design_wh is not None else st.get("design_wh"), 2)
    health = None
    if full and design and design > 0:
        health = round(full / design * 100.0, 1)
    eta = None
    if r.remaining_wh and power and power > 0.05:
        eta = round(r.remaining_wh / power * 60.0, 1)
    elif getattr(r, "estimated_time_min", None) is not None:
        # Surface 等设备 Rate 不可靠时，回退到系统预估剩余时间
        eta = round(float(r.estimated_time_min), 1)
    cycles = r.cycle_count if r.cycle_count is not None else st.get("cycle_count")
    key = _status_key(r)
    simulated = getattr(r, "source", "") == "virtual"
    status_text = _STATUS_TEXT.get(key, "未知")
    if simulated:
        status_text = {"discharging": "虚拟电池 · 放电中", "charging": "虚拟电池 · 充电中"}.get(
            key, "虚拟电池（模拟）")
    return {
        "present": True, "percent": percent, "status": key,
        "status_text": status_text,
        "ac_online": r.ac_online, "charging": r.charging, "discharging": r.discharging,
        "power_w": power, "voltage_v": _num(r.voltage_v, 3), "current_a": _num(r.current_a, 3),
        "remaining_wh": _num(r.remaining_wh, 2), "temp_c": _num(r.temp_c, 1),
        "full_wh": full, "design_wh": design, "cycle_count": cycles,
        "health_pct": health, "eta_min": eta, "simulated": simulated,
    }


def _slim_summary(s: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """把 analyze() 的结果压缩成前端需要的字段。"""
    if not s or not s.get("ok"):
        return {"ok": False, "notes": list((s or {}).get("notes") or ["分析失败"])}
    seg = s["segment"]
    pw = s.get("power") or {}
    est = s.get("estimates") or {}
    bt = s.get("battery") or {}
    reg = s.get("regression") or {}
    return {
        "ok": True,
        "duration_s": _num(seg.get("duration_s"), 1),
        "start_percent": _num(seg.get("start_percent"), 2),
        "end_percent": _num(seg.get("end_percent"), 2),
        "avg_w": _num(pw.get("avg_w"), 2),
        "max_w": _num(pw.get("max_w"), 2),
        "median_w": _num(pw.get("median_w"), 2),
        "recommended_min": _num(est.get("recommended_min"), 1),
        "method": est.get("recommended_method"),
        "ext100": _num(est.get("extrapolated_100_0_min"), 1),
        "ext95": _num(est.get("extrapolated_100_5_min"), 1),
        "wh_based": _num(est.get("wh_based_min"), 1),
        "health_pct": _num(bt.get("health_pct"), 1),
        "full_wh": _num(bt.get("full_wh"), 2),
        "design_wh": _num(bt.get("design_wh"), 2),
        "cycles": bt.get("cycle_count"),
        "r2": _num(reg.get("r2"), 3),
        "notes": list(s.get("notes") or []),
    }


def _seg_start(s: Dict[str, Any]) -> Optional[float]:
    seg = s.get("segment") or {}
    return seg.get("start_ts")


# --------------------------------------------------------------------------
# GUI API（供 Qt 界面直接调用）
# --------------------------------------------------------------------------
class GuiApi:
    def __init__(self) -> None:
        self._real_provider = create_provider()
        self.provider = self._real_provider
        self.use_virtual = False          # 跳过电池检测：使用虚拟电池
        self.lock = threading.RLock()
        self.window = None
        self.static: Dict[str, Any] = {}
        self.latest = None
        self._poller: Optional[threading.Thread] = None
        self.monitor: Dict[str, Any] = {"running": False, "t0": None, "points": []}
        # 功率平滑：Surface 等设备 Rate 抖动较大，用滚动窗口取中位数/均值，
        # 界面实时功率 / 预计续航用平滑值，避免跳变与偶发 0 值。
        self._pw_window: List[float] = []   # 最近 N 秒的放电功率采样（仅放电正值）
        self.test: Dict[str, Any] = {
            "status": "idle",          # idle | running | done
            "config": None,
            "elapsed": 0.0,
            "percent": None,
            "power_w": None,
            "start_percent": None,
            "log": [],
            "result": None,
            "sim": None,
            "real": None,
            "samples": 0,
            "stop_evt": None,
            "thread": None,
        }

    # ---- 生命周期 ----
    def attach(self, window) -> None:
        self.window = window

    def start_poller(self) -> None:
        if self._poller is not None:
            return
        t = threading.Thread(target=self._poll_loop, name="battlab-poller", daemon=True)
        t.start()
        self._poller = t

    def _refresh_static(self, prov) -> None:
        try:
            info = prov.static_info() or {}
        except Exception:
            return
        with self.lock:
            if prov is self.provider:
                self.static = info

    def _poll_loop(self) -> None:
        # 先读一次实时数据（快），让界面尽快有内容；静态信息（WMI 查询，较慢）随后再取
        try:
            r = self.provider.read()
            with self.lock:
                self.latest = r
        except Exception:
            pass
        self._refresh_static(self.provider)
        while True:
            prov = self.provider
            if isinstance(prov, VirtualBattery):
                with self.lock:
                    # 虚拟电池：只有测试进行中才放电（空闲时暂停，避免没开始就耗光）
                    prov.held = self.test["status"] != "running"
            try:
                r = prov.read()
            except Exception:
                r = None
            if r is not None:
                with self.lock:
                    if prov is self.provider:
                        # 功率平滑窗口：只吸收「放电正值」，充电/0/None 跳过，
                        # 避免把充电负值或偶发 0 混进放电均值。
                        if r.power_w is not None and r.power_w > 0:
                            self._pw_window.append(float(r.power_w))
                            # 约 30 秒窗口（poller 1 秒一次）
                            if len(self._pw_window) > 30:
                                self._pw_window.pop(0)
                        # 把平滑后的放电功率写回读数，下游（_battery_dict / 界面）直接取平滑值
                        if r.power_w is not None and r.power_w > 0 and len(self._pw_window) >= 2:
                            s = sorted(self._pw_window)
                            r.power_w = round((s[len(s) // 2] + sum(self._pw_window) / len(self._pw_window)) / 2.0, 2)
                        self.latest = r
                        # 滚动缓冲：最近约 7 分钟的读数（poller 1 秒一次 → 420 个点）。
                        # 时间戳统一相对 monitor 起点 t0 累加，不在这里做归零/重排：
                        # 实时曲线由 ChartWidget 按「最近 7 分钟滑动窗口」自行裁剪并平移 X 轴，
                        # 避免删头后时间戳仍从旧值起算导致曲线左侧整段空白。
                        if self.monitor["t0"] is None:
                            self.monitor["t0"] = r.ts
                        self.monitor["points"].append([
                            round(r.ts - self.monitor["t0"], 1),
                            _num(r.percent, 1),
                            _num(r.power_w, 2),
                        ])
                        if len(self.monitor["points"]) > 420:
                            del self.monitor["points"][:len(self.monitor["points"]) - 420]
            time.sleep(1.0)

    # ---- 实时状态 ----
    def live(self) -> Dict[str, Any]:
        with self.lock:
            r = self.latest
            st = self.static or {}
            battery = _battery_dict(r, st)
            monitor = {"running": bool(self.monitor["running"]), "points": list(self.monitor["points"])}
            test = self._test_public()
            static = {
                "design_wh": _num(st.get("design_wh"), 2),
                "full_charge_wh": _num(st.get("full_charge_wh"), 2),
                "cycle_count": st.get("cycle_count"),
                "manufacturer": st.get("manufacturer"),
                "model": st.get("model"),
                "chemistry_desc": st.get("chemistry_desc"),
            }
        return {
            "version": __version__,
            "battery": battery,
            "static": static,
            "monitor": monitor,
            "test": test,
            "virtual": bool(self.use_virtual),
            "ready": r is not None,
        }

    def _test_public(self) -> Dict[str, Any]:
        t = self.test
        cfg = t.get("config") or {}
        return {
            "status": t["status"],
            "elapsed": _num(t["elapsed"], 1),
            "percent": _num(t["percent"], 1),
            "power_w": _num(t["power_w"], 2),
            "start_percent": _num(t["start_percent"], 1),
            "samples": int(t.get("samples") or 0),
            "stop_at": cfg.get("stop_at"),
            "profile": cfg.get("profile"),
            "gfx": cfg.get("gfx"),
            "gfx_level": cfg.get("gfx_level"),
            "gfx_desc": cfg.get("gfx_desc"),
            "low_batt_stop": bool(cfg.get("low_batt_stop", True)),
            "keep_awake": bool(cfg.get("keep_awake", True)),
            "fix_brightness": bool(cfg.get("fix_brightness", True)),
            "brightness": cfg.get("brightness"),
            "sim": t.get("sim"),
            "real": t.get("real"),
            "log": list(t["log"][-30:]),
            "result": t.get("result"),
        }

    # ---- 跳过电池检测（虚拟电池） ----
    def set_virtual_battery(self, enabled: bool) -> Dict[str, Any]:
        """开启/关闭“跳过电池检测”。

        开启后用 VirtualBattery 代替真实数据源：没有电池的机器也能跑通测试
        并生成报告（数据为模拟值，按真实时间放电）。测试进行中不允许切换。
        """
        enabled = bool(enabled)
        with self.lock:
            if self.test["status"] == "running":
                return {"ok": False, "error": "测试进行中，无法切换虚拟电池模式。"}
            if enabled == self.use_virtual:
                return {"ok": True, "virtual": self.use_virtual}
            self.use_virtual = enabled
            vb = VirtualBattery() if enabled else None
            if vb is not None:
                vb.held = True              # 空闲态：先暂停放电
            self.provider = vb if enabled else self._real_provider
            self.latest = None
            self.static = {}
            self.monitor["points"] = []
            self.monitor["t0"] = None
            prov = self.provider
        try:
            r = prov.read()
            with self.lock:
                if self.provider is prov:
                    self.latest = r
            if enabled:
                with self.lock:
                    if self.provider is prov:
                        self.static = prov.static_info()
            else:
                threading.Thread(target=self._refresh_static, args=(prov,), daemon=True).start()
        except Exception as exc:
            return {"ok": False, "error": f"切换数据源失败：{exc}"}
        return {"ok": True, "virtual": self.use_virtual}

    # ---- 实时监控 ----
    def monitor_start(self) -> Dict[str, Any]:
        with self.lock:
            self.monitor["running"] = True
            if self.monitor["t0"] is None or not self.monitor["points"]:
                self.monitor["t0"] = None
                self.monitor["points"] = []
        return {"ok": True}

    def monitor_stop(self) -> Dict[str, Any]:
        with self.lock:
            self.monitor["running"] = False
        return {"ok": True}

    def monitor_clear(self) -> Dict[str, Any]:
        with self.lock:
            self.monitor["points"] = []
            self.monitor["t0"] = None
        return {"ok": True}

    # ---- 续航测试 ----
    @staticmethod
    def _normalize_config(config: Dict[str, Any]) -> Dict[str, Any]:
        def clamp(v, lo, hi, default):
            try:
                x = float(v)
            except (TypeError, ValueError):
                return default
            return max(lo, min(hi, x))

        profile = str(config.get("profile") or "office")
        interval = clamp(config.get("interval"), 1, 60, 5)
        stop_at = clamp(config.get("stop_at"), 1, 95, 5)
        raw_low = config.get("low_batt_stop", True)
        if isinstance(raw_low, str):
            low_stop = raw_low.strip().lower() not in ("0", "false", "no", "off", "")
        else:
            low_stop = bool(raw_low)
        # 测试期间阻止系统睡眠 / 黑屏（默认开启）
        raw_awake = config.get("keep_awake", True)
        if isinstance(raw_awake, str):
            keep_awake = raw_awake.strip().lower() not in ("0", "false", "no", "off", "")
        else:
            keep_awake = bool(raw_awake)
        # 测试期间固定屏幕亮度（默认开启，默认 80%）
        raw_fix_br = config.get("fix_brightness", True)
        if isinstance(raw_fix_br, str):
            fix_brightness = raw_fix_br.strip().lower() not in ("0", "false", "no", "off", "")
        else:
            fix_brightness = bool(raw_fix_br)
        brightness = int(round(clamp(config.get("brightness"), 0, 100, 80)))
        max_hours = clamp(config.get("max_hours"), 0.05, 48, 12)
        name = str(config.get("name") or "").strip()[:60]
        note = str(config.get("note") or "").strip()[:200]
        web_url = str(config.get("web_url") or "").strip() or DEFAULT_WEB_URL
        video_url = str(config.get("video_url") or "").strip() or DEFAULT_VIDEO_URL
        # 各模块独立运行时间（分钟），默认 办公 5 / 网页 5 / 视频 5 / 网络流量 1
        seg_minutes = config.get("seg_minutes") or {}
        minutes_map: Dict[str, float] = {}
        for key in REAL_SEGMENT_KEYS:
            default_min = float(DEFAULT_SEGMENT_MINUTES_MAP.get(key, DEFAULT_SEGMENT_MINUTES))
            minutes_map[key] = clamp(seg_minutes.get(key), 0.05, 240, default_min)
        if profile == SIM_PROFILE:
            # 仿真运行：场景轮换，图形负载随场景自动切换（忽略手动 gfx）
            rm = clamp(config.get("round_minutes"), 0.02, 240, DEFAULT_ROUND_MINUTES)
            brief = scenario_brief(rm)
            return {
                "profile": SIM_PROFILE,
                "profile_label": SIM_LABEL,
                "mode": "sim",
                "low_batt_stop": low_stop,
                "keep_awake": keep_awake,
                "fix_brightness": fix_brightness,
                "brightness": brightness,
                "round_minutes": rm,
                "sim_brief": brief,
                "gfx": "auto",
                "gfx_level": "scenario",
                "gfx_desc": f"随场景切换（{brief}）",
                "interval": interval,
                "stop_at": stop_at,
                "max_hours": max_hours,
                "name": name,
                "note": note,
            }
        if profile in REAL_PROFILES:
            rp = REAL_PROFILES[profile]
            if profile == REAL_PROFILE:
                brief = real_scenario_brief(DEFAULT_ROUND_MINUTES, minutes_map)
                return {
                    "profile": profile,
                    "profile_label": rp["label"],
                    "mode": "real",
                    "low_batt_stop": low_stop,
                    "keep_awake": keep_awake,
                    "fix_brightness": fix_brightness,
                    "brightness": brightness,
                    "round_minutes": DEFAULT_ROUND_MINUTES,
                    "seg_minutes": dict(minutes_map),
                    "sim_brief": brief,
                    "real_kind": None,
                    "web_url": web_url,
                    "video_url": video_url,
                    "gfx": "real",
                    "gfx_level": "real",
                    "gfx_desc": f"随场景切换（{brief}）",
                    "interval": interval,
                    "stop_at": stop_at,
                    "max_hours": max_hours,
                    "name": name,
                    "note": note,
                }
            kind = REAL_SINGLE_PROFILES[profile]
            return {
                "profile": profile,
                "profile_label": rp["label"],
                "mode": "real",
                "low_batt_stop": low_stop,
                "keep_awake": keep_awake,
                "fix_brightness": fix_brightness,
                "brightness": brightness,
                "real_kind": kind,
                "web_url": web_url,
                "video_url": video_url,
                "gfx": "real",
                "gfx_level": "real",
                "gfx_desc": REAL_INFO[kind]["desc"],
                "interval": interval,
                "stop_at": stop_at,
                "max_hours": max_hours,
                "name": name,
                "note": note,
            }
        if profile not in PROFILES:
            profile = "office"
        gfx = str(config.get("gfx") or "auto")
        if gfx not in ("auto", *GFX_LEVELS.keys()):
            gfx = "auto"
        gfx_level = resolve_level(gfx, profile)
        if not (0 < interval <= 60):
            interval = 5.0
        return {
            "profile": profile,
            "profile_label": PROFILES[profile]["label"],
            "mode": "synthetic",
            "low_batt_stop": low_stop,
            "keep_awake": keep_awake,
            "fix_brightness": fix_brightness,
            "brightness": brightness,
            "gfx": gfx,                       # auto / off / light / medium / heavy
            "gfx_level": gfx_level,           # 解析后的实际档位
            "gfx_desc": gfx_desc(gfx_level),
            "interval": interval,
            "stop_at": stop_at,
            "max_hours": max_hours,
            "name": name,
            "note": note,
        }

    def test_start(self, config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        config = config or {}
        with self.lock:
            if self.test["status"] == "running":
                return {"ok": False, "error": "已有测试正在进行，请先停止当前测试。"}
        try:
            r = self.provider.read()
        except Exception as exc:
            return {"ok": False, "error": f"读取电池失败：{exc}"}
        if not r.present:
            return {"ok": False, "error": "未检测到电池，无法进行续航测试。可勾选「跳过电池检测（虚拟电池）」后再试。"}
        if r.ac_online is True:
            return {"ok": False, "error": "检测到已接通电源。请先拔掉电源适配器，再用电池供电开始测试。"}
        pct = r.percent
        if pct is not None and pct <= 3:
            return {"ok": False, "error": f"当前电量仅 {pct:.0f}%，请先充电后再测试。"}

        cfg = self._normalize_config(config)
        evt = threading.Event()
        with self.lock:
            if isinstance(self.provider, VirtualBattery):
                self.provider.held = False   # 虚拟电池：测试期间开始放电
            self.test.update({
                "status": "running", "config": cfg, "elapsed": 0.0,
                "percent": r.percent, "power_w": r.power_w,
                "start_percent": r.percent, "log": [], "result": None,
                "sim": None, "real": None,
                "samples": 0, "stop_evt": evt,
            })
            th = threading.Thread(target=self._run_test, args=(cfg, evt), name="battlab-test", daemon=True)
            self.test["thread"] = th
        th.start()
        return {"ok": True}

    def test_stop(self) -> Dict[str, Any]:
        with self.lock:
            evt = self.test.get("stop_evt")
        if evt is not None:
            evt.set()
        return {"ok": True}

    def test_reset(self) -> Dict[str, Any]:
        """「再测一次」：把上一次的完成状态清回空闲；虚拟电池同时重新充满。"""
        with self.lock:
            if self.test["status"] == "running":
                return {"ok": False, "error": "测试进行中，无法重置"}
            self.test.update({
                "status": "idle", "config": None, "elapsed": 0.0, "percent": None,
                "power_w": None, "start_percent": None, "log": [], "result": None,
                "sim": None, "real": None, "samples": 0, "stop_evt": None,
            })
            refill = self.use_virtual
        if refill:
            prov = VirtualBattery()
            prov.held = True            # 复位后空闲态：充满并暂停放电
            try:
                r = prov.read()
                static = prov.static_info()
            except Exception:
                r, static = None, {}
            with self.lock:
                self.provider = prov
                self.latest = r
                self.static = static
                self.monitor["points"] = []
                self.monitor["t0"] = None
        return {"ok": True}

    def _log(self, msg: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        with self.lock:
            self.test["log"].append(f"{stamp}  {msg}")
            if len(self.test["log"]) > 80:
                del self.test["log"][:-80]

    @staticmethod
    def _new_run_id(profile: str) -> str:
        base = f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{profile}"
        rid, k = base, 1
        while (RUNS_DIR / rid).exists():
            rid = f"{base}-{k}"
            k += 1
        return rid

    def _build_meta(self, cfg: Dict[str, Any], started: float, virtual: bool = False) -> Dict[str, Any]:
        st = self.static or {}
        if cfg["profile"] == SIM_PROFILE:
            default_name = "混合日常场景仿真续航测试"
        elif cfg["profile"] == REAL_PROFILE:
            default_name = "混合日常场景真实负载续航测试"
        elif cfg.get("mode") == "real":
            default_name = f"{cfg['profile_label']}续航测试"
        else:
            default_name = f"{cfg['profile_label']}负载续航测试"
        if virtual:
            default_name += "（虚拟电池）"
        meta = {
            "name": cfg["name"] or default_name,
            "profile": cfg["profile"],
            "profile_label": cfg["profile_label"],
            "mode": cfg.get("mode") or "synthetic",
            "note": cfg["note"],
            "low_batt_stop": bool(cfg.get("low_batt_stop", True)),
            "keep_awake": bool(cfg.get("keep_awake", True)),
            "fix_brightness": bool(cfg.get("fix_brightness", True)),
            "interval": cfg["interval"],
            "started_at": started,
            "started_text": datetime.fromtimestamp(started).strftime("%Y-%m-%d %H:%M:%S"),
            "stop_at": cfg["stop_at"],
            "max_hours": cfg["max_hours"],
            "brightness": (int(cfg["brightness"]) if cfg.get("fix_brightness", True)
                           and cfg.get("brightness") is not None else None),
            "version": __version__,
            "host": host_summary(),
            "manufacturer": st.get("manufacturer"),
            "model": st.get("model"),
            "chemistry_desc": st.get("chemistry_desc"),
            "design_wh": st.get("design_wh"),
            "full_charge_wh": st.get("full_charge_wh"),
            "static": st,
            "source": "gui-virtual" if virtual else "gui",
            "simulated": bool(virtual),
        }
        meta.update(self._gfx_meta(cfg))
        if cfg["profile"] == SIM_PROFILE:
            meta["sim"] = {
                "round_minutes": cfg["round_minutes"],
                "brief": cfg["sim_brief"],
                "schedule": [
                    {"key": s["key"], "label": s["label"], "minutes": s["minutes"],
                     "gfx": s["gfx"], "seconds": s["seconds"]}
                    for s in sim_segments(cfg["round_minutes"])
                ],
                "rounds": 0,
            }
        elif cfg["profile"] == REAL_PROFILE:
            meta["sim"] = {
                "mode": "real",
                "round_minutes": cfg["round_minutes"],
                "brief": cfg["sim_brief"],
                "seg_minutes": dict(cfg.get("seg_minutes") or {}),
                "schedule": [
                    {"key": s["key"], "label": s["label"], "minutes": s["minutes"],
                     "real": s["real"], "real_label": REAL_INFO.get(str(s["real"]), {}).get("label", ""),
                     "seconds": s["seconds"]}
                    for s in real_segments(cfg["round_minutes"], cfg.get("seg_minutes"))
                ],
                "rounds": 0,
            }
        elif cfg.get("mode") == "real" and cfg.get("real_kind"):
            kind = str(cfg["real_kind"])
            meta["real"] = {"kind": kind, "label": REAL_INFO.get(kind, {}).get("label", kind),
                            "desc": REAL_INFO.get(kind, {}).get("desc", "")}
        return meta

    @staticmethod
    def _gfx_meta(cfg: Dict[str, Any]) -> Dict[str, Any]:
        if cfg.get("profile") == SIM_PROFILE:
            return {"gfx": "scenario", "gfx_desc": cfg.get("gfx_desc") or "随场景切换"}
        if cfg.get("mode") == "real":
            return {"gfx": "real", "gfx_desc": cfg.get("gfx_desc") or "真实应用负载"}
        level = cfg.get("gfx_level") or "off"
        return {"gfx": level, "gfx_desc": gfx_desc(level)}

    def _run_test(self, cfg: Dict[str, Any], evt: threading.Event) -> None:
        started = time.time()
        # 独立计时线程：从点击「开始测试」起就持续刷新界面运行时间，
        # 不受真实负载启动阶段（浏览器/Office 初始化需 18~25 秒）阻塞影响。
        elapsed_stop = threading.Event()

        def _elapsed_clock() -> None:
            while not elapsed_stop.is_set():
                with self.lock:
                    if self.test["status"] == "running":
                        self.test["elapsed"] = time.time() - started
                elapsed_stop.wait(0.5)

        threading.Thread(target=_elapsed_clock, name="battlab-elapsed", daemon=True).start()

        run_id: Optional[str] = None
        rec: Optional[Recorder] = None
        prov = self.provider
        virtual = getattr(prov, "source", "") == "virtual"
        sim = cfg["profile"] == SIM_PROFILE
        real_mixed = cfg["profile"] == REAL_PROFILE
        real_single = cfg.get("mode") == "real" and not real_mixed
        real_clock = cfg.get("mode") == "real"      # 真实负载按真实墙钟计时
        tracked = sim or real_mixed
        if sim:
            load: Any = ScenarioLoad(cfg["round_minutes"])
        elif real_mixed:
            load = RealScenarioLoad(
                cfg["round_minutes"],
                web_url=cfg.get("web_url"),
                video_url=cfg.get("video_url"),
                minutes_map=cfg.get("seg_minutes"),
            )
        elif real_single:
            load = make_real_load(
                str(cfg.get("real_kind")),
                web_url=cfg.get("web_url"),
                video_url=cfg.get("video_url"),
            )
        else:
            load = LoadGenerator(cfg["profile"], gfx=cfg.get("gfx_level"))
        tracker = ScenarioTracker() if tracked else None
        status, reason = "completed", ""
        last_r = None
        t0_read: Optional[float] = None
        last_ts_clock: Optional[float] = None
        last_real_detail: Optional[str] = None
        last_real_active: bool = False
        try:
            run_id = self._new_run_id(cfg["profile"])
            run_dir = RUNS_DIR / run_id
            rec = Recorder(run_dir, prov, cfg["interval"]).open()
            meta = self._build_meta(cfg, started, virtual)
            write_meta(run_dir, meta)
            if tracked and tracker is not None:
                tracker.csv_path = run_dir / "rounds.csv"
                if sim:
                    self._log(f"仿真运行模式：{scenario_brief(cfg['round_minutes'])}")
                    self._log("按轮次自动切换场景（CPU + 图形负载），每段结束写入 rounds.csv")
                else:
                    self._log(f"真实应用混合场景：{real_scenario_brief(cfg['round_minutes'], cfg.get('seg_minutes'))}")
                    self._log("按轮次切换真实负载（Office / 浏览器 / 视频 / 网络流量），不可用项自动降级为合成负载")
            if virtual:
                self._log(
                    "已跳过电池检测：使用虚拟电池（模拟数据，按真实时间放电），"
                    "结果不代表真实电池"
                )
            low_stop = bool(cfg.get("low_batt_stop", True))
            stop_desc = (f"电量 ≤ {cfg['stop_at']:g}% 停止" if low_stop
                         else "不启用低电量自动停止（持续到手动停止 / 电量耗尽 / 最长时长）")
            self._log(
                f"开始测试：{cfg['profile_label']}{'' if tracked else '负载'}，采样间隔 {cfg['interval']:g} 秒，"
                f"{stop_desc}"
            )
            if not low_stop:
                self._log("低电量自动停止已关闭：测试不会在停止电量阈值处结束，直到电量耗尽（0%）、手动停止或达到最长时长")
            keep_awake = bool(cfg.get("keep_awake", True))
            if keep_awake:
                self._log("测试期间阻止系统睡眠和黑屏（可在左侧取消勾选「测试中阻止睡眠和黑屏」）")
            else:
                self._log("已关闭「阻止睡眠和黑屏」：测试期间系统可能按电源计划自动睡眠 / 熄屏")
            fix_brightness = bool(cfg.get("fix_brightness", True))
            brightness = int(cfg.get("brightness") if cfg.get("brightness") is not None else 80)
            if fix_brightness:
                self._log(f"测试期间固定屏幕亮度为 {brightness}%（结束时恢复原亮度，可在左侧取消勾选「测试中固定屏幕亮度」）")
            else:
                self._log("已关闭「固定屏幕亮度」：测试期间不调整屏幕亮度")

            with KeepAwake(enabled=keep_awake, prevent_display=True), \
                    BrightnessLock(level=brightness, enabled=fix_brightness) as bright:
                if fix_brightness:
                    if bright.ok:
                        extra = f"（原亮度 {bright.original}%，测试结束后恢复）" if bright.original is not None else ""
                        self._log(f"屏幕亮度已固定为 {brightness}%{extra}")
                    else:
                        self._log(f"! 屏幕亮度固定失败：{bright.message}（显示器不支持亮度控制，测试继续）")
                load.start()
                if tracked:
                    meta["gfx_active"] = bool(load.gfx_active)
                    if load.gfx_renderer:
                        meta["gfx_renderer"] = load.gfx_renderer
                elif real_single:
                    meta["real_active"] = bool(getattr(load, "active", False))
                else:
                    meta["gfx_active"] = bool(load.gfx_active)
                    if load.gfx is not None and load.gfx.renderer:
                        meta["gfx_renderer"] = load.gfx.renderer
                write_meta(run_dir, meta)
                if sim:
                    seg = load.current
                    self._log(segment_line(seg, load.round, load.index + 1, len(load.segments)))
                    if load.error:
                        self._log(f"图形负载不可用（{load.error}），已降级为仅 CPU 负载")
                elif real_mixed:
                    seg = load.current
                    self._log(real_segment_line(seg, load.round, load.index + 1, len(load.segments)))
                    if load.fallback_reason:
                        self._log(f"! {load.fallback_reason}")
                    else:
                        self._log(f"真实负载：{load.detail}")
                elif real_single:
                    if load.error:
                        raise RuntimeError(f"真实负载不可用：{load.error}")
                    self._log(f"真实负载：{load.detail}")
                elif load.gfx_level == "off":
                    self._log("图形负载：关闭（仅 CPU 负载）")
                elif load.gfx_active:
                    self._log(f"图形负载：{gfx_desc(load.gfx_level)}")
                else:
                    err = getattr(load.gfx, "error", None) if load.gfx is not None else None
                    self._log(f"图形负载不可用（{err or '未知原因'}），已跳过")
                try:
                    next_t = time.time() + cfg["interval"]
                    last_log_pct: Optional[float] = None
                    seg = load.current if tracked else None
                    seg_t0: Optional[float] = None
                    while not evt.is_set():
                        r = rec.sample()
                        last_r = r
                        sample_ts = time.time() if real_clock else r.ts
                        last_ts_clock = sample_ts
                        if t0_read is None:
                            t0_read = sample_ts
                            if tracked and tracker is not None and seg is not None:
                                seg_t0 = sample_ts
                                tracker.begin(load.round, load.index + 1, len(load.segments), seg, sample_ts, 0.0)
                        elapsed = sample_ts - t0_read
                        pct = r.percent
                        if real_single or real_mixed:
                            last_real_detail = getattr(load, "detail", "")
                            last_real_active = bool(getattr(load, "active", False))
                        with self.lock:
                            # elapsed 由独立计时线程持续刷新（见 _run_test 开头）
                            self.test["percent"] = pct
                            self.test["power_w"] = r.power_w
                            self.test["samples"] += 1
                            if self.test["start_percent"] is None and pct is not None:
                                self.test["start_percent"] = pct
                            if real_single:
                                kind = str(cfg.get("real_kind"))
                                self.test["real"] = {
                                    "kind": kind,
                                    "label": REAL_INFO.get(kind, {}).get("label", kind),
                                    "detail": last_real_detail or "",
                                    "active": last_real_active,
                                }

                        # ---- 仿真 / 真实混合：段计时 / 场景轮换 ----
                        if tracked and tracker is not None and seg is not None and seg_t0 is not None:
                            tracker.sample(r)
                            seg_elapsed = max(0.0, sample_ts - seg_t0)
                            if seg_elapsed >= float(seg["seconds"]):
                                tracker.end_segment(sample_ts)
                                seg = load.next_segment()
                                seg_t0 = sample_ts
                                tracker.begin(load.round, load.index + 1, len(load.segments), seg, sample_ts, elapsed)
                                seg_elapsed = 0.0
                                if sim:
                                    self._log(segment_line(seg, load.round, load.index + 1, len(load.segments)))
                                else:
                                    self._log(real_segment_line(seg, load.round, load.index + 1, len(load.segments)))
                                    if load.fallback_reason:
                                        self._log(f"! {load.fallback_reason}")
                                    else:
                                        self._log(f"真实负载：{load.detail}")
                            with self.lock:
                                entry: Dict[str, Any] = {
                                    "round": load.round,
                                    "index": load.index + 1,
                                    "count": len(load.segments),
                                    "key": seg["key"],
                                    "label": seg["label"],
                                    "elapsed": round(seg_elapsed, 1),
                                    "total": float(seg["seconds"]),
                                }
                                if real_mixed:
                                    entry["detail"] = getattr(load, "detail", "")
                                    entry["mode"] = getattr(load, "segment_mode", "")
                                self.test["sim"] = entry

                        if pct is not None and (last_log_pct is None or last_log_pct - pct >= 10.0):
                            last_log_pct = pct
                            self._log(
                                f"电量 {pct:.0f}% · 已用 {fmt_duration(elapsed)} · "
                                f"放电 {abs(r.power_w or 0):.1f} W"
                            )

                        if r.ac_online is True and elapsed > 3:
                            status, reason = "aborted", "检测到电源接入，测试中断"
                            break
                        if low_stop and pct is not None and pct <= cfg["stop_at"]:
                            status, reason = "completed", f"电量已降至 {pct:.1f}%（≤ {cfg['stop_at']:g}%）"
                            break
                        if not low_stop and pct is not None and pct <= 0.05:
                            status, reason = "completed", "电量已耗尽（0%）"
                            break
                        if elapsed >= cfg["max_hours"] * 3600:
                            status, reason = "timeout", f"达到最长测试时长 {cfg['max_hours']:g} 小时"
                            break

                        wait = next_t - time.time()
                        next_t += cfg["interval"]
                        if wait > 0 and evt.wait(wait):
                            status, reason = "interrupted", "已手动停止"
                            break
                        if evt.is_set():
                            status, reason = "interrupted", "已手动停止"
                            break
                finally:
                    load.stop()

            rec.close()
            self._log(f"采样结束：{reason or status}")

            scen_stats = None
            if tracked and tracker is not None:
                tracker.end_segment(last_ts_clock if last_ts_clock is not None else time.time())
                meta["sim"]["rounds"] = load.round
                meta["sim"]["segments"] = len(tracker.records)
                scen_stats = tracker.stats()
            if real_single:
                if isinstance(meta.get("real"), dict):
                    meta["real"]["detail"] = last_real_detail or getattr(load, "detail", "")
                meta["real_active"] = bool(last_real_active)

            readings = read_csv(rec.csv_path)
            summary = analyze(readings, meta)
            summary["status"] = status
            summary["stop_reason"] = reason
            if scen_stats:
                summary["scenarios"] = scen_stats
            meta.update(status=status, stop_reason=reason, ended_at=time.time())
            write_meta(run_dir, meta)
            save_summary(run_dir, summary)
            report_path = run_dir / "report.html"
            report_path.write_text(render_report(summary, meta, readings), encoding="utf-8")

            with self.lock:
                self.test["result"] = {
                    "run_id": run_id,
                    "report": str(report_path),
                    "stop_status": status,
                    "stop_reason": reason,
                    "simulated": bool(virtual),
                    "summary": _slim_summary(summary),
                }
                self.test["status"] = "done"
                # 统一口径：运行时间从点击「开始测试」起算（含真实负载启动耗时），
                # 与界面计时线程一致；无读数时才回退到读数时间差。
                if readings:
                    self.test["elapsed"] = max(0.0, time.time() - started)
                else:
                    self.test["elapsed"] = 0.0
                if isinstance(prov, VirtualBattery):
                    prov.held = True         # 测试结束：虚拟电池暂停放电
            self._log("测试完成，报告已生成")
        except Exception as exc:  # pragma: no cover - 兜底
            self._log(f"测试失败：{exc}")
            with self.lock:
                self.test["status"] = "done"
                if isinstance(prov, VirtualBattery):
                    prov.held = True
                self.test["result"] = {
                    "run_id": run_id, "report": None, "stop_status": "error",
                    "stop_reason": str(exc), "summary": {"ok": False, "notes": [str(exc)]},
                }
        finally:
            elapsed_stop.set()
            try:
                load.stop()
            except Exception:
                pass
            if rec is not None:
                try:
                    rec.close()
                except Exception:
                    pass

    # ---- 报告 ----
    @staticmethod
    def _safe_run_id(run_id: Any) -> Optional[str]:
        rid = str(run_id or "")
        if not rid or "/" in rid or "\\" in rid or ".." in rid:
            return None
        return rid

    def _run_dir(self, run_id: Any) -> Optional[Path]:
        rid = self._safe_run_id(run_id)
        return (RUNS_DIR / rid) if rid else None

    @staticmethod
    def _open_path(path: Path) -> Dict[str, Any]:
        try:
            if os.name == "nt":
                os.startfile(str(path))  # type: ignore[attr-defined]
            else:
                import subprocess
                opener = "open" if sys.platform == "darwin" else "xdg-open"
                subprocess.Popen([opener, str(path)])
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def list_reports(self) -> list:
        items = []
        try:
            if not RUNS_DIR.exists():
                return items
            for d in RUNS_DIR.iterdir():
                if not d.is_dir():
                    continue
                sp = d / "summary.json"
                if not sp.exists():
                    continue
                try:
                    s = json.loads(sp.read_text(encoding="utf-8"))
                    m = json.loads((d / "meta.json").read_text(encoding="utf-8")) if (d / "meta.json").exists() else {}
                except (OSError, ValueError):
                    continue
                slim = _slim_summary(s)
                items.append({
                    "run_id": d.name,
                    "name": m.get("name") or d.name,
                    "profile": m.get("profile") or "",
                    "profile_label": m.get("profile_label") or m.get("profile") or "—",
                    "started_at": m.get("started_at") or _seg_start(s),
                    "duration_s": slim.get("duration_s"),
                    "estimate_min": slim.get("recommended_min"),
                    "avg_w": slim.get("avg_w"),
                    "health_pct": slim.get("health_pct"),
                    "ok": bool(slim.get("ok")),
                    "has_report": (d / "report.html").exists(),
                    "demo": bool(m.get("demo")),
                    "simulated": bool(m.get("simulated")),
                })
        except OSError:
            pass
        items.sort(key=lambda x: (x.get("started_at") or 0), reverse=True)
        return items

    def report_detail(self, run_id: str) -> Dict[str, Any]:
        rd = self._run_dir(run_id)
        if rd is None:
            return {"ok": False, "error": "无效的报告 ID"}
        sp = rd / "summary.json"
        if not sp.exists():
            return {"ok": False, "error": "找不到该报告的摘要数据"}
        try:
            summary = json.loads(sp.read_text(encoding="utf-8"))
            meta = json.loads((rd / "meta.json").read_text(encoding="utf-8")) if (rd / "meta.json").exists() else {}
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": f"读取报告失败：{exc}"}
        return {
            "ok": True,
            "run_id": rd.name,
            "name": meta.get("name") or rd.name,
            "meta": {
                "profile_label": meta.get("profile_label") or meta.get("profile"),
                "interval": meta.get("interval"),
                "started_at": meta.get("started_at"),
                "note": meta.get("note") or "",
                "host": meta.get("host") or {},
                "stop_reason": meta.get("stop_reason") or summary.get("stop_reason") or "",
                "demo": bool(meta.get("demo")),
                "simulated": bool(meta.get("simulated")),
            },
            "summary": _slim_summary(summary),
            "has_report": (rd / "report.html").exists(),
        }

    def open_report(self, run_id: str) -> Dict[str, Any]:
        rd = self._run_dir(run_id)
        if rd is None:
            return {"ok": False, "error": "无效的报告 ID"}
        p = rd / "report.html"
        if not p.exists():
            return {"ok": False, "error": "报告文件不存在"}
        return self._open_path(p)

    def open_folder(self, run_id: str) -> Dict[str, Any]:
        rd = self._run_dir(run_id)
        if rd is None or not rd.exists():
            return {"ok": False, "error": "目录不存在"}
        return self._open_path(rd)

    def make_demo(self) -> Dict[str, Any]:
        try:
            readings, meta = make_demo_readings()
            run_dir = RUNS_DIR / "demo-latest"
            write_csv(run_dir / "data.csv", readings, start_ts=readings[0].ts)
            meta.update({
                "version": __version__,
                "started_at": readings[0].ts,
                "started_text": datetime.fromtimestamp(readings[0].ts).strftime("%Y-%m-%d %H:%M:%S"),
                "host": host_summary(),
                "source": "demo",
            })
            write_meta(run_dir, meta)
            summary = analyze(readings, meta)
            save_summary(run_dir, summary)
            (run_dir / "report.html").write_text(render_report(summary, meta, readings), encoding="utf-8")
            return {"ok": True, "run_id": "demo-latest"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def app_info(self) -> Dict[str, Any]:
        return {
            "version": __version__,
            "title": APP_TITLE,
            "runs_dir": str(RUNS_DIR),
            "provider": type(self.provider).__name__,
            "virtual": bool(self.use_virtual),
        }
