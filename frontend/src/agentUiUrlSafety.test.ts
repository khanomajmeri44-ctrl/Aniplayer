import { describe, expect, it } from "vitest";

import { isSafeExternalUrl } from "./agentUi";

// 2026-12-03 稳定性审查 F-1: 流式草稿阶段前端是外链唯一把关,
// 必须与后端 _validate_public_http_url_syntax 同向拒绝内网/本机地址。
describe("isSafeExternalUrl 内网/本机地址防线", () => {
  it("放行公网 http(s) 链接", () => {
    expect(isSafeExternalUrl("https://example.com/a")).toBe("https://example.com/a");
    expect(isSafeExternalUrl("http://docs.example.org/x?y=1")).toBe("http://docs.example.org/x?y=1");
    expect(isSafeExternalUrl("https://8.8.8.8/dns-query")).toBe("https://8.8.8.8/dns-query");
    expect(isSafeExternalUrl("https://music.163.com/song")).toBe("https://music.163.com/song");
  });

  it("拒绝凭据与非 http 协议", () => {
    expect(isSafeExternalUrl("https://user:pass@example.com")).toBeUndefined();
    expect(isSafeExternalUrl("javascript:alert(1)")).toBeUndefined();
    expect(isSafeExternalUrl("file:///etc/passwd")).toBeUndefined();
  });

  it("拒绝本机/内网/链路本地/单段主机", () => {
    expect(isSafeExternalUrl("http://localhost:5000/")).toBeUndefined();
    expect(isSafeExternalUrl("http://api.localhost/")).toBeUndefined();
    expect(isSafeExternalUrl("http://intranet/")).toBeUndefined();
    expect(isSafeExternalUrl("http://nas.local/")).toBeUndefined();
    expect(isSafeExternalUrl("http://host.internal/")).toBeUndefined();
    expect(isSafeExternalUrl("http://10.220.1.10/")).toBeUndefined();
    expect(isSafeExternalUrl("http://10.0.0.2/")).toBeUndefined();
    expect(isSafeExternalUrl("http://172.16.0.9/")).toBeUndefined();
    expect(isSafeExternalUrl("http://192.0.2.80/")).toBeUndefined();
    expect(isSafeExternalUrl("http://169.254.1.1/")).toBeUndefined();
    expect(isSafeExternalUrl("http://127.0.0.1:7894/")).toBeUndefined();
    expect(isSafeExternalUrl("http://0.0.0.0/")).toBeUndefined();
  });

  it("拒绝 IPv6 本机/ULA/链路本地与 IPv4-mapped 旁路", () => {
    expect(isSafeExternalUrl("http://[::1]/")).toBeUndefined();
    expect(isSafeExternalUrl("http://[::]/")).toBeUndefined();
    expect(isSafeExternalUrl("http://[fd00::1]/")).toBeUndefined();
    expect(isSafeExternalUrl("http://[fe80::1]/")).toBeUndefined();
    expect(isSafeExternalUrl("http://[::ffff:10.220.1.1]/")).toBeUndefined();
    expect(isSafeExternalUrl("http://[::ffff:10.0.0.5]/")).toBeUndefined();
  });

  it("放行公网 IPv6 字面量", () => {
    const href = isSafeExternalUrl("http://[2606:4700::6810:85e5]/");
    expect(href?.startsWith("http://[2606:4700")).toBe(true);
  });

  it("非字符串返回 undefined; 超长输入截断到 2000 字符后仍可解析", () => {
    expect(isSafeExternalUrl(undefined)).toBeUndefined();
    expect(isSafeExternalUrl(123)).toBeUndefined();
    expect(isSafeExternalUrl("http://example.com/" + "a".repeat(2100))?.startsWith("http://example.com/")).toBe(true);
  });
});
