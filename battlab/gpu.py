"""GPU 使用率读取（Windows PDH 性能计数器，纯 ctypes）。

读取 `\\GPU Engine(*)\\Utilization Percentage`（Win10 1709+ 提供），
按引擎类型（3D / Copy / VideoDecode / VideoEncode …）汇总后取最大值，
口径接近任务管理器的「GPU 利用率」。

不可用时（非 Windows / 计数器缺失 / PDH 调用失败）`read()` 返回 None，
上层界面显示 `--` 即可，不影响其它功能。
"""
from __future__ import annotations

import ctypes
import os
import threading
import time
from ctypes import wintypes
from typing import Dict, Optional

_COUNTER_PATH = r"\GPU Engine(*)\Utilization Percentage"
_PDH_FMT_DOUBLE = 0x00000200
_PDH_MORE_DATA = 0x800007D2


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


class _PDH_FMT_COUNTERVALUE_ITEM_W(ctypes.Structure):
    _fields_ = [("szName", ctypes.c_wchar_p), ("FmtValue", _PDH_FMT_COUNTERVALUE)]


class GpuUsage:
    """PDH 读取 GPU 使用率（0~100）。线程安全。"""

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
            pdh.PdhGetFormattedCounterArrayW.argtypes = [
                wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
            ]
            pdh.PdhCloseQuery.argtypes = [wintypes.HANDLE]
            pdh.PdhRemoveCounter.argtypes = [wintypes.HANDLE]

            q = wintypes.HANDLE()
            if pdh.PdhOpenQueryW(None, None, ctypes.byref(q)) != 0:
                self._failed = True
                return
            h = wintypes.HANDLE()
            if pdh.PdhAddCounterW(q, _COUNTER_PATH, None, ctypes.byref(h)) != 0:
                pdh.PdhCloseQuery(q)
                self._failed = True
                return
            # 速率型计数器需要两次采集才有值；这里先采一次基线
            pdh.PdhCollectQueryData(q)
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

    def __del__(self) -> None:  # pragma: no cover - 解释器退出时可能已清理
        try:
            self.close()
        except Exception:
            pass

    def read(self, min_interval: float = 0.25) -> Optional[float]:
        """返回 GPU 使用率（0~100）；不可用返回 None。"""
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
                size = wintypes.DWORD(0)
                count = wintypes.DWORD(0)
                r = pdh.PdhGetFormattedCounterArrayW(h, _PDH_FMT_DOUBLE, ctypes.byref(size),
                                                     ctypes.byref(count), None)
                if (r & 0xFFFFFFFF) != _PDH_MORE_DATA or not size.value:
                    self._last_read = now
                    self._last_value = 0.0
                    return self._last_value
                buf = (ctypes.c_byte * size.value)()
                r = pdh.PdhGetFormattedCounterArrayW(h, _PDH_FMT_DOUBLE, ctypes.byref(size),
                                                     ctypes.byref(count), buf)
                if r != 0:
                    return self._last_value
                items = ctypes.cast(buf, ctypes.POINTER(_PDH_FMT_COUNTERVALUE_ITEM_W))
                groups: Dict[str, float] = {}
                for i in range(count.value):
                    it = items[i]
                    if it.FmtValue.CStatus != 0:
                        continue
                    name = it.szName or ""
                    p = name.rfind("engtype_")
                    kind = name[p + 8:].strip("\x00 ") if p >= 0 else "other"
                    groups[kind] = groups.get(kind, 0.0) + float(it.FmtValue.doubleValue)
                val = max(groups.values()) if groups else 0.0
                val = max(0.0, min(100.0, round(val, 1)))
                self._last_read = now
                self._last_value = val
                return val
            except Exception:
                return self._last_value
