"""BattLab 单元测试（标准库 unittest，无需第三方依赖）。

运行：python -m unittest discover -s tests -v
"""
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from battlab.analyzer import analyze, linear_fit, _longest_discharge_segment
from battlab.demo import make_demo_readings
from battlab.providers import VirtualBattery, create_provider
from battlab.readings import Reading, read_csv, write_csv
from battlab.report import line_chart, render_report, _nice_bounds
from battlab.stress import LoadGenerator
from battlab.util import fmt_duration, fmt_hm, fmt_hours, window_points, clamp_view, zoom_window, fit_range


class TestMath(unittest.TestCase):
    def test_linear_fit_exact(self):
        xs = [0, 1, 2, 3, 4]
        ys = [100 - 2 * x for x in xs]
        fit = linear_fit(xs, ys)
        self.assertAlmostEqual(fit["slope"], -2.0, places=6)
        self.assertAlmostEqual(fit["intercept"], 100.0, places=6)
        self.assertAlmostEqual(fit["r2"], 1.0, places=6)

    def test_linear_fit_noisy(self):
        xs = [0, 1, 2, 3, 4, 5]
        ys = [100, 99, 97, 96, 94, 93]
        fit = linear_fit(xs, ys)
        self.assertLess(fit["slope"], 0)
        self.assertGreater(fit["r2"], 0.98)

    def test_linear_fit_too_few(self):
        self.assertIsNone(linear_fit([0, 1], [1, 2]))

    def test_nice_bounds(self):
        lo, hi, step = _nice_bounds(0, 100)
        self.assertEqual((lo, hi, step), (0, 100, 20))
        lo, hi, step = _nice_bounds(0, 16)
        self.assertEqual(hi, 20)
        self.assertGreaterEqual(hi, 16)


class TestAnalyze(unittest.TestCase):
    def test_demo_analyze(self):
        readings, meta = make_demo_readings()
        s = analyze(readings, meta)
        self.assertTrue(s["ok"])
        self.assertGreater(s["samples"], 500)
        seg = s["segment"]
        self.assertGreater(seg["duration_s"], 3600 * 3)
        self.assertAlmostEqual(seg["start_percent"], 100.0, delta=0.5)
        self.assertLess(seg["end_percent"], 10.0)
        self.assertAlmostEqual(s["battery"]["health_pct"], 81.9, places=1)
        self.assertEqual(s["battery"]["cycle_count"], 214)
        est = s["estimates"]
        # 50.8Wh / 11.5W ≈ 4.4h → 约 265 分钟
        self.assertGreater(est["recommended_min"], 230)
        self.assertLess(est["recommended_min"], 300)
        self.assertGreater(est["extrapolated_100_5_min"], 0)
        self.assertLess(est["extrapolated_100_5_min"], est["extrapolated_100_0_min"])
        self.assertGreaterEqual(len(s["segments"]), 8)
        self.assertIn("avg_w", s["power"])

    def test_no_battery(self):
        rs = [Reading(ts=float(i), present=False) for i in range(5)]
        s = analyze(rs)
        self.assertFalse(s["ok"])
        self.assertEqual(s["reason"], "no_battery_data")

    def test_empty(self):
        s = analyze([])
        self.assertFalse(s["ok"])
        self.assertEqual(s["reason"], "no_battery_data")

    def test_never_discharging(self):
        rs = [Reading(ts=float(i), percent=80.0 - i, ac_online=True, discharging=False)
              for i in range(10)]
        s = analyze(rs)
        self.assertFalse(s["ok"])
        self.assertEqual(s["reason"], "no_discharge_segment")

    def test_segment_skips_ac_gap(self):
        r = lambda ts, pct, ac: Reading(ts=ts, percent=pct, ac_online=ac, discharging=not ac)
        a = [r(0, 100, False), r(10, 99, False), r(20, 98, False), r(30, 98, True)]
        b = [r(40, 60, False), r(50, 59, False), r(60, 58, False), r(70, 57, False),
             r(80, 56, False)]
        seg = _longest_discharge_segment(a + b)
        # 第二段更长（5 个点），应被选中
        self.assertEqual(len(seg), 5)
        self.assertAlmostEqual(seg[0].percent, 60)

    def test_scaled_and_wh_estimates_consistent(self):
        readings, meta = make_demo_readings()
        s = analyze(readings, meta)
        est = s["estimates"]
        self.assertIsNotNone(est["scaled_from_measured_min"])
        self.assertIsNotNone(est["wh_based_min"])
        # 各口径应互相接近（演示数据很线性）
        self.assertAlmostEqual(est["scaled_from_measured_min"], est["wh_based_min"], delta=25)


