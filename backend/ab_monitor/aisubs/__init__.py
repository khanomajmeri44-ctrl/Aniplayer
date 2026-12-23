"""AI 自动字幕域: ASR 转录 → 时间轴校正 → 小寻翻译 → ASS/SRT 输出。

设计边界:
- 配置独立于小寻 LLM 设置(`ai.*`), 保存在 `aisubs.*` 命名空间, API Key 只写不读。
- 语音识别经 Provider Adapter(当前 OpenRouter /audio/transcriptions), 便于更换 STT。
- 翻译必须复用现有小寻模型链路(rt.research.model), 不新增 LLM 提供商配置。
- 原始转录/标准化字幕/译文分层落盘(transcode-cache/ai-subs/), 单阶段失败不重复计费。
- 最终字幕经 SubtitleService.store_external_subtitle 落到视频旁, 现有字幕列表自动可见。
"""
from .config import AiSubsConfig, configured, resolve_config
from .service import AiSubtitleService

__all__ = ["AiSubsConfig", "AiSubtitleService", "configured", "resolve_config"]
