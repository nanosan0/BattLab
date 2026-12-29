"""HTML 报告生成（零依赖，内嵌 SVG 图表）。

对外只暴露 render_report(summary, meta, readings) -> str。
"""
from __future__ import annotations

import html
import math
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .util import fmt_duration, fmt_hm, fmt_hours, num

esc = html.escape


def _skipped_brief(skipped: Sequence[Dict[str, Any]]) -> str:
    """把跳过的场景段汇总成一行：场景（原因）× N。"""
    counts: Dict[Tuple[str, str], int] = {}
    order: List[Tuple[str, str]] = []
    for s in skipped:
        key = (str(s.get("label") or s.get("key") or "—"), str(s.get("reason") or ""))
        if key not in counts:
            counts[key] = 0
            order.append(key)
        counts[key] += 1
    parts = []
    for label, reason in order:
        n = counts[(label, reason)]
        times = f" × {n}" if n > 1 else ""
        parts.append(f"{label}{times}（{reason}）" if reason else f"{label}{times}")
    return "；".join(parts)

# --------------------------------------------------------------------------
# SVG 图表基础
# --------------------------------------------------------------------------
_FONT = '-apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft YaHei", "PingFang SC", Roboto, sans-serif'


def _nice_bounds(lo: float, hi: float, max_ticks: int = 6) -> Tuple[float, float, float]:
    lo, hi = float(lo), float(hi)
    if hi <= lo:
        hi = lo + 1.0
    span = hi - lo
    raw = span / max_ticks
    mag = 10 ** math.floor(math.log10(raw)) if raw > 0 else 1.0
    step = raw
    for m in (1.0, 2.0, 2.5, 5.0, 10.0):
        step = m * mag
        if step >= raw:
            break
    lo2 = math.floor(lo / step + 1e-9) * step
    hi2 = math.ceil(hi / step - 1e-9) * step
    if hi2 <= lo2:
        hi2 = lo2 + step
    return lo2, hi2, step


def _tick_text(v: float, step: float) -> str:
    if step >= 1:
        return f"{v:.0f}"
    if step >= 0.1:
        return f"{v:.1f}"
    return f"{v:.2f}"


def _downsample(points: Sequence[Tuple[float, float]], max_points: int = 500) -> List[Tuple[float, float]]:
    n = len(points)
    if n <= max_points:
        return list(points)
    out: List[Tuple[float, float]] = []
    step = (n - 1) / (max_points - 1)
    idx = 0.0
    while int(idx) < n - 1:
        out.append(points[int(idx)])
        idx += step
    out.append(points[-1])
    return out