class TestCsv(unittest.TestCase):
    def test_roundtrip(self):
        readings, _ = make_demo_readings()
        sample = readings[:50] + readings[-5:]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "data.csv"
            write_csv(path, sample, start_ts=sample[0].ts)
            back = read_csv(path)
        self.assertEqual(len(back), len(sample))
        for a, b in zip(sample, back):
            self.assertAlmostEqual(a.ts, b.ts, places=2)
            self.assertAlmostEqual(a.percent, b.percent, places=3)
            self.assertAlmostEqual(a.power_w, b.power_w, places=3)
            self.assertEqual(a.ac_online, b.ac_online)
            self.assertEqual(a.discharging, b.discharging)
            self.assertEqual(a.cycle_count, b.cycle_count)
            self.assertEqual(a.source, b.source)

    def test_row_has_all_fields(self):
        r = Reading(ts=1000.0, percent=50.0, power_w=10.0, present=True, source="x")
        row = r.row(start_ts=900.0)
        self.assertEqual(row["elapsed"], "100.0")
        self.assertEqual(row["power_w"], "10.0000")
        self.assertEqual(row["present"], "1")
        self.assertEqual(row["ac_online"], "")


class TestReport(unittest.TestCase):
    def test_line_chart_svg(self):
        svg = line_chart([{"name": "a", "color": "#000000",
                           "points": [(0, 1), (10, 5), (20, 8)], "area": True}])
        self.assertTrue(svg.startswith("<svg"))
        self.assertTrue(svg.endswith("</svg>"))
        self.assertIn("<path", svg)

    def test_line_chart_empty(self):
        self.assertIn("暂无可绘制的数据", line_chart([{"name": "a", "color": "#000", "points": []}]))

    def test_render_report_ok(self):
        readings, meta = make_demo_readings()
        meta.update({"version": "1.0.0", "host": {"os": "TestOS", "processor": "TestCPU"}})
        summary = analyze(readings, meta)
        html = render_report(summary, meta, readings)
        for needle in ("电量曲线", "放电功率", "分段耗时", "电池信息", "续航估算口径",
                       "预计续航", "BattLab", "<svg"):
            self.assertIn(needle, html)
        self.assertNotIn("NaN", html)
        self.assertNotIn(">nan<", html)

    def test_render_report_not_ok(self):
        html = render_report({"ok": False, "notes": ["未检测到电池"]}, {"name": "t"}, [])
        self.assertIn("无法生成分析", html)
        self.assertIn("未检测到电池", html)

    def test_render_report_escapes_user_text(self):
        readings, meta = make_demo_readings()
        meta["name"] = "<script>alert(1)</script>"
        meta["note"] = '<b>hi</b>'
        summary = analyze(readings, meta)
        html = render_report(summary, meta, readings)
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;", html)


class TestStress(unittest.TestCase):
    def test_idle_no_threads(self):
        gen = LoadGenerator("idle")
        gen.start()
        self.assertEqual(gen._workers, [])
        gen.stop()

    def test_heavy_starts_and_stops(self):
        gen = LoadGenerator("heavy", threads=2, gfx="off")   # 单测不依赖 GPU
        gen.start()
        time.sleep(0.25)
        gen.stop()
        self.assertEqual(gen._workers, [])

    def test_invalid_profile(self):
        with self.assertRaises(ValueError):
            LoadGenerator("nope")


