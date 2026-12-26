"""真实应用负载的公共辅助：资源路径、进程清理、基类。"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Optional, Tuple


def asset_path(*parts: str) -> Path:
    """定位随程序分发的资源文件（assets/...），兼容 PyInstaller 单文件。"""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        cand = Path(sys._MEIPASS).joinpath("assets", *parts)
        if cand.exists():
            return cand
    return Path(__file__).resolve().parents[1].joinpath("assets", *parts)


def find_edge() -> Optional[Path]:
    """定位系统 Microsoft Edge（Windows）。"""
    if os.name != "nt":
        return None
    cands = []
    try:
        import winreg
        for exe in ("msedge.exe",):
            try:
                with winreg.OpenKey(
                    winreg.HKEY_LOCAL_MACHINE,
                    rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}",
                ) as key:
                    cands.insert(0, Path(winreg.QueryValueEx(key, "")[0]))
            except OSError:
                pass
    except Exception:
        pass
    found = shutil.which("msedge")
    if found:
        cands.append(Path(found))
    for env in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA"):
        base = os.environ.get(env)
        if base:
            cands.append(Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe")
    for c in cands:
        try:
            if c and c.exists():
                return c
        except OSError:
            continue
    return None


def kill_tree(pid: Optional[int]) -> None:
    """强制结束进程及其子进程（Windows 用 taskkill /T /F）。"""
    if not pid:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(int(pid))],
                capture_output=True, timeout=8,
            )
        else:
            os.kill(int(pid), 9)
    except Exception:
        pass


def kill_name_tree(pid: Optional[int]) -> None:
    """结束指定进程（不递归），用于 Office 这类单进程应用。"""
    if not pid:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/PID", str(int(pid))],
                           capture_output=True, timeout=8)
    except Exception:
        pass


def rmtree_retry(path: Optional[str], attempts: int = 16) -> None:
    if not path:
        return
    for _ in range(attempts):
        try:
            shutil.rmtree(path, ignore_errors=False)
            return
        except FileNotFoundError:
            return
        except OSError:
            time.sleep(0.3)
    shutil.rmtree(path, ignore_errors=True)


class BaseRealLoad:
    """真实应用负载基类。子类实现 start()/stop() 与 detail 属性。

    统一约定：
      * start() 成功则 error 为 None，失败则 error 为原因字符串（不抛异常）。
      * stop() 可重复调用，负责清理全部子进程 / 临时文件。
    """

    kind: str = "base"
    label: str = "真实负载"
    desc: str = ""

    def __init__(self) -> None:
        self.error: Optional[str] = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    @property
    def active(self) -> bool:
        return bool(self._thread is not None and self._thread.is_alive() and not self.error)

    @property
    def detail(self) -> str:
        return self.desc

    @classmethod
    def available(cls) -> Tuple[bool, str]:
        return True, ""

    def start(self) -> "BaseRealLoad":
        return self

    def stop(self) -> None:
        self._stop.set()

    def __enter__(self) -> "BaseRealLoad":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()
