"""系统硬件状态读取：CPU 频率 / 屏幕刷新率（Windows 优先，纯 ctypes，无第三方依赖）。

- CPU 频率：优先 PDH `\\Processor Information(_Total)\\% Processor Performance` × 基准频率
  （口径接近任务管理器，随负载动态变化）；不可用时回退 CallNtPowerInformation。
- 屏幕刷新率：EnumDisplaySettingsW 读取主显示器当前模式。
非 Windows 或接口不可用时返回 None，调用方显示 "--" 即可。
"""
from __future__ import annotations

import ctypes
import os
import platform
import threading
import time
from ctypes import wintypes
from typing import Optional

_PDH_FMT_DOUBLE = 0x00000200
_PERF_COUNTER_PATH = r"\Processor Information(_Total)\% Processor Performance"


def _base_frequency_mhz() -> Optional[float]:
    """CPU 基准频率（MHz）：注册表 ~MHz，失败时回退 CallNtPowerInformation 的 MaxMhz。"""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
            val, _ = winreg.QueryValueEx(k, "~MHz")
            val = float(val)
            if val > 0:
                return val
    except Exception:
        pass
    try:
        class _ProcessorPowerInformation(ctypes.Structure):
            _fields_ = [
                ("Number", ctypes.c_ulong),
                ("MaxMhz", ctypes.c_ulong),
                ("CurrentMhz", ctypes.c_ulong),
                ("MhzLimit", ctypes.c_ulong),
                ("MaxIdleState", ctypes.c_ulong),
                ("CurrentIdleState", ctypes.c_ulong),
            ]

        n = int(os.cpu_count() or 0)
        if n <= 0:
            return None
        buf = (_ProcessorPowerInformation * n)()
        fn = ctypes.windll.powrprof.CallNtPowerInformation
        fn.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong,
                       ctypes.c_void_p, ctypes.c_ulong]
        fn.restype = ctypes.c_ulong
        if fn(11, None, 0, ctypes.byref(buf), ctypes.sizeof(buf)) != 0:
            return None
        vals = [float(p.MaxMhz) for p in buf if p.MaxMhz > 0]
        return (sum(vals) / len(vals)) if vals else None
    except Exception:
        return None


def _nt_current_frequency_mhz() -> Optional[float]:
    """CallNtPowerInformation(ProcessorInformation) 的当前频率（部分机型为固定值）。"""
    if platform.system() != "Windows":
        return None
    try:
        class _ProcessorPowerInformation(ctypes.Structure):
            _fields_ = [
                ("Number", ctypes.c_ulong),
                ("MaxMhz", ctypes.c_ulong),
                ("CurrentMhz", ctypes.c_ulong),
                ("MhzLimit", ctypes.c_ulong),
                ("MaxIdleState", ctypes.c_ulong),
                ("CurrentIdleState", ctypes.c_ulong),
            ]

        n = int(os.cpu_count() or 0)
        if n <= 0:
            return None
        buf = (_ProcessorPowerInformation * n)()
        fn = ctypes.windll.powrprof.CallNtPowerInformation
        fn.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong,
                       ctypes.c_void_p, ctypes.c_ulong]
        fn.restype = ctypes.c_ulong
        if fn(11, None, 0, ctypes.byref(buf), ctypes.sizeof(buf)) != 0:
            return None
        vals = [float(p.CurrentMhz) for p in buf if p.CurrentMhz > 0]
        if not vals:
            return None
        return sum(vals) / len(vals)
    except Exception:
        return None


