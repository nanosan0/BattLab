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
from battlab.providers import create_provider
from battlab.readings import Reading, read_csv, write_csv
from battlab.report import line_chart, render_report, _nice_bounds
from battlab.stress import LoadGenerator
from battlab.util import fmt_duration, fmt_hm, fmt_hours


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
        gen = LoadGenerator("heavy", threads=2)
        gen.start()
        time.sleep(0.25)
        gen.stop()
        self.assertEqual(gen._workers, [])

    def test_invalid_profile(self):
        with self.assertRaises(ValueError):
            LoadGenerator("nope")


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


class TestFormat(unittest.TestCase):
    def test_fmt(self):
        self.assertEqual(fmt_hm(267), "4 小时 27 分")
        self.assertEqual(fmt_hm(45), "45 分钟")
        self.assertEqual(fmt_duration(3725), "1 小时 02 分")
        self.assertEqual(fmt_duration(65), "1 分 05 秒")
        self.assertEqual(fmt_duration(9), "9 秒")
        self.assertEqual(fmt_hours(270), "4.50 h")
        self.assertEqual(fmt_hm(None), "--")


if __name__ == "__main__":
    unittest.main()
