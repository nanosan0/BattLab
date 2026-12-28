"""BattLab 命令行入口。

子命令：
  info      查看电池健康度 / 容量 / 实时状态快照
  monitor   实时监控（终端一行刷新，可存 CSV）
  test      续航测试（自动采样 + 负载 + 停止条件 + 报告）
  report    从已有 CSV / 运行目录重新生成报告
  demo      用模拟数据跑完整流程，预览报告
  doctor    环境自检
"""
from __future__ import annotations

import argparse
import csv
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import __version__
from .analyzer import analyze
from .demo import make_demo_readings
from .gfx import gfx_desc
from .real import (
    REAL_INFO, REAL_LABEL, REAL_PROFILE, REAL_PROFILES, REAL_SINGLE_PROFILES, make_real_load,
)
from .scenario import (
    DEFAULT_ROUND_MINUTES, DEFAULT_SEGMENT_MINUTES_MAP, SIM_LABEL, SIM_PROFILE,
    RealScenarioLoad, ScenarioLoad, ScenarioTracker,
    real_scenario_brief, real_segment_line, scenario_brief, segment_line,
)
from .monitor import (
    BrightnessLock, KeepAwake, Recorder, host_summary, load_meta, save_summary,
    set_brightness, write_meta,
)
from .providers import BatteryProvider, VirtualBattery, create_provider
from .readings import CSV_FIELDS, Reading, read_csv, write_csv
from .report import render_report
from .stress import PROFILES, LoadGenerator
from .util import fmt_duration, fmt_hm, num

LINE = "─" * 58


def _cmd_hint() -> str:
    """当前运行方式下的命令前缀：打包后的 exe 用 battlab.exe，源码运行用 python main.py。"""
    return "battlab.exe" if getattr(sys, "frozen", False) else "python main.py"


# --------------------------------------------------------------------------
# 通用辅助
# --------------------------------------------------------------------------
def _disp_width(text: str) -> int:
    return sum(2 if ord(ch) > 0x2E80 else 1 for ch in text)


def _pad(text: str, width: int = 120) -> str:
    return text + " " * max(0, width - _disp_width(text))


def _open_file(path) -> None:
    try:
        if sys.platform == "win32":
            os.startfile(str(path))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])
    except Exception as exc:  # pragma: no cover
        print(f"（无法自动打开浏览器：{exc}，请手动打开报告文件）")


class _EtaEstimator:
    """估算“从现在到放空”的剩余时间（分钟）。"""

    def __init__(self) -> None:
        self.t0: Optional[float] = None
        self.p0: Optional[float] = None

    def update(self, r: Reading) -> Optional[float]:
        if r.remaining_wh and r.power_w and r.power_w > 0.05:
            return r.remaining_wh / r.power_w * 60.0
        if r.percent is None:
            return None
        now = time.time()
        if self.t0 is None:
            self.t0, self.p0 = now, r.percent
            return None
        dt = now - self.t0
        if self.p0 is not None and dt > 60 and (self.p0 - r.percent) > 0.3:
            rate = (self.p0 - r.percent) / dt  # 百分点/秒
            return r.percent / rate / 60.0
        return None


def _status_text(r: Reading) -> str:
    if r.charging:
        return "充电中"
    if r.discharging:
        return "放电中"
    if r.ac_online:
        return "外接电源"
    return "未知"


def _live_line(r: Reading, eta_min: Optional[float] = None) -> str:
    pct = f"{r.percent:5.1f}%" if r.percent is not None else "  --  "
    parts = [f"{time.strftime('%H:%M:%S')}  电量 {pct}", _status_text(r)]
    if r.power_w is not None:
        arrow = "充" if r.power_w < 0 else "放"
        parts.append(f"{arrow} {abs(r.power_w):5.2f} W")
    if r.voltage_v is not None:
        parts.append(f"{r.voltage_v:5.2f} V")
    if r.temp_c is not None:
        parts.append(f"{r.temp_c:4.1f} °C")
    if eta_min is not None:
        parts.append(f"剩余约 {fmt_hm(eta_min)}")
    return " | ".join(parts)


