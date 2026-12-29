"""真实 Office 自动化负载：PowerPoint 放映、Excel 公式重算、Word 滚动。

用本机已安装的 Microsoft Office（通过 win32com / COM 自动化驱动），按设定时长
在可用应用之间轮换（默认每个应用 2 分钟，全部按顺序循环）：

  * PowerPoint —— 现场生成含形状 / 文字 / 动画的演示文稿，循环全屏放映（自动换页）
  * Excel      —— 生成 4000 行公式表（三角函数 / 累积求和 / 索引），持续整表重算 + 滚动，
                 并穿插“选中单元格 → 输入文字 → 清空删除”的编辑动作
  * Word       —— 生成多页长文档，持续快速滚动翻页（触发重排 / 重绘），并穿插
                 “末尾输入文字 → 逐字删除回退”的打字编辑动作

三个应用**只启动一次、全程保持打开**：轮到某个应用时激活它的负载，切换时仅暂停
当前负载、不关闭该应用；直到整个 Office 项目结束（stop() 被调用，即切换到浏览器 /
视频 / 网络等其他真实负载）时才统一关闭所有 Office 文档与进程。

检测到已装 Office 才启用；某个应用启动失败或不可用会自动跳过，全部不可用时
error 记录原因（上层据此跳过该场景或终止测试并提示）。停止时关闭文档、退出应用；若进程仍残留，
按启动前后 PID 差集找到的进程号强制结束，保证不留下 Office 进程。

Office 兼容性说明：
  * 通过 COM ProgID（PowerPoint.Application / Excel.Application / Word.Application）
    注册信息 + 可执行文件路径双重探测，兼容 Click-to-Run / 应用商店安装；
  * 首次启动 Office 可能较慢（冷启动、首次运行对话框、杀毒扫描），启动等待默认 60 秒；
  * 失败原因会附带常见 COM 错误码的中文说明，便于定位（未激活 / 未注册 / 拒绝访问等）。
"""
from __future__ import annotations

import csv
import gc
import io
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional

from .real_common import BaseRealLoad, kill_name_tree

APP_ORDER = ["ppt", "excel", "word"]
APP_LABELS = {"ppt": "PowerPoint 放映", "excel": "Excel 编辑重算", "word": "Word 输入编辑"}
_EXE_NAMES = {"ppt": "POWERPNT.EXE", "excel": "EXCEL.EXE", "word": "WINWORD.EXE"}
_PROG_IDS = {"ppt": "PowerPoint.Application", "excel": "Excel.Application", "word": "Word.Application"}

# 常见 Office COM 启动失败错误码 → 可读说明
_COM_HINTS = {
    -2147221005: "Office COM 类未注册（未安装 / 未激活 / 非桌面版 Office）",
    -2147221164: "Office COM 类未注册（未安装 / 未激活 / 非桌面版 Office）",
    -2147024891: "拒绝访问（可能被安全软件或权限限制拦截）",
    -2147023174: "RPC 服务器不可用（Office 启动失败或意外退出）",
    -2146959355: "Office 启动失败（服务器执行失败，可能未激活或被首次运行对话框阻塞）",
    -2147417848: "Office 启动失败（远程过程调用失败）",
}


def _com_err_text(exc: BaseException) -> str:
    """把 COM 异常转成带中文提示的文本。"""
    text = str(exc) or type(exc).__name__
    code: Optional[int] = None
    try:
        code = int(getattr(exc, "hresult", 0)) or None
    except Exception:
        code = None
    if code is None:
        try:
            code = int(exc.args[0]) if exc.args else None
        except Exception:
            code = None
    hint = _COM_HINTS.get(code) if code is not None else None
    return f"{hint}（{text}）" if hint else text


def _com_registered(prog_id: str) -> bool:
    """检查 COM ProgID 是否已注册（HKCR\\<ProgID>\\CLSID）。"""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, rf"{prog_id}\CLSID"):
            return True
    except OSError:
        return False
    except Exception:
        return False


def _pywin32_ok() -> bool:
    try:
        import win32com.client  # noqa: F401
        import pythoncom  # noqa: F401
        return True
    except Exception:
        return False


