"""可重复的负载生成器（CPU + 图形 / GPU）。

档位（profile）：
  idle   —— 不施加额外负载（测“待机/空载”续航）
  light  —— 少量线程 + 低占空比（近似文档 / 网页浏览）        + 轻度图形负载
  office —— 半核周期性突发负载（近似办公软件、视频会议）      + 中度图形负载
  heavy  —— 全核满载（近似渲染 / 编译 / 游戏）               + 重度图形负载

图形负载由 gfx.GraphicsLoad 提供（Windows 下 OpenGL 隐藏窗口渲染，模拟
视频播放 / 窗口合成 / 3D 渲染等日常图形场景），可用 gfx 参数显式指定
off / light / medium / heavy；传 None 则按档位取默认（PROFILE_GFX）。

说明：负载只影响 CPU 与 GPU，功耗差异会直接反映在电池放电功率上。
      屏幕亮度、Wi-Fi、后台程序等请自行保持一致，否则结果不可比。
"""
from __future__ import annotations

import math
import os
import threading
import time
from typing import Optional

from .gfx import GFX_LEVELS, PROFILE_GFX, GraphicsLoad, gfx_desc, resolve_level

PROFILES = {
    "idle": {"label": "空闲", "desc": "不施加额外负载，测空载续航"},
    "light": {"label": "轻度", "desc": "少量线程低占空比，近似文档 / 网页浏览"},
    "office": {"label": "办公", "desc": "半核周期性突发负载，近似办公软件 / 视频会议"},
    "heavy": {"label": "重度", "desc": "全核满载，近似渲染 / 编译 / 游戏"},
}


class LoadGenerator:
    """后台线程池负载 + 图形负载。使用 with 语句或 start()/stop() 控制生命周期。"""

    def __init__(self, profile: str = "office", threads: Optional[int] = None,
                 duty: Optional[float] = None, gfx: Optional[str] = None) -> None:
        if profile not in PROFILES and profile != "custom":
            raise ValueError(f"未知负载档位: {profile}")
        cpu = os.cpu_count() or 4
        self.profile = profile

        if profile == "idle":
            default_threads, default_duty, self.mode = 0, 0.0, "idle"
        elif profile == "light":
            default_threads, default_duty, self.mode = max(1, cpu // 4), 0.15, "steady"
        elif profile == "heavy":
            default_threads, default_duty, self.mode = cpu, 1.0, "steady"
        elif profile == "office":
            default_threads, default_duty, self.mode = max(1, (cpu + 1) // 2), 0.5, "burst"
        else:  # custom：用 duty 控制稳态占空比
            default_threads, default_duty, self.mode = max(1, (cpu + 1) // 2), 0.5, "steady"

        self.threads = default_threads if threads is None else max(0, int(threads))
        self.duty = default_duty if duty is None else max(0.0, min(1.0, float(duty)))
        if self.threads <= 0:
            self.mode = "idle"

        self._stop = threading.Event()
        self._workers = []

        # 图形负载：显式 gfx 优先，否则按档位取默认（idle/custom 默认关闭）
        self.gfx_level: str = resolve_level(gfx, profile if profile in PROFILES else "custom")
        self.gfx: Optional[GraphicsLoad] = (
            GraphicsLoad(self.gfx_level) if self.gfx_level in GFX_LEVELS and self.gfx_level != "off" else None
        )

    @property
    def gfx_desc(self) -> str:
        return gfx_desc(self.gfx_level)

    @property
    def gfx_active(self) -> bool:
        """图形负载是否真的在跑（可能因无 OpenGL 而降级跳过）。"""
        g = self.gfx
        return bool(g is not None and g._thread is not None and not g.error)

    # ---- 生命周期 ----
    def start(self) -> "LoadGenerator":
        if self.gfx is not None and self.gfx._thread is None and not self.gfx.error:
            try:
                self.gfx.start()
            except Exception:
                pass
        if self.mode == "idle":
            return self
        self._stop.clear()
        for idx in range(self.threads):
            t = threading.Thread(
                target=self._worker, args=(idx,),
                name=f"battlab-load-{idx}", daemon=True,
            )
            t.start()
            self._workers.append(t)
        return self

    def stop(self) -> None:
        self._stop.set()
        for t in self._workers:
            t.join(timeout=2.0)
        self._workers.clear()
        if self.gfx is not None:
            try:
                self.gfx.stop()
            except Exception:
                pass

    def __enter__(self) -> "LoadGenerator":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()

    # ---- 内部 ----
    def _worker(self, idx: int) -> None:
        if self.mode == "burst":
            # 20 秒一个周期：前 10 秒忙、后 10 秒闲；线程间轻微错峰
            phase0 = (idx % 3) * 0.7
            while not self._stop.is_set():
                phase = (time.monotonic() + phase0) % 20.0
                if phase < 10.0:
                    self._burn(0.25)
                else:
                    self._stop.wait(0.25)
        else:
            if self.duty >= 0.999:
                while not self._stop.is_set():
                    self._burn(0.25)
            elif self.duty <= 0.001:
                return
            else:
                on = 0.1
                off = on * (1.0 - self.duty) / self.duty
                while not self._stop.is_set():
                    self._burn(on)
                    if self._stop.wait(off):
                        break

    def _burn(self, seconds: float) -> None:
        """持续做一段混合浮点/整数运算，直到时间到或收到停止信号。"""
        stop = self._stop
        end = time.monotonic() + seconds
        acc = 0.0
        i = 0
        while not stop.is_set() and time.monotonic() < end:
            for j in range(1500):
                acc += math.sqrt((i + j) & 0xFFFF) * 0.0001
                acc = acc % 1000.0 + 1.0
            i += 1
        self._sink = acc  # 防止被优化掉
