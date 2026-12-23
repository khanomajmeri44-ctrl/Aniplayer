// GET /api/settings 有两种形状：管理员拿到完整设置，开关在 services 之下；
// 普通用户拿到 limited_settings_payload，开关被提升到顶层。详情页两者都要认。
export type AutoRefreshSettingsPayload = {
  auto_refresh_download?: unknown;
  services?: { auto_refresh_download?: unknown } | null;
};

/** 缺省开启：只有明确读到 false 才隐藏手动补种入口。 */
export function autoRefreshDownloadEnabled(payload: AutoRefreshSettingsPayload | undefined): boolean {
  if (!payload) return true;
  const nested = payload.services?.auto_refresh_download;
  if (typeof nested === "boolean") return nested;
  return payload.auto_refresh_download !== false;
}
