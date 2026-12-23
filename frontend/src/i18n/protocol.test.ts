import { describe, expect, it } from "vitest";
import protocol from "../../../docs/contracts/i18n-protocol.json";
import { zhHans } from "./messages/zh-Hans";

describe("i18n 协议契约（docs/contracts/i18n-protocol.json）", () => {
  it("协议错误码全部存在于前端目录", () => {
    for (const code of protocol.error_codes) {
      expect(zhHans, `错误码 ${code} 缺失`).toHaveProperty(code);
    }
  });

  it("协议任务消息键全部存在于前端目录（SSE/GET 载荷渲染依赖）", () => {
    for (const key of protocol.job_message_keys) {
      expect(zhHans, `任务键 ${key} 缺失`).toHaveProperty(key);
    }
  });

  it("参数白名单与目录占位符一致", () => {
    for (const [key, params] of Object.entries(protocol.param_whitelist)) {
      const template = String((zhHans as Record<string, string>)[key] ?? "");
      const placeholders = [...template.matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort();
      expect(placeholders, `键 ${key} 占位符`).toEqual([...params].sort());
    }
  });
});
