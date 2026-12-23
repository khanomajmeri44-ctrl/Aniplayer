import { describe, expect, it } from "vitest";
import { autoRefreshDownloadEnabled } from "./autoRefreshDownload";

describe("自动刷新下载开关读取", () => {
  it("管理员完整设置: 读取 services 下的开关", () => {
    expect(autoRefreshDownloadEnabled({ services: { auto_refresh_download: false } })).toBe(false);
    expect(autoRefreshDownloadEnabled({ services: { auto_refresh_download: true } })).toBe(true);
  });

  it("普通用户脱敏设置: 读取顶层开关", () => {
    expect(autoRefreshDownloadEnabled({ auto_refresh_download: false })).toBe(false);
    expect(autoRefreshDownloadEnabled({ auto_refresh_download: true })).toBe(true);
  });

  it("完整设置里没有 services 开关时回退顶层, 再回退默认开启", () => {
    expect(autoRefreshDownloadEnabled({ auto_refresh_download: false, services: {} })).toBe(false);
    expect(autoRefreshDownloadEnabled({ services: {} })).toBe(true);
    expect(autoRefreshDownloadEnabled(undefined)).toBe(true);
  });
});
