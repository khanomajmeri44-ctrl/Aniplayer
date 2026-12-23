/** 设置搜索索引与 Beta 原因表（四语 i18n）。
 *  展示文案约定：tab 标签 / title / hint / Beta 原因只存消息键，渲染时经 t() 解析；
 *  搜索匹配在调用时经 tNow() 以当前语言解析（组件经 useT() 订阅保证语言切换后重渲染）。
 *  keywords 保持多语言合并的检索数据原样（中文用户搜中文、英文用户搜英文）——
 *  它是搜索数据不是展示文案，不做键化。 */
import { tNow, type MessageKey, type TranslateFn } from "../i18n";

export type SettingsTabKey = "profile" | "personal" | "ai" | "subtitles" | "danmaku" | "metadata" | "media" | "services" | "push" | "diagnostics" | "users";

const SETTINGS_BETA_REASONS: Readonly<Partial<Record<string, MessageKey>>> = {
  "personal-language": "set.search.beta.personalLanguage",
  "ai-frame-identify": "set.search.beta.aiFrameIdentify",
  "ai-file-approval": "set.search.beta.aiFileApproval",
  "ai-download-delete-approval": "set.search.beta.aiDownloadDeleteApproval",
  "subtitles-elevenlabs": "set.search.beta.subtitlesElevenlabs",
  "subtitles-hardsub": "set.search.beta.subtitlesHardsub",
  "services-hardware": "set.search.beta.servicesHardware",
  "services-proxy-subscription": "set.search.beta.servicesProxySubscription",
  "services-pikpak": "set.search.beta.servicesPikpak",
  "push-xiaomi": "set.search.beta.pushXiaomi",
  "push-oppo": "set.search.beta.pushOppo",
  "push-vivo": "set.search.beta.pushVivo",
};

/** Beta 原因的消息键（渲染方自行 t() 解析；搜索匹配只判断存在性）。 */
export function settingsBetaReasonKey(anchor?: string): MessageKey | undefined {
  return anchor === undefined ? undefined : SETTINGS_BETA_REASONS[anchor];
}

/** Beta 原因文案：非组件上下文默认 tNow；组件传入 useT() 的 t 以获得语言切换响应。 */
export function settingsBetaReason(anchor: string | undefined, t: TranslateFn = tNow): string | undefined {
  const key = settingsBetaReasonKey(anchor);
  return key === undefined ? undefined : t(key);
}

export interface SettingsSearchEntry {
  tab: SettingsTabKey;
  anchor: string;
  title: MessageKey;
  hint: MessageKey;
  keywords: string[];
  labels?: MessageKey[];
  /** Set on a search result only when one control matches the query. */
  matchedLabel?: MessageKey;
  adminOnly?: boolean;
  requiresAcoustic?: boolean;
}

/** 页签显示名：复用 AccountPage 页签按钮的既有键，保证搜索结果分组与真实页签同名。 */
export const SETTINGS_TAB_LABELS: Record<SettingsTabKey, MessageKey> = {
  profile: "account.tab.profile",
  personal: "account.tab.personal",
  ai: "account.tab.ai",
  subtitles: "account.tab.subtitles",
  danmaku: "account.tab.danmaku",
  metadata: "account.tab.metadata",
  media: "account.tab.media",
  services: "account.tab.services",
  push: "account.tab.push",
  diagnostics: "account.tab.diagnostics",
  users: "account.tab.users",
};

/** 设置搜索索引：标题面向用户（消息键，渲染时解析），keywords 覆盖常见中英文别名。
 *  anchor 必须对应页面中真实存在的 id（分组卡片或独立设置卡）。 */
