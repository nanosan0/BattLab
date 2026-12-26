"""GUI 后端测试：GuiApi（状态整形 / 测试线程 / 报告管理）与 HTTP 层。

不启动浏览器窗口：用假数据源直接验证后端逻辑。
"""
import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from battlab import gui
from battlab.readings import Reading


class FakeProvider:
    """模拟电池：每次 read() 电量下降 step。"""

    def __init__(self, start=100.0, step=2.0, ac=False):
        self.pct = start
        self.step = step
        self.ac = ac

    def read(self):
        r = Reading(
            ts=0.0, percent=self.pct, ac_online=self.ac,
            charging=False, discharging=not self.ac,
            power_w=12.0, voltage_v=11.4, current_a=1.05,
            remaining_wh=50.0 * self.pct / 100.0, full_charge_wh=50.0,
            design_wh=60.0, cycle_count=100, temp_c=35.0,
            present=True, source="fake",
        )
        self.pct = max(0.0, self.pct - self.step)
        return r

    def static_info(self):
        return {
            "design_wh": 60.0, "full_charge_wh": 50.0, "cycle_count": 100,
            "manufacturer": "Fake", "model": "FB-1", "chemistry": 5,
            "chemistry_desc": "锂离子 (Li-ion)",
        }


class NoBatteryProvider:
    def read(self):
        return Reading(ts=0.0, present=False, ac_online=True, source="fake")

    def static_info(self):
        return {"design_wh": None, "full_charge_wh": None, "cycle_count": None,
                "manufacturer": None, "model": None, "chemistry": None, "chemistry_desc": None}


def make_api(provider):
    with mock.patch.object(gui, "create_provider", lambda: provider):
        return gui.GuiApi()


class TestLive(unittest.TestCase):
    def test_live_without_battery(self):
        api = make_api(NoBatteryProvider())
        api.latest = api.provider.read()
        s = api.live()
        self.assertFalse(s["battery"]["present"])
        self.assertEqual(s["battery"]["status"], "nobattery")
        self.assertEqual(s["battery"]["percent"], None)
        self.assertEqual(s["monitor"]["points"], [])
        self.assertEqual(s["test"]["status"], "idle")

    def test_live_with_battery(self):
        api = make_api(FakeProvider())
        api.latest = api.provider.read()
        api.static = api.provider.static_info()
        s = api.live()
        b = s["battery"]
        self.assertTrue(b["present"])
        self.assertEqual(b["status"], "discharging")
        self.assertAlmostEqual(b["percent"], 100.0, places=1)
        self.assertAlmostEqual(b["health_pct"], 83.3, places=1)   # 50 / 60
        self.assertAlmostEqual(b["eta_min"], 250.0, places=0)     # 50Wh / 12W = 250min
        self.assertEqual(b["cycle_count"], 100)

    def test_live_is_json_serializable(self):
        api = make_api(FakeProvider())
        api.latest = api.provider.read()
        text = json.dumps(api.live(), ensure_ascii=False, allow_nan=False)
        self.assertIn("battery", text)