def line_chart(series: List[Dict[str, Any]], width: int = 760, height: int = 290,
               x_label: str = "时间（分钟）", x_min: Optional[float] = None,
               x_max: Optional[float] = None, y_min: Optional[float] = None,
               y_max: Optional[float] = None) -> str:
    """生成折线图 SVG 字符串。

    series 每项: {"name": str, "color": str, "points": [(x, y), ...], "area": bool, "dashed": bool}
    """
    all_pts = [p for s in series for p in s["points"]]
    if not all_pts:
        return '<p class="hint">暂无可绘制的数据</p>'

    xs = [p[0] for p in all_pts]
    ys = [p[1] for p in all_pts]
    lo_x = x_min if x_min is not None else min(xs)
    hi_x = x_max if x_max is not None else max(xs)
    lo_y = y_min if y_min is not None else min(ys)
    hi_y = y_max if y_max is not None else max(ys)

    x0, x1, xstep = _nice_bounds(lo_x, hi_x)
    if y_min is not None and y_max is not None:
        y0, y1 = float(y_min), float(y_max)
        ystep = (y1 - y0) / 5.0
    else:
        y0, y1, ystep = _nice_bounds(lo_y, hi_y)

    ml, mr = 48, 16
    mt = 28 if len(series) > 1 else 18
    mb = 42
    pw = width - ml - mr
    ph = height - mt - mb

    def sx(v: float) -> float:
        return ml + (v - x0) / (x1 - x0) * pw

    def sy(v: float) -> float:
        return mt + ph - (v - y0) / (y1 - y0) * ph

    out: List[str] = [
        f'<svg viewBox="0 0 {width} {height}" width="100%" xmlns="http://www.w3.org/2000/svg" '
        f'font-family=\'{_FONT}\' role="img">'
    ]

    # 横向网格 + y 刻度
    v = y0
    guard = 0
    while v <= y1 + 1e-9 and guard < 40:
        yy = sy(v)
        out.append(f'<line x1="{ml}" y1="{yy:.1f}" x2="{ml + pw}" y2="{yy:.1f}" stroke="#e8edf5" stroke-width="1"/>')
        out.append(f'<text x="{ml - 8}" y="{yy + 4:.1f}" text-anchor="end" font-size="11" fill="#94a3b8">'
                   f'{_tick_text(v, ystep)}</text>')
        v += ystep
        guard += 1

    # 纵向网格 + x 刻度
    v = x0
    guard = 0
    while v <= x1 + 1e-9 and guard < 40:
        xx = sx(v)
        out.append(f'<line x1="{xx:.1f}" y1="{mt}" x2="{xx:.1f}" y2="{mt + ph}" stroke="#f2f5fa" stroke-width="1"/>')
        out.append(f'<text x="{xx:.1f}" y="{mt + ph + 17}" text-anchor="middle" font-size="11" fill="#94a3b8">'
                   f'{_tick_text(v, xstep)}</text>')
        v += xstep
        guard += 1

    # 轴线
    out.append(f'<line x1="{ml}" y1="{mt + ph}" x2="{ml + pw}" y2="{mt + ph}" stroke="#cbd5e1" stroke-width="1"/>')
    out.append(f'<line x1="{ml}" y1="{mt}" x2="{ml}" y2="{mt + ph}" stroke="#cbd5e1" stroke-width="1"/>')
    out.append(f'<text x="{ml + pw / 2:.1f}" y="{height - 4}" text-anchor="middle" font-size="10" fill="#94a3b8">'
               f'{esc(x_label)}</text>')

    # 曲线
    for s in series:
        pts = _downsample(s["points"])
        if not pts:
            continue
        d = " ".join(
            f'{"M" if i == 0 else "L"}{sx(x):.1f} {sy(y):.1f}'
            for i, (x, y) in enumerate(pts)
        )
        if s.get("area") and len(pts) >= 2:
            base = sy(max(y0, 0.0)) if y0 <= 0 else sy(y0)
            area_d = (f'{d} L{sx(pts[-1][0]):.1f} {base:.1f} L{sx(pts[0][0]):.1f} {base:.1f} Z')
            out.append(f'<path d="{area_d}" fill="{s["color"]}" fill-opacity="0.10" stroke="none"/>')
        dash = ' stroke-dasharray="6 5"' if s.get("dashed") else ""
        out.append(f'<path d="{d}" fill="none" stroke="{s["color"]}" stroke-width="2"'
                   f'{dash} stroke-linecap="round" stroke-linejoin="round"/>')

    # 图例（多序列时）
    if len(series) > 1:
        lx = float(ml)
        for s in series:
            out.append(f'<rect x="{lx:.0f}" y="{mt - 17}" width="14" height="3" rx="1.5" fill="{s["color"]}"/>')
            out.append(f'<text x="{lx + 20:.0f}" y="{mt - 11}" font-size="11" fill="#64748b">{esc(s["name"])}</text>')
            lx += 32 + len(s["name"]) * 11.5

    out.append("</svg>")
    return "".join(out)


# --------------------------------------------------------------------------
# 小部件
# --------------------------------------------------------------------------
def _kpi(label: str, value: str, sub: str = "", primary: bool = False) -> str:
    cls = "kpi primary" if primary else "kpi"
    sub_html = f'<div class="kpi-sub">{esc(sub)}</div>' if sub else ""
    return (f'<div class="{cls}"><div class="kpi-label">{esc(label)}</div>'
            f'<div class="kpi-value">{esc(value)}</div>{sub_html}</div>')


def _seg_bars(segments: List[Dict[str, Any]]) -> str:
    if not segments:
        return '<p class="hint">数据不足，无法分段</p>'
    max_min = max(s["minutes"] for s in segments) or 1.0
    rows = []
    for s in sorted(segments, key=lambda x: x["bucket"], reverse=True):
        pct = max(2.0, s["minutes"] / max_min * 100.0)
        pw = f'{s["avg_power_w"]:.1f} W' if s.get("avg_power_w") else "—"
        rows.append(
            '<div class="seg-row">'
            f'<span class="seg-label">{esc(s["label"])}</span>'
            f'<span class="seg-track"><span class="seg-fill" style="width:{pct:.1f}%"></span></span>'
            f'<span class="seg-val">{s["minutes"]:.0f} 分</span>'
            f'<span class="seg-pw">{pw}</span>'
            '</div>'
        )
    return (
        '<div class="seg-head"><span>电量区间</span><span></span><span>耗时</span><span>均功率</span></div>'
        + "".join(rows)
    )


