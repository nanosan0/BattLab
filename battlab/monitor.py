"""采样记录、运行目录管理与系统辅助（防睡眠 / 亮度）。"""
from __future__ import annotations

import csv
import json
import platform
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, Optional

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


def set_brightness(level: int) -> tuple:
    """尝试把屏幕亮度设为 level（0-100）。返回 (ok, message)。

    仅 Windows 且设备支持 WMI 亮度控制时生效（外接屏、台式机通常不支持）。
    """
    if platform.system() != "Windows":
        return False, "仅支持 Windows 内屏亮度调节，请手动设置"
    level = int(max(0, min(100, level)))
    ps = shutil.which("powershell") or shutil.which("pwsh")
    if not ps:
        return False, "未找到 PowerShell"
    script = (
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
        "$ErrorActionPreference='Stop';"
        "$m=Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods;"
        f"$m|ForEach-Object{{$_.WmiSetBrightness(1,{level})}};'ok'"
    )
    try:
        proc = subprocess.run(
            [ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
            capture_output=True, timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return False, "调用失败"
    text = (proc.stdout or b"").decode("utf-8", errors="replace")
    return ("ok" in text), ("已设置亮度" if "ok" in text else "设备不支持亮度控制，请手动设置")
