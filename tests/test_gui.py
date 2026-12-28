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

# 单元测试不真正调用 WMI / PowerShell 改屏幕亮度（默认开启亮度固定会触发）：
# 模块级统一替换为“设备不支持”，需要验证成功路径的用例在测试内再 mock 覆盖。
_BRIGHT_PATCHES = []


class FakeRealLoad:
    """假真实负载：不启动浏览器 / Office / 视频 / 网络，只记录 start/stop。"""

    def __init__(self, kind="net", **kw):
        self.kind = kind
        self.error = None
        self.detail = f"假 {kind} 负载运行中"
        self.started = False
        self.stopped = False
        self.active = False

    def start(self):
        self.started = True
        self.active = True
        return self

    def stop(self):
        self.stopped = True
        self.active = False


def _fake_real_load(kind, **kw):
    return FakeRealLoad(kind)


def setUpModule():
    for target, ret in (
        ("battlab.monitor.set_brightness_keep", (False, "测试环境跳过亮度控制", None)),
        ("battlab.monitor.set_brightness", (False, "测试环境跳过亮度控制")),
        ("battlab.monitor.get_brightness", None),
    ):
        p = mock.patch(target, return_value=ret)
        p.start()
        _BRIGHT_PATCHES.append(p)
    # 不真正启动真实应用负载（浏览器 / Office / 视频 / 网络）
    for target in ("battlab.gui.make_real_load", "battlab.scenario.make_real_load"):
        p = mock.patch(target, side_effect=_fake_real_load)
        p.start()
        _BRIGHT_PATCHES.append(p)