def _print_summary(summary: Dict[str, Any], report_path=None) -> None:
    print()
    print("=" * 58)
    if summary.get("ok"):
        seg = summary["segment"]
        est = summary["estimates"]
        reg = summary.get("regression") or {}
        pw = summary.get("power") or {}
        bt = summary.get("battery") or {}
        print(f"  实测区间      {seg['start_percent']:.1f}% → {seg['end_percent']:.1f}%"
              f"    用时 {fmt_duration(seg['duration_s'])}")
        print(f"  平均放电功率  {num(pw.get('avg_w'), 1, 'W')}    "
              f"峰值 {num(pw.get('max_w'), 1, 'W')}    中位 {num(pw.get('median_w'), 1, 'W')}")
        print(f"  预计续航      {fmt_hm(est.get('recommended_min'))}   [{est.get('recommended_method')}]")
        print(f"    · 100%→5%   {fmt_hm(est.get('extrapolated_100_5_min'))}   (PCMark 口径)")
        print(f"    · Wh 口径   {fmt_hm(est.get('wh_based_min'))}")
        if reg.get("r2") is not None:
            print(f"    · 线性拟合  R² = {reg['r2']:.3f}，每 1% 电量约 {num(reg.get('minutes_per_percent'), 2, '分钟')}")
        if bt.get("health_pct") is not None:
            print(f"  电池健康度    {bt['health_pct']:.1f}%   "
                  f"（满充 {num(bt.get('full_wh'), 1, 'Wh')} / 设计 {num(bt.get('design_wh'), 1, 'Wh')}）")
        if bt.get("cycle_count") is not None:
            print(f"  循环次数      {bt['cycle_count']}")
        for note in summary.get("notes", []):
            print(f"  ! {note}")
        scen = summary.get("scenarios") or []
        if scen:
            print("  仿真场景统计（按场景累计）")
            for sc in scen:
                print(f"    · {str(sc.get('label') or sc.get('key') or '—'):<8}"
                      f" {int(sc.get('segments') or 0)} 段 ·"
                      f" {num((sc.get('total_s') or 0.0) / 60.0, 1, ' 分钟')} ·"
                      f" 平均 {num(sc.get('avg_power_w'), 1, 'W')} ·"
                      f" 耗电 {num(sc.get('drop_percent'), 1, '%')}")
    else:
        print(f"  无法分析：{summary.get('reason')}")
        for note in summary.get("notes", []):
            print(f"  {note}")
    if report_path:
        print(f"  报告文件      {report_path}")
    print("=" * 58)


# --------------------------------------------------------------------------
# info
# --------------------------------------------------------------------------
def cmd_info(args: argparse.Namespace) -> int:
    provider = create_provider()
    st = provider.static_info()
    r = provider.read()

    print(f"BattLab {__version__} · 电池信息")
    print(LINE)
    if not r.present:
        print("  未检测到电池。")
        if r.ac_online is not None:
            print(f"  当前供电：{'外接电源' if r.ac_online else '未知'}")
        print("  该设备可能是台式机 / 虚拟机，或电池未被系统识别。")
        print(f"  可以用 `{_cmd_hint()} demo` 预览报告效果。")
        return 2

    rows = [
        ("厂商 / 型号", " / ".join(x for x in [st.get("manufacturer"), st.get("model")] if x) or "未知"),
        ("化学类型", st.get("chemistry_desc") or "未知"),
        ("设计容量", num(st.get("design_wh"), 2, "Wh")),
        ("满充容量", num(r.full_charge_wh if r.full_charge_wh is not None else st.get("full_charge_wh"), 2, "Wh")),
    ]
    health = None
    full = r.full_charge_wh if r.full_charge_wh is not None else st.get("full_charge_wh")
    if full and st.get("design_wh"):
        health = full / st["design_wh"] * 100.0
    rows.append(("电池健康度", (f"{health:.1f} %" if health is not None else "—")))
    cycles = r.cycle_count if r.cycle_count is not None else st.get("cycle_count")
    rows.append(("循环次数", str(cycles) if cycles is not None else "—"))

    for k, v in rows:
        print(f"  {k}    {v}")
    print(LINE)
    rows2 = [
        ("当前状态", _status_text(r)),
        ("当前电量", (f"{r.percent:.1f} %" if r.percent is not None else "—")),
        ("放电功率", (f"{r.power_w:.2f} W" if r.power_w is not None else "—")),
        ("端电压", (f"{r.voltage_v:.3f} V" if r.voltage_v is not None else "—")),
        ("电流", (f"{r.current_a:.3f} A" if r.current_a is not None else "—")),
        ("电池温度", (f"{r.temp_c:.1f} °C" if r.temp_c is not None else "—")),
        ("剩余容量", num(r.remaining_wh, 2, "Wh")),
    ]
    for k, v in rows2:
        print(f"  {k}    {v}")
    print(LINE)
    if health is not None:
        if health >= 90:
            verdict = "电池状态良好。"
        elif health >= 80:
            verdict = "电池有一定衰减，属正常使用范围。"
        elif health >= 60:
            verdict = "电池衰减明显，续航可能显著短于出厂水平。"
        else:
            verdict = "电池严重老化，建议更换。"
        print(f"  {verdict}")
    return 0


