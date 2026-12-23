import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { formatEta, formatRate, runMediaUpload } from "./mediaUpload";

type FetchHandler = (input: string, init?: RequestInit) => Response | Promise<Response>;

const originalFetch = globalThis.fetch;

function mockFetch(handler: FetchHandler) {
  globalThis.fetch = vi.fn(async (input, init) => handler(input, init)) as typeof fetch;
}

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

function fileOf(size: number): File {
  return new File([new Uint8Array(size)], "Show - 01.mkv", { type: "video/x-matroska" });
}

beforeEach(() => {
  // Response.json 依赖 FormData/TextEncoder 等运行时设施, happy-dom 提供齐备。
});

afterEach(() => {
  globalThis.fetch = originalFetch;
  vi.useRealTimers();
});

describe("runMediaUpload", () => {
  it("按分片顺序上传并在 complete 提交意图", async () => {
    const seen: Array<{ offset: number; bytes: number }> = [];
    const intents: Array<Record<string, unknown>> = [];
    mockFetch((input, init) => {
      const url = input;
      if (url.endsWith("/api/v1/uploads")) {
        expect(init?.method).toBe("POST");
        return jsonResponse(200, { ok: true, upload: { id: "u1", received_size: 0, total_size: 10, chunk_size: 4 } });
      }
      if (url.includes("/chunks")) {
        const offset = Number(new Headers(init?.headers).get("Upload-Offset"));
        seen.push({ offset, bytes: (init?.body as Blob).size });
        return jsonResponse(200, { ok: true, upload: { id: "u1", received_size: offset + (init?.body as Blob).size } });
      }
      intents.push(JSON.parse(init?.body as string).metadata);
      return jsonResponse(200, { ok: true, upload: { id: "u1", state: "completed" }, result: { ok: true, message: "落盘完成" } });
    });
    const outcome = await runMediaUpload({
      file: fileOf(10),
      uploadKey: "test:1",
      buildIntent: () => ({ mode: "episode", bangumi_id: 7, episode: 1 }),
    });
    expect(seen.map((row) => row.offset)).toEqual([0, 4, 8]);
    expect(seen.map((row) => row.bytes)).toEqual([4, 4, 2]);
    expect(intents).toEqual([{ mode: "episode", bangumi_id: 7, episode: 1 }]);
    expect(outcome.resumed).toBe(false);
    expect(outcome.message).toBe("落盘完成");
  });

  it("服务端返回续传会话时从已收偏移继续", async () => {
    const offsets: number[] = [];
    mockFetch((input, init) => {
      const url = input;
      if (url.endsWith("/api/v1/uploads")) {
        return jsonResponse(200, { ok: true, upload: { id: "u2", received_size: 6, total_size: 10, chunk_size: 4, resumed: true } });
      }
      if (url.includes("/chunks")) {
        offsets.push(Number(new Headers(init?.headers).get("Upload-Offset")));
        return jsonResponse(200, { ok: true, upload: { id: "u2", received_size: 10 } });
      }
      return jsonResponse(200, { ok: true, result: { message: "ok" } });
    });
    const outcome = await runMediaUpload({ file: fileOf(10), uploadKey: "test:2", buildIntent: () => ({}) });
    expect(offsets).toEqual([6]);
    expect(outcome.resumed).toBe(true);
  });

  it("只对同一文件采样和换源目标发送相同的续传键", async () => {
    const keys: string[] = [];
    mockFetch((url, init) => {
      if (url.endsWith("/api/v1/uploads")) {
        keys.push(JSON.parse(init?.body as string).metadata.resume_key);
        return jsonResponse(200, { ok: true, upload: { id: "u5", received_size: 0, total_size: 4, chunk_size: 4 } });
      }
      return jsonResponse(200, { ok: true });
    });
    const original = new File(["ABCD"], "same.mkv", { lastModified: 1 });
    const different = new File(["WXYZ"], "same.mkv", { lastModified: 1 });
    const upload = (file: File, episode: number, confirm = false, version = "first", policy = "replace") => runMediaUpload({
      file, uploadKey: "same-control",
      buildIntent: () => ({ mode: "episode", bangumi_id: 7, episode, target_version: version, conflict_policy: policy, confirm_size_mismatch: confirm }),
    });
    await upload(original, 1);
    await upload(original, 1, true);
    await upload(different, 1);
    await upload(original, 2);
    await upload(original, 1, false, "second");
    await upload(original, 1, false, "first", "keep_both");
    expect(keys[0]).toMatch(/^v1-[0-9a-f]{16}$/);
    expect(keys[0]).toBe(keys[1]);
    expect(new Set(keys).size).toBe(5);
  });

  it("409 offset mismatch 时按 expected 重同步", async () => {
    let chunkCalls = 0;
    mockFetch((input) => {
      const url = input;
      if (url.endsWith("/api/v1/uploads")) {
        return jsonResponse(200, { ok: true, upload: { id: "u3", received_size: 0, total_size: 8, chunk_size: 4 } });
      }
      if (url.includes("/chunks")) {
        chunkCalls += 1;
        if (chunkCalls === 1) {
          return jsonResponse(409, { detail: "offset mismatch: expected 2" });
        }
        return jsonResponse(200, { ok: true, upload: { id: "u3", received_size: 8 } });
      }
      return jsonResponse(200, { ok: true, result: { message: "ok" } });
    });
    const outcome = await runMediaUpload({ file: fileOf(8), uploadKey: "test:3", buildIntent: () => ({}) });
    expect(chunkCalls).toBe(3);
    expect(outcome.resumed).toBe(false);
  });

  it("complete 409 size_mismatch 映射为专用错误", async () => {
    mockFetch((input) => {
      const url = input;
      if (url.endsWith("/api/v1/uploads")) {
        return jsonResponse(200, { ok: true, upload: { id: "u4", received_size: 0, total_size: 4, chunk_size: 4 } });
      }
      if (url.includes("/chunks")) return jsonResponse(200, { ok: true, upload: { id: "u4", received_size: 4 } });
      return jsonResponse(409, { ok: false, error: "大小不符", size_mismatch: true, expected_size: 100, upload_size: 4 });
    });
    await expect(runMediaUpload({ file: fileOf(4), uploadKey: "test:4", buildIntent: () => ({ mode: "hash" }) }))
      .rejects.toMatchObject({ kind: "size_mismatch", payload: { expected_size: 100 } });
  });

  it("网络失败给出可续传提示", async () => {
    mockFetch(() => { throw new TypeError("network down"); });
    await expect(runMediaUpload({ file: fileOf(4), uploadKey: "test:5", buildIntent: () => ({}) }))
      .rejects.toMatchObject({ kind: "network" });
  });
});

describe("格式化助手", () => {
  it("速度与 ETA 的人类可读输出", () => {
    expect(formatRate(undefined)).toBe("");
    expect(formatRate(1024 * 1024)).toContain("MB/s");
    expect(formatEta(30)).toContain("秒");
    expect(formatEta(120)).toContain("分");
    expect(formatEta(undefined)).toBe("");
  });
});
