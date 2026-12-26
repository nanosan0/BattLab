"""真实 Office 自动化负载：PowerPoint 放映、Excel 公式重算、Word 滚动。

用本机已安装的 Microsoft Office（通过 win32com / COM 自动化驱动），按设定时长
在可用应用之间轮换（默认 20 秒换一个，全部按顺序循环）：

  * PowerPoint —— 现场生成含形状 / 文字 / 动画的演示文稿，循环全屏放映（自动换页）
  * Excel      —— 生成 4000 行公式表（三角函数 / 累积求和 / 索引），持续整表重算 + 滚动，
                 并穿插“选中单元格 → 输入文字 → 清空删除”的编辑动作
  * Word       —— 生成多页长文档，持续快速滚动翻页（触发重排 / 重绘），并穿插
                 “末尾输入文字 → 逐字删除回退”的打字编辑动作

检测到已装 Office 才启用；某个应用启动失败或不可用会自动跳过，全部不可用时
error 记录原因（上层降级为合成负载）。停止时关闭文档、退出应用；若进程仍残留，
按启动前后 PID 差集找到的进程号强制结束，保证不留下 Office 进程。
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
    """返回本机可用的 Office 应用 key 列表（按 ppt → excel → word 顺序）。"""
    try:
        import win32com.client  # noqa: F401
        import pythoncom  # noqa: F401
    except Exception:
        return []
    return [k for k in APP_ORDER if _find_exe(k) is not None]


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

    def __init__(self, apps: Optional[List[str]] = None, switch_seconds: float = 20.0) -> None:
        super().__init__()
        self.requested_apps = list(apps) if apps else None
        self.switch_seconds = max(4.0, float(switch_seconds))
        self.current_app: Optional[str] = None
        self.stage: str = ""
        self.switches: int = 0
        self._apps: List[str] = []
        self._pid: Optional[int] = None
        self._last_error: Optional[str] = None

    # ---- 可用性 ----
    @classmethod
    def available(cls):
        apps = detect_apps()
        if not apps:
            return False, "未检测到已安装的 Microsoft Office（PowerPoint / Excel / Word）或缺少 pywin32"
        return True, "、".join(APP_LABELS[a] for a in apps)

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
        if self.requested_apps:
            wanted = [a for a in self.requested_apps if a in apps]
        else:
            wanted = apps
        if not wanted:
            self.error = "未检测到已安装的 Microsoft Office（PowerPoint / Excel / Word）或缺少 pywin32"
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
        # 等待第一个应用进入实际负载（最多 18 秒）
        deadline = time.time() + 18.0
        while time.time() < deadline and self.error is None:
            if self.stage and "…" not in self.stage and "正在启动" not in self.stage:
                break
            if self._thread is not None and not self._thread.is_alive():
                break
            time.sleep(0.15)
        if self.error is None and (not self.stage or "…" in self.stage or "正在启动" in self.stage):
            self.error = "Office 在 18 秒内未完成启动"
        if self.error:
            self.stop()
        return self

    def stop(self) -> None:
        self._stop.set()
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout=6.0)
            if t.is_alive():
                # COM 调用可能正忙：直接结束我们启动的 Office 进程，让线程解阻塞
                pid = self._pid
                if pid:
                    kill_name_tree(pid)
                t.join(timeout=6.0)
        self._thread = None
        self.current_app = None
        self._pid = None

    # ---- 线程主体：应用轮换 ----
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
                t0 = time.time()
                self.current_app = None
                ok = False
                try:
                    self._run_one(app_key, t0 + self.switch_seconds)
                    ok = True
                    consecutive_fail = 0
                except Exception as exc:  # noqa: BLE001
                    self._last_error = f"{APP_LABELS[app_key]}：{exc}"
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
            pythoncom.CoUninitialize()

    def _run_one(self, key: str, deadline: float) -> None:
        if key == "ppt":
            self._run_ppt(deadline)
        elif key == "excel":
            self._run_excel(deadline)
        else:
            self._run_word(deadline)

    def _should_stop(self, deadline: float) -> bool:
        return self._stop.is_set() or time.time() >= deadline

    def _dispatch(self, prog_id: str, exe_name: str):
        import win32com.client
        before = _list_pids(exe_name)
        app = win32com.client.DispatchEx(prog_id)
        new_pids = _list_pids(exe_name) - before
        self._pid = min(new_pids) if new_pids else None
        return app

    # ---- PowerPoint ----
    def _run_ppt(self, deadline: float) -> None:
        state: Dict[str, object] = {}

        def work() -> None:
            app = self._dispatch("PowerPoint.Application", "POWERPNT.EXE")
            state["app"] = app
            app.Visible = True
            self.current_app = "ppt"
            self.stage = "生成演示文稿…"
            pres = app.Presentations.Add()
            state["pres"] = pres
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
            self.stage = f"放映中（{n_slides} 页自动换页循环）"
            ss = pres.SlideShowSettings
            try:
                ss.LoopUntilStopped = -1
            except Exception:
                pass
            try:
                ss.ShowWithAnimation = -1
            except Exception:
                pass
            ss.Run()
            del ss
            while not self._should_stop(deadline):
                time.sleep(0.15)

        try:
            work()
        finally:
            app = state.pop("app", None)
            pres = state.pop("pres", None)
            try:
                if pres is not None:
                    try:
                        pres.SlideShowWindow.View.Exit()
                    except Exception:
                        pass
                    try:
                        pres.Saved = True
                    except Exception:
                        pass
                    try:
                        pres.Close()
                    except Exception:
                        pass
                if app is not None:
                    try:
                        app.Quit()
                    except Exception:
                        pass
            finally:
                del pres, app, state
                self._release()

    # ---- Excel ----
    def _run_excel(self, deadline: float) -> None:
        state: Dict[str, object] = {}

        def work() -> None:
            app = self._dispatch("Excel.Application", "EXCEL.EXE")
            state["app"] = app
            app.Visible = True
            app.DisplayAlerts = False
            try:
                app.ScreenUpdating = True
            except Exception:
                pass
            self.current_app = "excel"
            self.stage = "生成公式表…"
            wb = app.Workbooks.Add()
            state["wb"] = wb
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
            # 预留一个编辑区：第 H 列留空，供后续模拟打字 / 删除
            ws.Range("H1").Resize(rows, 1).NumberFormat = "@"
            del ws
            self.stage = f"公式重算 + 单元格输入（{rows} 行 × 4 列）"
            n = 0
            while not self._should_stop(deadline):
                app.CalculateFull()
                n += 1
                # 每 3 次重算，穿插一次“选中单元格 → 输入文字 → 删除”的编辑动作
                if n % 3 == 0:
                    self._excel_edit(app)
                if n % 40 == 0:
                    try:
                        r = int(app.ActiveWindow.ScrollRow)
                        app.ActiveWindow.ScrollRow = (r + 67) % (rows - 40) + 1
                    except Exception:
                        pass

        try:
            work()
        finally:
            app = state.pop("app", None)
            wb = state.pop("wb", None)
            try:
                if wb is not None:
                    try:
                        wb.Close(False)
                    except Exception:
                        pass
                if app is not None:
                    try:
                        app.Quit()
                    except Exception:
                        pass
            finally:
                del wb, app, state
                self._release()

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
    def _run_word(self, deadline: float) -> None:
        state: Dict[str, object] = {}

        def work() -> None:
            app = self._dispatch("Word.Application", "WINWORD.EXE")
            state["app"] = app
            app.Visible = True
            try:
                app.DisplayAlerts = 0  # wdAlertsNone
            except Exception:
                pass
            self.current_app = "word"
            self.stage = "生成文档…"
            doc = app.Documents.Add()
            state["doc"] = doc
            para = ("BattLab 真实办公负载测试段落：文档滚动、重排与页面渲染。"
                    "The quick brown fox jumps over the lazy dog. "
                    "0123456789 表格 图表 演示 文稿 报表 汇总 分析 " * 4 + "\r\n")
            doc.Content.Text = para * 500
            doc.Repaginate()
            try:
                pages = int(doc.ComputeStatistics(2))  # wdStatisticPages
            except Exception:
                pages = 100
            self.stage = f"滚动 + 输入编辑（{pages} 页文档）"
            n = 0
            while not self._should_stop(deadline):
                n += 1
                # 每 4 次滚动，穿插一次“输入文字 → 逐字删除”的编辑动作
                if n % 4 == 0:
                    self._word_edit(app, doc)
                app.Selection.MoveDown(Unit=5, Count=12)  # wdLine
                try:
                    if int(app.Selection.Information(3)) >= pages - 1:  # wdActiveEndPageNumber
                        app.Selection.HomeKey(Unit=6)  # wdStory
                except Exception:
                    app.Selection.HomeKey(Unit=6)

        try:
            work()
        finally:
            app = state.pop("app", None)
            doc = state.pop("doc", None)
            try:
                if doc is not None:
                    try:
                        doc.Close(0)  # wdDoNotSaveChanges
                    except Exception:
                        pass
                if app is not None:
                    try:
                        app.Quit()
                    except Exception:
                        pass
            finally:
                del doc, app, state
                self._release()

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
        """释放 COM 引用并确认 Office 进程退出，残留则强制结束。"""
        pid = self._pid
        gc.collect()
        if pid and not _wait_gone(pid, timeout=3.0):
            kill_name_tree(pid)
            _wait_gone(pid, timeout=2.0)
        self._pid = None
        self.current_app = None
