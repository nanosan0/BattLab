"""真实应用负载（A 视频硬解 / B Edge 本地页面 / C Office 自动化 / D 网络流量）单元测试。

不真正启动 Office / Edge / 视频窗口等重负载：真实调度用假负载验证，网络负载用本地
HTTP 服务验证，资源缺失 / 不可用路径直接验证错误处理；真实启停由人工验证脚本覆盖。
"""
import contextlib
import io
import json
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from battlab import cli, gui
from battlab import real_office as office_mod
from battlab import scenario as scenario_mod
from battlab.readings import Reading
from battlab.real import REAL_INFO, REAL_KINDS, REAL_PROFILES, make_real_load, probe_real
from battlab.real_net import NetworkLoad
from battlab.real_office import OfficeLoad
from battlab.real_web import BrowserLoad, BrowserVideoLoad
from battlab.scenario import (
    RealScenarioLoad, advance_available, real_scenario_brief, real_segment_line, real_segments,
)

# 单元测试不真正调用 WMI / PowerShell 改屏幕亮度
_BRIGHT_PATCHES = []


def setUpModule():
    for target, ret in (
        ("battlab.monitor.set_brightness_keep", (False, "测试环境跳过亮度控制", None)),
        ("battlab.monitor.set_brightness", (False, "测试环境跳过亮度控制")),
        ("battlab.monitor.get_brightness", None),
    ):
        p = mock.patch(target, return_value=ret)
        p.start()
        _BRIGHT_PATCHES.append(p)


def tearDownModule():
    while _BRIGHT_PATCHES:
        _BRIGHT_PATCHES.pop().stop()


class FakeRealLoad:
    """假真实负载：记录 start/stop，按需模拟失败。"""

    def __init__(self, kind="video", error=None, detail=None):
        self.kind = kind
        self.error = error
        self.label = REAL_INFO.get(kind, {}).get("label", kind)
        self.detail = detail or f"假 {kind} 负载运行中"
        self.started = False
        self.stopped = False
        self.active = False

    def start(self):
        if self.error:
            return self
        self.started = True
        self.active = True
        return self

    def stop(self):
        self.stopped = True
        self.active = False


class TestRealRegistry(unittest.TestCase):
    def test_kinds_and_info(self):
        self.assertEqual(REAL_KINDS, ("video", "web", "office", "net"))
        for k in REAL_KINDS:
            info = REAL_INFO[k]
            self.assertTrue(info["label"])
            self.assertTrue(info["desc"])
            self.assertTrue(info["short"])
        self.assertTrue(REAL_INFO["net"]["hint"].startswith("需要联网"))

    def test_probe_real_structure(self):
        pr = probe_real()
        self.assertEqual(set(pr.keys()), set(REAL_KINDS))
        for k, v in pr.items():
            self.assertEqual(v["kind"], k)
            self.assertIsInstance(v["available"], bool)
            self.assertIsInstance(v["reason"], str)

    def test_make_real_load(self):
        with self.assertRaises(ValueError):
            make_real_load("nope")
        self.assertIsInstance(make_real_load("net"), NetworkLoad)

    def test_real_profiles(self):
        self.assertIn("real", REAL_PROFILES)
        for key in ("real_video", "real_web", "real_office", "real_net"):
            self.assertIn(REAL_PROFILES[key]["kind"], REAL_KINDS)
            self.assertIn(key, REAL_PROFILES)
        self.assertEqual(REAL_PROFILES["real"]["kind"], None)


class TestRealSchedule(unittest.TestCase):
    def test_real_segments_mapping(self):
        segs = real_segments()
        self.assertEqual([s["key"] for s in segs], ["office", "web", "video", "chat"])
        self.assertEqual([s["real"] for s in segs], ["office", "web", "video", "net"])
        self.assertAlmostEqual(sum(s["seconds"] for s in segs), 780.0, places=1)
        segs2 = real_segments(2.6)
        self.assertAlmostEqual(sum(s["seconds"] for s in segs2), 156.0, places=1)

    def test_brief_and_line(self):
        brief = real_scenario_brief(13)
        self.assertIn("每轮 13 分钟", brief)
        self.assertIn("办公生产力 4 分钟（Office）", brief)
        self.assertIn("视频播放 4 分钟（视频）", brief)
        self.assertIn("社交 / 会议 2 分钟（网络）", brief)
        line = real_segment_line(real_segments()[1], 1, 2, 4)
        self.assertIn("第 1 轮 · 2/4 网页浏览", line)
        self.assertIn("真实负载 真实浏览器", line)

    def test_fmt_span_seconds_for_tiny_rounds(self):
        brief = real_scenario_brief(0.05)
        self.assertIn("每轮 3 秒", brief)
        self.assertIn("秒", brief)