# --------------------------------------------------------------------------
# monitor
# --------------------------------------------------------------------------
def cmd_monitor(args: argparse.Namespace) -> int:
    provider = VirtualBattery() if getattr(args, "virtual_battery", False) else create_provider()
    r0 = provider.read()
    if not r0.present:
        print("未检测到电池，无法监控。")
        print(f"可用 `{_cmd_hint()} monitor --virtual-battery` 看虚拟电池（模拟数据），"
              f"或用 `{_cmd_hint()} demo` 预览报告效果。")
        return 2

    tty = sys.stdout.isatty()
    eta = _EtaEstimator()
    deadline = time.time() + args.duration if args.duration and args.duration > 0 else None

    fh = None
    writer = None
    start_ts = time.time()
    if args.csv:
        csv_path = Path(args.csv)
        csv_path.parent.mkdir(parents=True, exist_ok=True)
        fh = csv_path.open("w", newline="", encoding="utf-8")
        writer = csv.DictWriter(fh, fieldnames=CSV_FIELDS)
        writer.writeheader()

    print(f"开始实时监控（间隔 {args.interval} 秒）{'，按 Ctrl+C 结束' if not deadline else ''} ...")
    count = 0
    try:
        while True:
            r = provider.read()
            if not getattr(provider, "owns_ts", False):
                r.ts = time.time()
            if writer is not None:
                writer.writerow(r.row(start_ts))
                fh.flush()
            line = _live_line(r, eta.update(r))
            if tty:
                sys.stdout.write("\r" + _pad(line))
                sys.stdout.flush()
            elif count % 5 == 0:
                print(line)
            count += 1
            if deadline is not None and time.time() >= deadline:
                break
            time.sleep(args.interval)
    except KeyboardInterrupt:
        pass
    finally:
        if fh is not None:
            fh.close()
        if tty:
            print()
    print(f"监控结束，共采样 {count} 次。" + (f" 已保存：{args.csv}" if args.csv else ""))
    return 0