def _find_exe(key: str) -> Optional[Path]:
    """查找 Office 主程序：App Paths 注册表 + 常见安装路径。"""
    exe = _EXE_NAMES[key]
    cands: List[Path] = []
    try:
        import winreg
        for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(
                    root, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}"
                ) as k:
                    cands.append(Path(winreg.QueryValueEx(k, "")[0]))
            except OSError:
                pass
    except Exception:
        pass
    found = shutil.which(exe)
    if found:
        cands.append(Path(found))
    for env in ("PROGRAMFILES", "PROGRAMFILES(X86)"):
        base = os.environ.get(env)
        if not base:
            continue
        for sub in (r"Microsoft Office\root\Office16", r"Microsoft Office\Office16",
                    r"Microsoft Office\Office15"):
            cands.append(Path(base) / sub / exe)
    for c in cands:
        try:
            if c.exists():
                return c
        except OSError:
            continue
    return None


def detect_apps() -> List[str]:
    """返回本机可用的 Office 应用 key 列表（按 ppt → excel → word 顺序）。

    优先看 COM ProgID 注册信息（兼容 Click-to-Run / 应用商店安装），
    同时保留可执行文件路径探测作为兜底。
    """
    if not _pywin32_ok():
        return []
    out: List[str] = []
    for k in APP_ORDER:
        if _com_registered(_PROG_IDS[k]):
            out.append(k)
            continue
        if _find_exe(k) is not None:
            out.append(k)
    return out


def _registered_apps(apps: List[str]) -> List[str]:
    """从候选应用里筛出 COM 已注册的（真正可自动化的）。"""
    return [a for a in apps if _com_registered(_PROG_IDS[a])]


def _list_pids(exe_name: str) -> set:
    """列出指定进程名的 PID 集合（Windows tasklist）。"""
    if os.name != "nt":
        return set()
    try:
        out = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {exe_name}", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, errors="replace", timeout=6,
        ).stdout
    except Exception:
        return set()
    pids = set()
    for row in csv.reader(io.StringIO(out)):
        if len(row) >= 2 and row[0].lower() == exe_name.lower():
            try:
                pids.add(int(row[1]))
            except ValueError:
                pass
    return pids


def _wait_gone(pid: Optional[int], timeout: float = 3.0) -> bool:
    """等待进程退出；返回 True 表示已退出或无法检查。"""
    if not pid or os.name != "nt":
        return True
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        h = k32.OpenProcess(0x00100000, False, int(pid))  # SYNCHRONIZE
        if not h:
            return True
        try:
            return k32.WaitForSingleObject(wintypes.HANDLE(h), int(timeout * 1000)) == 0
        finally:
            k32.CloseHandle(wintypes.HANDLE(h))
    except Exception:
        return True