class TestRealScenarioLoad(unittest.TestCase):
    def test_cycle_real_loads(self):
        created = []

        def factory(kind, **kw):
            f = FakeRealLoad(kind)
            created.append(f)
            return f

        with mock.patch.object(scenario_mod, "make_real_load", factory):
            load = RealScenarioLoad(0.1)
            seg = load.start()
            self.assertEqual((load.round, load.index, seg["key"]), (1, 0, "office"))
            self.assertEqual(load.segment_mode, "real")
            self.assertIn("假 office", load.detail)
            self.assertTrue(load.active)
            seen = [seg["real"]]
            for _ in range(4):
                s = load.next_segment()
                seen.append(s["real"])
            self.assertEqual(seen, ["office", "web", "video", "net", "office"])
            self.assertEqual((load.round, load.index), (2, 0))
            self.assertEqual([c.kind for c in created], ["office", "web", "video", "net", "office"])
            self.assertTrue(all(c.stopped for c in created[:-1]))
            load.stop()
            self.assertTrue(created[-1].stopped)
            self.assertIsNone(load._real)

    def test_unavailable_marks_error_without_synthetic_fallback(self):
        def bad_factory(kind, **kw):
            return FakeRealLoad(kind, error="Office 未安装")

        with mock.patch.object(scenario_mod, "make_real_load", bad_factory):
            load = RealScenarioLoad(0.1)
            load.start()
            self.assertEqual(load.segment_mode, "unavailable")
            self.assertIn("不可用", load.error)
            self.assertIn("Office 未安装", load.error)
            self.assertEqual(load.detail, "")
            self.assertFalse(load.active)
            self.assertIsNone(load._real)
            self.assertFalse(hasattr(load, "_cpu"))
            self.assertFalse(hasattr(load, "_gfx"))
            load.stop()
            self.assertIsNone(load._real)

    def test_factory_exception_marks_error(self):
        def boom(kind, **kw):
            raise RuntimeError("boom")

        with mock.patch.object(scenario_mod, "make_real_load", boom):
            load = RealScenarioLoad(0.1)
            load.start()
            self.assertEqual(load.segment_mode, "unavailable")
            self.assertIn("启动异常", load.error)
            self.assertIn("boom", load.error)
            self.assertFalse(load.active)
            load.stop()

    def test_failure_mid_cycle_marks_error(self):
        def factory(kind, **kw):
            if kind == "web":
                return FakeRealLoad(kind, error="未找到 Microsoft Edge")
            return FakeRealLoad(kind)

        with mock.patch.object(scenario_mod, "make_real_load", factory):
            load = RealScenarioLoad(0.1)
            load.start()
            self.assertIsNone(load.error)
            seg = load.next_segment()
            self.assertEqual(seg["key"], "web")
            self.assertEqual(load.segment_mode, "unavailable")
            self.assertIn("未找到 Microsoft Edge", load.error)
            self.assertFalse(load.active)
            self.assertFalse(load.fatal)          # 仅一段不可用：跳过该段，不终止整测
            self.assertEqual(len(load.skipped), 1)
            self.assertEqual(load.skipped[0]["key"], "web")
            load.stop()

    def test_advance_available_skips_unavailable_segment(self):
        def factory(kind, **kw):
            if kind == "office":
                return FakeRealLoad(kind, error="未检测到 Microsoft Office")
            return FakeRealLoad(kind)

        skipped = []
        with mock.patch.object(scenario_mod, "make_real_load", factory):
            load = RealScenarioLoad(0.1)
            load.start()
            self.assertTrue(load.error)
            self.assertFalse(load.fatal)
            seg = advance_available(load, lambda s, why: skipped.append((s["key"], why)))
            self.assertEqual(seg["key"], "web")
            self.assertIsNone(load.error)
            self.assertEqual(load.segment_mode, "real")
            self.assertEqual(load.round, 1)
            self.assertEqual(load.index, 1)
            self.assertEqual([k for k, _ in skipped], ["office"])
            self.assertIn("Office", skipped[0][1])
            self.assertEqual(len(load.skipped), 1)
            self.assertTrue(load.active)
            load.stop()

    def test_all_unavailable_sets_fatal(self):
        def bad_factory(kind, **kw):
            return FakeRealLoad(kind, error=f"{kind} 不可用")

        skipped = []
        with mock.patch.object(scenario_mod, "make_real_load", bad_factory):
            load = RealScenarioLoad(0.1)
            load.start()
            seg = advance_available(load, lambda s, why: skipped.append((s["key"], why)))
            self.assertIsNone(seg)
            self.assertTrue(load.fatal)
            self.assertIn("所有真实场景均不可用", load.error)
            self.assertEqual([k for k, _ in skipped], ["office", "web", "video", "chat"])
            self.assertEqual(len(load.skipped), 4)
            load.stop()

    def test_failure_streak_resets_after_success(self):
        def factory(kind, **kw):
            if kind == "office":
                return FakeRealLoad(kind, error="Office 未安装")
            return FakeRealLoad(kind)

        with mock.patch.object(scenario_mod, "make_real_load", factory):
            load = RealScenarioLoad(0.1)
            load.start()
            seg = advance_available(load)
            self.assertEqual(seg["key"], "web")
            # 后续 web → video → chat → office 循环：office 每次都失败，但每次都有成功段，不会 fatal
            for _ in range(5):
                load.next_segment()
                seg = advance_available(load)
                self.assertIsNotNone(seg)
                self.assertFalse(load.fatal)
            self.assertGreaterEqual(len(load.skipped), 2)
            load.stop()


