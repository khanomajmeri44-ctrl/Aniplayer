import { describe, expect, it } from "vitest";
import { buildQrLoginPayload, parseQrLoginPayload } from "./QrLogin";

const credentials = {
  ticket: "ticket_0123456789abcdefghij",
  secret: "secret_0123456789abcdefghijklmnopqrstuvwxyz",
};

describe("QR login payload", () => {
  it("keeps credentials in a same-origin URL fragment", () => {
    const value = buildQrLoginPayload(credentials, "https://bangumi.example");
    const url = new URL(value);

    expect(url.origin).toBe("https://bangumi.example");
    expect(url.pathname).toBe("/qr-login");
    expect(url.search).toBe("");
    expect(url.hash).toContain("type=ab-monitor-login");
    expect(url.hash).toContain("secret=");
    expect(parseQrLoginPayload(value, "https://bangumi.example")).toEqual(credentials);
  });

  it("accepts the same signed ticket through a different public or private origin", () => {
    const valid = buildQrLoginPayload(credentials, "https://bangumi.example");

    expect(parseQrLoginPayload(valid, "http://10.220.110.30:7894")).toEqual(credentials);
  });

  it("rejects malformed, unmarked, and wrong-path QR values", () => {
    expect(() =>
      parseQrLoginPayload(
        "https://bangumi.example/library#ticket=ticket_0123456789abcdefghij&secret=secret_0123456789abcdefghijklmnopqrstuvwxyz",
        "https://bangumi.example",
      ),
    ).toThrow("这不是有效的 AniPlayer 登录二维码");
    expect(() =>
      parseQrLoginPayload(
        "https://bangumi.example/qr-login#ticket=ticket_0123456789abcdefghij&secret=secret_0123456789abcdefghijklmnopqrstuvwxyz",
        "https://bangumi.example",
      ),
    ).toThrow("这不是有效的 AniPlayer 登录二维码");
    expect(() =>
      parseQrLoginPayload(
        "https://bangumi.example/qr-login#type=ab-monitor-login&v=1&ticket=short&secret=also-short",
        "https://bangumi.example",
      ),
    ).toThrow("登录二维码内容不完整");
  });
});