class TestTestFlow(unittest.TestCase):
    def test_rejects_without_battery(self):
        api = make_api(NoBatteryProvider())
        r = api.test_start({"profile": "idle"})
        self.assertFalse(r["ok"])
        self.assertIn("未检测到电池", r["error"])

    def test_rejects_when_ac_online(self):
        api = make_api(FakeProvider(ac=True))
        r = api.test_start({"profile": "idle"})
        self.assertFalse(r["ok"])
        self.assertIn("电源", r["error"])

    def test_rejects_second_start_while_running(self):
        api = make_api(FakeProvider())
        api.test["status"] = "running"
        r = api.test_start({"profile": "idle"})
        self.assertFalse(r["ok"])
        self.assertIn("正在进行", r["error"])

    def test_full_test_flow(self):
        fake = FakeProvider(start=100.0, step=2.0)
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(gui, "RUNS_DIR", Path(tmp)):
                api = make_api(fake)
                r = api.test_start({"profile": "idle", "interval": 1, "stop_at": 95,
                                    "name": "GUI 测试", "note": "单元测试"})
                self.assertTrue(r["ok"], r)
                th = api.test["thread"]
                th.join(timeout=20)

                self.assertEqual(api.test["status"], "done")
                res = api.test["result"]
                self.assertEqual(res["stop_status"], "completed")
                sm = res["summary"]
                self.assertTrue(sm["ok"])
                self.assertIsNotNone(sm["recommended_min"])
                self.assertTrue(any("开始测试" in ln for ln in api.test["log"]))

                run_dir = Path(tmp) / res["run_id"]
                for name in ("data.csv", "meta.json", "summary.json", "report.html"):
                    self.assertTrue((run_dir / name).exists(), name)

                # 报告列表 / 详情
                reports = api.list_reports()
                self.assertEqual(len(reports), 1)
                self.assertEqual(reports[0]["name"], "GUI 测试")
                self.assertTrue(reports[0]["ok"])
                detail = api.report_detail(res["run_id"])
                self.assertTrue(detail["ok"])
                self.assertTrue(detail["summary"]["ok"])
                self.assertEqual(detail["meta"]["note"], "单元测试")

                # idle 场景默认关闭图形负载：日志与 meta 都有记录
                self.assertTrue(any("图形负载：关闭" in ln for ln in api.test["log"]))
                meta_file = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
                self.assertEqual(meta_file["gfx"], "off")
                self.assertIn("关闭", meta_file["gfx_desc"])

                # 再测一次：重置回空闲（日志一并清空）
                self.assertEqual(api.test_reset()["ok"], True)
                self.assertEqual(api.test["status"], "idle")
                self.assertIsNone(api.test["result"])

    def test_manual_stop(self):
        fake = FakeProvider(start=100.0, step=0.01)   # 几乎不掉电，靠手动停
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(gui, "RUNS_DIR", Path(tmp)):
                api = make_api(fake)
                r = api.test_start({"profile": "idle", "interval": 0.02, "stop_at": 1})
                self.assertTrue(r["ok"])
                time.sleep(0.08)
                api.test_stop()
                api.test["thread"].join(timeout=20)
                self.assertEqual(api.test["status"], "done")
                self.assertEqual(api.test["result"]["stop_status"], "interrupted")


class TestReportsAndSafety(unittest.TestCase):
    def test_path_traversal_rejected(self):
        api = make_api(NoBatteryProvider())
        for bad in ("../x", "..\\x", "a/b", "a\\b", "", ".."):
            self.assertFalse(api.report_detail(bad)["ok"], bad)
            self.assertFalse(api.open_report(bad)["ok"], bad)
            self.assertFalse(api.open_folder(bad)["ok"], bad)

    def test_make_demo_and_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(gui, "RUNS_DIR", Path(tmp)):
                api = make_api(NoBatteryProvider())
                r = api.make_demo()
                self.assertTrue(r["ok"], r)
                self.assertTrue((Path(tmp) / "demo-latest" / "report.html").exists())
                reports = api.list_reports()
                self.assertEqual(len(reports), 1)
                self.assertTrue(reports[0]["demo"])
                self.assertAlmostEqual(reports[0]["estimate_min"], 267.0, delta=20)
                detail = api.report_detail("demo-latest")
                self.assertTrue(detail["ok"])
                self.assertTrue(detail["summary"]["ok"])