# --------------------------------------------------------------------------
# test
# --------------------------------------------------------------------------
def cmd_test(args: argparse.Namespace) -> int:
    virtual = bool(getattr(args, "virtual_battery", False))
    provider = VirtualBattery() if virtual else create_provider()
    first = provider.read()

    if not first.present:
        print("未检测到电池，无法进行续航测试。")
        print(f"可以加 --virtual-battery 跳过电池检测、用虚拟电池（模拟数据）跑通完整流程，"
              f"或运行 `{_cmd_hint()} demo` 预览报告。")
        return 2
    if first.ac_online is True and not args.force:
        print("检测到已接通电源。续航测试需要电池供电，请拔掉电源适配器后重试（或加 --force 忽略）。")
        return 2
    if first.percent is not None and first.percent < args.min_start:
        print(f"当前电量 {first.percent:.1f}%，低于设置的起始电量下限 {args.min_start}%。请先充满电再测。")
        return 2

    profile = args.profile
    sim = profile == SIM_PROFILE
    real_mixed = profile == REAL_PROFILE
    real_single = profile in REAL_SINGLE_PROFILES
    tracked = sim or real_mixed
    real_clock = (real_mixed or real_single)      # 真实负载按真实墙钟计时
    low_batt_stop = bool(getattr(args, "low_batt_stop", True))
    keep_awake = bool(getattr(args, "keep_awake", True))
    fix_brightness = bool(getattr(args, "fix_brightness", True))
    brightness_arg = getattr(args, "brightness", None)
    brightness = 80 if brightness_arg is None else max(0, min(100, int(brightness_arg)))
    rm = getattr(args, "sim_minutes", None)
    real_kind: Optional[str] = None
    web_url = getattr(args, "web_url", None)
    video_url = getattr(args, "video_url", None)

    if sim:
        label = SIM_LABEL
        load: Any = ScenarioLoad(float(rm) if rm else DEFAULT_ROUND_MINUTES)
    elif real_mixed:
        label = REAL_LABEL
        if rm:
            load = RealScenarioLoad(
                float(rm),
                web_url=web_url or None, video_url=video_url or None,
            )
        else:
            load = RealScenarioLoad(
                DEFAULT_ROUND_MINUTES,
                web_url=web_url or None, video_url=video_url or None,
                minutes_map=dict(DEFAULT_SEGMENT_MINUTES_MAP),
            )
    elif real_single:
        real_kind = REAL_SINGLE_PROFILES[profile]
        label = REAL_PROFILES[profile]["label"]
        kwargs: Dict[str, Any] = {}
        if real_kind == "net":
            nd = getattr(args, "net_down", None)
            nu = getattr(args, "net_up", None)
            if nd is not None:
                kwargs["download_mbps"] = max(0.0, float(nd))
            if nu is not None:
                kwargs["upload_mbps"] = max(0.0, float(nu))
        elif real_kind == "web" and web_url:
            kwargs["url"] = web_url
        elif real_kind == "video" and video_url:
            kwargs["url"] = video_url
        load = make_real_load(real_kind, **kwargs)
    else:
        label = PROFILES[profile]["label"] if profile in PROFILES else "自定义"
        load = LoadGenerator(profile, args.threads, args.duty, gfx=getattr(args, "gfx", None))
    tracker = ScenarioTracker() if tracked else None

    run_dir = Path(args.out) / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{profile}"
    k = 1
    while run_dir.exists():
        run_dir = Path(args.out) / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{profile}-{k}"
        k += 1

    started = time.time()
    st = provider.static_info()
    mode = "sim" if sim else ("real" if (real_mixed or real_single) else "synthetic")
    if sim:
        default_name = "混合日常场景仿真续航测试"
        gfx_meta = {"gfx": "scenario",
                    "gfx_desc": f"随场景切换（{scenario_brief(load.round_minutes)}）"}
    elif real_mixed:
        default_name = "混合日常场景真实负载续航测试"
        gfx_meta = {"gfx": "real",
                    "gfx_desc": f"随场景切换（{real_scenario_brief(load.round_minutes, load.minutes_map)}）"}
    elif real_single:
        default_name = f"{label}续航测试"
        gfx_meta = {"gfx": "real", "gfx_desc": REAL_INFO[real_kind]["desc"]}
    else:
        default_name = f"{label}负载续航测试"
        gfx_meta = {"gfx": load.gfx_level, "gfx_desc": gfx_desc(load.gfx_level)}
    meta: Dict[str, Any] = {
        "name": args.name or default_name + ("（虚拟电池）" if virtual else ""),
        "profile": profile,
        "profile_label": label,
        "mode": mode,
        "low_batt_stop": low_batt_stop,
        "keep_awake": keep_awake,
        "fix_brightness": fix_brightness,
        "note": args.note or "",
        "interval": args.interval,
        "started_at": started,
        "started_text": datetime.fromtimestamp(started).strftime("%Y-%m-%d %H:%M:%S"),
        "stop_at": args.stop_at,
        "max_hours": args.max_hours,
        "brightness": (brightness if fix_brightness else brightness_arg),
        "threads": args.threads,
        "duty": args.duty,
        "version": __version__,
        "host": host_summary(),
        "manufacturer": st.get("manufacturer"),
        "model": st.get("model"),
        "chemistry_desc": st.get("chemistry_desc"),
        "design_wh": st.get("design_wh"),
        "full_charge_wh": st.get("full_charge_wh"),
        "static": st,
        "source": "cli-virtual" if virtual else "cli",
        "simulated": bool(virtual),
        **gfx_meta,
    }
    if sim:
        meta["sim"] = {
            "round_minutes": load.round_minutes,
            "brief": scenario_brief(load.round_minutes),
            "schedule": [
                {"key": s["key"], "label": s["label"], "minutes": s["minutes"],
                 "gfx": s["gfx"], "seconds": s["seconds"]}
                for s in load.segments
            ],
            "rounds": 0,
        }
    elif real_mixed:
        meta["sim"] = {
            "mode": "real",
            "round_minutes": load.round_minutes,
            "brief": real_scenario_brief(load.round_minutes, load.minutes_map),
            "seg_minutes": dict(load.minutes_map or {}),
            "schedule": [
                {"key": s["key"], "label": s["label"], "minutes": s["minutes"],
                 "real": s["real"], "real_label": REAL_INFO.get(str(s["real"]), {}).get("label", ""),
                 "seconds": s["seconds"]}
                for s in load.segments
            ],
            "rounds": 0,
        }
    elif real_single:
        meta["real"] = {"kind": real_kind, "label": REAL_INFO[real_kind]["label"],
                        "desc": REAL_INFO[real_kind]["desc"]}

    print(f"BattLab {__version__} · 续航测试")
    print(LINE)
    if virtual:
        print("  虚拟电池   已跳过电池检测 · 模拟数据 · 按真实时间放电（不代表真实电池）")
    if sim:
        print(f"  负载档位   {label} — 按轮次自动切换场景（CPU + 图形负载）")
        print(f"  场景轮换   {scenario_brief(load.round_minutes)}")
    elif real_mixed:
        print(f"  负载档位   {label} — 按轮次切换真实应用负载")
        print(f"  场景轮换   {real_scenario_brief(load.round_minutes, load.minutes_map)}")
    elif real_single:
        print(f"  真实负载   {label} — {REAL_INFO[real_kind]['desc']}")
    else:
        print(f"  负载档位   {label} — {PROFILES.get(profile, {}).get('desc', '自定义负载')}")
        print(f"  图形负载   {load.gfx_desc}")
    print(f"  采样间隔   {args.interval} 秒")
    if keep_awake:
        print("  电源保持   测试期间阻止系统睡眠和黑屏（--no-keep-awake 可关闭）")
    else:
        print("  电源保持   已关闭阻止睡眠 / 黑屏（系统可能自动睡眠或熄屏）")
    if fix_brightness:
        print(f"  亮度固定   测试期间固定屏幕亮度 {brightness}%（结束时恢复原亮度；--no-fix-brightness 可关闭）")
    else:
        print("  亮度固定   已关闭（测试期间不调整屏幕亮度）")
    if low_batt_stop:
        print(f"  停止条件   电量 ≤ {args.stop_at}%  或  {args.max_hours} 小时")
    else:
        print(f"  停止条件   低电量自动停止已关闭（测到手动停止 / 电量耗尽）  或  {args.max_hours} 小时")
    print(f"  初始电量   {first.percent:.1f}%   初始功率 {num(first.power_w, 1, 'W')}")
    print(LINE)
    if virtual:
        print("  [虚拟电池] 未使用真实电池，电量与功率为模拟值；按真实时间放电，仅用于体验完整流程。")
    elif mode == "real":
        print("  [真实负载] 会打开对应的真实应用 / 视频 / 网络流量，停止测试后自动关闭并清理。")
    else:
        print("  请断开电源适配器；保持屏幕亮度、Wi-Fi、后台程序不变。")
    print("  测试中请勿合盖或运行其它大负载程序；按 Ctrl+C 可提前结束并生成报告。")
    if not fix_brightness and brightness_arg is not None:
        ok, msg = set_brightness(brightness_arg)
        print(f"  亮度设置   {brightness_arg}% → {msg}")
    print(LINE)

    rec = Recorder(run_dir, provider, args.interval).open()
    if tracked and tracker is not None:
        tracker.csv_path = run_dir / "rounds.csv"
    write_meta(run_dir, meta)

    status = "completed"
    stop_reason = ""
    tty = sys.stdout.isatty()
    dirty = False
    eta = _EtaEstimator()
    idx = 0
    last_ts: Optional[float] = None
    last_detail: Optional[str] = None
    last_active = False

    try:
        with KeepAwake(enabled=keep_awake, prevent_display=True), \
                BrightnessLock(level=brightness, enabled=fix_brightness) as bright:
            if fix_brightness:
                if bright.ok:
                    extra = f"（原亮度 {bright.original}%，测试结束后恢复）" if bright.original is not None else ""
                    print(f"  亮度结果   屏幕亮度已固定为 {brightness}%{extra}")
                else:
                    print(f"  ! 屏幕亮度固定失败：{bright.message}（显示器不支持亮度控制，测试继续）")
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
                print(f"  初始场景   {segment_line(load.current, load.round, load.index + 1, len(load.segments))}")
                if load.error:
                    print(f"  ! 图形负载不可用（{load.error}），已降级为仅 CPU 负载")
            elif real_mixed:
                print(f"  初始场景   {real_segment_line(load.current, load.round, load.index + 1, len(load.segments))}")
                if load.fallback_reason:
                    print(f"  ! {load.fallback_reason}")
                else:
                    print(f"  真实负载   {load.detail}")
            elif real_single:
                if load.error:
                    print(f"  ! 真实负载不可用：{load.error}")
                    print("  测试终止：请检查对应环境（Office / Edge / 网络 / 视频资源），或改用其它场景。")
                    return 2
                print(f"  真实负载   {load.detail}")
            elif load.gfx_level != "off" and not load.gfx_active:
                err = getattr(load.gfx, "error", None) if load.gfx is not None else None
                print(f"  图形负载不可用（{err or '未知原因'}），已跳过")
            try:
                t0_ts: Optional[float] = None
                seg = load.current if tracked else None
                seg_t0: Optional[float] = None
                while True:
                    r = rec.sample()
                    sample_ts = time.time() if real_clock else r.ts
                    last_ts = sample_ts
                    if t0_ts is None:
                        t0_ts = sample_ts
                        if tracked and tracker is not None and seg is not None:
                            seg_t0 = sample_ts
                            tracker.begin(load.round, load.index + 1, len(load.segments), seg, sample_ts, 0.0)
                    elapsed = max(0.0, sample_ts - t0_ts)   # 虚拟电池为模拟时间（真实模式用墙钟）
                    if real_single or real_mixed:
                        last_detail = getattr(load, "detail", "")
                        last_active = bool(getattr(load, "active", False))

                    # ---- 仿真 / 真实混合：段计时 / 场景轮换 ----
                    if tracked and tracker is not None and seg is not None and seg_t0 is not None:
                        tracker.sample(r)
                        seg_elapsed = max(0.0, sample_ts - seg_t0)
                        if seg_elapsed >= float(seg["seconds"]):
                            tracker.end_segment(sample_ts)
                            seg = load.next_segment()
                            seg_t0 = sample_ts
                            tracker.begin(load.round, load.index + 1, len(load.segments), seg, sample_ts, elapsed)
                            if tty and dirty:
                                sys.stdout.write("\n")
                                dirty = False
                            if sim:
                                print("  " + segment_line(seg, load.round, load.index + 1, len(load.segments)))
                            else:
                                print("  " + real_segment_line(seg, load.round, load.index + 1, len(load.segments)))
                                if load.fallback_reason:
                                    print(f"  ! {load.fallback_reason}")
                                else:
                                    print(f"  真实负载   {load.detail}")

                    # ---- 终止判断 ----
                    if not args.force and r.ac_online is True and elapsed > 3:
                        status, stop_reason = "aborted", "检测到电源接入，测试中断"
                        break
                    if low_batt_stop and r.percent is not None and r.percent <= args.stop_at:
                        status, stop_reason = "completed", f"电量已降至 {r.percent:.1f}%（≤ {args.stop_at}%）"
                        break
                    if not low_batt_stop and r.percent is not None and r.percent <= 0.05:
                        status, stop_reason = "completed", "电量已耗尽（0%）"
                        break
                    if elapsed >= args.max_hours * 3600:
                        status, stop_reason = "timeout", f"达到最长测试时长 {args.max_hours} 小时"
                        break

                    # ---- 进度显示 ----
                    extra = ""
                    if real_single:
                        extra = f" · {getattr(load, 'detail', '')}"
                    elif real_mixed and seg is not None:
                        extra = (f" · 第 {load.round} 轮 {load.index + 1}/{len(load.segments)} {seg['label']}"
                                 f" · {getattr(load, 'detail', '')}")
                    line = f"[{fmt_duration(elapsed)}] " + _live_line(r, eta.update(r)) + extra
                    if tty:
                        sys.stdout.write("\r" + _pad(line))
                        sys.stdout.flush()
                        dirty = True
                    elif idx % 12 == 0:
                        print(line)
                    idx += 1

                    time.sleep(args.interval)
            except KeyboardInterrupt:
                status, stop_reason = "interrupted", "用户手动中断"
    finally:
        load.stop()
        rec.close()
        if tty:
            print()

    # ---- 收尾：分析 + 报告 ----
    scen_stats = None
    if tracked and tracker is not None:
        tracker.end_segment(last_ts if last_ts is not None else time.time())
        meta["sim"]["rounds"] = load.round
        meta["sim"]["segments"] = len(tracker.records)
        scen_stats = tracker.stats()
    if real_single:
        if isinstance(meta.get("real"), dict):
            meta["real"]["detail"] = last_detail or getattr(load, "detail", "")
        meta["real_active"] = bool(last_active)
    readings = read_csv(rec.csv_path)
    summary = analyze(readings, meta)
    summary["status"] = status
    summary["stop_reason"] = stop_reason
    if scen_stats:
        summary["scenarios"] = scen_stats
    meta["status"] = status
    meta["stop_reason"] = stop_reason
    meta["ended_at"] = time.time()

    write_meta(run_dir, meta)
    save_summary(run_dir, summary)
    report_path = run_dir / "report.html"
    report_path.write_text(render_report(summary, meta, readings), encoding="utf-8")

    print()
    print(f"测试结束：{stop_reason}")
    _print_summary(summary, report_path)
    if virtual:
        print("  ! 本报告由虚拟电池（模拟数据）生成，不代表任何真实设备的电池表现。")
    if mode == "real":
        print("  ! 真实应用负载会随软件版本 / 系统环境略有差异；与合成负载的结果不完全可比。")
    if args.open:
        _open_file(report_path)
    return 0