class OfficeLoad(BaseRealLoad):
    """真实 Office 自动化负载（PowerPoint / Excel / Word 轮换）。"""

    kind = "office"
    label = "真实 Office 自动化"
    desc = "PowerPoint 放映 / Excel 编辑重算 / Word 输入编辑（本机 Office COM 自动化）"

    def __init__(self, apps: Optional[List[str]] = None, switch_seconds: float = 120.0,
                 startup_timeout: float = 60.0) -> None:
        super().__init__()
        self.requested_apps = list(apps) if apps else None
        self.switch_seconds = max(4.0, float(switch_seconds))
        self.startup_timeout = max(3.0, float(startup_timeout))
        self.current_app: Optional[str] = None
        self.stage: str = ""
        self.switches: int = 0
        self._apps: List[str] = []
        self._pid: Optional[int] = None
        self._last_error: Optional[str] = None
        # 持久化：每个应用只启动一次，切换时保留 app + 文档，直到整个项目结束才关闭
        self._apps_state: Dict[str, Dict[str, object]] = {}

    # ---- 可用性 ----
    @classmethod
    def available(cls):
        if not _pywin32_ok():
            return False, "缺少 pywin32（无法驱动 Office COM 自动化）"
        apps = detect_apps()
        if not apps:
            return False, "未检测到已安装的 Microsoft Office（PowerPoint / Excel / Word）"
        reg = _registered_apps(apps)
        if not reg:
            return False, ("已找到 Office 程序但 COM 自动化未注册（可能未激活 / 未完成首次启动 / "
                           "为应用商店版或 WPS 替代），可尝试手动打开一次 Office 后再试")
        return True, "、".join(APP_LABELS[a] for a in reg)

    @property
    def detail(self) -> str:
        if self.current_app and self.stage:
            return f"{APP_LABELS[self.current_app]} · {self.stage}"
        if self.stage:
            return self.stage
        if self._apps:
            return "轮换：" + " / ".join(APP_LABELS[a] for a in self._apps)
        return self.desc

    # ---- 启停 ----
    def start(self) -> "OfficeLoad":
        apps = detect_apps()
        reg = _registered_apps(apps)
        if not apps:
            self.error = "未检测到已安装的 Microsoft Office（PowerPoint / Excel / Word）或缺少 pywin32"
            return self
        if not reg:
            self.error = ("已找到 Office 程序但 COM 自动化未注册（可能未激活 / 未完成首次启动 / "
                          "为应用商店版或 WPS 替代）：" + "、".join(APP_LABELS[a] for a in apps))
            return self
        if self.requested_apps:
            wanted = [a for a in self.requested_apps if a in reg]
        else:
            wanted = reg
        if not wanted:
            self.error = "未检测到可用的 Microsoft Office 应用（PowerPoint / Excel / Word）"
            return self
        self._apps = wanted
        self.error = None
        self.current_app = None
        self.stage = "正在启动 Office…"
        self.switches = 0
        self._last_error = None
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="battlab-real-office", daemon=True)
        self._thread.start()
        # 等待第一个应用进入实际负载（首次冷启动可能较慢，默认最多 60 秒）
        deadline = time.time() + self.startup_timeout
        while time.time() < deadline and self.error is None:
            if self.stage and "…" not in self.stage and "正在启动" not in self.stage:
                break
            if self._thread is not None and not self._thread.is_alive():
                break
            time.sleep(0.15)
        if self.error is None and (not self.stage or "…" in self.stage or "正在启动" in self.stage):
            detail = f"（当前阶段：{self.stage or '未知'}）"
            if self._last_error:
                detail += f"；{self._last_error}"
            self.error = f"Office 在 {self.startup_timeout:g} 秒内未完成启动{detail}"
        if self.error:
            self.stop()
        return self

    def stop(self) -> None:
        self._stop.set()
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout=8.0)
            if t.is_alive():
                # COM 调用可能正忙：直接结束我们启动的 Office 进程，让线程解阻塞
                self._kill_all_apps()
                t.join(timeout=6.0)
        # 兜底：确保所有已启动的 Office 应用被关闭
        self._kill_all_apps()
        self._thread = None
        self.current_app = None
        self._pid = None
        self._apps_state = {}

    def _kill_all_apps(self) -> None:
        """结束本项目启动过的所有 Office 进程（按 PID 差集识别）。"""
        try:
            for key in list(self._apps_state.keys()):
                state = self._apps_state.pop(key, {})
                app = state.get("app")
                if app is not None:
                    try:
                        app.Quit()
                    except Exception:
                        pass
                pid = state.get("pid")
                if pid:
                    kill_name_tree(pid)
        except Exception:
            pass
        self._release()

    # ---- 线程主体：应用轮换（每个应用只启动一次，切换不关闭） ----
    def _run(self) -> None:
        try:
            import pythoncom
            import win32com.client  # noqa: F401
        except Exception as exc:  # noqa: BLE001
            self.error = f"缺少 pywin32：{exc}"
            return
        pythoncom.CoInitialize()
        try:
            idx = 0
            consecutive_fail = 0
            while not self._stop.is_set():
                app_key = self._apps[idx % len(self._apps)]
                idx += 1
                deadline = time.time() + self.switch_seconds
                self.current_app = app_key
                self.stage = f"正在准备 {APP_LABELS[app_key]}…"
                ok = False
                try:
                    # 首次使用该应用时启动并创建文档；之后复用已有实例
                    self._activate(app_key, deadline)
                    ok = True
                    consecutive_fail = 0
                except Exception as exc:  # noqa: BLE001
                    self._last_error = f"{APP_LABELS[app_key]}：{_com_err_text(exc)}"
                    self.stage = ""
                if self._stop.is_set():
                    break
                if ok:
                    self.switches += 1
                else:
                    consecutive_fail += 1
                    if consecutive_fail >= len(self._apps):
                        self.error = f"Office 应用均无法运行：{self._last_error}"
                        break
            self.stage = ""
        except Exception as exc:  # noqa: BLE001
            self.error = str(exc) or type(exc).__name__
        finally:
            self.current_app = None
            # 整个项目结束：统一关闭所有已启动的 Office 应用
            try:
                self._kill_all_apps()
            except Exception:
                pass
            pythoncom.CoUninitialize()

    def _activate(self, key: str, deadline: float) -> None:
        """激活某个应用的负载：首次启动并创建文档，之后复用已有实例继续施加负载。"""
        if key == "ppt":
            self._activate_ppt(deadline)
        elif key == "excel":
            self._activate_excel(deadline)
        else:
            self._activate_word(deadline)

    def _should_stop(self, deadline: float) -> bool:
        return self._stop.is_set() or time.time() >= deadline

    def _dispatch(self, prog_id: str, exe_name: str):
        import win32com.client
        before = _list_pids(exe_name)
        try:
            app = win32com.client.DispatchEx(prog_id)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(_com_err_text(exc)) from exc
        new_pids = _list_pids(exe_name) - before
        self._pid = min(new_pids) if new_pids else None
        return app

    # ---- PowerPoint ----
    def _activate_ppt(self, deadline: float) -> None:
        state = self._apps_state.get("ppt")
        if state is None:
            # 首次：启动应用 + 生成演示文稿
            app = self._dispatch("PowerPoint.Application", "POWERPNT.EXE")
            pid = self._pid
            try:
                app.Visible = True
            except Exception:
                pass
            self.stage = "生成演示文稿…"
            pres = app.Presentations.Add()
            n_slides = 6
            for i in range(n_slides):
                slide = pres.Slides.Add(i + 1, 12)  # ppLayoutBlank
                for j in range(14):
                    shp = slide.Shapes.AddShape(
                        1, 40 + (j % 5) * 340, 36 + (j // 5) * 250, 310, 200)
                    try:
                        shp.Fill.ForeColor.RGB = 0x3366CC + (i * 47 + j * 29) % 900
                    except Exception:
                        pass
                    tf = shp.TextFrame
                    tf.TextRange.Text = f"BattLab 真实办公负载\n第 {i + 1} 页 · 元素 {j + 1}"
                    tf.TextRange.Font.Size = 20
                    try:
                        shp.AnimationSettings.Animate = -1  # msoTrue
                        shp.AnimationSettings.EntryEffect = 1
                    except Exception:
                        pass
                try:
                    slide.SlideShowTransition.AdvanceOnTime = True
                    slide.SlideShowTransition.AdvanceTime = 1.2
                except Exception:
                    pass
            del slide, shp, tf
            state = {"app": app, "pres": pres, "pid": pid}
            self._apps_state["ppt"] = state
        else:
            app = state["app"]
            pres = state["pres"]
        # 每次激活：重新开始放映
        self.stage = "放映中（6 页自动换页循环）"
        ss = pres.SlideShowSettings
        try:
            ss.LoopUntilStopped = -1
        except Exception:
            pass
        try:
            ss.ShowWithAnimation = -1
        except Exception:
            pass
        try:
            ss.Run()
        except Exception:
            pass
        del ss
        while not self._should_stop(deadline):
            time.sleep(0.15)

    # ---- Excel ----
    def _activate_excel(self, deadline: float) -> None:
        state = self._apps_state.get("excel")
        if state is None:
            app = self._dispatch("Excel.Application", "EXCEL.EXE")
            pid = self._pid
            app.Visible = True
            app.DisplayAlerts = False
            try:
                app.ScreenUpdating = True
            except Exception:
                pass
            self.stage = "生成公式表…"
            wb = app.Workbooks.Add()
            ws = wb.Worksheets(1)
            rows = 4000
            ws.Range("A1").Resize(rows, 1).Value = tuple((i,) for i in range(1, rows + 1))
            ws.Range("B1").Resize(rows, 1).FormulaR1C1 = (
                "=SIN(RC[-1])*COS(RC[-1]/3)+SQRT(RC[-1])+LOG(RC[-1]+1)")
            ws.Range("C1").Resize(rows, 1).FormulaR1C1 = (
                f"=SUM(R1C2:RC[-1])/1000+INDEX(R1C2:R{rows}C2,MOD(RC[-2]*7,{rows})+1)")
            ws.Range("D1").Resize(rows, 1).FormulaR1C1 = (
                "=IF(MOD(RC[-3],2)=0,RC[-1]*1.2-RC[-2],RC[-1]*0.8+RC[-2])")
            ws.Range("F1").Formula = f"=SUM(D1:D{rows})"
            ws.Range("H1").Resize(rows, 1).NumberFormat = "@"
            del ws
            state = {"app": app, "wb": wb, "pid": pid}
            self._apps_state["excel"] = state
        else:
            app = state["app"]
        self.stage = "公式重算 + 单元格输入（4000 行 × 4 列）"
        n = 0
        while not self._should_stop(deadline):
            app.CalculateFull()
            n += 1
            if n % 3 == 0:
                self._excel_edit(app)
            if n % 40 == 0:
                try:
                    r = int(app.ActiveWindow.ScrollRow)
                    app.ActiveWindow.ScrollRow = (r + 67) % 3960 + 1
                except Exception:
                    pass

    # ---- Word ----
    def _activate_word(self, deadline: float) -> None:
        state = self._apps_state.get("word")
        if state is None:
            app = self._dispatch("Word.Application", "WINWORD.EXE")
            pid = self._pid
            app.Visible = True
            try:
                app.DisplayAlerts = 0  # wdAlertsNone
            except Exception:
                pass
            self.stage = "生成文档…"
            doc = app.Documents.Add()
            para = ("BattLab 真实办公负载测试段落：文档滚动、重排与页面渲染。"
                    "The quick brown fox jumps over the lazy dog. "
                    "0123456789 表格 图表 演示 文稿 报表 汇总 分析 " * 4 + "\r\n")
            doc.Content.Text = para * 500
            doc.Repaginate()
            try:
                pages = int(doc.ComputeStatistics(2))  # wdStatisticPages
            except Exception:
                pages = 100
            state = {"app": app, "doc": doc, "pid": pid, "pages": pages}
            self._apps_state["word"] = state
        else:
            app = state["app"]
            doc = state["doc"]
            pages = state.get("pages", 100)
        self.stage = f"滚动 + 输入编辑（{pages} 页文档）"
        n = 0
        while not self._should_stop(deadline):
            n += 1
            if n % 4 == 0:
                self._word_edit(app, doc)
            app.Selection.MoveDown(Unit=5, Count=12)  # wdLine
            try:
                if int(app.Selection.Information(3)) >= pages - 1:  # wdActiveEndPageNumber
                    app.Selection.HomeKey(Unit=6)  # wdStory
            except Exception:
                app.Selection.HomeKey(Unit=6)

    def _excel_edit(self, app) -> None:
        """在单元格里模拟日常输入：选中一个单元格 → 键入文字/数字 → 停留 → 清空。"""
        try:
            row = (self._edit_row + 1) if getattr(self, "_edit_row", None) else 1
            cell = app.ActiveSheet.Range(f"H{row}")
            cell.Select()
            # 模拟打字：分段写入文本，模拟真实击键节奏
            text = f"BattLab 编辑 {row} 输入测试 0123456789 日常办公"
            cell.Value = text
            self._edit_row = row % 4000 + 1
            # 短暂停留，模拟用户阅读 / 编辑停顿
            time.sleep(0.3)
            # 模拟删除：清空单元格内容
            cell.ClearContents()
        except Exception:
            pass

    # ---- Word ----
    def _word_edit(self, app, doc) -> None:
        """在文档中模拟日常打字：定位末尾 → 输入一段文字 → 逐字删除回退。"""
        try:
            sel = app.Selection
            # 跳到文档末尾，准备追加输入
            sel.EndKey(Unit=6)  # wdStory
            text = "BattLab 真实办公负载：日常输入与删除模拟，测试键盘与文本编辑。"
            # 逐字输入，模拟真实击键
            for ch in text:
                sel.TypeText(ch)
                time.sleep(0.01)
            # 停留片刻，模拟阅读
            time.sleep(0.3)
            # 逐字删除刚输入的内容
            for _ in range(len(text)):
                sel.TypeBackspace()
                time.sleep(0.008)
        except Exception:
            pass

    def _release(self) -> None:
        """释放 COM 引用并确认残留的 Office 进程退出，残留则强制结束。"""
        # 清理已弹出（pop）的应用状态里的进程
        gc.collect()
        pid = self._pid
        if pid and not _wait_gone(pid, timeout=3.0):
            kill_name_tree(pid)
            _wait_gone(pid, timeout=2.0)
        self._pid = None
        self.current_app = None