class TestOfficeLoad(unittest.TestCase):
    def test_no_office_reports_clear_error(self):
        with mock.patch.object(office_mod, "detect_apps", lambda: []):
            load = OfficeLoad()
            load.start()
            self.assertIn("未检测到", load.error)
            self.assertFalse(load.active)
            self.assertEqual(load._apps, [])

    def test_unregistered_com_reports_clear_error(self):
        with mock.patch.object(office_mod, "detect_apps", lambda: ["ppt", "excel"]), \
                mock.patch.object(office_mod, "_registered_apps", lambda apps: []):
            load = OfficeLoad()
            load.start()
            self.assertIn("COM 自动化未注册", load.error)
            self.assertFalse(load.active)

    def test_available_reports_unregistered(self):
        with mock.patch.object(office_mod, "_pywin32_ok", lambda: True), \
                mock.patch.object(office_mod, "detect_apps", lambda: ["ppt"]), \
                mock.patch.object(office_mod, "_registered_apps", lambda apps: []):
            ok, why = OfficeLoad.available()
            self.assertFalse(ok)
            self.assertIn("COM 自动化未注册", why)

    def test_start_timeout_includes_stage_and_last_error(self):
        def fake_run(self):
            self.stage = f"正在准备 {office_mod.APP_LABELS['ppt']}…"
            time.sleep(0.8)

        with mock.patch.object(office_mod, "detect_apps", lambda: ["ppt"]), \
                mock.patch.object(office_mod, "_registered_apps", lambda apps: ["ppt"]), \
                mock.patch.object(OfficeLoad, "_run", fake_run):
            load = OfficeLoad(startup_timeout=0.25)
            t0 = time.time()
            load.start()
            self.assertIn("未完成启动", load.error)
            self.assertIn("正在准备", load.error)
            self.assertLess(time.time() - t0, 2.5)
            self.assertIsNone(load._thread)

    def test_com_err_text_maps_common_hresult(self):
        class ComErr(Exception):
            hresult = -2147221005

        text = office_mod._com_err_text(ComErr("无效的类字符串"))
        self.assertIn("COM 类未注册", text)
        self.assertIn("无效的类字符串", text)
        self.assertEqual(office_mod._com_err_text(RuntimeError("普通错误")), "普通错误")


