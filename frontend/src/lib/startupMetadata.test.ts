import { afterEach, describe, expect, it, vi } from "vitest";
import { readStartupMetadata } from "./startupMetadata";

afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); });
describe("startup metadata bounded reads", () => {
  it("retries a transient fetch failure then returns the actual metadata", async () => {
    vi.useFakeTimers();
    const fetcher = vi.fn().mockRejectedValueOnce(new TypeError("Failed to fetch")).mockResolvedValue(new Response('{"duration":900}', { headers: { "content-type": "application/json" } }));
    vi.stubGlobal("fetch", fetcher);
    const result = readStartupMetadata("/api/video/meta", new AbortController().signal, vi.fn());
    await vi.advanceTimersByTimeAsync(500);
    await expect(result).resolves.toEqual({ duration: 900 });
    expect(fetcher).toHaveBeenCalledTimes(2);
  });
  it.each([401, 403, 404, 429, 500])("does not retry HTTP %s", async (status) => {
    const fetcher = vi.fn().mockResolvedValue(new Response("error", { status }));
    vi.stubGlobal("fetch", fetcher);
    await expect(readStartupMetadata("/api/video/meta", new AbortController().signal, vi.fn())).rejects.toMatchObject({ status });
    expect(fetcher).toHaveBeenCalledTimes(1);
  });
  it("stops after three network failures", async () => {
    vi.useFakeTimers();
    const fetcher = vi.fn().mockRejectedValue(new TypeError("Failed to fetch"));
    vi.stubGlobal("fetch", fetcher);
    const result = readStartupMetadata("/api/video/meta", new AbortController().signal, vi.fn());
    const rejected = expect(result).rejects.toThrow("Failed to fetch");
    await vi.advanceTimersByTimeAsync(2000);
    await rejected;
    expect(fetcher).toHaveBeenCalledTimes(3);
  });
  it("cancels a hung request at the shared deadline", async () => {
    vi.useFakeTimers();
    const fetcher = vi.fn().mockImplementation(() => new Promise(() => {}));
    vi.stubGlobal("fetch", fetcher);
    const result = readStartupMetadata("/api/video/meta", new AbortController().signal, vi.fn());
    const rejected = expect(result).rejects.toMatchObject({ name: "TimeoutError" });
    await vi.advanceTimersByTimeAsync(15_000);
    await rejected;
    expect(fetcher.mock.calls[0][1].signal.aborted).toBe(true);
  });
  it("cancels during backoff without another request", async () => {
    vi.useFakeTimers();
    const fetcher = vi.fn().mockRejectedValue(new TypeError("Failed to fetch"));
    vi.stubGlobal("fetch", fetcher);
    const controller = new AbortController();
    const result = readStartupMetadata("/api/video/meta", controller.signal, vi.fn());
    const rejected = expect(result).rejects.toMatchObject({ name: "AbortError" });
    await vi.advanceTimersByTimeAsync(1);
    controller.abort();
    await rejected;
    await vi.advanceTimersByTimeAsync(2000);
    expect(fetcher).toHaveBeenCalledTimes(1);
  });
});