def _kv_rows(pairs: Iterable[Tuple[str, str]]) -> str:
    return "".join(
        f'<tr><th>{esc(k)}</th><td>{esc(v)}</td></tr>' for k, v in pairs
    )


def _fmt_time(ts: Optional[float]) -> str:
    if not ts:
        return "--"
    try:
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
    except (OverflowError, OSError, ValueError):
        return "--"


# --------------------------------------------------------------------------
# 样式
# --------------------------------------------------------------------------
_CSS = """
*{box-sizing:border-box}
html,body{margin:0;padding:0}
body{
  font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei","PingFang SC",Roboto,sans-serif;
  background:#eef2f8;color:#0f172a;line-height:1.6;-webkit-font-smoothing:antialiased;
}
.wrap{max-width:1120px;margin:0 auto;padding:36px 24px 56px}
header{margin-bottom:22px}
.eyebrow{font-size:12px;letter-spacing:.14em;text-transform:uppercase;color:#2563eb;font-weight:700}
h1{font-size:30px;margin:6px 0 8px;letter-spacing:-.01em}
.meta{font-size:13px;color:#64748b;display:flex;flex-wrap:wrap;gap:6px 18px}
.meta b{color:#334155;font-weight:600}

.kpis{display:grid;grid-template-columns:repeat(3,1fr);gap:14px;margin:0 0 16px}
.kpis>*{min-width:0}
.kpi{background:#fff;border-radius:16px;padding:16px 18px;box-shadow:0 1px 2px rgba(15,23,42,.05),0 8px 24px -12px rgba(15,23,42,.12)}
.kpi-label{font-size:12px;color:#64748b;margin-bottom:4px}
.kpi-value{font-size:28px;font-weight:700;letter-spacing:-.02em;line-height:1.25}
.kpi-sub{font-size:12px;color:#94a3b8;margin-top:4px}
.kpi.primary{background:linear-gradient(135deg,#1d4ed8,#2563eb 55%,#3b82f6);color:#fff;box-shadow:0 12px 28px -12px rgba(37,99,235,.7)}
.kpi.primary .kpi-label{color:#bfdbfe}
.kpi.primary .kpi-sub{color:#bfdbfe}

.card{background:#fff;border-radius:18px;padding:18px 20px 20px;box-shadow:0 1px 2px rgba(15,23,42,.05),0 8px 24px -12px rgba(15,23,42,.12);margin-bottom:16px;min-width:0;overflow:hidden}
.card svg{display:block;width:100%;max-width:100%;height:auto}
.card h2{font-size:15px;margin:0 0 2px;font-weight:700}
.card h2 span{font-weight:500;color:#94a3b8;font-size:12px;margin-left:6px}
.hint{font-size:12px;color:#94a3b8;margin:2px 0 10px}
.grid2{display:grid;grid-template-columns:1.15fr 1fr;gap:16px;margin-bottom:16px}
.grid2>*{min-width:0}
.grid2 .card{margin-bottom:0}

table{width:100%;border-collapse:collapse;font-size:13px}
th{text-align:left;color:#64748b;font-weight:500;padding:7px 0;width:42%;vertical-align:top}
td{padding:7px 0;color:#0f172a;font-variant-numeric:tabular-nums;word-break:break-word}
tr+tr th,tr+tr td{border-top:1px solid #f1f5f9}
table.simtbl th{width:auto;padding-right:14px;white-space:nowrap}
table.simtbl td{padding-left:14px;text-align:right;white-space:nowrap}
table.simtbl td:first-child{text-align:left;padding-left:0;font-weight:600}
table.simtbl th:last-child,table.simtbl td:last-child{padding-right:0}
.tbl-val{font-weight:600}

.seg-head,.seg-row{display:grid;grid-template-columns:62px 1fr 46px 50px;gap:8px;align-items:center;font-size:12px}
.seg-head{color:#94a3b8;margin:2px 0 2px}
.seg-head span:nth-child(3),.seg-head span:nth-child(4){text-align:right}
.seg-row{margin:6px 0}
.seg-label{color:#475569;font-variant-numeric:tabular-nums}
.seg-track{height:9px;background:#f1f5f9;border-radius:6px;overflow:hidden}
.seg-fill{display:block;height:100%;border-radius:6px;background:linear-gradient(90deg,#34d399,#10b981)}
.seg-val{text-align:right;color:#334155;font-weight:600;font-variant-numeric:tabular-nums}
.seg-pw{text-align:right;color:#94a3b8;font-variant-numeric:tabular-nums}

.notes{margin:0;padding:0;list-style:none}
.notes li{padding:8px 0;font-size:13px;color:#475569;border-top:1px solid #f1f5f9}
.notes li:first-child{border-top:none}
.notes li::before{content:"›";color:#2563eb;font-weight:700;margin-right:8px}

footer{margin-top:22px;text-align:center;font-size:12px;color:#94a3b8}

@media (max-width:860px){
  .kpis{grid-template-columns:repeat(2,1fr)}
  .grid2{grid-template-columns:1fr}
  .wrap{padding:22px 14px 40px}
  h1{font-size:24px}
}
@media (max-width:520px){
  .kpis{grid-template-columns:1fr}
  .kpi-value{font-size:24px}
  .seg-head,.seg-row{grid-template-columns:56px 1fr 42px 44px;font-size:11px}
}
"""


