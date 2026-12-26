"""CPU 功耗读取（Windows PDH「Energy Meter Interface」，纯 ctypes，免驱动免管理员）。

Windows 11 通过「Energy Meter Interface」（EMI）把 Intel RAPL 的封装功耗暴露为
PDH 性能计数器 `\\Energy Meter(RAPL_Package0_PKG)\\Power`（单位 mW），
无需内核驱动、无需管理员权限。

优先读「封装总功耗」(PKG)，读不到再回退「核心功耗」(PP0) / 「_Total」。
不可用时（非 Win11 / 计数器缺失 / PDH 失败）`read()` 返回 None，上层显示 `--`，
不影响其它功能。
"""
from __future__ import annotations

import ctypes
import os
import threading
import time
from ctypes import wintypes
from typing import Optional

# 候选计数器路径（按优先级：封装 > 核心 > _Total）
_COUNTER_PATHS = (
    r"\Energy Meter(RAPL_Package0_PKG)\Power",
    r"\Energy Meter(RAPL_Package0_PP0)\Power",
    r"\Energy Meter(_Total)\Power",
)
_PDH_FMT_DOUBLE = 0x00000200


class _PDH_FMT_COUNTERVALUE(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [
            ("longValue", ctypes.c_long),
            ("doubleValue", ctypes.c_double),
            ("largeValue", ctypes.c_longlong),
            ("AnsiStringValue", ctypes.c_char_p),
            ("WideStringValue", ctypes.c_wchar_p),
        ]

    _fields_ = [("CStatus", wintypes.DWORD), ("u", _U)]
    _anonymous_ = ("u",)


class CpuPower:
    """通过 EMI 读取 CPU 封装功耗（瓦特）。线程安全。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pdh = None
        self._query = None
        self._counter = None
        self._ok = False
        self._failed = os.name != "nt"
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
                wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                ctypes.POINTER(_PDH_FMT_COUNTERVALUE),
            ]
            pdh.PdhCloseQuery.argtypes = [wintypes.HANDLE]

            q = wintypes.HANDLE()
            if pdh.PdhOpenQueryW(None, None, ctypes.byref(q)) != 0:
                self._failed = True
                return
            added = False
            for path in _COUNTER_PATHS:
                h = wintypes.HANDLE()
                if pdh.PdhAddCounterW(q, path, None, ctypes.byref(h)) == 0:
                    self._pdh, self._query, self._counter = pdh, q, h
                    added = True
                    break
            if not added:
                pdh.PdhCloseQuery(q)
                self._failed = True
                return
            pdh.PdhCollectQueryData(q)  # 基线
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

    def read(self, min_interval: float = 0.5) -> Optional[float]:
        """返回 CPU 封装功耗（瓦特）；不可用返回 None。"""
        if not self._ok:
            return None
        now = time.time()
        with self._lock:
            if self._last_value is not None and now - self._last_read < min_interval:
                return self._last_value
            try:
                pdh, q, h = self._pdh, self._query, self._counter
                if pdh.PdhCollectQueryData(q) != 0:
                    return self._last_value
                dtype = wintypes.DWORD()
                val = _PDH_FMT_COUNTERVALUE()
                r = pdh.PdhGetFormattedCounterValue(h, _PDH_FMT_DOUBLE, ctypes.byref(dtype),
                                                    ctypes.byref(val))
                if r != 0 or val.CStatus != 0:
                    return self._last_value
                # mW → W
                watts = float(val.doubleValue) / 1000.0
                watts = round(max(0.0, watts), 2)
                self._last_read = now
                self._last_value = watts
                return watts
            except Exception:
                return self._last_value
