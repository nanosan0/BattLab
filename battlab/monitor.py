"""采样记录、运行目录管理与系统辅助（防睡眠 / 亮度）。"""
from __future__ import annotations

import csv
import ctypes
import json
import platform
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from .providers import BatteryProvider
from .readings import CSV_FIELDS, Reading


# --------------------------------------------------------------------------
# 记录器
# --------------------------------------------------------------------------
class Recorder:
    """把每次采样实时写入 <run_dir>/data.csv（逐行 flush，崩溃不丢数据）。"""

    def __init__(self, run_dir, provider: BatteryProvider, interval: float = 2.0) -> None:
        self.run_dir = Path(run_dir)
        self.interval = float(interval)
        self.provider = provider
        self.csv_path = self.run_dir / "data.csv"
        self.start_ts: Optional[float] = None
        self.count = 0
        self.last: Optional[Reading] = None
        self._fh = None
        self._writer = None

    def open(self) -> "Recorder":
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self._fh = self.csv_path.open("w", newline="", encoding="utf-8")
        self._writer = csv.DictWriter(self._fh, fieldnames=CSV_FIELDS)
        self._writer.writeheader()
        self._fh.flush()
        self.start_ts = time.time()
        return self

    def sample(self) -> Reading:
        if self._writer is None:
            self.open()
        r = self.provider.read()
        owns_ts = bool(getattr(self.provider, "owns_ts", False))
        if not owns_ts:
            # 虚拟电池自带时钟，其余数据源用真实时间
            r.ts = time.time()
        elif self.count == 0:
            self.start_ts = r.ts          # 虚拟时钟：elapsed 从第一条读数起算
        if self.start_ts is None:
            self.start_ts = r.ts
        self._writer.writerow(r.row(self.start_ts))
        self._fh.flush()
        self.count += 1
        self.last = r
        return r

    def close(self) -> None:
        if self._fh is not None:
            try:
                self._fh.flush()
            finally:
                self._fh.close()
                self._fh = None
                self._writer = None

    def __enter__(self) -> "Recorder":
        return self.open()

    def __exit__(self, *exc) -> None:
        self.close()


# --------------------------------------------------------------------------
# 元数据
# --------------------------------------------------------------------------
def write_meta(run_dir, meta: Dict[str, Any]) -> Path:
    path = Path(run_dir) / "meta.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def load_meta(run_dir) -> Dict[str, Any]:
    path = Path(run_dir) / "meta.json"
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass
    return {}


def save_summary(run_dir, summary: Dict[str, Any]) -> Path:
    path = Path(run_dir) / "summary.json"
    path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def host_summary() -> Dict[str, Any]:
    """记录测试机型，便于多台机器对比。"""
    return {
        "os": platform.platform(),
        "machine": platform.machine(),
        "processor": platform.processor(),
        "python": platform.python_version(),
        "hostname": platform.node(),
    }


# --------------------------------------------------------------------------
# 系统辅助
# --------------------------------------------------------------------------
class KeepAwake:
    """测试期间阻止系统睡眠 / 关闭显示器（Windows: SetThreadExecutionState）。

    enabled=False 时不调用任何系统接口（用户可在界面 / 命令行关闭）；
    prevent_display=False 时只阻止睡眠，不阻止显示器自动关闭（黑屏）。
    """

    _ES_CONTINUOUS = 0x80000000
    _ES_SYSTEM_REQUIRED = 0x00000001
    _ES_DISPLAY_REQUIRED = 0x00000002

    def __init__(self, enabled: bool = True, prevent_display: bool = True) -> None:
        self.enabled = bool(enabled)
        self.prevent_display = bool(prevent_display)
        self._active = False

    def flags(self) -> int:
        """本次要设置的执行状态标志位：防睡眠 +（可选）防黑屏。"""
        f = self._ES_CONTINUOUS | self._ES_SYSTEM_REQUIRED
        if self.prevent_display:
            f |= self._ES_DISPLAY_REQUIRED
        return f

    def __enter__(self) -> "KeepAwake":
        if self.enabled and platform.system() == "Windows":
            try:
                import ctypes
                k32 = ctypes.windll.kernel32
                k32.SetThreadExecutionState(self.flags())
                self._active = True
            except Exception:
                self._active = False
        return self

    def __exit__(self, *exc) -> None:
        if self._active:
            try:
                import ctypes
                ctypes.windll.kernel32.SetThreadExecutionState(self._ES_CONTINUOUS)
            except Exception:
                pass
            self._active = False


