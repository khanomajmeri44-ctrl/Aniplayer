from __future__ import annotations

from typing import Any

CLIENT_TRANSCODE_PERMISSION = "playback.client_transcode"
_CLIENT_TRANSCODE_NODE = {"id": CLIENT_TRANSCODE_PERMISSION, "label": "修改客户端转码", "description": "更改本人播放器的客户端转码开关"}

PERMISSION_GROUPS: list[dict[str, Any]] = [
    {
        "id": "monitor",
        "label": "监控面板",
        "permissions": [
            {"id": "monitor.view", "label": "查看监控", "description": "查看番剧状态、官方进度和下载状态"},
            {"id": "monitor.refresh", "label": "刷新状态", "description": "触发普通状态刷新"},
            {"id": "monitor.force_refresh", "label": "强制刷新 Bangumi", "description": "绕过缓存刷新 Bangumi/剧集数据"},
        ],
    },
    {
        "id": "mikan",
        "label": "追番来源",
        "permissions": [
            {"id": "mikan.browse", "label": "浏览 Mikan", "description": "浏览当季、搜索番剧、查看字幕组和 RSS 预览"},
            {"id": "mikan.refresh", "label": "刷新 Mikan 缓存", "description": "主动刷新 Mikan 首页/搜索/详情缓存"},
            {"id": "subscription.create", "label": "添加追番", "description": "添加追番订阅"},
            {"id": "subscription.rss", "label": "手动 RSS 订阅", "description": "手动输入 RSS/Atom 地址并添加追番订阅"},
            {"id": "subscription.duplicate", "label": "允许重复下载", "description": "允许在作品已订阅时确认后继续添加其他字幕组订阅"},
        ],
    },
    {
        "id": "agent",
        "label": "星光助手",
        "permissions": [
            {"id": "agent.use", "label": "AI 找番", "description": "在发现页使用只读 AI 助手检索片库与公开番剧元数据"},
            {"id": "agent.mcp", "label": "MCP 扩展工具", "description": "在小寻对话中使用管理员配置的 MCP 扩展工具（含联网搜索增强）；默认不授予"},
        ],
    },
    {
        "id": "download",
        "label": "下载操作",
        "permissions": [
            {"id": "download.retry", "label": "刷新下载", "description": "重新提交缺失集下载"},
            {"id": "download.priority", "label": "优先下载", "description": "把指定集的 qB 任务排到下载队列最前并恢复传输"},
            {"id": "download.replace", "label": "番剧换源", "description": "为剧集更换或补齐字幕组资源并提交到 qB；换源会删除被替换集的旧任务与残留文件"},
            {"id": "upload.submit", "label": "上传文件", "description": "上传本机下载好的视频/字幕并交给 qB 校验做种"},
        ],
    },
    {"id": "playback", "label": "播放设置", "permissions": [_CLIENT_TRANSCODE_NODE]},
    {
        "id": "subtitles",
        "label": "字幕操作",
        "permissions": [
            {"id": "subtitle.upload", "label": "上传字幕", "description": "为剧集上传本地字幕文件"},
            {"id": "subtitle.search", "label": "在线搜索字幕", "description": "使用 OpenSubtitles 搜索并下载中文字幕"},
            {"id": "subtitle.ai_generate", "label": "AI 生成字幕", "description": "用语音识别与小寻翻译为剧集后台生成中日双语字幕（消耗 ASR/翻译额度）"},
            {"id": "subtitle.hardsub_generate", "label": "画面文字翻译", "description": "识别画面内嵌文字并原位替换为中文译文，生成翻译版视频（长任务，原片保留）"},
        ],
    },
    {
        "id": "admin",
        "label": "账户管理",
        "permissions": [
            {"id": "users.manage", "label": "用户管理", "description": "创建账户、停用账户、分配权限、重置密码"},
            {"id": "settings.manage", "label": "系统设置", "description": "配置智能追番的大模型 API、模型版本和默认资源要求"},
        ],
    },
]
# V2 树状权限: 领域 -> 子域/权限, 叶子即权限字符串(与旧扁平 id 完全一致, 另新增
# media.manage / diagnostics.view / quark.manage 三个可授予的细分权限)。GUI 与
# /api/users 消费树; PERMISSION_GROUPS 保留供旧客户端兼容。
PERMISSION_TREE: list[dict[str, Any]] = [
    {
        "id": "library",
        "label": "片库与播放",
        "children": [
            {"id": "monitor", "label": "状态与刷新", "children": [
                {"id": "monitor.view", "label": "查看监控", "description": "查看番剧状态、官方进度和下载状态"},
                {"id": "monitor.refresh", "label": "刷新状态", "description": "触发普通状态刷新"},
                {"id": "monitor.force_refresh", "label": "强制刷新 Bangumi", "description": "绕过缓存刷新 Bangumi/剧集数据"},
            ]},
            {"id": "playback", "label": "播放设置", "children": [_CLIENT_TRANSCODE_NODE]},
            {"id": "subtitle", "label": "字幕", "children": [
                {"id": "subtitle.upload", "label": "上传字幕", "description": "为剧集上传本地字幕文件"},
                {"id": "subtitle.search", "label": "在线搜索字幕", "description": "使用 OpenSubtitles 搜索并下载中文字幕"},
                {"id": "subtitle.ai_generate", "label": "AI 生成字幕", "description": "用语音识别与小寻翻译为剧集后台生成中日双语字幕（消耗 ASR/翻译额度）"},
                {"id": "subtitle.hardsub_generate", "label": "画面文字翻译", "description": "识别画面内嵌文字并原位替换为中文译文，生成翻译版视频（长任务，原片保留）"},
            ]},
        ],
    },
    {
        "id": "discover",
        "label": "发现与追番",
        "children": [
            {"id": "mikan.view", "label": "Mikan 浏览与刷新", "children": [
                {"id": "mikan.browse", "label": "浏览 Mikan", "description": "浏览当季、搜索番剧、查看字幕组和 RSS 预览"},
                {"id": "mikan.refresh", "label": "刷新 Mikan 缓存", "description": "主动刷新 Mikan 首页/搜索/详情缓存"},
            ]},
            {"id": "subscription", "label": "订阅", "children": [
                {"id": "subscription.create", "label": "添加追番", "description": "添加追番订阅"},
                {"id": "subscription.rss", "label": "手动 RSS 订阅", "description": "手动输入 RSS/Atom 地址并添加追番订阅"},
                {"id": "subscription.duplicate", "label": "允许重复下载", "description": "允许在作品已订阅时确认后继续添加其他字幕组订阅"},
            ]},
        ],
    },
    {
        "id": "download",
        "label": "下载与上传",
        "children": [
            {"id": "download.retry", "label": "刷新下载", "description": "重新提交缺失集下载"},
            {"id": "download.priority", "label": "优先下载", "description": "把指定集的 qB 任务排到下载队列最前并恢复传输"},
            {"id": "download.replace", "label": "番剧换源", "description": "为剧集更换或补齐字幕组资源并提交到 qB；换源会删除被替换集的旧任务与残留文件"},
            {"id": "upload.submit", "label": "上传文件", "description": "上传本机下载好的视频/字幕并交给 qB 校验做种"},
        ],
    },
    {
        "id": "agent",
        "label": "星光助手",
        "children": [
            {"id": "agent.use", "label": "AI 找番", "description": "在发现页使用只读 AI 助手检索片库与公开番剧元数据"},
            {"id": "agent.mcp", "label": "MCP 扩展工具", "description": "在小寻对话中使用管理员配置的 MCP 扩展工具（含联网搜索增强）；默认不授予"},
        ],
    },
    {
        "id": "media",
        "label": "媒体库与诊断",
        "children": [
            {"id": "media.manage", "label": "媒体目录管理", "description": "添加/编辑/扫描媒体目录、处理刮削确认与 SMB 连接"},
            {"id": "diagnostics.view", "label": "查看运行诊断", "description": "查看服务运行状态与审计日志（只读）"},
        ],
    },
    {
        "id": "services",
        "label": "网盘与外部服务",
        "children": [
            {"id": "quark.manage", "label": "夸克网盘管理", "description": "夸克 TV 登录、网盘取回与 OpenList 同步"},
        ],
    },
    {
        "id": "admin",
        "label": "系统管理",
        "children": [
            {"id": "settings.manage", "label": "系统设置", "description": "配置智能追番的大模型 API、模型版本和默认资源要求"},
            {"id": "users.manage", "label": "用户管理", "description": "创建账户、停用账户、分配权限、重置密码"},
        ],
    },
]


def _tree_leaves(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    leaves: list[dict[str, Any]] = []
    for node in nodes:
        children = node.get("children")
        if isinstance(children, list) and children:
            leaves.extend(_tree_leaves(children))
        else:
            leaves.append(node)
    return leaves


_TREE_LEAVES = _tree_leaves(PERMISSION_TREE)
ALL_PERMISSIONS = sorted({perm["id"] for perm in _TREE_LEAVES} | {perm["id"] for group in PERMISSION_GROUPS for perm in group["permissions"]})
DEFAULT_USER_PERMISSIONS = ["monitor.view", "mikan.browse", "agent.use"]