def tearDownModule():
    while _BRIGHT_PATCHES:
        _BRIGHT_PATCHES.pop().stop()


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
        r = api.test_start({"profile": "real_net"})
        self.assertFalse(r["ok"])
        self.assertIn("未检测到电池", r["error"])

    def test_rejects_when_ac_online(self):
        api = make_api(FakeProvider(ac=True))
        r = api.test_start({"profile": "real_net"})
        self.assertFalse(r["ok"])
        self.assertIn("电源", r["error"])

    def test_rejects_second_start_while_running(self):
        api = make_api(FakeProvider())
        api.test["status"] = "running"
        r = api.test_start({"profile": "real_net"})
        self.assertFalse(r["ok"])
        self.assertIn("正在进行", r["error"])

    def test_full_test_flow(self):
        fake = FakeProvider(start=100.0, step=2.0)
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(gui, "RUNS_DIR", Path(tmp)):
                api = make_api(fake)
                r = api.test_start({"profile": "real_net", "interval": 1, "stop_at": 95,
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

                # 真实负载：日志与 meta 都有记录
                self.assertTrue(any("真实负载：" in ln for ln in api.test["log"]))
                meta_file = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
                self.assertEqual(meta_file["mode"], "real")
                self.assertEqual(meta_file["gfx"], "real")
                self.assertIn("真实", meta_file["gfx_desc"])

                # 再测一次：重置回空闲（日志一并清空）
                self.assertEqual(api.test_reset()["ok"], True)
                self.assertEqual(api.test["status"], "idle")
                self.assertIsNone(api.test["result"])

    def test_manual_stop(self):
        fake = FakeProvider(start=100.0, step=0.01)   # 几乎不掉电，靠手动停
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(gui, "RUNS_DIR", Path(tmp)):
                api = make_api(fake)
                r = api.test_start({"profile": "real_net", "interval": 0.02, "stop_at": 1})
                self.assertTrue(r["ok"])
                time.sleep(0.08)
                api.test_stop()
                api.test["thread"].join(timeout=20)
                self.assertEqual(api.test["status"], "done")
                self.assertEqual(api.test["result"]["stop_status"], "interrupted")


class TestLowBatteryStop(unittest.TestCase):
    def test_normalize_low_battery_stop(self):
        c = gui.GuiApi._normalize_config({"profile": "real_net", "stop_at": 10})
        self.assertTrue(c["low_batt_stop"])
        for prof in ("real", "real_video", "real_web", "real_office", "real_net"):
            c = gui.GuiApi._normalize_config({"profile": prof, "low_batt_stop": False})
            self.assertIs(c["low_batt_stop"], False, prof)
        c = gui.GuiApi._normalize_config({"profile": "real", "low_batt_stop": "false"})
        self.assertIs(c["low_batt_stop"], False)
        c = gui.GuiApi._normalize_config({"profile": "real", "low_batt_stop": "1"})
        self.assertIs(c["low_batt_stop"], True)

    def test_disabled_runs_until_empty(self):
        fake = FakeProvider(start=8.0, step=2.0)     # 8 → 6 → 4 → 2 → 0
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(gui, "RUNS_DIR", Path(tmp)):
                api = make_api(fake)
                r = api.test_start({"profile": "real_net", "interval": 0.02, "stop_at": 5,
                                    "low_batt_stop": False, "name": "关闭低电量停止"})
                self.assertTrue(r["ok"], r)
                api.test["thread"].join(timeout=15)
                self.assertEqual(api.test["status"], "done")
                res = api.test["result"]
                self.assertEqual(res["stop_status"], "completed")
                self.assertIn("耗尽", res["stop_reason"])
                self.assertIs(api.live()["test"]["low_batt_stop"], False)
                self.assertTrue(any("低电量自动停止已关闭" in ln for ln in api.test["log"]))
                rd = Path(tmp) / res["run_id"]
                meta = json.loads((rd / "meta.json").read_text(encoding="utf-8"))
                self.assertIs(meta["low_batt_stop"], False)
                html = (rd / "report.html").read_text(encoding="utf-8")
                self.assertIn("未启用低电量自动停止", html)

    def test_enabled_stops_at_threshold(self):
        fake = FakeProvider(start=8.0, step=2.0)     # 8 → 6 → 4（≤5 停）
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(gui, "RUNS_DIR", Path(tmp)):
                api = make_api(fake)
                r = api.test_start({"profile": "real_net", "interval": 0.02, "stop_at": 5})
                self.assertTrue(r["ok"], r)
                api.test["thread"].join(timeout=15)
                res = api.test["result"]
                self.assertEqual(res["stop_status"], "completed")
                self.assertIn("电量已降至", res["stop_reason"])
                self.assertIs(api.live()["test"]["low_batt_stop"], True)


class TestKeepAwakeConfig(unittest.TestCase):
    def test_keep_awake_flags(self):
        from battlab.monitor import KeepAwake
        self.assertEqual(
            KeepAwake().flags(),
            KeepAwake._ES_CONTINUOUS | KeepAwake._ES_SYSTEM_REQUIRED | KeepAwake._ES_DISPLAY_REQUIRED,
        )
        self.assertEqual(
            KeepAwake(prevent_display=False).flags(),
            KeepAwake._ES_CONTINUOUS | KeepAwake._ES_SYSTEM_REQUIRED,
        )

    def test_keep_awake_calls(self):
        from battlab.monitor import KeepAwake
        calls = []
        fake_k32 = mock.Mock()
        fake_k32.SetThreadExecutionState.side_effect = lambda f: calls.append(f)
        with mock.patch("battlab.monitor.platform.system", return_value="Windows"), \
                mock.patch("ctypes.windll", mock.Mock(kernel32=fake_k32), create=True):
            with KeepAwake(enabled=True, prevent_display=True) as k:
                self.assertTrue(k._active)
            self.assertEqual(calls, [0x80000003, 0x80000000])
            calls.clear()
            with KeepAwake(enabled=False) as k2:
                self.assertFalse(k2._active)
            self.assertEqual(calls, [])
            calls.clear()
            with KeepAwake(enabled=True, prevent_display=False):
                pass
            self.assertEqual(calls, [0x80000001, 0x80000000])

    def test_normalize_keep_awake(self):
        for prof in ("real", "real_video", "real_web", "real_office", "real_net"):
            c = gui.GuiApi._normalize_config({"profile": prof})
            self.assertIs(c["keep_awake"], True, prof)
            c = gui.GuiApi._normalize_config({"profile": prof, "keep_awake": False})
            self.assertIs(c["keep_awake"], False, prof)
        c = gui.GuiApi._normalize_config({"profile": "real", "keep_awake": "false"})
        self.assertIs(c["keep_awake"], False)
        c = gui.GuiApi._normalize_config({"profile": "real", "keep_awake": "1"})
        self.assertIs(c["keep_awake"], True)

    def test_disabled_logged_and_meta(self):
        fake = FakeProvider(start=8.0, step=2.0)
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(gui, "RUNS_DIR", Path(tmp)):
                api = make_api(fake)
                r = api.test_start({"profile": "real_net", "interval": 0.02, "stop_at": 5,
                                    "keep_awake": False})
                self.assertTrue(r["ok"], r)
                api.test["thread"].join(timeout=15)
                self.assertIs(api.live()["test"]["keep_awake"], False)
                self.assertTrue(any("已关闭「阻止睡眠和黑屏」" in ln for ln in api.test["log"]))
                rd = Path(tmp) / api.test["result"]["run_id"]
                meta = json.loads((rd / "meta.json").read_text(encoding="utf-8"))
                self.assertIs(meta["keep_awake"], False)

    def test_enabled_by_default_logged(self):
        fake = FakeProvider(start=8.0, step=2.0)
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(gui, "RUNS_DIR", Path(tmp)):
                api = make_api(fake)
                r = api.test_start({"profile": "real_net", "interval": 0.02, "stop_at": 5})
                self.assertTrue(r["ok"], r)
                api.test["thread"].join(timeout=15)
                self.assertIs(api.live()["test"]["keep_awake"], True)
                self.assertTrue(any("阻止系统睡眠和黑屏" in ln for ln in api.test["log"]))
                rd = Path(tmp) / api.test["result"]["run_id"]
                meta = json.loads((rd / "meta.json").read_text(encoding="utf-8"))
                self.assertIs(meta["keep_awake"], True)


class TestBrightnessConfig(unittest.TestCase):
    def test_normalize_brightness(self):
        for prof in ("real", "real_video", "real_web", "real_office", "real_net"):
            c = gui.GuiApi._normalize_config({"profile": prof})
            self.assertIs(c["fix_brightness"], True, prof)
            self.assertEqual(c["brightness"], 80, prof)
            c = gui.GuiApi._normalize_config(
                {"profile": prof, "fix_brightness": False, "brightness": 55})
            self.assertIs(c["fix_brightness"], False, prof)
            self.assertEqual(c["brightness"], 55, prof)
        c = gui.GuiApi._normalize_config({"profile": "real", "fix_brightness": "false"})
        self.assertIs(c["fix_brightness"], False)
        c = gui.GuiApi._normalize_config({"profile": "real", "brightness": 150})
        self.assertEqual(c["brightness"], 100)
        c = gui.GuiApi._normalize_config({"profile": "real", "brightness": -5})
        self.assertEqual(c["brightness"], 0)
        c = gui.GuiApi._normalize_config({"profile": "real", "brightness": "abc"})
        self.assertEqual(c["brightness"], 80)

    def test_brightness_lock_disabled(self):
        from battlab.monitor import BrightnessLock
        with mock.patch("battlab.monitor.set_brightness_keep") as keep, \
                mock.patch("battlab.monitor.set_brightness") as sb:
            with BrightnessLock(level=70, enabled=False) as b:
                self.assertFalse(b.ok)
                self.assertFalse(b._active)
            keep.assert_not_called()
            sb.assert_not_called()

    def test_brightness_lock_apply_and_restore(self):
        from battlab.monitor import BrightnessLock
        calls = []

        def fake_set(level):
            calls.append(level)
            return True, "已设置亮度"

        with mock.patch("battlab.monitor.set_brightness_keep",
                        return_value=(True, "已设置亮度", 45)) as keep, \
                mock.patch("battlab.monitor.set_brightness", side_effect=fake_set):
            with BrightnessLock(level=70, enabled=True, reapply_seconds=60) as b:
                self.assertTrue(b.ok)
                self.assertEqual(b.original, 45)
                keep.assert_called_once_with(70)
            self.assertEqual(calls, [45])   # 退出时恢复原亮度

    def test_brightness_lock_same_level_no_restore(self):
        from battlab.monitor import BrightnessLock
        calls = []
        with mock.patch("battlab.monitor.set_brightness_keep",
                        return_value=(True, "已设置亮度", 70)), \
                mock.patch("battlab.monitor.set_brightness",
                           side_effect=lambda lv: (calls.append(lv) or (True, "已设置亮度"))):
            with BrightnessLock(level=70, enabled=True, reapply_seconds=60):
                pass
        self.assertEqual(calls, [])

    def test_brightness_default_logged_and_meta(self):
        fake = FakeProvider(start=8.0, step=2.0)
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(gui, "RUNS_DIR", Path(tmp)), \
                    mock.patch("battlab.monitor.set_brightness_keep",
                               return_value=(True, "已设置亮度", 55)), \
                    mock.patch("battlab.monitor.set_brightness", return_value=(True, "已设置亮度")):
                api = make_api(fake)
                r = api.test_start({"profile": "real_net", "interval": 0.02, "stop_at": 5})
                self.assertTrue(r["ok"], r)
                api.test["thread"].join(timeout=15)
                t = api.live()["test"]
                self.assertIs(t["fix_brightness"], True)
                self.assertEqual(t["brightness"], 80)
                self.assertTrue(any("屏幕亮度已固定为 80%" in ln for ln in api.test["log"]),
                                api.test["log"])
                rd = Path(tmp) / api.test["result"]["run_id"]
                meta = json.loads((rd / "meta.json").read_text(encoding="utf-8"))
                self.assertIs(meta["fix_brightness"], True)
                self.assertEqual(meta["brightness"], 80)

    def test_brightness_disabled_logged_and_meta(self):
        fake = FakeProvider(start=8.0, step=2.0)
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(gui, "RUNS_DIR", Path(tmp)):
                api = make_api(fake)
                r = api.test_start({"profile": "real_net", "interval": 0.02, "stop_at": 5,
                                    "fix_brightness": False})
                self.assertTrue(r["ok"], r)
                api.test["thread"].join(timeout=15)
                t = api.live()["test"]
                self.assertIs(t["fix_brightness"], False)
                self.assertTrue(any("已关闭「固定屏幕亮度」" in ln for ln in api.test["log"]),
                                api.test["log"])
                rd = Path(tmp) / api.test["result"]["run_id"]
                meta = json.loads((rd / "meta.json").read_text(encoding="utf-8"))
                self.assertIs(meta["fix_brightness"], False)
                self.assertIsNone(meta["brightness"])

    def test_brightness_unsupported_still_runs(self):
        """设备不支持亮度控制时只记日志，测试照常完成。"""
        fake = FakeProvider(start=8.0, step=2.0)
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(gui, "RUNS_DIR", Path(tmp)):
                api = make_api(fake)
                r = api.test_start({"profile": "real_net", "interval": 0.02, "stop_at": 5})
                self.assertTrue(r["ok"], r)
                api.test["thread"].join(timeout=15)
                self.assertEqual(api.test["status"], "done")
                self.assertTrue(any("屏幕亮度固定失败" in ln for ln in api.test["log"]),
                                api.test["log"])


class TestSysInfo(unittest.TestCase):
    def test_cpu_frequency(self):
        from battlab.sysinfo import cpu_frequency_mhz
        v = cpu_frequency_mhz()
        if v is not None:
            self.assertGreater(v, 100.0)
            self.assertLess(v, 20000.0)

    def test_screen_refresh(self):
        from battlab.sysinfo import screen_refresh_hz
        v = screen_refresh_hz()
        if v is not None:
            self.assertIsInstance(v, int)
            self.assertGreaterEqual(v, 20)
            self.assertLessEqual(v, 1000)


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
        r = api.test_start({"profile": "real_net"})
        self.assertFalse(r["ok"])
        self.assertIn("未检测到电池", r["error"])
        self.assertIn("跳过电池检测", r["error"])

    def test_virtual_test_flow_and_reset(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(gui, "RUNS_DIR", Path(tmp)):
                api = make_api(NoBatteryProvider())
                self.assertTrue(api.set_virtual_battery(True)["ok"])
                api.provider.SPEED = 120.0        # 测试用加速：每秒真实时间少约 0.6% 电量
                r = api.test_start({"profile": "real_net", "interval": 1, "stop_at": 5})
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


class TestRealMixedMode(unittest.TestCase):
    def test_normalize_real_mixed_config(self):
        api = make_api(NoBatteryProvider())
        norm = api._normalize_config
        c = norm({"profile": "real"})
        self.assertEqual(c["profile"], "real")
        self.assertEqual(c["mode"], "real")
        self.assertEqual(c["gfx"], "real")
        self.assertEqual(c["gfx_level"], "real")
        self.assertAlmostEqual(c["round_minutes"], 13.0)
        self.assertIn("办公生产力", c["sim_brief"])
        self.assertIn("随场景切换", c["gfx_desc"])
        self.assertEqual(c["seg_minutes"], {"office": 5.0, "web": 5.0, "video": 5.0, "chat": 1.0})
        # 旧的 gfx / round_minutes 字段不再影响真实场景
        c2 = norm({"profile": "real", "gfx": "off", "round_minutes": 0.5})
        self.assertEqual(c2["gfx"], "real")
        self.assertEqual(c2["mode"], "real")

    def test_real_mixed_flow(self):
        fake = FakeProvider(start=100.0, step=2.0)
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(gui, "RUNS_DIR", Path(tmp)):
                api = make_api(fake)
                r = api.test_start({"profile": "real",
                                    "seg_minutes": {"office": 0.02, "web": 0.02, "video": 0.02, "chat": 0.02},
                                    "interval": 1, "stop_at": 90})
                self.assertTrue(r["ok"], r)
                api.test["thread"].join(timeout=25)

                self.assertEqual(api.test["status"], "done")
                res = api.test["result"]
                self.assertEqual(res["stop_status"], "completed")
                self.assertTrue(res["summary"]["ok"], res["summary"])

                run_dir = Path(tmp) / res["run_id"]
                for name in ("rounds.csv", "meta.json", "summary.json", "report.html"):
                    self.assertTrue((run_dir / name).exists(), name)

                summary = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
                keys = [s["key"] for s in summary["scenarios"]]
                self.assertGreaterEqual(len(keys), 2)
                self.assertIn("office", keys)
                self.assertIn("web", keys)

                meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
                self.assertEqual(meta["mode"], "real")
                self.assertEqual(meta["gfx"], "real")
                self.assertIn("随场景切换", meta["gfx_desc"])
                self.assertEqual(meta["sim"]["mode"], "real")
                self.assertEqual(len(meta["sim"]["schedule"]), 4)
                self.assertEqual(meta["sim"]["schedule"][1]["real"], "web")

                rounds_csv = (run_dir / "rounds.csv").read_text(encoding="utf-8").strip().splitlines()
                self.assertGreaterEqual(len(rounds_csv), 3)
                self.assertIn("scenario", rounds_csv[0])

                html = (run_dir / "report.html").read_text(encoding="utf-8")
                self.assertIn("真实场景统计", html)
                self.assertIn("办公生产力", html)

                log = "\n".join(api.test["log"])
                self.assertIn("真实应用混合场景", log)
                self.assertIn("第 1 轮", log)
                self.assertIn("真实负载：假 office 负载运行中", log)

                # 复位清空场景进度
                self.assertTrue(api.test_reset()["ok"])
                self.assertIsNone(api.test["sim"])

    def test_mixed_state_visible_while_running(self):
        fake = FakeProvider(start=100.0, step=0.01)   # 几乎不掉电，靠手动停
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(gui, "RUNS_DIR", Path(tmp)):
                api = make_api(fake)
                r = api.test_start({"profile": "real",
                                    "seg_minutes": {"office": 0.05, "web": 0.05, "video": 0.05, "chat": 0.05},
                                    "interval": 1, "stop_at": 5})
                self.assertTrue(r["ok"], r)
                time.sleep(1.4)
                state = api.live()["test"]["sim"]
                self.assertIsNotNone(state)
                self.assertIn("label", state)
                self.assertEqual(state["count"], 4)
                self.assertGreaterEqual(state["index"], 1)
                self.assertEqual(state["mode"], "real")
                self.assertIn("假 ", state["detail"])
                api.test_stop()
                api.test["thread"].join(timeout=25)
                self.assertEqual(api.test["result"]["stop_status"], "interrupted")


class TestProfileFallback(unittest.TestCase):
    def test_legacy_profiles_fall_back_to_real(self):
        api = make_api(NoBatteryProvider())
        norm = api._normalize_config
        for legacy in ("office", "idle", "heavy", "light", "custom", "sim"):
            c = norm({"profile": legacy})
            self.assertEqual(c["profile"], "real", legacy)
            self.assertEqual(c["mode"], "real", legacy)
            self.assertEqual(c["gfx"], "real", legacy)
            self.assertIn("随场景切换", c["gfx_desc"], legacy)
        c = norm({"profile": "real_net", "gfx": "bogus"})
        self.assertEqual(c["profile"], "real_net")
        self.assertEqual(c["gfx"], "real")
        self.assertEqual(c["real_kind"], "net")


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