export const SETTINGS_SEARCH_ENTRIES: SettingsSearchEntry[] = [
  { tab: "profile", anchor: "profile-account", title: "set.search.title.profileAccount", hint: "set.search.hint.profileAccount", keywords: ["账号", "用户", "退出", "logout", "权限数量"] },
  { tab: "profile", anchor: "profile-qr", title: "detail.qr.profileTitle", hint: "detail.qr.profileBody", keywords: ["二维码", "扫码登录", "授权", "qr", "scan", "スキャン", "掃碼"] },
  { tab: "profile", anchor: "profile-email", title: "set.search.title.profileEmail", hint: "set.search.hint.profileEmail", labels: ["acct.email.addressLabel", "acct.email.codeLabel", "acct.email.pushToggleLabel"], keywords: ["email", "邮件", "验证码", "通知", "推送", "绑定邮箱"] },
  { tab: "profile", anchor: "profile-bangumi", title: "set.search.title.profileBangumi", hint: "set.search.hint.profileBangumi", keywords: ["bgm", "bangumi", "chii_auth", "收藏", "同步", "评分"] },
  { tab: "profile", anchor: "profile-permissions", title: "set.search.title.profilePermissions", hint: "set.search.hint.profilePermissions", keywords: ["permission", "权限", "角色"] },
  { tab: "personal", anchor: "personal-language", title: "set.search.title.personalLanguage", hint: "set.search.hint.personalLanguage", keywords: ["语言", "界面语言", "切换语言", "language", "locale", "i18n", "english", "日本語", "簡體", "繁體"] },
  { tab: "personal", anchor: "personal-theme", title: "set.search.title.personalTheme", hint: "set.search.hint.personalTheme", labels: ["account.minimalCards.title"], keywords: ["主题", "主题色", "色板", "配色", "玻璃", "卡片", "theme", "palette"] },
  { tab: "personal", anchor: "personal-font-size", title: "set.search.title.personalFontSize", hint: "set.search.hint.personalFontSize", keywords: ["字号", "字体大小", "缩放", "font size", "文字"] },
  { tab: "personal", anchor: "personal-ui-font", title: "set.search.title.personalUiFont", hint: "set.search.hint.personalUiFont", keywords: ["字体", "font", "上传字体", "界面字体"] },
  { tab: "personal", anchor: "personal-subtitle-style", title: "set.nav.style", hint: "set.substyle.personalDesc", labels: ["set.substyle.horizontalOffset", "set.substyle.sizeRatio", "set.substyle.lineHeight", "set.substyle.lyricSize", "set.substyle.positionLabel", "set.substyle.motionLabel", "set.substyle.edgeColor", "set.substyle.edgeWidth", "set.substyle.bgOpacity"], keywords: ["字幕样式", "字幕外观", "字幕字号", "字幕颜色", "描边", "歌词", "OP", "ED", "subtitle style", "outline", "字幕樣式", "字幕スタイル"] },
  { tab: "personal", anchor: "personal-song-badge", title: "set.search.title.personalSongBadge", hint: "set.search.hint.personalSongBadge", labels: ["set.songcard.durationTitle", "set.songcard.toggleTitle"], keywords: ["识曲", "词条", "气泡", "持续时间", "不自动消失", "液态玻璃", "op", "ed", "剧中曲", "插入曲", "网易云", "音乐"], requiresAcoustic: true },
  { tab: "ai", anchor: "ai-general", title: "set.search.title.aiGeneral", hint: "set.search.hint.aiGeneral", labels: ["acct.ai.enableToggle", "acct.ai.episodeMappingToggle"], keywords: ["启用", "智能追番", "集数", "映射", "集数映射", "episode"] },
  { tab: "ai", anchor: "ai-frame-identify", title: "set.search.title.aiFrameIdentify", hint: "set.search.hint.aiFrameIdentify", labels: ["acct.ai.frameIdentifyToggle"], keywords: ["识别", "视觉", "截图", "截帧", "刮削"] },
  { tab: "ai", anchor: "ai-file-approval", title: "set.search.title.aiFileApproval", hint: "set.search.hint.aiFileApproval", labels: ["acct.ai.fileApprovalLabel"], keywords: ["夸克", "网盘", "审批", "自动批准"] },
  { tab: "ai", anchor: "ai-download-delete-approval", title: "set.search.title.aiDownloadDeleteApproval", hint: "set.search.hint.aiDownloadDeleteApproval", labels: ["acct.ai.downloadDeleteApprovalLabel"], keywords: ["qb", "下载任务", "删除", "审批", "自动批准"] },
  { tab: "ai", anchor: "ai-providers", title: "set.search.title.aiProviders", hint: "set.search.hint.aiProviders", labels: ["acct.ai.baseUrlLabel", "acct.ai.modelLabel", "acct.ai.useProxy", "acct.ai.addFallback"], keywords: ["api key", "base url", "小寻", "AI 模型", "模型", "model", "备用", "fallback", "代理", "测试模型", "图片输入", "vision"] },
  { tab: "ai", anchor: "ai-resources", title: "set.search.title.aiResources", hint: "set.search.hint.aiResources", labels: ["acct.ai.resourceSitesLabel"], keywords: ["资源", "搜索", "rss", "站点", "source", "query"] },
  { tab: "ai", anchor: "ai-prompts", title: "set.search.title.aiPrompts", hint: "set.search.hint.aiPrompts", labels: ["acct.ai.groupPromptLabel", "acct.ai.rssPromptLabel"], keywords: ["提示词", "prompt", "字幕组", "rss", "追番", "解析"] },
  { tab: "ai", anchor: "ai-mcp", title: "set.mcp.title", hint: "set.mcp.desc", labels: ["set.mcp.glmTitle", "set.mcp.enableWebSearch", "set.mcp.allowedLabel", "set.mcp.deniedLabel", "set.mcp.effectLabel"], keywords: ["mcp", "GLM", "小寻", "工具扩展", "联网搜索", "web search", "tools"], adminOnly: true },
  { tab: "subtitles", anchor: "subtitles-source", title: "set.search.title.subtitlesSource", hint: "set.search.hint.subtitlesSource", labels: ["acct.sub.osEnable"], keywords: ["opensubtitles", "字幕", "在线字幕", "api", "密钥", "下载字幕"] },
  { tab: "subtitles", anchor: "subtitles-aisubs", title: "set.search.title.subtitlesAisubs", hint: "set.search.hint.subtitlesAisubs", labels: ["acct.sub.aisubsEnable", "acct.sub.trackLanguageLabel", "acct.sub.providerLabel", "acct.sub.modelIdLabel", "acct.sub.addFallbackModel"], keywords: ["自动字幕", "ai 字幕", "asr", "语音识别", "转录", "whisper", "openrouter", "elevenlabs", "deepgram", "speechmatics", "assemblyai", "groq", "vercel", "多模型", "备用模型", "识别服务", "音轨", "语言"] },
  { tab: "subtitles", anchor: "subtitles-elevenlabs", title: "set.search.title.subtitlesElevenlabs", hint: "set.search.hint.subtitlesElevenlabs", keywords: ["elevenlabs", "scribe", "语音识别", "说话人分离"] },
  { tab: "subtitles", anchor: "subtitles-aisubs-advanced", title: "set.search.title.subtitlesAisubsAdvanced", hint: "set.search.hint.subtitlesAisubsAdvanced", labels: ["acct.sub.segmentSecondsLabel", "acct.sub.perUserLimitLabel", "acct.sub.maxConcurrentLabel", "acct.sub.requestTimeoutLabel", "acct.sub.maxRetriesLabel", "acct.sub.translateBatchLabel"], keywords: ["分段", "并发", "上限", "超时", "重试", "批次", "timeout", "retry", "batch"] },
  { tab: "subtitles", anchor: "subtitles-hardsub", title: "set.search.title.subtitlesHardsub", hint: "set.search.hint.subtitlesHardsub", labels: ["acct.sub.hardsubEnable", "acct.sub.scanStrideLabel", "acct.sub.textScoreLabel", "acct.sub.minBoxLabel", "acct.sub.gpuLabel"], keywords: ["画面文字", "硬字幕", "内嵌", "ocr", "替换", "翻译视频", "hardsub", "烧录"], adminOnly: true },
  { tab: "subtitles", anchor: "subtitles-acoustic", title: "set.search.title.subtitlesAcoustic", hint: "set.search.hint.subtitlesAcoustic", labels: ["set.acoustic.toggleLabel", "set.acoustic.songToggleLabel"], keywords: ["声学", "自动声学识别", "自动识曲", "识曲", "op", "ed", "插入曲", "网易云", "ncm", "歌曲"] },
  { tab: "subtitles", anchor: "subtitles-fonts", title: "set.search.title.subtitlesFonts", hint: "set.search.hint.subtitlesFonts", labels: ["acct.sub.aisubsFontLabel", "acct.sub.perLanguageFontsTitle", "acct.fontLib.title"], keywords: ["字体", "font", "字幕字体", "弹幕字体", "中文", "日语", "韩语", "英语", "字体库", "上传", "批量导入"] },
  { tab: "danmaku", anchor: "danmaku-service", title: "set.search.title.danmakuService", hint: "set.search.hint.danmakuService", labels: ["acct.danmaku.versionLabel", "acct.danmaku.enable"], keywords: ["弹幕", "弹弹play", "dandanplay", "appid", "密钥", "版本", "测试"] },
  { tab: "metadata", anchor: "metadata-source", title: "set.search.title.metadataSource", hint: "set.search.hint.metadataSource", labels: ["acct.meta.tmdbEnable", "acct.meta.tokenLabel"], keywords: ["tmdb", "元数据", "海报", "简介", "imdb", "token", "bangumi"] },
  { tab: "media", anchor: "media-maintenance", title: "set.search.title.mediaMaintenance", hint: "set.search.hint.mediaMaintenance", labels: ["set.msection.incremental.title", "set.msection.full.title", "set.msection.rescrape.title"], keywords: ["扫描", "重扫", "刮削", "重新刮削", "rescan", "rescrape", "全量", "增量"] },
  { tab: "media", anchor: "media-roots", title: "set.search.title.mediaRoots", hint: "set.search.hint.mediaRoots", labels: ["set.roots.addRoot", "set.roots.addSmb", "set.roots.hostPathLabel", "set.roots.ignoreLabel", "set.roots.domainLabel", "set.roots.qbPathLabel", "set.roots.layoutLabel", "set.roots.intervalLabel", "set.roots.depthLabel", "set.roots.autoScan", "set.roots.makePrimary", "set.roots.metadataLangLabel", "set.roots.sourcePriorityTitle", "set.roots.scrapeSidecar", "set.roots.smbVersionLabel"], keywords: ["媒体目录", "目录", "扫描", "smb", "nas", "刮削", "媒体库"] },
  { tab: "services", anchor: "services-qb", title: "set.search.title.servicesQb", hint: "set.search.hint.servicesQb", labels: ["acct.svc.qbUrlLabel", "acct.svc.qbUsernameLabel", "acct.svc.qbPasswordLabel"], keywords: ["qbittorrent", "qb", "下载器", "下载器连接", "地址", "用户名", "密码", "连接"] },
  { tab: "services", anchor: "services-downloads", title: "set.search.title.servicesDownloads", hint: "set.search.hint.servicesDownloads", labels: ["acct.svc.backfillToggle", "acct.svc.postSeedToggle", "acct.svc.ratioLabel"], keywords: ["自动补全", "补种", "缺失", "补全", "转码", "分享率", "ratio", "transcode", "backfill"] },
  { tab: "services", anchor: "services-qbqueue", title: "set.search.title.servicesQbqueue", hint: "set.search.hint.servicesQbqueue", labels: ["set.qbq.field.enableQueue", "set.qbq.field.slowExclude", "set.qbq.field.slowDlThreshold", "set.qbq.field.slowUlThreshold", "set.qbq.field.slowTimer"], keywords: ["qb 队列", "队列", "慢速种子", "slow torrent", "queue", "暂停任务"] },
  { tab: "services", anchor: "services-hardware", title: "set.search.title.servicesHardware", hint: "set.search.hint.servicesHardware", labels: ["set.hw.toggleLabel", "set.hw.selectGpu"], keywords: ["gpu", "cpu", "硬件", "解码", "显卡", "cuda", "nvdec", "回退"], adminOnly: true },
  { tab: "services", anchor: "services-ports", title: "set.search.title.servicesPorts", hint: "set.search.hint.servicesPorts", labels: ["set.port.newPortLabel"], keywords: ["端口", "port", "重启", "访问地址"], adminOnly: true },
  { tab: "services", anchor: "services-proxy", title: "set.search.title.servicesProxy", hint: "set.search.hint.servicesProxy", labels: ["set.proxy.enableProxy", "set.proxy.protocolLabel", "set.proxy.routingTitle", "set.proxy.testTargetLabel"], keywords: ["代理", "proxy", "http", "https", "socks5", "网络", "测试", "分流"], adminOnly: true },
  { tab: "services", anchor: "services-proxy-core", title: "set.search.title.servicesProxyCore", hint: "set.search.hint.servicesProxyCore", labels: ["set.pcore.manualConfigLabel", "set.pcore.enableCore", "set.pcore.useForApp", "set.pcore.modeSelectLabel", "set.pcore.directDomains", "set.pcore.controllerPort"], keywords: ["mihomo", "代理核心", "节点", "测速", "clash", "proxy core"], adminOnly: true },
  { tab: "services", anchor: "services-proxy-subscription", title: "set.search.title.servicesProxySubscription", hint: "set.search.hint.servicesProxySubscription", labels: ["set.pcore.updateIntervalLabel", "set.pcore.subscriptionLabel"], keywords: ["订阅", "mihomo", "节点", "刷新"], adminOnly: true },
  { tab: "services", anchor: "services-backup", title: "set.search.title.servicesBackup", hint: "set.search.hint.servicesBackup", labels: ["set.bak.exportTitle", "set.bak.importTitle", "set.bak.importPasswordLabel"], keywords: ["备份", "恢复", "导出", "导入", "迁移", "backup", "export", "import", "加密"], adminOnly: true },
  { tab: "services", anchor: "services-smtp", title: "set.search.title.servicesSmtp", hint: "set.search.hint.servicesSmtp", labels: ["acct.svc.smtpHostLabel", "acct.svc.securityLabel", "acct.svc.smtpUsernameLabel", "acct.svc.fromNameLabel"], keywords: ["smtp", "邮箱", "验证码", "发件", "ssl", "starttls", "邮件"] },
  { tab: "services", anchor: "services-openlist", title: "set.search.title.servicesOpenlist", hint: "set.search.hint.servicesOpenlist", labels: ["acct.svc.adminUsernameLabel", "acct.svc.adminPasswordLabel", "acct.svc.openlistBaseLabel", "acct.quark.title"], keywords: ["openlist", "夸克", "quark", "网盘", "tv 扫码", "管理员", "挂载"] },
  { tab: "services", anchor: "services-pikpak", title: "set.search.title.servicesPikpak", hint: "set.search.hint.servicesPikpak", labels: ["acct.pikpak.offloadToggle", "acct.pikpak.stalledHoursLabel", "acct.pikpak.dailyQuotaLabel", "tasks.pikpak.rolling"], keywords: ["pikpak", "滚动下载", "自动清理", "云存储", "輪替下載", "ローテーション", "rotation", "storage", "cleanup", "离线下载", "羁押", "云端", "流量", "限额", "360", "小时", "refresh_token", "救种", "自动救种", "网盘救种"] },
  { tab: "services", anchor: "services-wizard", title: "set.search.title.servicesWizard", hint: "set.search.hint.servicesWizard", keywords: ["向导", "初始化", "setup", "重新运行", "首次设置"] },
  { tab: "push", anchor: "push-xiaomi", title: "set.search.title.pushXiaomi", hint: "set.search.hint.pushXiaomi", keywords: ["小米", "mi push", "xiaomi", "推送", "厂商推送", "追番提醒"] },
  { tab: "push", anchor: "push-oppo", title: "set.search.title.pushOppo", hint: "set.search.hint.pushOppo", keywords: ["oppo", "一加", "真我", "heytap", "推送", "厂商"] },
  { tab: "push", anchor: "push-vivo", title: "set.search.title.pushVivo", hint: "set.search.hint.pushVivo", keywords: ["vivo", "iqoo", "推送", "厂商"] },
  { tab: "diagnostics", anchor: "diagnostics-run", title: "set.search.title.diagnosticsRun", hint: "set.search.hint.diagnosticsRun", keywords: ["诊断", "版本", "健康", "health", "状态", "diagnostics"] },
  { tab: "diagnostics", anchor: "diagnostics-audit", title: "set.search.title.diagnosticsAudit", hint: "set.search.hint.diagnosticsAudit", keywords: ["审计", "日志", "操作记录", "audit", "log"] },
  { tab: "users", anchor: "users-guest", title: "set.search.title.usersGuest", hint: "set.search.hint.usersGuest", keywords: ["访客", "guest", "只读", "观看", "免登录"] },
  { tab: "users", anchor: "users-invites", title: "set.search.title.usersInvites", hint: "set.search.hint.usersInvites", labels: ["acct.invite.nameLabel", "acct.invite.customCodeLabel", "acct.invite.trafficLabel", "acct.invite.usesLabel", "acct.invite.expiryLabel"], keywords: ["邀请码", "注册", "invite", "自助注册", "权限"] },
  { tab: "users", anchor: "users-list", title: "set.search.title.usersList", hint: "set.search.hint.usersList", labels: ["acct.users.usernamePlaceholder", "set.nav.password", "set.nav.traffic", "acct.users.trafficLimitLabel", "agent.budget.title"], keywords: ["用户", "账户", "权限", "流量", "限额", "小寻", "令牌", "token", "预算", "删除用户", "user", "permission"] },
];