def _run_ps(script: str, timeout: float = 15.0) -> Optional[str]:
    """执行 PowerShell 脚本并返回 stdout 文本；找不到 PowerShell 或调用失败返回 None。"""
    ps = shutil.which("powershell") or shutil.which("pwsh")
    if not ps:
        return None
    try:
        proc = subprocess.run(
            [ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
            capture_output=True, timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return (proc.stdout or b"").decode("utf-8", errors="replace")


class _Point(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _PhysicalMonitor(ctypes.Structure):
    _fields_ = [
        ("hPhysicalMonitor", ctypes.c_void_p),
        ("szPhysicalMonitorDescription", ctypes.c_wchar * 128),
    ]


def _dxva2_monitors():
    """取主显示器的物理显示器句柄（dxva2 DDC/CI）。返回 (dxva2, array, count)。"""
    if platform.system() != "Windows":
        return None, None, 0
    try:
        user32 = ctypes.windll.user32
        dxva2 = ctypes.WinDLL("dxva2")
        user32.MonitorFromPoint.argtypes = [_Point, ctypes.c_uint]
        user32.MonitorFromPoint.restype = ctypes.c_void_p
        dxva2.GetNumberOfPhysicalMonitorsFromHMONITOR.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint)]
        dxva2.GetNumberOfPhysicalMonitorsFromHMONITOR.restype = ctypes.c_int
        dxva2.GetPhysicalMonitorsFromHMONITOR.argtypes = [
            ctypes.c_void_p, ctypes.c_uint, ctypes.POINTER(_PhysicalMonitor)]
        dxva2.GetPhysicalMonitorsFromHMONITOR.restype = ctypes.c_int
        dxva2.GetMonitorBrightness.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint),
            ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint)]
        dxva2.GetMonitorBrightness.restype = ctypes.c_int
        dxva2.SetMonitorBrightness.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        dxva2.SetMonitorBrightness.restype = ctypes.c_int
        dxva2.DestroyPhysicalMonitors.argtypes = [
            ctypes.c_uint, ctypes.POINTER(_PhysicalMonitor)]
        dxva2.DestroyPhysicalMonitors.restype = ctypes.c_int

        hmon = user32.MonitorFromPoint(_Point(0, 0), 1)   # MONITOR_DEFAULTTOPRIMARY
        if not hmon:
            return None, None, 0
        n = ctypes.c_uint(0)
        if not dxva2.GetNumberOfPhysicalMonitorsFromHMONITOR(hmon, ctypes.byref(n)) or n.value <= 0:
            return None, None, 0
        arr = (_PhysicalMonitor * n.value)()
        if not dxva2.GetPhysicalMonitorsFromHMONITOR(hmon, n.value, arr):
            return None, None, 0
        return dxva2, arr, int(n.value)
    except Exception:
        return None, None, 0


def _dxva2_release(dxva2, arr, n: int) -> None:
    if dxva2 is not None and arr is not None and n > 0:
        try:
            dxva2.DestroyPhysicalMonitors(n, arr)
        except Exception:
            pass


def _dxva2_get_brightness() -> Optional[int]:
    """DDC/CI 读取主显示器亮度（0-100）；不可用返回 None。"""
    dxva2, arr, n = _dxva2_monitors()
    if dxva2 is None:
        return None
    try:
        for i in range(n):
            mn, cur, mx = ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint()
            if dxva2.GetMonitorBrightness(arr[i].hPhysicalMonitor,
                                          ctypes.byref(mn), ctypes.byref(cur), ctypes.byref(mx)):
                if mx.value > mn.value:
                    pct = (cur.value - mn.value) * 100.0 / (mx.value - mn.value)
                    return int(round(max(0.0, min(100.0, pct))))
                return int(cur.value)
        return None
    finally:
        _dxva2_release(dxva2, arr, n)


def _dxva2_set_brightness(level: int) -> bool:
    """DDC/CI 设置主显示器亮度（0-100）；成功返回 True。"""
    dxva2, arr, n = _dxva2_monitors()
    if dxva2 is None:
        return False
    ok_any = False
    try:
        for i in range(n):
            mn, cur, mx = ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint()
            if not dxva2.GetMonitorBrightness(arr[i].hPhysicalMonitor,
                                              ctypes.byref(mn), ctypes.byref(cur), ctypes.byref(mx)):
                continue
            if mx.value <= mn.value:
                continue
            raw = int(round(mn.value + (mx.value - mn.value) * level / 100.0))
            if dxva2.SetMonitorBrightness(arr[i].hPhysicalMonitor, raw):
                ok_any = True
        return ok_any
    finally:
        _dxva2_release(dxva2, arr, n)