class TestVirtualBatteryMode(unittest.TestCase):
    def test_toggle_and_live(self):
        api = make_api(NoBatteryProvider())
        self.assertFalse(api.live()["virtual"])
        r = api.set_virtual_battery(True)
        self.assertTrue(r["ok"], r)
        s = api.live()
        self.assertTrue(s["virtual"])
        b = s["battery"]
        self.assertTrue(b["present"])
        self.assertTrue(b["simulated"])
        self.assertEqual(b["status"], "discharging")
        self.assertIn("虚拟", b["status_text"])
        self.assertAlmostEqual(b["percent"], 100.0, places=0)
        self.assertAlmostEqual(b["health_pct"], 90.0, places=1)
        self.assertEqual(b["cycle_count"], gui.VirtualBattery.CYCLE_COUNT)

        # 关掉后恢复真实数据源（无电池）
        self.assertTrue(api.set_virtual_battery(False)["ok"])
        s2 = api.live()
        self.assertFalse(s2["virtual"])
        self.assertFalse(s2["battery"]["present"])

    def test_toggle_rejected_while_running(self):
        api = make_api(NoBatteryProvider())
        api.test["status"] = "running"
        r = api.set_virtual_battery(True)
        self.assertFalse(r["ok"])
        self.assertIn("测试进行中", r["error"])

    def test_no_battery_error_mentions_option(self):
        api = make_api(NoBatteryProvider())
        r = api.test_start({"profile": "idle"})
        self.assertFalse(r["ok"])
        self.assertIn("未检测到电池", r["error"])
        self.assertIn("跳过电池检测", r["error"])

    def test_virtual_test_flow_and_reset(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(gui, "RUNS_DIR", Path(tmp)):
                api = make_api(NoBatteryProvider())
                self.assertTrue(api.set_virtual_battery(True)["ok"])
                api.provider.SPEED = 120.0        # 测试用加速：每秒真实时间少约 0.6% 电量
                r = api.test_start({"profile": "idle", "interval": 1, "stop_at": 5})
                self.assertTrue(r["ok"], r)
                time.sleep(3.3)                   # 让测试线程采到 4 个点再手动停止
                api.test_stop()
                api.test["thread"].join(timeout=25)

                self.assertEqual(api.test["status"], "done")
                res = api.test["result"]
                self.assertTrue(res["simulated"])
                self.assertEqual(res["stop_status"], "interrupted")
                self.assertTrue(res["summary"]["ok"], res["summary"])

                run_dir = Path(tmp) / res["run_id"]
                meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
                self.assertTrue(meta["simulated"])
                self.assertEqual(meta["source"], "gui-virtual")
                self.assertIn("虚拟电池", meta["name"])
                html = (run_dir / "report.html").read_text(encoding="utf-8")
                self.assertIn("虚拟电池（模拟数据）", html)
                self.assertTrue(any("跳过电池检测" in ln for ln in api.test["log"]))

                reports = api.list_reports()
                self.assertEqual(len(reports), 1)
                self.assertTrue(reports[0]["simulated"])
                detail = api.report_detail(res["run_id"])
                self.assertTrue(detail["meta"]["simulated"])

                # 复位：虚拟电池重新充满，可再测一次
                self.assertEqual(api.test_reset()["ok"], True)
                self.assertEqual(api.test["status"], "idle")
                self.assertAlmostEqual(api.live()["battery"]["percent"], 100.0, places=0)


class TestGfxConfig(unittest.TestCase):
    def test_normalize_gfx(self):
        api = make_api(NoBatteryProvider())
        norm = api._normalize_config
        self.assertEqual(norm({"profile": "office"})["gfx"], "auto")
        self.assertEqual(norm({"profile": "office"})["gfx_level"], "medium")
        self.assertEqual(norm({"profile": "office", "gfx": "heavy"})["gfx_level"], "heavy")
        self.assertEqual(norm({"profile": "heavy", "gfx": "off"})["gfx_level"], "off")
        self.assertEqual(norm({"profile": "light", "gfx": "auto"})["gfx_level"], "light")
        self.assertEqual(norm({"profile": "idle", "gfx": "bogus"})["gfx"], "auto")
        self.assertIn("中度", norm({"profile": "office"})["gfx_desc"])


class TestMonitor(unittest.TestCase):
    def test_toggle(self):
        api = make_api(FakeProvider())
        self.assertFalse(api.live()["monitor"]["running"])
        api.monitor_start()
        self.assertTrue(api.live()["monitor"]["running"])
        api.monitor_stop()
        self.assertFalse(api.live()["monitor"]["running"])
        api.monitor["points"].append([0.0, 50.0, 10.0])
        api.monitor_clear()
        self.assertEqual(api.live()["monitor"]["points"], [])


if __name__ == "__main__":
    unittest.main()