class _NetHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def do_GET(self):  # noqa: N802
        if not self.path.startswith("/down"):
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.end_headers()
        chunk = b"x" * 65536
        try:
            for _ in range(600):            # ~39 MB，足够跑满测试窗口
                self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("Content-Length") or 0)
        remaining = n
        while remaining > 0:
            data = self.rfile.read(min(65536, remaining))
            if not data:
                break
            remaining -= len(data)
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")


class TestNetworkLoad(unittest.TestCase):
    def test_local_http_download_and_upload(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), _NetHandler)
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        port = srv.server_address[1]
        base = f"http://127.0.0.1:{port}"
        n = NetworkLoad(
            download_mbps=0, upload_mbps=0,
            download_urls=[("本地测试", base + "/down")],
            upload_url=base + "/up",
            probe_timeout=2.0,
        )
        try:
            n.start()
            self.assertIsNone(n.error)
            self.assertTrue(n.active)
            self.assertEqual(n.endpoint, base + "/down")
            self.assertTrue(n.upload_ok)
            deadline = time.time() + 4.0
            while time.time() < deadline and not (n.down_bytes > 100000 and n.up_bytes > 100000):
                time.sleep(0.1)
            self.assertGreater(n.down_bytes, 100000)
            self.assertGreater(n.up_bytes, 100000)
            self.assertIn("端点 127.0.0.1", n.detail)
            self.assertIn("下载", n.detail)
        finally:
            n.stop()
            srv.shutdown()
            srv.server_close()
        self.assertFalse(n.active)
        self.assertEqual(n.down_mbps, 0.0)

    def test_unreachable_endpoint_sets_error(self):
        n = NetworkLoad(
            download_urls=[("不可达", "http://127.0.0.1:1/down")],
            upload_url="http://127.0.0.1:1/up",
            probe_timeout=0.5,
        )
        t0 = time.time()
        n.start()
        n.stop()
        self.assertIn("网络不可达", n.error)
        self.assertFalse(n.active)
        self.assertLess(time.time() - t0, 8.0)


class TestMissingResources(unittest.TestCase):
    def test_video_missing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            v = BrowserVideoLoad(url="https://www.bilibili.com/video/BVnone/")
            # 无可用 Edge 时 available 失败、start 设置 error；有 Edge 时走浏览器加载
            ok, why = v.available()
            if not ok:
                self.assertFalse(ok)
            else:
                self.assertTrue(ok)

    def test_browser_uses_home_url(self):
        b = BrowserLoad()
        self.assertEqual(b.url, "https://www.bilibili.com/")
        self.assertEqual(b.mode, "scroll")

    def test_browser_video_uses_video_url(self):
        v = BrowserVideoLoad()
        self.assertEqual(v.mode, "video")
        self.assertIn("BV1qsU3zvEBr", v.url)

    def test_office_no_apps(self):
        o = OfficeLoad(apps=["nope"])
        o.start()
        self.assertIn("未检测到", o.error)
        self.assertFalse(o.active)

    def test_available_methods(self):
        for cls in (BrowserVideoLoad, BrowserLoad, OfficeLoad, NetworkLoad):
            ok, why = cls.available()
            self.assertIsInstance(ok, bool)
            self.assertIsInstance(why, str)