# --------------------------------------------------------------------------
# 主入口
# --------------------------------------------------------------------------
def render_report(summary: Dict[str, Any], meta: Dict[str, Any],
                  readings: Sequence = ()) -> str:
    meta = meta or {}
    generated = datetime.now().strftime("%Y-%m-%d %H:%M")
    title = meta.get("name") or "笔记本续航测试报告"
    simulated = bool(meta.get("simulated"))
    is_real = meta.get("mode") == "real" or str(meta.get("gfx", "")) == "real"
    gfx_label = "真实负载" if is_real else "图形负载"

    header = (
        '<header>'
        '<div class="eyebrow">笔记本续航仿真测试 · Battery Endurance Report</div>'
        f'<h1>{esc(title)}</h1>'
        '<div class="meta">'
        f'<span>生成时间 <b>{esc(generated)}</b></span>'
        f'<span>负载档位 <b>{esc(str(meta.get("profile_label") or meta.get("profile") or "—"))}</b></span>'
        f'<span>采样间隔 <b>{esc(str(meta.get("interval", "—")))} 秒</b></span>'
        + (f'<span>{gfx_label} <b>{esc(str(meta.get("gfx_desc")))}</b></span>'
           if meta.get("gfx_desc") and meta.get("gfx", "off") != "off" else '')
        + f'<span>工具版本 <b>笔记本续航仿真测试 {esc(str(meta.get("version", "1.0.0")))}</b></span>'
        + ('<span>数据来源 <b>虚拟电池（模拟数据）</b></span>' if simulated else '')
        + '</div></header>'
    )

    if not summary.get("ok"):
        reason = summary.get("notes") or ["数据不足，无法生成续航分析。"]
        body = "".join(f"<li>{esc(str(x))}</li>" for x in reason)
        return (
            '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{esc(title)}</title><style>{_CSS}</style></head><body><div class="wrap">'
            f'{header}<div class="card"><h2>无法生成分析</h2><ul class="notes">{body}</ul></div>'
            '</div></body></html>'
        )

    seg = summary["segment"]
    power = summary.get("power") or {}
    batt = summary.get("battery") or {}
    est = summary.get("estimates") or {}
    reg = summary.get("regression") or {}
    t0 = seg["start_ts"]

    # ------------------------------------------------------------------ KPI
    r2 = reg.get("r2")
    rec = est.get("recommended_min")
    rec_method = est.get("recommended_method") or "—"
    rec_sub = f"{rec_method}" + (f" · R² = {r2:.2f}" if r2 is not None else "")

    duration_s = seg["duration_s"]
    per10 = (duration_s / max(1e-9, seg["dropped_percent"]) * 10.0 / 60.0) if seg["dropped_percent"] > 0.05 else None

    kpis = "".join([
        _kpi("预计续航（100% → 0%）", fmt_hm(rec), rec_sub, primary=True),
        _kpi("实测区间", f'{seg["start_percent"]:.1f}% → {seg["end_percent"]:.1f}%',
             f'持续 {fmt_duration(duration_s)} · {seg["points"]} 个样本'),
        _kpi("平均放电功率", num(power.get("avg_w"), 1, "W"),
             f'中位 {num(power.get("median_w"), 1, "W")} · 峰值 {num(power.get("max_w"), 1, "W")}'),
        _kpi("电池健康度", (f'{batt["health_pct"]:.1f}%' if batt.get("health_pct") is not None else "--"),
             f'满充 {num(batt.get("full_wh"), 1, "Wh")} / 设计 {num(batt.get("design_wh"), 1, "Wh")}'),
        _kpi("循环次数", (f'{batt["cycle_count"]} 次' if batt.get("cycle_count") is not None else "--"),
             f'平均温度 {num(batt.get("temp_avg_c"), 1, "°C")} · 最高 {num(batt.get("temp_max_c"), 1, "°C")}'),
        _kpi("消耗能量", num(summary.get("energy_used_wh"), 1, "Wh"),
             f'平均每 10% 电量 {num(per10, 1, "分钟")}'),
    ])

    # ------------------------------------------------------------ 电量曲线
    seg_points = [r for r in readings
                  if seg["start_ts"] - 0.5 <= r.ts <= seg["end_ts"] + 0.5 and r.percent is not None]
    pct_pts = [( (r.ts - t0) / 60.0, float(r.percent) ) for r in seg_points]
    duration_min = duration_s / 60.0

    series = [{"name": "实测电量", "color": "#2563eb", "points": pct_pts, "area": True}]
    x_max = duration_min * 1.04
    if reg.get("minutes_per_percent") and reg.get("intercept", 0) > 0:
        mpp = reg["minutes_per_percent"]
        t_zero = reg["intercept"] * mpp
        if 0 < t_zero < duration_min * 3:
            series.append({"name": "线性拟合", "color": "#93c5fd", "dashed": True,
                           "points": [(0.0, float(reg["intercept"])), (t_zero, 0.0)]})
            x_max = max(x_max, t_zero * 1.03)

    pct_svg = line_chart(series, x_max=x_max, y_min=0.0, y_max=100.0, x_label="测试时间（分钟）")

    # ------------------------------------------------------------ 功率曲线
    pw_pts = [((r.ts - t0) / 60.0, float(r.power_w)) for r in seg_points
              if r.power_w is not None and r.power_w > 0.05]
    if pw_pts:
        power_svg = line_chart(
            [{"name": "放电功率", "color": "#f59e0b", "points": pw_pts, "area": True}],
            y_min=0.0, x_label="测试时间（分钟）",
        )
    else:
        power_svg = '<p class="hint">本次测试没有采集到功率数据（系统未提供放电功率）。</p>'

    # ------------------------------------------------------------ 电池信息
    batt_rows = [
        ("设计容量", num(batt.get("design_wh"), 2, "Wh")),
        ("当前满充容量", num(batt.get("full_wh"), 2, "Wh")),
        ("电池健康度", (f'{batt["health_pct"]:.1f}%' if batt.get("health_pct") is not None else "--")),
        ("循环次数", (f'{batt["cycle_count"]} 次' if batt.get("cycle_count") is not None else "--")),
        ("化学类型", str(meta.get("chemistry_desc") or "—")),
        ("电池型号", " / ".join(x for x in [meta.get("manufacturer"), meta.get("model")] if x) or "—"),
        ("平均 / 最高温度", f'{num(batt.get("temp_avg_c"), 1, "°C")} / {num(batt.get("temp_max_c"), 1, "°C")}'),
    ]
    batt_html = f'<table>{_kv_rows(batt_rows)}</table>'

    # ------------------------------------------------------------ 估算口径
    est_rows = [
        ("线性回归外推（100% → 0%）", fmt_hm(est.get("extrapolated_100_0_min"))),
        ("线性回归外推（100% → 5%，PCMark 口径）", fmt_hm(est.get("extrapolated_100_5_min"))),
        ("满充容量 ÷ 平均放电功率", fmt_hm(est.get("wh_based_min"))),
        ("实测区间等比缩放", fmt_hm(est.get("scaled_from_measured_min"))),
        ("每 1% 电量耗时", num(reg.get("minutes_per_percent"), 2, "分钟")),
        ("线性拟合 R²", (f'{r2:.3f}' if r2 is not None else "--")),
    ]
    est_html = f'<table>{_kv_rows(est_rows)}</table>'

    # ------------------------------------------------------------ 说明区
    notes: List[str] = []
    sim_meta = meta.get("sim") or {}
    skipped = sim_meta.get("skipped") or []
    if simulated:
        notes.append("本报告由虚拟电池（模拟数据）生成：电量与功率为模型模拟值，不代表任何真实设备的电池表现。")
    if is_real:
        notes.append("本报告使用真实应用负载（浏览器视频 / 浏览器 / Office / 网络流量）：结果受软件版本、系统环境与网络状况影响，"
                     "不同负载场景 / 版本之间的结果不完全可比。")
    if skipped:
        notes.append("本次测试跳过了本机不可用的真实场景：" + _skipped_brief(skipped)
                     + "。跳过的场景未施加负载、未占用时长，也不计入场景统计。")
    if meta.get("low_batt_stop") is False:
        notes.append("本次测试未启用低电量自动停止：测试持续到手动停止 / 电量耗尽 / 最长时长。")
    notes.extend(summary.get("notes") or [])
    notes.append("“预计续航”是按实测放电速率线性外推得到的理论值，实际使用会因亮度、后台程序、网络环境而波动。")
    notes.append("对比不同测试时，请保持屏幕亮度、Wi-Fi 开关、电源计划和后台程序一致。")
    notes_html = "".join(f"<li>{esc(n)}</li>" for n in notes)

    host = meta.get("host") or {}
    host_line = " · ".join(x for x in [host.get("os"), host.get("processor")] if x)

    note_text = meta.get("note")
    note_html = f'<div class="hint" style="margin-top:6px">备注：{esc(str(note_text))}</div>' if note_text else ""

    # ------------------------------------------------------------ 场景统计
    scen_html = ""
    scen_list = summary.get("scenarios") or []
    if scen_list:
        rows_sim = "".join(
            f'<tr><td>{esc(str(s.get("label") or s.get("key") or "—"))}</td>'
            f'<td>{int(s.get("segments") or 0)} 段</td>'
            f'<td>{num((s.get("total_s") or 0.0) / 60.0, 1, " 分钟")}</td>'
            f'<td>{num(s.get("avg_power_w"), 1, " W")}</td>'
            f'<td>{num(s.get("drop_percent"), 1, "%")}</td></tr>'
            for s in scen_list
        )
        sim_hint = str(sim_meta.get("brief") or "按轮次自动切换场景")
        if sim_meta.get("rounds"):
            sim_hint = f'共 {int(sim_meta["rounds"])} 轮 · {sim_hint}'
        scen_title = "真实场景统计" if sim_meta.get("mode") == "real" else "场景统计"
        skip_html = ""
        if skipped:
            skip_html = (
                '<p class="hint" style="color:#b45309">已跳过本机不可用场景：'
                f'{esc(_skipped_brief(skipped))}（未施加负载、未计入统计）</p>'
            )
        scen_html = (
            '<section class="card">'
            f'<h2>{scen_title} <span>按场景累计</span></h2>'
            f'<p class="hint">{esc(sim_hint)}</p>'
            f'{skip_html}'
            '<table class="simtbl"><thead><tr><th>场景</th><th>段数</th><th>累计时长</th>'
            '<th>平均功率</th><th>电量消耗</th></tr></thead>'
            f'<tbody>{rows_sim}</tbody></table>'
            '</section>'
        )

    body_html = f"""
{header}
<section class="kpis">{kpis}</section>

<section class="card">
  <h2>电量曲线 <span>%，随时间变化</span></h2>
  <p class="hint">蓝线为实测电量，浅蓝虚线为线性拟合（用于外推续航）。</p>
  {pct_svg}
</section>

<section class="grid2">
  <div class="card">
    <h2>放电功率 <span>W</span></h2>
    <p class="hint">整机在电池供电时的实时功率，平均值决定续航长短。</p>
    {power_svg}
  </div>
  <div class="card">
    <h2>分段耗时 <span>每 10% 电量</span></h2>
    <p class="hint">各电量区间消耗的时间与平均功率，可看出降频 / 负载变化。</p>
    {_seg_bars(summary.get("segments") or [])}
  </div>
</section>

<section class="grid2">
  <div class="card">
    <h2>电池信息</h2>
    <p class="hint">容量与健康度来自系统电池管理接口。</p>
    {batt_html}
  </div>
  <div class="card">
    <h2>续航估算口径</h2>
    <p class="hint">多种算法交叉验证，推荐值取线性回归外推。</p>
    {est_html}
  </div>
</section>

{scen_html}

<section class="card">
  <h2>测试说明与建议</h2>
  <ul class="notes">{notes_html}</ul>
  {note_html}
</section>

<footer>
  由 笔记本续航仿真测试 v{esc(str(meta.get("version", "1.0.0")))} 生成 · {esc(host_line or "本机")} · 报告时间 {esc(generated)}
</footer>
"""

    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>{esc(title)}</title><style>{_CSS}</style></head><body>'
        f'<div class="wrap">{body_html}</div></body></html>'
    )
