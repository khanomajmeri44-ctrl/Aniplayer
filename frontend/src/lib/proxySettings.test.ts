import { describe, expect, it } from "vitest";
import * as settings from "./proxySettings";

describe("proxy draft", () => {
  it("preserves stored secrets and excludes derived status", () => {
    expect(settings.proxyPayload).toBeTypeOf("function");
    const result = settings.proxyPayload({ can_enable_ai_proxy: true, enabled: true, protocol: "http", host: "p.example", port: 8080, username: "u", ai_domains: {}, password_set: true, ca_set: true, version: 4, ai_domain_options: [] }, { password: "" });
    expect(result).not.toHaveProperty("password");
    expect(result).not.toHaveProperty("password_set");
    expect(result).not.toHaveProperty("version");
    expect(result.host).toBe("p.example");
  });
});