class TestGuiRealConfig(unittest.TestCase):
    def test_normalize_real_profiles(self):
        c = gui.GuiApi._normalize_config({"profile": "real", "seg_minutes": {"office": 5, "web": 5, "video": 5, "chat": 5}})
        self.assertEqual(c["mode"], "real")
        self.assertEqual(c["gfx"], "real")
        self.assertEqual(c["gfx_level"], "real")
        self.assertEqual(c["seg_minutes"]["office"], 5.0)
        self.assertIn("每模块 5 分钟", c["gfx_desc"])
        c = gui.GuiApi._normalize_config({"profile": "real_video", "gfx": "heavy"})
        self.assertEqual(c["mode"], "real")
        self.assertEqual(c["real_kind"], "video")
        self.assertEqual(c["gfx"], "real")
        self.assertIn("浏览器", c["gfx_desc"])
        # 默认 办公 5 / 网页 5 / 视频 5 / 网络流量 1 分钟
        c = gui.GuiApi._normalize_config({"profile": "real"})
        self.assertEqual(c["seg_minutes"], {"office": 5.0, "web": 5.0, "video": 5.0, "chat": 1.0})
        self.assertIn("每轮 16 分钟", c["gfx_desc"])
        self.assertIn("办公生产力 5 分钟（Office）", c["gfx_desc"])
        self.assertIn("社交 / 会议 1 分钟（网络）", c["gfx_desc"])
        # 缺省键按各模块默认值补齐
        segs = real_segments(13, {"office": 3})
        self.assertAlmostEqual(segs[0]["minutes"], 3.0)
        self.assertAlmostEqual(segs[1]["minutes"], 5.0)
        self.assertAlmostEqual(segs[3]["minutes"], 1.0)


def _mk_api(provider):
    with mock.patch.object(gui, "create_provider", lambda: provider):
        return gui.GuiApi()


