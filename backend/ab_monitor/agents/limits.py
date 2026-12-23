"""Retention, model and network limits shared by the agent application."""

from __future__ import annotations

AGENT_INTENT_TTL_SECONDS = 7 * 24 * 60 * 60
AGENT_PROPOSAL_TTL_SECONDS = 7 * 24 * 60 * 60
AGENT_RECOMMENDATION_LIMIT = 4
AGENT_MAX_TOOL_ROUNDS = 8
AGENT_MAX_TOOL_CALLS_PER_ROUND = 8
AGENT_TOOL_RESULT_CHARS = 12_000
# 会话附图: 数量与单张体积上限(data URL 字符长度), 前端已压缩到 ~1024px JPEG。
AGENT_IMAGE_TTL_SECONDS = 7 * 24 * 60 * 60
AI_VISION_TTL_SECONDS = 30 * 24 * 60 * 60
# 小寻全局记忆: 所有用户所有对话共享的长期记忆(meta 表持久化)。
# 只存不涉隐私的趣事与近况(作品/事件/协作氛围), 禁止用户名/账号/路径/密钥。
AGENT_MEMORY_META_KEY = "agent_global_memory"
AGENT_MEMORY_MAX_CHARS = 2_400
AGENT_MEMORY_NOTE_MAX_CHARS = 160
AGENT_SERIES_INSTALLMENT_LIMIT = 12
# 跟进检查已按用户要求全面停用: 下载只在用户提交(确认)时检查一次,
# 找不到可用资源直接在会话如实告知。以下间隔常量仅为兼容既有字段保留。
AGENT_EXTERNAL_FOLLOW_INTERVAL_SECONDS = 30 * 60
AGENT_EXTERNAL_FOLLOW_RETRY_SECONDS = 60 * 60
ACTIVE_RUN_STATES = {"queued", "planning", "researching", "composing"}
PUBLIC_PAGE_MAX_BYTES = 2 * 1024 * 1024
PUBLIC_TORRENT_MAX_BYTES = 12 * 1024 * 1024
PUBLIC_PAGE_REDIRECTS = 3