# --------------------------------------------------------------------------
# report
# --------------------------------------------------------------------------
def cmd_report(args: argparse.Namespace) -> int:
    src = Path(args.path)
    if src.is_dir():
        csv_path = src / "data.csv"
        meta = load_meta(src)
        out_path = src / "report.html"
    else:
        csv_path = src
        meta = load_meta(src.parent)
        out_path = src.with_suffix(".report.html")
    if args.output:
        out_path = Path(args.output)

    if not csv_path.exists():
        print(f"找不到数据文件：{csv_path}")
        return 2

    readings = read_csv(csv_path)
    if not readings:
        print("CSV 里没有数据。")
        return 2
    meta.setdefault("name", "笔记本续航测试报告")
    meta.setdefault("version", __version__)

    summary = analyze(readings, meta)
    save_summary(csv_path.parent, summary)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(render_report(summary, meta, readings), encoding="utf-8")

    _print_summary(summary, out_path)
    if args.open:
        _open_file(out_path)
    return 0


# --------------------------------------------------------------------------
# demo
# --------------------------------------------------------------------------
def cmd_demo(args: argparse.Namespace) -> int:
    readings, meta = make_demo_readings()
    run_dir = Path(args.out) / "demo-latest"
    write_csv(run_dir / "data.csv", readings, start_ts=readings[0].ts)

    meta.update({
        "version": __version__,
        "started_at": readings[0].ts,
        "started_text": datetime.fromtimestamp(readings[0].ts).strftime("%Y-%m-%d %H:%M:%S"),
        "host": host_summary(),
    })
    write_meta(run_dir, meta)

    summary = analyze(readings, meta)
    save_summary(run_dir, summary)
    report_path = run_dir / "report.html"
    report_path.write_text(render_report(summary, meta, readings), encoding="utf-8")

    print("已用模拟数据生成演示报告（该数据不代表任何真实设备）。")
    _print_summary(summary, report_path)
    if args.open:
        _open_file(report_path)
    return 0