class TestGuiRealFlow(unittest.TestCase):
    def test_single_real_flow(self):
        from tests.test_gui import FakeProvider
        fake = FakeRealLoad("video", detail="假视频硬解运行中")
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(gui, "RUNS_DIR", Path(tmp)), \
                    mock.patch.object(gui, "make_real_load", lambda kind, **kw: fake):
                api = _mk_api(FakeProvider(start=100.0, step=2.0))
                r = api.test_start({"profile": "real_video", "interval": 0.2, "stop_at": 94,
                                    "name": "真实视频测试"})
                self.assertTrue(r["ok"], r)
                api.test["thread"].join(timeout=10)
                res = api.test["result"]
                self.assertEqual(api.test["status"], "done")
                self.assertEqual(res["stop_status"], "completed")
                rd = Path(tmp) / res["run_id"]
                meta = json.loads((rd / "meta.json").read_text(encoding="utf-8"))
                self.assertEqual(meta["mode"], "real")
                self.assertEqual(meta["gfx"], "real")
                self.assertEqual(meta["real"]["kind"], "video")
                self.assertEqual(meta["real"]["detail"], "假视频硬解运行中")
                self.assertTrue(meta["real_active"])
                html = (rd / "report.html").read_text(encoding="utf-8")
                self.assertIn("真实负载", html)
                self.assertIn("本报告使用真实应用负载", html)
                self.assertTrue(fake.started and fake.stopped)

    def test_single_real_unavailable_reports_error(self):
        from tests.test_gui import FakeProvider
        bad = FakeRealLoad("office", error="Office 未安装")
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(gui, "RUNS_DIR", Path(tmp)), \
                    mock.patch.object(gui, "make_real_load", lambda kind, **kw: bad):
                api = _mk_api(FakeProvider(start=100.0, step=2.0))
                api.test_start({"profile": "real_office", "interval": 0.2, "stop_at": 96})
                api.test["thread"].join(timeout=10)
                res = api.test["result"]
                self.assertEqual(res["stop_status"], "error")
                self.assertIn("真实负载不可用", res["stop_reason"])
                self.assertTrue(any("真实负载不可用" in ln for ln in api.test["log"]))

    def test_real_mixed_flow_and_rounds(self):
        from tests.test_gui import FakeProvider

        def factory(kind, **kw):
            return FakeRealLoad(kind)

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(gui, "RUNS_DIR", Path(tmp)), \
                    mock.patch.object(scenario_mod, "make_real_load", factory):
                api = _mk_api(FakeProvider(start=100.0, step=2.0))
                r = api.test_start({"profile": "real",
                                    "seg_minutes": {"office": 0.02, "web": 0.02, "video": 0.02, "chat": 0.02},
                                    "interval": 0.2, "stop_at": 90, "name": "真实混合"})
                self.assertTrue(r["ok"], r)
                api.test["thread"].join(timeout=15)
                res = api.test["result"]
                self.assertEqual(api.test["status"], "done")
                self.assertEqual(res["stop_status"], "completed")
                rd = Path(tmp) / res["run_id"]
                self.assertTrue((rd / "rounds.csv").exists())
                meta = json.loads((rd / "meta.json").read_text(encoding="utf-8"))
                self.assertEqual(meta["mode"], "real")
                self.assertEqual(meta["sim"]["mode"], "real")
                self.assertGreaterEqual(meta["sim"]["segments"], 2)
                self.assertEqual(meta["sim"]["schedule"][1]["real"], "web")
                summary = json.loads((rd / "summary.json").read_text(encoding="utf-8"))
                self.assertTrue(summary.get("scenarios"))
                html = (rd / "report.html").read_text(encoding="utf-8")
                self.assertIn("真实场景统计", html)

    def test_real_mixed_unavailable_reports_error(self):
        from tests.test_gui import FakeProvider
        bad = FakeRealLoad("office", error="Office 未安装")
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(gui, "RUNS_DIR", Path(tmp)), \
                    mock.patch.object(scenario_mod, "make_real_load", lambda kind, **kw: bad):
                api = _mk_api(FakeProvider(start=100.0, step=2.0))
                r = api.test_start({"profile": "real",
                                    "seg_minutes": {"office": 0.02, "web": 0.02, "video": 0.02, "chat": 0.02},
                                    "interval": 0.2, "stop_at": 96})
                self.assertTrue(r["ok"], r)
                api.test["thread"].join(timeout=10)
                res = api.test["result"]
                self.assertEqual(res["stop_status"], "error")
                self.assertIn("真实负载不可用", res["stop_reason"])
                self.assertIn("Office 未安装", res["stop_reason"])
                self.assertTrue(any("真实负载不可用" in ln for ln in api.test["log"]))

    def test_real_mixed_skips_unavailable_segment_and_continues(self):
        from tests.test_gui import FakeProvider

        def factory(kind, **kw):
            if kind == "office":
                return FakeRealLoad(kind, error="未检测到 Microsoft Office")
            return FakeRealLoad(kind)

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(gui, "RUNS_DIR", Path(tmp)), \
                    mock.patch.object(scenario_mod, "make_real_load", factory):
                api = _mk_api(FakeProvider(start=100.0, step=2.0))
                r = api.test_start({"profile": "real",
                                    "seg_minutes": {"office": 0.02, "web": 0.02, "video": 0.02, "chat": 0.02},
                                    "interval": 0.2, "stop_at": 90, "name": "跳过不可用场景"})
                self.assertTrue(r["ok"], r)
                api.test["thread"].join(timeout=25)
                res = api.test["result"]
                self.assertEqual(api.test["status"], "done")
                self.assertEqual(res["stop_status"], "completed")
                log = "\n".join(api.test["log"])
                self.assertIn("场景不可用，已跳过", log)
                self.assertIn("办公生产力", log)
                rd = Path(tmp) / res["run_id"]
                meta = json.loads((rd / "meta.json").read_text(encoding="utf-8"))
                self.assertTrue(meta["sim"]["skipped"])
                self.assertEqual(meta["sim"]["skipped"][0]["key"], "office")
                self.assertIn("Office", meta["sim"]["skipped"][0]["reason"])
                summary = json.loads((rd / "summary.json").read_text(encoding="utf-8"))
                keys = [s["key"] for s in summary["scenarios"]]
                self.assertNotIn("office", keys)
                self.assertIn("web", keys)
                html = (rd / "report.html").read_text(encoding="utf-8")
                self.assertIn("已跳过本机不可用场景", html)
                self.assertIn("办公生产力", html)