class TestGfx(unittest.TestCase):
    def test_levels_and_resolution(self):
        from battlab.gfx import GFX_ORDER, gfx_desc, resolve_level
        self.assertEqual(GFX_ORDER, ["off", "light", "medium", "heavy"])
        self.assertEqual(resolve_level(None, "office"), "medium")
        self.assertEqual(resolve_level("auto", "heavy"), "heavy")
        self.assertEqual(resolve_level("auto", "idle"), "off")
        self.assertEqual(resolve_level("auto", "custom"), "off")
        self.assertEqual(resolve_level("off", "office"), "off")
        self.assertEqual(resolve_level("light", "heavy"), "light")
        # 非法值退回档位默认
        self.assertEqual(resolve_level("bogus", "office"), "medium")
        self.assertIn("中度", gfx_desc("medium"))
        self.assertIn("1600×900", gfx_desc("medium"))
        self.assertEqual(gfx_desc("off"), "关闭（不加载图形负载）")

    def test_load_generator_gfx_selection(self):
        g = LoadGenerator("office")
        self.assertEqual(g.gfx_level, "medium")
        self.assertIsNotNone(g.gfx)
        self.assertIsNone(g.gfx._thread)          # 未 start 时不起线程
        self.assertIn("中度", g.gfx_desc)

        g2 = LoadGenerator("office", gfx="off")
        self.assertEqual(g2.gfx_level, "off")
        self.assertIsNone(g2.gfx)

        g3 = LoadGenerator("idle", gfx="light")   # idle 场景也可显式开图形负载
        self.assertEqual(g3.gfx_level, "light")
        self.assertIsNotNone(g3.gfx)

        g4 = LoadGenerator("heavy")
        self.assertEqual(g4.gfx_level, "heavy")

    def test_graphics_load_start_stop_or_graceful(self):
        """有 OpenGL 时应真正开跑；没有时 error 记录原因并优雅降级。"""
        g = LoadGenerator("idle", gfx="light")
        g.start()
        try:
            time.sleep(0.35)
            gfx = g.gfx
            self.assertIsNotNone(gfx)
            if gfx.error:
                self.assertFalse(g.gfx_active)
                self.assertIsInstance(gfx.error, str)
            else:
                self.assertTrue(g.gfx_active)
                self.assertGreater(gfx.frames, 0)
                self.assertGreaterEqual(gfx.measured_fps, 0.0)
        finally:
            g.stop()
        self.assertFalse(g.gfx_active)
        self.assertIsNone(g.gfx._thread)

    def test_gpu_usage_reader(self):
        from battlab.gpu import GpuUsage
        g = GpuUsage()
        v = g.read()
        if v is not None:
            self.assertGreaterEqual(v, 0.0)
            self.assertLessEqual(v, 100.0)
        g.close()


class TestProvider(unittest.TestCase):
    def test_provider_readable(self):
        """无论本机有没有电池，read()/static_info() 都不应抛异常。"""
        p = create_provider()
        r = p.read()
        self.assertIsInstance(r, Reading)
        self.assertIn("design_wh", p.static_info())

    def test_demo_has_full_fields(self):
        readings, _ = make_demo_readings()
        r = readings[0]
        self.assertTrue(r.present)
        self.assertIsNotNone(r.power_w)
        self.assertIsNotNone(r.remaining_wh)
        self.assertIsNotNone(r.temp_c)


