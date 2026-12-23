"""hardsub 设置解析: `hardsub.*` 命名空间 -> 不可变配置对象。

画面文字翻译(内嵌硬字幕替换): AI 字幕完成后自动接续的后台任务——OCR 识别
画面内嵌文字 -> 小寻翻译 -> 原位擦除+相似排版重绘 -> 编码新视频安全替换。
键的默认值与校验归 configuration/service.py 所有; 本模块只负责把已保存的
payload 收敛成强类型配置。
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from ..rules.fonts import (
    DEFAULT_FONT_FAMILY,
    resolve_font_family,
    sanitize_font_family,
    sanitize_fonts,
)

# 两轮采样: 初筛每 scan_stride 帧抽 1 帧做"有无文字"检测(默认 36, 用户指定),
# 命中的片段在二轮逐帧处理(移动文字逐帧贴合)。
DEFAULT_SCAN_STRIDE = 36

# GPU 策略: auto=运行时探测 CUDA EP(失败自动回退 CPU); off=强制 CPU。
GPU_MODES = ("auto", "off")


@dataclass(frozen=True, slots=True)
class HardsubConfig:
    enabled: bool = True
    # 初筛抽样间隔(帧)。
    scan_stride: int = DEFAULT_SCAN_STRIDE
    use_gpu: str = "auto"
    # 识别语言(PP-OCR rec 模型语言码)与翻译目标(复用小寻链路, 固定简中)。
    detect_language: str = "japan"
    # 识别置信度阈值(过滤噪声框)。
    text_score: float = 0.55
    # 单框最小高度(px, 1080p 基准): 低于该高度的框视为字幕的可能性低, 跳过。
    min_box_height: int = 14
    # 重绘字体: font_family 默认, fonts 按识别语言覆盖(译文行固定 zh)。
    font_family: str = DEFAULT_FONT_FAMILY
    fonts: Mapping[str, str] = field(default_factory=dict)

    @property
    def font_for_translation(self) -> str:
        return resolve_font_family(self.fonts, "zh", self.font_family)


def resolve_config(payload: Mapping[str, Any] | None) -> HardsubConfig:
    values = payload if isinstance(payload, Mapping) else {}
    use_gpu = str(values.get("use_gpu") or "auto").strip().lower()
    if use_gpu not in GPU_MODES:
        use_gpu = "auto"
    language = str(values.get("detect_language") or "japan").strip().lower()[:12] or "japan"
    return HardsubConfig(
        # 默认开(用户指定): 存量设置无 hardsub 键时视为启用, 管理员显式关才停。
        enabled=bool(values.get("enabled", True)),
        scan_stride=_clamp_int(values.get("scan_stride"), DEFAULT_SCAN_STRIDE, 6, 96),
        use_gpu=use_gpu,
        detect_language=language,
        text_score=_clamp_float(values.get("text_score"), 0.55, 0.3, 0.95),
        min_box_height=_clamp_int(values.get("min_box_height"), 14, 6, 120),
        font_family=sanitize_font_family(values.get("font_family"), DEFAULT_FONT_FAMILY),
        fonts=sanitize_fonts(values.get("fonts")),
    )


def _clamp_int(value: Any, default: int, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def _clamp_float(value: Any, default: float, low: float, high: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if number != number:  # NaN
        return default
    return max(low, min(high, number))


_ENGINE_PROBE: bool | None = None


def engine_available(force: bool = False) -> bool:
    """OCR 推理栈是否可导入(numpy/cv2/rapidocr)。结果缓存, 缺失时特性优雅降级。"""
    global _ENGINE_PROBE
    if _ENGINE_PROBE is not None and not force:
        return _ENGINE_PROBE
    try:
        import cv2  # noqa: F401
        import numpy  # noqa: F401
        import rapidocr  # noqa: F401
    except Exception:  # pragma: no cover - 缺依赖时的环境差异
        _ENGINE_PROBE = False
    else:
        _ENGINE_PROBE = True
    return _ENGINE_PROBE


def reset_engine_probe() -> None:
    """测试专用: 清除引擎探测缓存。"""
    global _ENGINE_PROBE
    _ENGINE_PROBE = None
