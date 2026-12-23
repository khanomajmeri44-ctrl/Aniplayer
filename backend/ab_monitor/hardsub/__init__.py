"""画面文字翻译域: OCR 识别内嵌文字 → 小寻翻译 → 擦除重绘 → 编码安全替换。

设计边界:
- FFmpeg 抽样初筛, 跨帧跟踪与批量翻译后, 按原帧时间戳渲染。
- 翻译复用现有小寻模型链路(rt.research.model), 不新增 LLM 提供商配置。
- OCR 栈(numpy/cv2/rapidocr/onnxruntime)走 pyproject [ocr]/[ocr-gpu] extras,
  缺失时特性优雅降级; GPU(CUDA EP)运行时探测失败自动回退 CPU。
- 产物为 [aniplayer硬翻] 标记视频, 与原片同目录; 播放候选排序使其成为默认
  源, 原片保留为第二候选(删除翻译文件即回退)。
- 任务支持手动提交、重试、重新生成, 以及有权用户的 AI 字幕链式派生。
"""
from .config import HardsubConfig, engine_available, resolve_config
from .service import HardsubService

__all__ = ["HardsubConfig", "HardsubService", "engine_available", "resolve_config"]