class TestVirtualBattery(unittest.TestCase):
    def test_initial_state(self):
        v = VirtualBattery()
        r = v.read()
        self.assertTrue(r.present)
        self.assertEqual(r.source, "virtual")
        self.assertTrue(v.owns_ts)
        self.assertTrue(r.discharging)
        self.assertIs(r.ac_online, False)
        self.assertAlmostEqual(r.percent, 100.0, places=1)
        self.assertAlmostEqual(r.full_charge_wh, 54.0, places=2)
        self.assertAlmostEqual(r.design_wh, 60.0, places=2)
        self.assertGreaterEqual(r.power_w, VirtualBattery.BASE_W)
        self.assertLessEqual(r.power_w, VirtualBattery.MAX_W)
        self.assertGreater(r.voltage_v, 10.0)
        self.assertAlmostEqual(r.current_a, r.power_w / r.voltage_v, places=2)
        st = v.static_info()
        self.assertIn("虚拟电池", st["model"])
        self.assertEqual(st["cycle_count"], VirtualBattery.CYCLE_COUNT)

    def test_discharge_and_virtual_clock(self):
        v = VirtualBattery()
        r0 = v.read()
        v._last_real -= 5.0                 # 模拟过去 5 秒真实时间
        r1 = v.read()
        self.assertLess(r1.percent, r0.percent)   # 电量下降
        self.assertGreater(r1.percent, 99.0)      # 真实时间 1:1 放电，5 秒掉约 0.05%
        self.assertAlmostEqual(r1.ts - r0.ts, 5.0 * v.SPEED, places=3)
        self.assertGreater(r1.remaining_wh, 0.0)
        self.assertAlmostEqual(r1.remaining_wh, 54.0 * r1.percent / 100.0, places=2)

    def test_held_pauses_drain(self):
        v = VirtualBattery()
        v.held = True
        r0 = v.read()
        v._last_real -= 5.0
        r1 = v.read()
        self.assertAlmostEqual(r1.percent, r0.percent, places=3)   # 暂停放电：电量不变
        self.assertGreater(r1.ts, r0.ts)                           # 时钟仍然前进
        v.held = False
        v._last_real -= 5.0
        self.assertLess(v.read().percent, r1.percent)              # 恢复放电

    def test_drain_to_empty_is_clamped(self):
        v = VirtualBattery(start_percent=1.0)
        # SPEED=1（不加速），单次 read 的 dt 被钳制在 5 秒内，需多次采样累积放空
        for _ in range(300):
            v._last_real -= 5.0
            r = v.read()
            if r.percent <= 0.0:
                break
        self.assertEqual(r.percent, 0.0)
        self.assertGreaterEqual(r.remaining_wh, 0.0)
        self.assertTrue(r.discharging)


class TestFormat(unittest.TestCase):
    def test_fmt(self):
        self.assertEqual(fmt_hm(267), "4 小时 27 分")
        self.assertEqual(fmt_hm(45), "45 分钟")
        self.assertEqual(fmt_duration(3725), "1 小时 02 分")
        self.assertEqual(fmt_duration(65), "1 分 05 秒")
        self.assertEqual(fmt_duration(9), "9 秒")
        self.assertEqual(fmt_hours(270), "4.50 h")
        self.assertEqual(fmt_hm(None), "--")


class TestWindowPoints(unittest.TestCase):
    """实时曲线滑动窗口（修复「删头后左侧整段空白」的替代方案）。"""

    def test_short_history_keeps_origin(self):
        rows = [[0.0, 100, 12.0], [30.0, 99, 12.5], [60.0, 98, 13.0]]
        out = window_points(rows, 420.0)
        self.assertEqual([r[0] for r in out], [0.0, 30.0, 60.0])

    def test_trims_to_window_and_rebases(self):
        rows = [[float(t), 100 - t * 0.01, 10.0] for t in range(0, 531)]
        out = window_points(rows, 420.0)
        self.assertEqual(len(out), 421)
        self.assertEqual(out[0][0], 0.0)
        self.assertEqual(out[-1][0], 420.0)
        # 保留的是最新 420 秒（原 110..530），不是最旧的
        self.assertAlmostEqual(out[0][1], 100 - 110 * 0.01)
        self.assertAlmostEqual(out[-1][1], 100 - 530 * 0.01)

    def test_trimmed_head_still_starts_at_zero(self):
        # 模拟旧 bug 现场：数据已删掉头部，时间戳从 110s 起
        rows = [[float(t), 50.0] for t in range(110, 531)]
        out = window_points(rows, 420.0)
        self.assertEqual(out[0][0], 0.0)
        self.assertEqual(out[-1][0], 420.0)

    def test_absolute_timestamps(self):
        # 绝对时间戳（非 0 起点）同样能被窗口化
        rows = [[1700000000.0 + t, 80.0] for t in range(0, 500, 10)]
        out = window_points(rows, 420.0)
        self.assertEqual(out[0][0], 0.0)
        self.assertLessEqual(out[-1][0], 420.0)
        self.assertGreaterEqual(len(out), 42)

    def test_empty_and_bad_rows(self):
        self.assertEqual(window_points([], 420.0), [])
        self.assertEqual(window_points([[None, 1], ["x", 2]], 420.0), [])
        self.assertEqual(len(window_points([[0.0, 1], [1.0, 2]], 420.0)), 2)


