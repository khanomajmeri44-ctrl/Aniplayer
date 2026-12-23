"""OCR 引擎封装: rapidocr(PP-OCRv4 onnx) 检测/识别双实例, GPU 自动探测回退。

两个实例分离是刻意的: 初筛轮只跑检测(逐采样帧, 全图), 二轮对每个文字框
裁剪后只跑识别(可按内容哈希缓存)。引擎在 worker 进程内懒加载; 模型自动
下载到持久目录(Global.model_root_dir), 避免容器可写层重建后重复下载。
测试注入 OcrEngine 协议的假实现, 不 import rapidocr。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol

from ._lazy_numpy import lazy_numpy
from .config import HardsubConfig

if TYPE_CHECKING:
    import numpy as np
else:
    np = lazy_numpy()

LOG = logging.getLogger("uvicorn.error.hardsub.ocr")

EngineMode = Literal["det", "rec"]


@dataclass(slots=True)
class TextBox:
    """四点框(图像像素坐标, 左上起顺时针)。"""

    points: np.ndarray  # shape (4, 2)
    score: float = 0.0

    # PP-OCR 四点顺序: 左上→右上→右下→左下。p1-p0/p2-p3 是横向边(宽),
    # p3-p0/p2-p1 是纵向边(高)。写反会让高度过滤与字号适配全部失真。
    @property
    def width(self) -> float:
        top = float(np.linalg.norm(self.points[1] - self.points[0]))
        bottom = float(np.linalg.norm(self.points[2] - self.points[3]))
        return max(top, bottom)

    @property
    def height(self) -> float:
        left = float(np.linalg.norm(self.points[3] - self.points[0]))
        right = float(np.linalg.norm(self.points[2] - self.points[1]))
        return max(left, right)

    @property
    def center(self) -> tuple[float, float]:
        return float(self.points[:, 0].mean()), float(self.points[:, 1].mean())


class OcrEngine(Protocol):
    def detect(self, image: np.ndarray) -> list[TextBox]: ...

    def recognize(self, image: np.ndarray, box: TextBox) -> tuple[str, float]: ...

    @property
    def using_gpu(self) -> bool: ...


class RapidOcrEngine:
    """mode="det": 全图检测(初筛和跟踪关键帧); mode="rec": 裁剪块识别。

    use_cuda 失败(驱动/库缺失)时自动回退 CPU——GPU 是加速而非硬依赖。
    """

    def __init__(self, config: HardsubConfig, *, model_root_dir: Path, mode: EngineMode) -> None:
        self._mode = mode
        # engine_type/model_type/ocr_version 必须传枚举(实测 rapidocr 参数
        # 校验只认 Enum); lang_type 官方支持语言码字符串(如 "japan")。
        from rapidocr import EngineType, ModelType, OCRVersion, RapidOCR

        params: dict[str, Any] = {
            "Global.model_root_dir": str(model_root_dir),
            "Global.log_level": "error",
            "Global.use_cls": False,
            "Det.engine_type": EngineType.ONNXRUNTIME,
        }
        if mode == "det":
            params.update({"Global.use_det": True, "Global.use_rec": False})
        else:
            params.update({
                "Global.use_det": False,
                "Global.use_rec": True,
                "Rec.engine_type": EngineType.ONNXRUNTIME,
                "Rec.lang_type": config.detect_language,
                "Rec.model_type": ModelType.MOBILE,
                "Rec.ocr_version": OCRVersion.PPOCRV4,
            })
        cuda_requested = self._probe_cuda(config)
        params["EngineConfig.onnxruntime.use_cuda"] = cuda_requested

        def load_engine() -> tuple[Any, Any]:
            engine: Any = RapidOCR(params=params)
            # RapidOCR defers model creation until its first use. Load the
            # selected stage here so session initialization is inside fallback.
            stage = engine._load_det_model() if mode == "det" else engine._load_rec_model()
            return engine, stage

        try:
            self._engine, stage = load_engine()
        except Exception as error:
            if not cuda_requested:
                raise
            LOG.warning("hardsub OCR CUDA init failed (%s); falling back to CPU", type(error).__name__)
            params["EngineConfig.onnxruntime.use_cuda"] = False
            self._engine, stage = load_engine()
        runner = getattr(stage, "session", None)
        session = getattr(runner, "session", None)
        providers = getattr(session, "get_providers", None)
        self._using_gpu = bool(callable(providers) and "CUDAExecutionProvider" in providers())

    @staticmethod
    def _probe_cuda(config: HardsubConfig) -> bool:
        if config.use_gpu != "auto":
            return False
        try:
            import onnxruntime

            return "CUDAExecutionProvider" in onnxruntime.get_available_providers()
        except Exception:  # pragma: no cover - 缺 onnxruntime 的环境
            return False

    @property
    def using_gpu(self) -> bool:
        return self._using_gpu

    def detect(self, image: np.ndarray) -> list[TextBox]:
        if self._mode != "det":
            raise ValueError("detect() 只能在 det 模式引擎上调用")
        output = self._engine(image)
        boxes = getattr(output, "boxes", None)
        if boxes is None:
            return []
        raw_scores = getattr(output, "scores", None)
        raw_scores = raw_scores if raw_scores is not None else ()
        results: list[TextBox] = []
        for index, points in enumerate(boxes):
            score = float(raw_scores[index]) if index < len(raw_scores) else 0.0
            results.append(TextBox(points=np.asarray(points, dtype=float), score=score))
        return results

    def recognize(self, image: np.ndarray, box: TextBox) -> tuple[str, float]:
        if self._mode != "rec":
            raise ValueError("recognize() 只能在 rec 模式引擎上调用")
        from rapidocr.utils.process_img import get_rotate_crop_image

        crop = get_rotate_crop_image(image, box.points.astype(np.float32))
        output = self._engine(crop)
        txts = getattr(output, "txts", None)
        scores = getattr(output, "scores", None)
        scores = scores if scores is not None else ()
        if txts is None or not len(txts):
            return "", 0.0
        best = max(range(len(txts)), key=lambda index: float(scores[index]) if index < len(scores) else 0.0)
        return str(txts[best]).strip(), float(scores[best]) if best < len(scores) else 0.0
