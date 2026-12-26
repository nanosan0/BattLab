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
from .monitor import (
    KeepAwake, Recorder, host_summary, load_meta, save_summary,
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
    if virtual and getattr(args, "virtual_speed", None):
        provider.SPEED = max(1.0, float(args.virtual_speed))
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
    label = PROFILES[profile]["label"] if profile in PROFILES else "自定义"
    load = LoadGenerator(profile, args.threads, args.duty, gfx=getattr(args, "gfx", None))
    run_dir = Path(args.out) / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{profile}"
    k = 1
    while run_dir.exists():
        run_dir = Path(args.out) / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{profile}-{k}"
        k += 1

    started = time.time()
    st = provider.static_info()
    meta: Dict[str, Any] = {
        "name": args.name or f"{label}负载续航测试" + ("（虚拟电池）" if virtual else ""),
        "profile": profile,
        "profile_label": label,
        "note": args.note or "",
        "interval": args.interval,
        "started_at": started,
        "started_text": datetime.fromtimestamp(started).strftime("%Y-%m-%d %H:%M:%S"),
        "stop_at": args.stop_at,
        "max_hours": args.max_hours,
        "brightness": args.brightness,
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
        "gfx": load.gfx_level,
        "gfx_desc": gfx_desc(load.gfx_level),
        "source": "cli-virtual" if virtual else "cli",
        "simulated": bool(virtual),
    }
    if virtual:
        meta["virtual_speed"] = provider.SPEED

    print(f"BattLab {__version__} · 续航测试")
    print(LINE)
    if virtual:
        print(f"  虚拟电池   已跳过电池检测 · 模拟数据 · {provider.SPEED:g}× 加速（不代表真实电池）")
    print(f"  负载档位   {label} — {PROFILES.get(profile, {}).get('desc', '自定义负载')}")
    print(f"  图形负载   {load.gfx_desc}")
    print(f"  采样间隔   {args.interval} 秒")
    print(f"  停止条件   电量 ≤ {args.stop_at}%  或  {args.max_hours} 小时")
    print(f"  初始电量   {first.percent:.1f}%   初始功率 {num(first.power_w, 1, 'W')}")
    print(LINE)
    if virtual:
        print(f"  [虚拟电池] 未使用真实电池，电量与功率为模拟值；时间轴 {provider.SPEED:g}× 加速，仅用于体验完整流程。")
    else:
        print("  请断开电源适配器；保持屏幕亮度、Wi-Fi、后台程序不变。")
    print("  测试中请勿合盖或运行其它大负载程序；按 Ctrl+C 可提前结束并生成报告。")
    if args.brightness is not None:
        ok, msg = set_brightness(args.brightness)
        print(f"  亮度设置   {args.brightness}% → {msg}")
    print(LINE)

    rec = Recorder(run_dir, provider, args.interval).open()
    write_meta(run_dir, meta)

    status = "completed"
    stop_reason = ""
    tty = sys.stdout.isatty()
    eta = _EtaEstimator()
    idx = 0

    try:
        with KeepAwake():
            load.start()
            meta["gfx_active"] = bool(load.gfx_active)
            if load.gfx is not None and load.gfx.renderer:
                meta["gfx_renderer"] = load.gfx.renderer
            write_meta(run_dir, meta)
            if load.gfx_level != "off" and not load.gfx_active:
                err = getattr(load.gfx, "error", None) if load.gfx is not None else None
                print(f"  图形负载不可用（{err or '未知原因'}），已跳过")
            try:
                t0_ts: Optional[float] = None
                while True:
                    r = rec.sample()
                    if t0_ts is None:
                        t0_ts = r.ts
                    elapsed = max(0.0, r.ts - t0_ts)   # 虚拟电池为加速后的模拟时间

                    # ---- 终止判断 ----
                    if not args.force and r.ac_online is True and elapsed > 3:
                        status, stop_reason = "aborted", "检测到电源接入，测试中断"
                        break
                    if r.percent is not None and r.percent <= args.stop_at:
                        status, stop_reason = "completed", f"电量已降至 {r.percent:.1f}%（≤ {args.stop_at}%）"
                        break
                    if elapsed >= args.max_hours * 3600:
                        status, stop_reason = "timeout", f"达到最长测试时长 {args.max_hours} 小时"
                        break

                    # ---- 进度显示 ----
                    line = f"[{fmt_duration(elapsed)}] " + _live_line(r, eta.update(r))
                    if tty:
                        sys.stdout.write("\r" + _pad(line))
                        sys.stdout.flush()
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
    readings = read_csv(rec.csv_path)
    summary = analyze(readings, meta)
    summary["status"] = status
    summary["stop_reason"] = stop_reason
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
            f"  {h} test --profile office    跑一次办公负载续航测试\n"
            f"  {h} test --profile heavy --stop-at 10\n"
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
                   help="跳过电池检测：用虚拟电池（模拟数据，60× 加速）体验监控/测试")
    p.set_defaults(func=cmd_monitor)

    # test
    p = sub.add_parser("test", help="进行续航测试并生成报告")
    p.add_argument("-p", "--profile", default="office",
                   choices=["idle", "light", "office", "heavy", "custom"],
                   help="负载档位（默认 office）")
    p.add_argument("-i", "--interval", type=float, default=5.0, help="采样间隔秒数（默认 5）")
    p.add_argument("--stop-at", type=float, default=5.0, help="电量降到该百分比时停止（默认 5）")
    p.add_argument("--max-hours", type=float, default=12.0, help="最长测试时长，小时（默认 12）")
    p.add_argument("--min-start", type=float, default=0.0, help="要求的最低起始电量（默认 0，即不限制）")
    p.add_argument("--threads", type=int, default=None, help="自定义负载线程数（覆盖档位默认值）")
    p.add_argument("--duty", type=float, default=None, help="自定义负载占空比 0~1（覆盖档位默认值）")
    p.add_argument("--brightness", type=int, default=None, help="尝试把屏幕亮度设为该值（0-100）")
    p.add_argument("--name", default=None, help="测试名称（显示在报告标题）")
    p.add_argument("--note", default="", help="备注（如环境、条件）")
    p.add_argument("-o", "--out", default="runs", help="输出目录（默认 runs）")
    p.add_argument("--force", action="store_true", help="忽略“已接通电源”检查")
    p.add_argument("--virtual-battery", "--skip-battery-check", action="store_true", dest="virtual_battery",
                   help="跳过电池检测：用虚拟电池（模拟数据）跑通完整测试流程")
    p.add_argument("--virtual-speed", type=float, default=None, metavar="N",
                   help="虚拟电池时间加速倍率（默认 60，配合 --virtual-battery）")
    p.add_argument("--gfx", choices=["off", "light", "medium", "heavy"], default=None,
                   help="图形 / GPU 负载档位（默认随场景：idle→关闭、light→轻度、office→中度、heavy→重度）")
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
   3  续航测试 · 办公负载
   4  续航测试 · 重度负载
   5  续航测试 · 空闲负载
   6  预览报告（模拟数据，不需要电池）
   7  环境自检
   8  虚拟电池续航测试（跳过电池检测，模拟数据，无电池可用，约 3 分钟）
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
            choice = input("  请选择 [0-8]: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0

        if choice in ("0", "q", "Q", "exit", "quit"):
            return 0
        routes = {
            "1": ["info"],
            "2": ["monitor", "-i", "2"],
            "3": ["test", "--profile", "office"],
            "4": ["test", "--profile", "heavy"],
            "5": ["test", "--profile", "idle"],
            "6": ["demo", "--open"],
            "7": ["doctor"],
            "8": ["test", "--profile", "office", "--virtual-battery"],
        }
        argv = routes.get(choice)
        if not argv:
            print("  无效选择，请输入 0-8 的数字。")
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