class TestChartZoom(unittest.TestCase):
    """实时曲线轴缩放：窗口裁剪 + 锚点缩放 + 上下限。"""

    def test_clamp_view_follow(self):
        s, e, eff = clamp_view(0.0, 1000.0, 420.0)
        self.assertEqual((s, e, eff), (580.0, 1000.0, 420.0))

    def test_clamp_view_short_data(self):
        # 数据不足一个窗口时显示全部
        s, e, eff = clamp_view(0.0, 60.0, 420.0)
        self.assertEqual((s, e, eff), (0.0, 60.0, 60.0))

    def test_clamp_view_x_end_and_clamp(self):
        self.assertEqual(clamp_view(0.0, 1000.0, 200.0, x_end=500.0, follow=False),
                         (300.0, 500.0, 200.0))
        # 右边缘太靠左 → 夹紧到数据起点
        self.assertEqual(clamp_view(0.0, 1000.0, 200.0, x_end=50.0, follow=False),
                         (0.0, 200.0, 200.0))

    def test_zoom_in_anchor_right_keeps_following(self):
        span, follow, x_end = zoom_window(420.0, 0.8, 1.0, 0.0, 1000.0, True, None)
        self.assertAlmostEqual(span, 336.0)
        self.assertTrue(follow)
        self.assertIsNone(x_end)

    def test_zoom_in_anchor_left_stops_following(self):
        # 以左边缘（580s）为锚点放大：锚点不动，右边缘变为 916s，不再跟随
        span, follow, x_end = zoom_window(420.0, 0.8, 0.0, 0.0, 1000.0, True, None)
        self.assertAlmostEqual(span, 336.0)
        self.assertFalse(follow)
        self.assertAlmostEqual(x_end, 916.0)

    def test_zoom_limits(self):
        span, follow, x_end = 420.0, True, None
        for _ in range(60):
            span, follow, x_end = zoom_window(span, 0.8, 1.0, 0.0, 1000.0, follow, x_end)
        self.assertAlmostEqual(span, 20.0)       # 最小 20 秒
        for _ in range(60):
            span, follow, x_end = zoom_window(span, 1.25, 1.0, 0.0, 1000.0, follow, x_end)
        self.assertAlmostEqual(span, 1000.0)     # 最多显示全部数据
        self.assertTrue(follow)

    def test_zoom_in_short_data(self):
        # 只有 60s 数据、默认窗口 420s：仍可放大到 48s
        span, follow, x_end = zoom_window(420.0, 0.8, 1.0, 0.0, 60.0, True, None)
        self.assertAlmostEqual(span, 48.0)
        self.assertTrue(follow)

    def test_zoom_out_restores_follow_at_right_edge(self):
        # 从 336s 放大回 420s，右边缘回到最新点 → 恢复跟随
        span, follow, x_end = zoom_window(336.0, 1.25, 1.0, 0.0, 1000.0, True, None)
        self.assertAlmostEqual(span, 420.0)
        self.assertTrue(follow)


class TestFitRange(unittest.TestCase):
    """综合图纵轴范围：必须覆盖归一化后的瓦特曲线，避免红线被裁到图外。"""

    def test_empty(self):
        self.assertEqual(fit_range([]), (0.0, 100.0))

    def test_watt_curve_not_clipped(self):
        # 无电池数据时：CPU 10..35、内存 39、CPU功耗 归一化峰值约 87
        y0, y1 = fit_range([10, 35, 39, 87])
        self.assertLessEqual(y0, 10)
        self.assertGreaterEqual(y1, 87)      # 曲线峰值落在轴范围内

    def test_clamped_to_bounds(self):
        y0, y1 = fit_range([95, 100])
        self.assertGreaterEqual(y0, 0.0)
        self.assertLessEqual(y1, 100.0)
        self.assertGreaterEqual(y1, 95.0)

    def test_flat_data_centered(self):
        y0, y1 = fit_range([39, 39, 39])
        self.assertLess(y0, 39.0)
        self.assertGreater(y1, 39.0)


if __name__ == "__main__":
    unittest.main()