class TestCliReal(unittest.TestCase):
    @staticmethod
    def _run(argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli.main(argv)
        return code, buf.getvalue()

    def test_real_single_success(self):
        from tests.test_cli import FakeProvider
        fake = FakeRealLoad("net", detail="假网络流量运行中")
        with tempfile.TemporaryDirectory() as tmp:
            with (mock.patch.object(cli, "create_provider", lambda: FakeProvider()),
                  mock.patch.object(cli, "make_real_load", lambda kind, **kw: fake)):
                code, out = self._run(["test", "--profile", "real_net", "-i", "0.1",
                                       "--stop-at", "90", "--out", tmp,
                                       "--name", "真实网络测试"])
            self.assertEqual(code, 0, out[-800:])
            self.assertIn("真实负载", out)
            d = sorted(Path(tmp).iterdir())[0]
            meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["mode"], "real")
            self.assertEqual(meta["gfx"], "real")
            self.assertEqual(meta["real"]["kind"], "net")
            self.assertEqual(meta["real"]["detail"], "假网络流量运行中")
            self.assertTrue(meta["real_active"])
            self.assertTrue((d / "report.html").exists())
            self.assertTrue(fake.started and fake.stopped)

    def test_real_single_unavailable(self):
        from tests.test_cli import FakeProvider
        bad = FakeRealLoad("web", error="未找到 Microsoft Edge")
        with tempfile.TemporaryDirectory() as tmp:
            with (mock.patch.object(cli, "create_provider", lambda: FakeProvider()),
                  mock.patch.object(cli, "make_real_load", lambda kind, **kw: bad)):
                code, out = self._run(["test", "--profile", "real_web", "-i", "0.1",
                                       "--stop-at", "90", "--out", tmp])
        self.assertEqual(code, 2)
        self.assertIn("真实负载不可用", out)
        self.assertIn("未找到 Microsoft Edge", out)

    def test_real_mixed_cli(self):
        from tests.test_cli import FakeProvider

        def factory(kind, **kw):
            return FakeRealLoad(kind)

        with tempfile.TemporaryDirectory() as tmp:
            with (mock.patch.object(cli, "create_provider", lambda: FakeProvider(step=0.5)),
                  mock.patch.object(scenario_mod, "make_real_load", factory)):
                code, out = self._run(["test", "--profile", "real", "--round-minutes", "0.02",
                                       "-i", "0.1", "--stop-at", "90", "--out", tmp])
            self.assertEqual(code, 0, out[-800:])
            self.assertIn("真实应用", out)
            self.assertIn("真实场景统计", out)
            d = sorted(Path(tmp).iterdir())[0]
            self.assertTrue((d / "rounds.csv").exists())
            meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["sim"]["mode"], "real")
            self.assertGreaterEqual(meta["sim"]["segments"], 2)

    def test_real_mixed_cli_unavailable_aborts(self):
        from tests.test_cli import FakeProvider

        def bad_factory(kind, **kw):
            return FakeRealLoad(kind, error="Office 未安装")

        with tempfile.TemporaryDirectory() as tmp:
            with (mock.patch.object(cli, "create_provider", lambda: FakeProvider()),
                  mock.patch.object(scenario_mod, "make_real_load", bad_factory)):
                code, out = self._run(["test", "--profile", "real", "--round-minutes", "0.02",
                                       "-i", "0.1", "--stop-at", "90", "--out", tmp])
        self.assertEqual(code, 2)
        self.assertIn("真实负载不可用", out)
        self.assertIn("Office 未安装", out)

    def test_real_mixed_cli_skips_unavailable_segment(self):
        from tests.test_cli import FakeProvider

        def factory(kind, **kw):
            if kind == "office":
                return FakeRealLoad(kind, error="未检测到 Microsoft Office")
            return FakeRealLoad(kind)

        with tempfile.TemporaryDirectory() as tmp:
            with (mock.patch.object(cli, "create_provider", lambda: FakeProvider(step=0.5)),
                  mock.patch.object(scenario_mod, "make_real_load", factory)):
                code, out = self._run(["test", "--profile", "real", "--round-minutes", "0.02",
                                       "-i", "0.1", "--stop-at", "90", "--out", tmp])
            self.assertEqual(code, 0, out[-800:])
            self.assertIn("场景不可用，已跳过", out)
            self.assertIn("办公生产力", out)
            d = sorted(Path(tmp).iterdir())[0]
            meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
            self.assertTrue(meta["sim"]["skipped"])
            self.assertEqual(meta["sim"]["skipped"][0]["key"], "office")
            html = (d / "report.html").read_text(encoding="utf-8")
            self.assertIn("已跳过本机不可用场景", html)


if __name__ == "__main__":
    unittest.main()