# --------------------------------------------------------------------------
# doctor
# --------------------------------------------------------------------------
def cmd_doctor(args: argparse.Namespace) -> int:
    import platform

    print(f"BattLab {__version__} · 环境自检")
    print(LINE)
    print(f"  操作系统     {platform.system()} {platform.release()}")
    print(f"  Python       {platform.python_version()}")
    print(f"  处理器       {platform.processor() or platform.machine()}")

    try:
        provider = create_provider()
        print(f"  数据源       {type(provider).__name__}")
    except Exception as exc:
        print(f"  数据源       创建失败：{exc}")
        return 2

    r = provider.read()
    print(f"  电池存在     {'是' if r.present else '否 / 未识别'}")
    if r.present:
        print(f"  当前电量     {'%.1f%%' % r.percent if r.percent is not None else '—'}")
        print(f"  放电功率     {num(r.power_w, 2, 'W')}")
        print(f"  电压         {num(r.voltage_v, 3, 'V')}")
        print(f"  温度         {num(r.temp_c, 1, '°C')}")
        print(f"  满充容量     {num(r.full_charge_wh, 2, 'Wh')}")
    else:
        print("  提示：未检测到电池时只能使用 `demo` 预览流程。")

    st = provider.static_info()
    print(f"  设计容量     {num(st.get('design_wh'), 2, 'Wh')}")
    print(f"  循环次数     {st.get('cycle_count') if st.get('cycle_count') is not None else '—'}")
    print(LINE)
    try:
        from .real import probe_real
        pr = probe_real()
        print("  真实应用负载（--profile real / real_video / real_web / real_office / real_net）")
        for k in ("video", "web", "office", "net"):
            v = pr.get(k) or {}
            ok = bool(v.get("available"))
            extra = "" if ok else f"（{v.get('reason')}）"
            print(f"    {'可用' if ok else '不可用'}  {v.get('label', k)}{extra}")
        print(LINE)
    except Exception:
        pass

    if platform.system() == "Windows" and not (args.quiet):
        print("  说明：Windows 下电量/功率来自 powrprof，设计容量/循环次数/温度来自 WMI，")
        print("        部分机型不提供循环次数或温度，不影响续航测试。")
    return 0