class _PDH_FMT_COUNTERVALUE(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [
            ("longValue", ctypes.c_long),
            ("doubleValue", ctypes.c_double),
            ("largeValue", ctypes.c_longlong),
        ]

    _fields_ = [("CStatus", wintypes.DWORD), ("u", _U)]
    _anonymous_ = ("u",)


class CpuFrequency:
    """CPU 当前频率（MHz）。PDH 性能计数器优先，回退 NtPowerInformation。线程安全。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pdh = None
        self._query = None
        self._counter = None
        self._ok = False
        self._failed = os.name != "nt"
        self._base = _base_frequency_mhz() if os.name == "nt" else None
        self._last_read = 0.0
        self._last_value: Optional[float] = None
        self._init()

    @property
    def available(self) -> bool:
        return self._ok

    def _init(self) -> None:
        if self._failed:
            return
        try:
            pdh = ctypes.WinDLL("pdh")
            pdh.PdhOpenQueryW.argtypes = [ctypes.c_wchar_p, ctypes.c_void_p,
                                          ctypes.POINTER(wintypes.HANDLE)]
            pdh.PdhAddCounterW.argtypes = [wintypes.HANDLE, ctypes.c_wchar_p, ctypes.c_void_p,
                                           ctypes.POINTER(wintypes.HANDLE)]
            pdh.PdhCollectQueryData.argtypes = [wintypes.HANDLE]
            pdh.PdhGetFormattedCounterValue.argtypes = [
                wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p,
                ctypes.POINTER(_PDH_FMT_COUNTERVALUE),
            ]
            pdh.PdhCloseQuery.argtypes = [wintypes.HANDLE]

            q = wintypes.HANDLE()
            if pdh.PdhOpenQueryW(None, None, ctypes.byref(q)) != 0:
                self._failed = True
                return
            h = wintypes.HANDLE()
            if pdh.PdhAddCounterW(q, _PERF_COUNTER_PATH, None, ctypes.byref(h)) != 0:
                pdh.PdhCloseQuery(q)
                self._failed = True
                return
            pdh.PdhCollectQueryData(q)   # 速率型计数器先采一次基线
            self._pdh, self._query, self._counter = pdh, q, h
            self._ok = True
        except Exception:
            self._failed = True
            self._ok = False

    def close(self) -> None:
        with self._lock:
            try:
                if self._ok and self._pdh is not None and self._query is not None:
                    self._pdh.PdhCloseQuery(self._query)
            except Exception:
                pass
            self._ok = False
            self._failed = True

    def __del__(self) -> None:  # pragma: no cover
        try:
            self.close()
        except Exception:
            pass

    def read(self, min_interval: float = 0.4) -> Optional[float]:
        """返回当前 CPU 频率（MHz）；不可用返回 None。"""
        if os.name != "nt":
            return None
        now = time.time()
        with self._lock:
            if self._last_value is not None and now - self._last_read < min_interval:
                return self._last_value
            val: Optional[float] = None
            if self._ok and self._base:
                try:
                    pdh = self._pdh
                    if pdh.PdhCollectQueryData(self._query) == 0:
                        v = _PDH_FMT_COUNTERVALUE()
                        if pdh.PdhGetFormattedCounterValue(
                                self._counter, _PDH_FMT_DOUBLE, None, ctypes.byref(v)) == 0 \
                                and v.CStatus == 0:
                            perf = float(v.doubleValue)
                            if perf > 0:
                                val = self._base * perf / 100.0
                except Exception:
                    val = None
            if val is None or val <= 0:
                val = _nt_current_frequency_mhz()
            self._last_read = now
            if val is not None:
                self._last_value = val
            return self._last_value


_DEFAULT_CPU_FREQ: Optional[CpuFrequency] = None
_DEFAULT_LOCK = threading.Lock()


def cpu_frequency_mhz() -> Optional[float]:
    """当前 CPU 频率（MHz）的便捷函数；不可用返回 None。"""
    global _DEFAULT_CPU_FREQ
    if platform.system() != "Windows":
        return None
    try:
        with _DEFAULT_LOCK:
            if _DEFAULT_CPU_FREQ is None:
                _DEFAULT_CPU_FREQ = CpuFrequency()
            inst = _DEFAULT_CPU_FREQ
        return inst.read()
    except Exception:
        return None


def screen_refresh_hz() -> Optional[int]:
    """主显示器当前刷新率（Hz）。Windows: EnumDisplaySettingsW 读取当前显示模式。"""
    if platform.system() != "Windows":
        return None
    try:
        class _DEVMODEW(ctypes.Structure):
            _fields_ = [
                ("dmDeviceName", ctypes.c_wchar * 32),
                ("dmSpecVersion", ctypes.c_ushort),
                ("dmDriverVersion", ctypes.c_ushort),
                ("dmSize", ctypes.c_ushort),
                ("dmDriverExtra", ctypes.c_ushort),
                ("dmFields", ctypes.c_uint),
                ("dmPositionX", ctypes.c_long),
                ("dmPositionY", ctypes.c_long),
                ("dmDisplayOrientation", ctypes.c_uint),
                ("dmDisplayFixedOutput", ctypes.c_uint),
                ("dmColor", ctypes.c_short),
                ("dmDuplex", ctypes.c_short),
                ("dmYResolution", ctypes.c_short),
                ("dmTTOption", ctypes.c_short),
                ("dmCollate", ctypes.c_short),
                ("dmFormName", ctypes.c_wchar * 32),
                ("dmLogPixels", ctypes.c_ushort),
                ("dmBitsPerPel", ctypes.c_uint),
                ("dmPelsWidth", ctypes.c_uint),
                ("dmPelsHeight", ctypes.c_uint),
                ("dmDisplayFlags", ctypes.c_uint),
                ("dmDisplayFrequency", ctypes.c_uint),
                ("dmICMMethod", ctypes.c_uint),
                ("dmICMIntent", ctypes.c_uint),
                ("dmMediaType", ctypes.c_uint),
                ("dmDitherType", ctypes.c_uint),
                ("dmReserved1", ctypes.c_uint),
                ("dmReserved2", ctypes.c_uint),
                ("dmPanningWidth", ctypes.c_uint),
                ("dmPanningHeight", ctypes.c_uint),
            ]

        dm = _DEVMODEW()
        dm.dmSize = ctypes.sizeof(_DEVMODEW)
        fn = ctypes.windll.user32.EnumDisplaySettingsW
        fn.argtypes = [ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_void_p]
        fn.restype = ctypes.c_int
        # ENUM_CURRENT_SETTINGS = 0xFFFFFFFF
        if not fn(None, 0xFFFFFFFF, ctypes.byref(dm)):
            return None
        hz = int(dm.dmDisplayFrequency)
        if hz <= 0:
            return None
        return hz
    except Exception:
        return None
