"""真实应用混合场景单元测试：场景调度 / 记录与统计（不依赖真实负载与真实电池）。"""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from battlab.readings import Reading
from battlab.scenario import (
    DEFAULT_ROUND_MINUTES, ScenarioTracker, real_scenario_brief, real_segments,
)


class TestRealSchedule(unittest.TestCase):
    def test_default_schedule(self):
        self.assertEqual(DEFAULT_ROUND_MINUTES, 13.0)
        segs = real_segments()
        self.assertEqual([s["key"] for s in segs], ["office", "web", "video", "chat"])
        self.assertEqual([s["label"] for s in segs],
                         ["办公生产力", "网页浏览", "视频播放", "社交 / 会议"])
        self.assertEqual([s["real"] for s in segs], ["office", "web", "video", "net"])
        self.assertAlmostEqual(sum(s["seconds"] for s in segs), 780.0, places=1)
        self.assertAlmostEqual(sum(s["minutes"] for s in segs), 13.0, places=2)

    def test_minutes_map(self):
        segs = real_segments(13, {"office": 5, "web": 5, "video": 5, "chat": 1})
        self.assertEqual([s["minutes"] for s in segs], [5.0, 5.0, 5.0, 1.0])
        self.assertEqual([s["real"] for s in segs], ["office", "web", "video", "net"])

    def test_scale_and_clamp(self):
        segs = real_segments(2.6)
        self.assertAlmostEqual(sum(s["seconds"] for s in segs), 156.0, places=1)
        tiny = real_segments(0.0001)             # 过小会被钳制到下限
        self.assertGreater(min(s["seconds"] for s in tiny), 0.0)
        big = real_segments(99999)               # 过大被钳制到上限 240 分钟
        self.assertAlmostEqual(sum(s["seconds"] for s in big), 240 * 60.0, places=0)

    def test_brief(self):
        brief = real_scenario_brief(13)
        self.assertIn("每轮 13 分钟", brief)
        self.assertIn("办公生产力 4 分钟（Office）", brief)
        self.assertIn("社交 / 会议 2 分钟（网络）", brief)


class TestTracker(unittest.TestCase):
    @staticmethod
    def _r(ts, pct, power):
        return Reading(ts=ts, percent=pct, power_w=power, present=True,
                       discharging=True, ac_online=False)

    def test_records_csv_and_stats(self):
        segs = real_segments()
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
        segs = real_segments()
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
