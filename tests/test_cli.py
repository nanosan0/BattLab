"""CLI 集成测试：用假数据源把 test → 采样 → 分析 → 报告 整条链路跑通。"""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from battlab import cli
from battlab.readings import Reading

# 单元测试不真正调用 WMI / PowerShell 改屏幕亮度
_BRIGHT_PATCHES = []


class FakeRealLoad:
    """假真实负载：不启动 Office / Edge / 视频窗口，只记录 start/stop。"""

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
    for target in ("battlab.cli.make_real_load", "battlab.scenario.make_real_load"):
        p = mock.patch(target, side_effect=_fake_real_load)
        p.start()
        _BRIGHT_PATCHES.append(p)


def tearDownModule():
    while _BRIGHT_PATCHES:
        _BRIGHT_PATCHES.pop().stop()


class FakeProvider:
    """模拟一块电池：每次读取电量下降 2%。"""

    def __init__(self, start=100.0, step=2.0, ac=False):
        self.pct = start
        self.step = step
        self.ac = ac
        self.full = 50.0
        self.design = 60.0

    def read(self):
        r = Reading(
            ts=0.0,
            percent=self.pct,
            ac_online=self.ac,
            charging=False,
            discharging=not self.ac,
            power_w=12.0,
            voltage_v=11.4,
            current_a=12.0 / 11.4,
            remaining_wh=self.full * self.pct / 100.0,
            full_charge_wh=self.full,
            design_wh=self.design,
            cycle_count=100,
            temp_c=35.0,
            present=True,
            source="fake",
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


def _run(argv):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = cli.main(argv)
    return code, buf.getvalue()


class TestTestFlow(unittest.TestCase):
    def test_full_test_flow(self):
        fake = FakeProvider()
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(cli, "create_provider", lambda: fake):
                code, out = _run(["test", "--profile", "real_net", "-i", "0.01",
                                  "--stop-at", "90", "--out", tmp, "--name", "集成测试"])
            self.assertEqual(code, 0)
            dirs = [p for p in Path(tmp).iterdir() if p.is_dir()]
            self.assertEqual(len(dirs), 1)
            rd = dirs[0]
            for name in ("data.csv", "meta.json", "summary.json", "report.html"):
                self.assertTrue((rd / name).exists(), name)

            data = (rd / "data.csv").read_text(encoding="utf-8").strip().splitlines()
            n = len(data) - 1
            self.assertGreaterEqual(n, 4)                   # 每次采样下降 2%，停在 90%
            last_percent = float(data[-1].split(",")[2])
            self.assertAlmostEqual(last_percent, 90.0, places=2)

            html = (rd / "report.html").read_text(encoding="utf-8")
            self.assertIn("集成测试", html)
            self.assertIn("电量曲线", html)
            self.assertIn("预计续航", out)

            # report 子命令能从运行目录重新生成
            code2, out2 = _run(["report", str(rd)])
            self.assertEqual(code2, 0)
            self.assertIn("预计续航", out2)

    def test_no_low_battery_stop_runs_to_empty(self):
        fake = FakeProvider(start=8.0, step=2.0)
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(cli, "create_provider", lambda: fake):
                code, out = _run(["test", "--profile", "real_net", "-i", "0.02", "--stop-at", "5",
                                  "--no-low-batt-stop", "--out", tmp])
            self.assertEqual(code, 0, out)
            self.assertIn("低电量自动停止已关闭", out)
            self.assertIn("电量已耗尽", out)
            d = sorted(Path(tmp).iterdir())[0]
            meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
            self.assertIs(meta["low_batt_stop"], False)
            html = (d / "report.html").read_text(encoding="utf-8")
            self.assertIn("未启用低电量自动停止", html)

    def test_no_keep_awake_flag(self):
        fake = FakeProvider(start=8.0, step=2.0)
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(cli, "create_provider", lambda: fake):
                code, out = _run(["test", "--profile", "real_net", "-i", "0.02", "--stop-at", "5",
                                  "--no-keep-awake", "--out", tmp])
            self.assertEqual(code, 0, out)
            self.assertIn("已关闭阻止睡眠 / 黑屏", out)
            d = sorted(Path(tmp).iterdir())[0]
            meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
            self.assertIs(meta["keep_awake"], False)

    def test_brightness_default_and_disable(self):
        fake = FakeProvider(start=8.0, step=2.0)
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(cli, "create_provider", lambda: fake), \
                    mock.patch("battlab.monitor.set_brightness_keep",
                               return_value=(True, "已设置亮度", 50)), \
                    mock.patch("battlab.monitor.set_brightness", return_value=(True, "已设置亮度")):
                code, out = _run(["test", "--profile", "real_net", "-i", "0.02", "--stop-at", "5",
                                  "--out", tmp])
            self.assertEqual(code, 0, out)
            self.assertIn("屏幕亮度已固定为 80%", out)
            d = sorted(Path(tmp).iterdir())[0]
            meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
            self.assertIs(meta["fix_brightness"], True)
            self.assertEqual(meta["brightness"], 80)

    def test_no_fix_brightness_flag(self):
        fake = FakeProvider(start=8.0, step=2.0)
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(cli, "create_provider", lambda: fake):
                code, out = _run(["test", "--profile", "real_net", "-i", "0.02", "--stop-at", "5",
                                  "--no-fix-brightness", "--out", tmp])
            self.assertEqual(code, 0, out)
            self.assertIn("亮度固定   已关闭", out)
            d = sorted(Path(tmp).iterdir())[0]
            meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
            self.assertIs(meta["fix_brightness"], False)
            self.assertIsNone(meta["brightness"])

    def test_rejects_when_ac_online(self):
        fake = FakeProvider(ac=True)
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(cli, "create_provider", lambda: fake):
                code, out = _run(["test", "--profile", "real_net", "--out", tmp])
        self.assertEqual(code, 2)
        self.assertIn("电源", out)

    def test_rejects_without_battery(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(cli, "create_provider", lambda: NoBatteryProvider()):
                code, out = _run(["test", "--profile", "real_net", "--out", tmp])
        self.assertEqual(code, 2)
        self.assertIn("未检测到电池", out)
        self.assertIn("--virtual-battery", out)

    def test_virtual_battery_test_without_real_battery(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 测试用：临时提高虚拟电池放电倍率，让测试快速结束（生产环境按真实时间 1:1）
            from battlab.providers import VirtualBattery
            with mock.patch.object(VirtualBattery, "SPEED", 800.0), \
                    mock.patch.object(cli, "create_provider", lambda: NoBatteryProvider()):
                code, out = _run(["test", "--profile", "real_office", "--virtual-battery",
                                  "-i", "0.1",
                                  "--stop-at", "80", "--out", tmp,
                                  "--name", "虚拟电池集成测试"])
            self.assertEqual(code, 0, out)
            self.assertIn("虚拟电池", out)
            self.assertIn("预计续航", out)
            dirs = [p for p in Path(tmp).iterdir() if p.is_dir()]
            self.assertEqual(len(dirs), 1)
            rd = dirs[0]
            meta = json.loads((rd / "meta.json").read_text(encoding="utf-8"))
            self.assertTrue(meta["simulated"])
            self.assertEqual(meta["gfx"], "real")
            self.assertIn("真实负载", out)
            html = (rd / "report.html").read_text(encoding="utf-8")
            self.assertIn("虚拟电池（模拟数据）", html)
            self.assertIn("虚拟电池集成测试", html)
            summary = json.loads((rd / "summary.json").read_text(encoding="utf-8"))
            self.assertTrue(summary["ok"], summary)

    def test_virtual_battery_monitor(self):
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "vmon.csv"
            with mock.patch.object(cli, "create_provider", lambda: NoBatteryProvider()):
                code, out = _run(["monitor", "--virtual-battery", "-i", "0.01",
                                  "-d", "0.03", "--csv", str(csv_path)])
            self.assertEqual(code, 0, out)
            rows = csv_path.read_text(encoding="utf-8").strip().splitlines()
            self.assertGreater(len(rows), 2)
            self.assertIn("virtual", rows[1])

    def test_min_start_check(self):
        fake = FakeProvider(start=50.0)
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(cli, "create_provider", lambda: fake):
                code, out = _run(["test", "--profile", "real_net", "--out", tmp, "--min-start", "90"])
        self.assertEqual(code, 2)
        self.assertIn("低于", out)


class TestMixedCLI(unittest.TestCase):
    def test_real_mixed_profile_flow(self):
        fake = FakeProvider()
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(cli, "create_provider", lambda: fake):
                code, out = _run(["test", "--profile", "real", "--round-minutes", "0.04", "-i", "1",
                                  "--stop-at", "92", "--out", tmp])
            self.assertEqual(code, 0, out)
            self.assertIn("真实应用", out)
            self.assertIn("场景轮换", out)
            self.assertIn("真实场景统计", out)
            d = [p for p in Path(tmp).iterdir() if p.is_dir()][0]
            for name in ("rounds.csv", "meta.json", "summary.json", "report.html"):
                self.assertTrue((d / name).exists(), name)
            meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["gfx"], "real")
            self.assertEqual(meta["sim"]["mode"], "real")
            self.assertEqual(len(meta["sim"]["schedule"]), 4)
            summary = json.loads((d / "summary.json").read_text(encoding="utf-8"))
            self.assertGreaterEqual(len(summary["scenarios"]), 2)
            html = (d / "report.html").read_text(encoding="utf-8")
            self.assertIn("真实场景统计", html)
            self.assertIn("办公生产力", html)


class TestOtherCommands(unittest.TestCase):
    def test_demo_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out = _run(["demo", "--out", tmp])
            self.assertEqual(code, 0)
            rd = Path(tmp) / "demo-latest"
            self.assertTrue((rd / "report.html").exists())
            self.assertIn("预计续航", out)

    def test_monitor_writes_csv(self):
        fake = FakeProvider()
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "mon.csv"
            with mock.patch.object(cli, "create_provider", lambda: fake):
                code, out = _run(["monitor", "-i", "0.01", "-d", "0.05", "--csv", str(csv_path)])
            self.assertEqual(code, 0)
            self.assertTrue(csv_path.exists())
            rows = csv_path.read_text(encoding="utf-8").strip().splitlines()
            self.assertGreater(len(rows), 2)

    def test_info_without_battery(self):
        with mock.patch.object(cli, "create_provider", lambda: NoBatteryProvider()):
            code, out = _run(["info"])
        self.assertEqual(code, 2)
        self.assertIn("未检测到电池", out)

    def test_info_with_battery(self):
        with mock.patch.object(cli, "create_provider", lambda: FakeProvider()):
            code, out = _run(["info"])
        self.assertEqual(code, 0)
        self.assertIn("电池健康度", out)
        self.assertIn("放电功率", out)

    def test_doctor_runs(self):
        with mock.patch.object(cli, "create_provider", lambda: NoBatteryProvider()):
            code, out = _run(["doctor"])
        self.assertEqual(code, 0)
        self.assertIn("数据源", out)

    def test_no_args_prints_help_in_non_tty(self):
        # 非交互环境（stdout 被捕获）下无参数应打印帮助并返回 0，不能卡在菜单
        code, out = _run([])
        self.assertEqual(code, 0)
        self.assertIn("usage", out)


if __name__ == "__main__":
    unittest.main()
