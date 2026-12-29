"""真实应用负载注册表（A 浏览器视频 / B 真实浏览器 / C Office 自动化 / D 真实网络流量）。"""
from __future__ import annotations

from typing import Any, Dict, Type

from .real_common import BaseRealLoad
from .real_net import DEFAULT_DOWNLOAD_MBPS, DEFAULT_UPLOAD_MBPS, NetworkLoad
from .real_office import OfficeLoad, detect_apps
from .real_web import BrowserLoad, BrowserVideoLoad

REAL_KINDS = ("video", "web", "office", "net")

REAL_INFO: Dict[str, Dict[str, Any]] = {
    "video": {
        "label": "真实浏览器视频",
        "short": "视频",
        "desc": "Edge 可见窗口打开 B 站视频页并在浏览器内播放",
        "hint": "会弹出 Edge 窗口打开 B 站视频页并自动播放（停止测试即关闭）",
        "cls": BrowserVideoLoad,
    },
    "web": {
        "label": "真实浏览器",
        "short": "浏览器",
        "desc": "系统 Edge（DevTools 协议）打开 B 站主页，滑动模拟浏览信息流",
        "hint": "会弹出 Edge 窗口打开 B 站主页并循环滑动浏览",
        "cls": BrowserLoad,
    },
    "office": {
        "label": "真实 Office 自动化",
        "short": "Office",
        "desc": "PowerPoint 放映 / Excel 公式重算 / Word 滚动（本机 Office COM 自动化轮换）",
        "hint": "会打开本机 Office 窗口并在 PowerPoint / Excel / Word 间轮换",
        "cls": OfficeLoad,
    },
    "net": {
        "label": "真实网络流量",
        "short": "网络",
        "desc": "持续下载 / 上传真实网络流量（Cloudflare / 阿里云镜像端点）",
        "hint": "需要联网；消耗真实流量，受带宽影响，复现性较差",
        "cls": NetworkLoad,
    },
}

# 混合真实场景里各段对应的真实负载
REAL_SEGMENT_KINDS: Dict[str, str] = {
    "office": "office",   # 办公生产力 → Office 自动化
    "web": "web",         # 网页浏览   → 浏览器 B 站主页滑动
    "video": "video",     # 视频播放   → 浏览器播放 B 站视频
    "chat": "net",        # 社交 / 会议 → 真实网络流量
}


def make_real_load(kind: str, **kwargs: Any) -> BaseRealLoad:
    """按类型创建真实负载实例（不启动，需调用 start()）。

    支持透传自定义地址：web_url（浏览网址，供 web）与 video_url（视频地址，供 video）。
    """
    info = REAL_INFO.get(kind)
    if not info:
        raise ValueError(f"未知的真实负载类型：{kind}")
    cls: Type[BaseRealLoad] = info["cls"]
    if kind == "web" and kwargs.get("web_url"):
        kwargs.setdefault("url", kwargs.pop("web_url"))
    elif kind == "video" and kwargs.get("video_url"):
        kwargs.setdefault("url", kwargs.pop("video_url"))
    return cls(**kwargs)


def probe_real() -> Dict[str, Dict[str, Any]]:
    """探测四类真实负载当前是否可用（给界面提示 / 文档用）。"""
    out: Dict[str, Dict[str, Any]] = {}
    for k, info in REAL_INFO.items():
        try:
            ok, why = info["cls"].available()
        except Exception as exc:  # noqa: BLE001
            ok, why = False, str(exc)
        out[k] = {
            "kind": k, "label": info["label"], "desc": info["desc"],
            "hint": info["hint"], "available": bool(ok), "reason": why,
        }
    return out


# 可作为测试场景（profile）的真实模式：混合 + 四个单项
REAL_PROFILES: Dict[str, Dict[str, Any]] = {
    "real": {
        "label": "真实应用 · 混合日常",
        "desc": "按轮次轮换真实应用：办公（Office 自动化）→ 网页（B 站主页滑动浏览）→ 视频（B 站浏览器播放）→ 社交 / 会议（真实网络流量）；"
                "只使用真实应用负载，某段不可用时自动跳过并继续，全部不可用时终止并提示",
        "kind": None,
    },
    "real_video": {"label": "真实视频 · 浏览器播放", "desc": REAL_INFO["video"]["desc"], "kind": "video"},
    "real_web": {"label": "真实浏览器 · B 站主页", "desc": REAL_INFO["web"]["desc"], "kind": "web"},
    "real_office": {"label": "真实 Office · 自动化", "desc": REAL_INFO["office"]["desc"], "kind": "office"},
    "real_net": {"label": "真实网络 · 下载 / 上传", "desc": REAL_INFO["net"]["desc"], "kind": "net"},
}

REAL_PROFILE = "real"
REAL_LABEL = REAL_PROFILES[REAL_PROFILE]["label"]
REAL_SINGLE_PROFILES: Dict[str, str] = {
    k: str(v["kind"]) for k, v in REAL_PROFILES.items() if v["kind"]
}

__all__ = [
    "REAL_KINDS", "REAL_INFO", "REAL_SEGMENT_KINDS", "REAL_PROFILES", "REAL_PROFILE",
    "REAL_LABEL", "REAL_SINGLE_PROFILES", "make_real_load", "probe_real",
    "DEFAULT_DOWNLOAD_MBPS", "DEFAULT_UPLOAD_MBPS", "detect_apps",
]