def get_brightness() -> Optional[int]:
    """读取当前屏幕亮度（0-100）：优先 dxva2 DDC/CI，其次 WMI；不支持返回 None。"""
    v = _dxva2_get_brightness()
    if v is not None:
        return v
    if platform.system() != "Windows":
        return None
    script = (
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
        "$ErrorActionPreference='Stop';"
        "$b=Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness "
        "| Select-Object -First 1 -ExpandProperty CurrentBrightness;"
        "Write-Output $b"
    )
    text = _run_ps(script, timeout=10.0)
    if not text:
        return None
    for line in reversed(text.strip().splitlines()):
        line = line.strip()
        if line.isdigit():
            return max(0, min(100, int(line)))
    return None


def _wmi_set_brightness(level: int) -> tuple:
    if platform.system() != "Windows":
        return False, "仅支持 Windows 屏幕亮度调节，请手动设置"
    if not (shutil.which("powershell") or shutil.which("pwsh")):
        return False, "未找到 PowerShell"
    script = (
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
        "$ErrorActionPreference='Stop';"
        "$m=Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods;"
        f"$m|ForEach-Object{{$_.WmiSetBrightness(1,{level})}};'ok'"
    )
    text = _run_ps(script)
    if text is None:
        return False, "调用失败"
    return ("ok" in text), ("已设置亮度" if "ok" in text else "设备不支持亮度控制，请手动设置")


def set_brightness(level: int) -> tuple:
    """尝试把屏幕亮度设为 level（0-100）。返回 (ok, message)。

    优先 dxva2 DDC/CI（纯 ctypes，快），失败时回退 WMI（PowerShell）。
    外接屏 / 台式机不支持时返回 (False, ...)。
    """
    level = int(max(0, min(100, level)))
    if _dxva2_set_brightness(level):
        return True, "已设置亮度"
    return _wmi_set_brightness(level)


def set_brightness_keep(level: int) -> Tuple[bool, str, Optional[int]]:
    """把屏幕亮度设为 level，并读回原亮度。返回 (ok, message, 原亮度)。"""
    level = int(max(0, min(100, level)))
    orig = _dxva2_get_brightness()
    if _dxva2_set_brightness(level):
        return True, "已设置亮度", orig
    if platform.system() != "Windows":
        return False, "仅支持 Windows 屏幕亮度调节，请手动设置", None
    if not (shutil.which("powershell") or shutil.which("pwsh")):
        return False, "未找到 PowerShell", None
    script = (
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
        "$ErrorActionPreference='Stop';"
        "$b=Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness "
        "| Select-Object -First 1 -ExpandProperty CurrentBrightness;"
        "$m=Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods;"
        f"$m|ForEach-Object{{$_.WmiSetBrightness(1,{level})}};"
        "\"orig=$b\";'ok'"
    )
    text = _run_ps(script)
    if text is None:
        return False, "调用失败", None
    ok = "ok" in text
    orig_wmi: Optional[int] = None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("orig="):
            raw = line[5:].strip()
            if raw.isdigit():
                orig_wmi = max(0, min(100, int(raw)))
    return ok, ("已设置亮度" if ok else "设备不支持亮度控制，请手动设置"), orig_wmi


class BrightnessLock:
    """测试期间固定屏幕亮度（默认开启，可在界面 / 命令行关闭）。

    - 进入时把亮度设为目标值，并记录原亮度；
    - 测试期间每隔 reapply_seconds 重申一次，抵消系统自适应亮度 / 节能调暗；
    - 退出时恢复原亮度（若读到过原亮度）。
    enabled=False 时不做任何系统调用；设备不支持（显示器不支持 DDC/CI / WMI 亮度控制）时
    ok=False，测试继续，不抛异常。
    """

    def __init__(self, level: int = 80, enabled: bool = True,
                 reapply_seconds: float = 30.0) -> None:
        self.level = int(max(0, min(100, level)))
        self.enabled = bool(enabled)
        self.reapply_seconds = max(5.0, float(reapply_seconds))
        self.original: Optional[int] = None
        self.ok = False
        self.message = ""
        self._active = False
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._io_lock = threading.Lock()

    def _apply(self, level: int) -> Tuple[bool, str]:
        with self._io_lock:
            return set_brightness(level)

    def __enter__(self) -> "BrightnessLock":
        if not self.enabled:
            return self
        ok, msg, orig = set_brightness_keep(self.level)
        self.ok = bool(ok)
        self.message = msg
        self.original = orig
        if self.ok:
            self._active = True
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._loop, name="battlab-brightness", daemon=True)
            self._thread.start()
        return self

    def _loop(self) -> None:
        while not self._stop.wait(self.reapply_seconds):
            if self._stop.is_set():
                break
            try:
                self._apply(self.level)
            except Exception:
                pass

    def __exit__(self, *exc) -> None:
        if not self._active:
            return
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=16.0)
            self._thread = None
        if self.original is not None and self.original != self.level:
            try:
                self._apply(self.original)
            except Exception:
                pass
        self._active = False