function normalized(value: string): string {
  return value.normalize("NFKC").toLowerCase().replace(/\s+/g, " ").trim();
}

/** 多关键词取交集，标题命中权重高于别名；空查询返回空结果。
 *  标题/说明按传入语言解析（组件传 useT() 的 t 保证语言切换后重算；
 *  缺省 tNow 供非组件/测试路径读取当前语言）。 */
export function searchSettings(
  query: string,
  allowedTabs?: Iterable<SettingsTabKey>,
  isAdmin = false,
  acousticEnabled = false,
  t: TranslateFn = tNow,
): SettingsSearchEntry[] {
  const raw = normalized(query);
  if (!raw) return [];
  const tokens = raw.split(" ").filter(Boolean);
  const allowed = allowedTabs ? new Set(allowedTabs) : null;
  return SETTINGS_SEARCH_ENTRIES
    .filter((entry) => (!allowed || allowed.has(entry.tab)) && (!entry.adminOnly || isAdmin) && (!entry.requiresAcoustic || acousticEnabled))
    .map((entry) => {
      const title = normalized(t(entry.title));
      const hint = normalized(t(entry.hint));
      // Index translated control labels, never live inputs or account data.
      const labels = (entry.labels ?? []).map(key => normalized(t(key)));
      const keywords = entry.keywords.map(normalized);
      if (settingsBetaReasonKey(entry.anchor)) keywords.push("beta", "测试版");
      let score = 0;
      for (const token of tokens) {
        const labelHit = labels.some(label => label.includes(token));
        const keywordHit = keywords.some(keyword => keyword.includes(token));
        const titleHit = title.includes(token);
        const hintHit = hint.includes(token);
        if (!titleHit && !hintHit && !labelHit && !keywordHit) return { entry, score: 0 };
        if (title === token) score += 80;
        else if (titleHit) score += 36;
        else if (labelHit) score += 30;
        else if (keywords.includes(token)) score += 28;
        else if (keywordHit) score += 20;
        else score += 8;
      }
      if (title.includes(raw)) score += 30;
      if (labels.includes(raw)) score += 36;
      if (keywords.some((keyword) => keyword === raw)) score += 24;
      const matches = entry.labels?.filter((_, index) => labels[index].includes(raw));
      const matchedLabel = entry.labels?.[labels.indexOf(raw)] ?? (matches?.length === 1 ? matches[0] : undefined);
      return { entry: matchedLabel ? { ...entry, matchedLabel } : entry, score };
    })
    .filter((result) => result.score > 0)
    .sort((left, right) => right.score - left.score)
    .map((result) => result.entry);
}
