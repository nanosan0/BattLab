"""仿真运行模式单元测试：场景调度 / 轮换 / 记录与统计（不依赖 GPU 与真实电池）。"""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from battlab.readings import Reading
from battlab.scenario import (
    DEFAULT_ROUND_MINUTES, ScenarioLoad, ScenarioTracker, scenario_brief, segment_line, sim_segments,
)


class TestSimSchedule(unittest.TestCase):
    def test_default_schedule(self):
        self.assertEqual(DEFAULT_ROUND_MINUTES, 13.0)
        segs = sim_segments()
        self.assertEqual([s["key"] for s in segs], ["office", "web", "video", "chat"])
        self.assertEqual([s["label"] for s in segs],
                         ["办公生产力", "网页浏览", "视频播放", "社交 / 会议"])
        self.assertAlmostEqual(sum(s["seconds"] for s in segs), 780.0, places=1)
        self.assertAlmostEqual(sum(s["minutes"] for s in segs), 13.0, places=2)
        self.assertEqual([s["gfx"] for s in segs], ["medium", "light", "heavy", "medium"])
        self.assertEqual(segs[0]["cpu"]["profile"], "office")
        self.assertEqual(segs[1]["cpu"]["profile"], "light")
        self.assertEqual(segs[2]["cpu"]["profile"], "custom")
        self.assertEqual(segs[2]["cpu"]["threads"], 1)

    def test_scale_and_clamp(self):
        segs = sim_segments(2.6)
        self.assertAlmostEqual(sum(s["seconds"] for s in segs), 156.0, places=1)
        tiny = sim_segments(0.0001)              # 过小会被钳制到下限
        self.assertGreater(min(s["seconds"] for s in tiny), 0.0)
        big = sim_segments(99999)                # 过大被钳制到上限 240 分钟
        self.assertAlmostEqual(sum(s["seconds"] for s in big), 240 * 60.0, places=0)

    def test_brief_and_segment_line(self):
        brief = scenario_brief(13)
        self.assertIn("每轮 13 分钟", brief)
        self.assertIn("办公生产力 4 分", brief)
        self.assertIn("社交 / 会议 2 分", brief)
        line = segment_line(sim_segments()[2], 2, 3, 4)
        self.assertIn("第 2 轮 · 3/4 视频播放", line)
        self.assertIn("图形负载 重度", line)
        self.assertIn("1 线程", line)


class TestScenarioLoad(unittest.TestCase):
    def test_cycle_and_rounds_without_gfx(self):
        load = ScenarioLoad(round_minutes=1, enable_gfx=False)
        s = load.start()
        self.assertEqual((load.round, load.index, s["key"]), (1, 0, "office"))
        self.assertFalse(load.gfx_active)
        seen = [s["key"]]
        for _ in range(4):
            seen.append(load.next_segment()["key"])
        self.assertEqual(seen, ["office", "web", "video", "chat", "office"])
        self.assertEqual((load.round, load.index), (2, 0))
        load.stop()
        self.assertIsNone(load._cpu)
        self.assertIsNone(load._gfx)


class TestTracker(unittest.TestCase):
    @staticmethod
    def _r(ts, pct, power):
        return Reading(ts=ts, percent=pct, power_w=power, present=True,
                       discharging=True, ac_online=False)

    def test_records_csv_and_stats(self):
        segs = sim_segments()
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "rounds.csv"
            tr = ScenarioTracker(csv_path)
            # 第 1 段：办公生产力 240s，90% → 85%
            tr.begin(1, 1, 4, segs[0], 100.0, 0.0)
            tr.sample(self._r(100.0, 90.0, 12.0))
            tr.sample(self._r(220.0, 85.0, 14.0))
            tr.end_segment(340.0)
            # 第 2 段：网页浏览 180s，85% → 82%
            tr.begin(1, 2, 4, segs[1], 340.0, 240.0)
            tr.sample(self._r(340.0, 85.0, 8.0))
            tr.sample(self._r(520.0, 82.0, 10.0))
            tr.end_segment(520.0)
            # 零时长段被忽略
            tr.begin(1, 3, 4, segs[2], 520.0, 420.0)
            self.assertIsNone(tr.end_segment(520.0))

            self.assertEqual(len(tr.records), 2)
            lines = csv_path.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(lines), 3)
            self.assertIn("scenario", lines[0])
            self.assertIn("办公生产力", lines[1])
            self.assertIn("网页浏览", lines[2])

            self.assertAlmostEqual(tr.records[0]["actual_s"], 240.0)
            self.assertAlmostEqual(tr.records[0]["drop_percent"], 5.0, places=2)
            self.assertAlmostEqual(tr.records[0]["avg_power_w"], 13.0, places=2)
            self.assertAlmostEqual(tr.records[1]["started_elapsed_s"], 240.0)

            st = tr.stats()
            self.assertEqual([x["key"] for x in st], ["office", "web"])
            self.assertEqual(st[0]["segments"], 1)
            self.assertAlmostEqual(st[0]["total_s"], 240.0)
            self.assertAlmostEqual(st[1]["drop_percent"], 3.0, places=2)

    def test_stats_aggregate_same_scenario(self):
        segs = sim_segments()
        tr = ScenarioTracker(None)
        for i in range(2):   # 两轮里的办公生产力
            base = i * 200.0
            tr.begin(i + 1, 1, 4, segs[0], base, i * 200.0)
            tr.sample(self._r(base, 90.0 - i * 5.0, 12.0))
            tr.sample(self._r(base + 60.0, 88.0 - i * 5.0, 16.0))
            tr.end_segment(base + 60.0)
        st = tr.stats()
        self.assertEqual(len(st), 1)
        self.assertEqual(st[0]["segments"], 2)
        self.assertAlmostEqual(st[0]["total_s"], 120.0)
        self.assertAlmostEqual(st[0]["drop_percent"], 4.0, places=2)
        self.assertAlmostEqual(st[0]["avg_power_w"], 14.0, places=2)


if __name__ == "__main__":
    unittest.main()