# --------------------------------------------------------------------------
# 参数解析
# --------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    h = _cmd_hint()
    parser = argparse.ArgumentParser(
        prog="battlab",
        description=f"BattLab {__version__} — 笔记本电池健康与续航测试工具",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            f"  {h} info                     查看电池健康度与实时状态\n"
            f"  {h} monitor -i 2             实时监控\n"
            f"  {h} test --profile real      真实应用混合负载（Office/浏览器/视频/网络）\n"
            f"  {h} test --profile real_web --web-url https://www.bilibili.com/\n"
            f"  {h} test --profile real_video --video-url https://www.bilibili.com/video/BV...\n"
            f"  {h} report runs/20261226-143000-office\n"
            f"  {h} demo                     用模拟数据预览报告\n"
        ),
    )
    parser.add_argument("--version", action="version", version=f"BattLab {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    # info
    p = sub.add_parser("info", help="查看电池健康度 / 容量 / 实时状态")
    p.set_defaults(func=cmd_info)

    # monitor
    p = sub.add_parser("monitor", help="实时监控电池状态")
    p.add_argument("-i", "--interval", type=float, default=2.0, help="采样间隔秒数（默认 2）")
    p.add_argument("-d", "--duration", type=float, default=0, help="持续秒数，0 表示直到 Ctrl+C")
    p.add_argument("--csv", help="同时把采样保存为 CSV")
    p.add_argument("--virtual-battery", "--skip-battery-check", action="store_true", dest="virtual_battery",
                   help="跳过电池检测：用虚拟电池（模拟数据，按真实时间放电）体验监控/测试")
    p.set_defaults(func=cmd_monitor)

    # test
    p = sub.add_parser("test", help="进行续航测试并生成报告")
    p.add_argument("-p", "--profile", default="real",
                   choices=["idle", "light", "office", "heavy", "custom", "sim",
                            "real", "real_video", "real_web", "real_office", "real_net"],
                   help="负载档位（默认 real）；sim = 仿真运行（合成负载轮换）；"
                        "real = 真实应用混合（Office/浏览器/视频/网络）；"
                        "real_video / real_web / real_office / real_net = 单项真实负载")
    p.add_argument("--web-url", default=None,
                   help="自定义浏览网址（仅 real / real_web，默认 B 站主页）")
    p.add_argument("--video-url", default=None,
                   help="自定义视频地址（仅 real / real_video，默认 B 站视频）")
    p.add_argument("-i", "--interval", type=float, default=5.0, help="采样间隔秒数（默认 5）")
    p.add_argument("--stop-at", type=float, default=5.0,
                   help="电量降到该百分比时停止（默认 5；加 --no-low-batt-stop 时忽略）")
    p.add_argument("--no-low-batt-stop", dest="low_batt_stop", action="store_false",
                   help="关闭低电量自动停止：忽略 --stop-at，持续到手动停止 / 电量耗尽（0%%）/ 最长时长")
    p.add_argument("--no-keep-awake", dest="keep_awake", action="store_false", default=True,
                   help="测试期间不阻止系统睡眠和黑屏（默认阻止睡眠与黑屏）")
    p.add_argument("--no-fix-brightness", dest="fix_brightness", action="store_false", default=True,
                   help="关闭亮度固定：测试期间不修改屏幕亮度（默认固定为 80%% 并在结束后恢复）")
    p.add_argument("--max-hours", type=float, default=12.0, help="最长测试时长，小时（默认 12）")
    p.add_argument("--min-start", type=float, default=0.0, help="要求的最低起始电量（默认 0，即不限制）")
    p.add_argument("--threads", type=int, default=None, help="自定义负载线程数（覆盖档位默认值）")
    p.add_argument("--duty", type=float, default=None, help="自定义负载占空比 0~1（覆盖档位默认值）")
    p.add_argument("--brightness", type=int, default=None,
                   help="测试期间固定的屏幕亮度 0-100（默认 80；加 --no-fix-brightness 时仅设置一次）")
    p.add_argument("--name", default=None, help="测试名称（显示在报告标题）")
    p.add_argument("--note", default="", help="备注（如环境、条件）")
    p.add_argument("-o", "--out", default="runs", help="输出目录（默认 runs）")
    p.add_argument("--force", action="store_true", help="忽略“已接通电源”检查")
    p.add_argument("--virtual-battery", "--skip-battery-check", action="store_true", dest="virtual_battery",
                   help="跳过电池检测：用虚拟电池（模拟数据，按真实时间放电）跑通完整测试流程")
    p.add_argument("--gfx", choices=["off", "light", "medium", "heavy"], default=None,
                   help="图形 / GPU 负载档位（默认随场景：idle→关闭、light→轻度、office→中度、heavy→重度）")
    p.add_argument("--sim-minutes", type=float, default=None, metavar="M",
                   help="仿真 / 真实混合模式（--profile sim / real）每轮时长，分钟（默认 13，按 4:3:4:2 分给 4 个场景）")
    p.add_argument("--net-down", type=float, default=None, metavar="MBPS",
                   help="真实网络负载下载限速 Mbps（默认 25；0 = 不限速，配合 --profile real_net）")
    p.add_argument("--net-up", type=float, default=None, metavar="MBPS",
                   help="真实网络负载上传限速 Mbps（默认 5；0 = 不限速，配合 --profile real_net）")
    p.add_argument("--open", action="store_true", help="结束后自动打开报告")
    p.set_defaults(func=cmd_test)

    # report
    p = sub.add_parser("report", help="从已有数据重新生成报告")
    p.add_argument("path", help="运行目录（含 data.csv）或 CSV 文件路径")
    p.add_argument("-o", "--output", default=None, help="输出 HTML 路径")
    p.add_argument("--open", action="store_true", help="生成后自动打开")
    p.set_defaults(func=cmd_report)

    # demo
    p = sub.add_parser("demo", help="用模拟数据跑完整流程（预览报告）")
    p.add_argument("-o", "--out", default="runs", help="输出目录（默认 runs）")
    p.add_argument("--open", action="store_true", help="生成后自动打开")
    p.set_defaults(func=cmd_demo)

    # doctor
    p = sub.add_parser("doctor", help="环境自检")
    p.add_argument("--quiet", action="store_true", help="少输出一点")
    p.set_defaults(func=cmd_doctor)

    return parser


_MENU = """
  BattLab · 笔记本电池健康与续航测试
  ──────────────────────────────────────────────
   1  查看电池信息（健康度 / 容量 / 状态）
   2  实时监控电量与功耗
   3  真实应用混合场景（Office / 浏览器 / 视频 / 网络）
   4  真实视频 · 浏览器播放
   5  真实浏览器 · 网页滑动浏览
   6  真实 Office · 自动化
   7  真实网络 · 下载 / 上传流量
   8  预览报告（模拟数据，不需要电池）
   9  环境自检
   0  退出
"""


def _set_console_title(title: str) -> None:
    """Windows 控制台窗口标题（其他平台忽略）。"""
    try:
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.kernel32.SetConsoleTitleW(title)
    except Exception:
        pass


def interactive_menu() -> int:
    """双击 exe（无参数）时的交互菜单。

    如果 stdin/stdout 不是终端（被管道或重定向），只打印帮助后退出，
    这样脚本里 `battlab.exe > out.txt` 之类不会卡住。
    """
    if not (sys.stdin and sys.stdin.isatty() and sys.stdout and sys.stdout.isatty()):
        build_parser().print_help()
        return 0

    _set_console_title("BattLab - 笔记本电池健康与续航测试")
    while True:
        print(_MENU)
        try:
            choice = input("  请选择 [0-9]: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0

        if choice in ("0", "q", "Q", "exit", "quit"):
            return 0
        routes = {
            "1": ["info"],
            "2": ["monitor", "-i", "2"],
            "3": ["test", "--profile", "real"],
            "4": ["test", "--profile", "real_video"],
            "5": ["test", "--profile", "real_web"],
            "6": ["test", "--profile", "real_office"],
            "7": ["test", "--profile", "real_net"],
            "8": ["demo", "--open"],
            "9": ["doctor"],
        }
        argv = routes.get(choice)
        if not argv:
            print("  无效选择，请输入 0-9 的数字。")
            continue
        try:
            main(argv)
        except KeyboardInterrupt:
            print("\n  已取消。")
        except SystemExit as exc:          # argparse 的 --help 等
            if exc.code not in (0, None):
                print(f"  （命令退出码 {exc.code}）")
        try:
            input("\n  按回车返回菜单...")
        except (EOFError, KeyboardInterrupt):
            return 0


def main(argv: Optional[List[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream and stream.encoding and stream.encoding.lower() not in ("utf-8", "utf-16"):
                stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    args_list = list(sys.argv[1:] if argv is None else argv)
    if not args_list:
        return interactive_menu()

    parser = build_parser()
    args = parser.parse_args(args_list)
    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        print("\n已取消。")
        return 130
