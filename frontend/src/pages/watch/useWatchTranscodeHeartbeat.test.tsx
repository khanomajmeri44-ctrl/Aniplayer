// @vitest-environment happy-dom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, expect, it, vi } from "vitest";
import { useWatchTranscodeHeartbeat } from "./useWatchTranscodeHeartbeat";

const lease = { key: "gpu", clientId: "viewer" };
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

it("uses the existing 8s lease cadence and stops updates and timers after teardown", async () => {
  vi.useFakeTimers(); vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  let resolve!: (response: Response) => void;
  const requests: Array<{ url: string; body: unknown }> = [], frontiers: number[] = [];
  let cancellations = 0;
  vi.stubGlobal("fetch", (url: string, init: RequestInit) => {
    requests.push({ url, body: typeof init.body === "string" ? JSON.parse(init.body) : null });
    return new Promise<Response>(done => { resolve = done; });
  });
  const host = document.createElement("div"), root = createRoot(host);
  function Fixture() {
    useWatchTranscodeHeartbeat({ lease: () => lease, attempt: () => 7, generation: () => 0, position: () => 30,
      frontier: value => frontiers.push(value), caughtUp() {}, hardwareStatus: () => false, visible() {},
      cancelRecovery: () => { cancellations++; } });
    return null;
  }
  await act(async () => { root.render(<Fixture />); await Promise.resolve(); });
  await act(async () => { await vi.advanceTimersByTimeAsync(7999); });
  expect(requests).toEqual([]);
  await act(async () => { await vi.advanceTimersByTimeAsync(1); });
  expect(requests).toEqual([{ url: "/api/transcode/heartbeat", body: { key: "gpu", client_id: "viewer" } }]);
  await act(async () => { root.unmount(); await Promise.resolve(); });
  await act(async () => {
    resolve(new Response(JSON.stringify({ ok: true, key: "gpu", status: "running", ready: true, transcoded_until: 60 }), { headers: { "Content-Type": "application/json" } }));
    await Promise.resolve();
    await vi.advanceTimersByTimeAsync(16000);
  });
  expect(frontiers).toEqual([]); expect(requests).toHaveLength(1); expect(cancellations).toBe(1);
});

it("fences an older heartbeat after a newer response and aborts outstanding work on teardown", async () => {
  vi.useFakeTimers(); vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  const pending: Array<{ signal?: AbortSignal | null; resolve: (response: Response) => void }> = [];
  const frontiers: number[] = [];
  // Deliberately allow the response body to finish after cancellation, as can
  // happen when a decoded response is already queued for publication.
  vi.stubGlobal("fetch", (_url: string, init: RequestInit) => new Promise<Response>(resolve => {
    pending.push({ signal: init.signal, resolve });
  }));
  const host = document.createElement("div"), root = createRoot(host);
  function Fixture() {
    useWatchTranscodeHeartbeat({ lease: () => lease, attempt: () => 7, generation: () => 0, position: () => 30,
      frontier: value => frontiers.push(value), caughtUp() {}, hardwareStatus: () => false, visible() {}, cancelRecovery() {} });
    return null;
  }
  const response = (frontier: number) => new Response(JSON.stringify({ ok: true, key: "gpu", status: "running", ready: true,
    transcoded_until: frontier }), { headers: { "Content-Type": "application/json" } });
  vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
  await act(async () => { await Promise.resolve(); root.render(<Fixture />); });
  await act(async () => { await vi.advanceTimersByTimeAsync(8000); });
  await act(async () => { await Promise.resolve(); document.dispatchEvent(new Event("visibilitychange")); });
  expect(pending).toHaveLength(2);
  await act(async () => { await Promise.resolve(); pending[1].resolve(response(80)); });
  await act(async () => { await Promise.resolve(); pending[0].resolve(response(40)); });
  expect(frontiers).toEqual([80]);
  await act(async () => { await vi.advanceTimersByTimeAsync(8000); });
  await act(async () => { await Promise.resolve(); root.unmount(); });
  expect(pending[2].signal?.aborted).toBe(true);
});

it("keeps one periodic heartbeat in flight and retries a timed out request at the next existing tick", async () => {
  vi.useFakeTimers(); vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  let requests = 0;
  let firstSignal: AbortSignal | null | undefined, resolve!: (response: Response) => void;
  const frontiers: number[] = [];
  vi.stubGlobal("fetch", (_url: string, init: RequestInit) => {
    requests++;
    if (requests === 1) firstSignal = init.signal;
    return new Promise<Response>(done => { resolve = done; });
  });
  const root = createRoot(document.createElement("div"));
  function Fixture() {
    useWatchTranscodeHeartbeat({ lease: () => lease, attempt: () => 7, generation: () => 0, position: () => 30,
      frontier: value => frontiers.push(value), caughtUp() {}, hardwareStatus: () => false, visible() {}, cancelRecovery() {} });
    return null;
  }
  await act(async () => { await Promise.resolve(); root.render(<Fixture />); });
  await act(async () => { await vi.advanceTimersByTimeAsync(16000); });
  expect(requests).toBe(1);
  await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
  expect(firstSignal?.aborted).toBe(true);
  expect(requests).toBe(1);
  await act(async () => { await Promise.resolve();
    resolve(new Response(JSON.stringify({ ok: true, key: "gpu", status: "running", ready: true, transcoded_until: 40 }), {
      headers: { "Content-Type": "application/json" },
    }));
  });
  expect(frontiers).toEqual([]);
  await act(async () => { await vi.advanceTimersByTimeAsync(6000); });
  expect(requests).toBe(2);
  await act(async () => { await Promise.resolve(); root.unmount(); });
});

it("renews a replacement lease at the existing tick even while its old lease heartbeat is pending", async () => {
  vi.useFakeTimers(); vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  let current = lease;
  const requests: Array<{ key: string; signal?: AbortSignal | null }> = [];
  vi.stubGlobal("fetch", (_url: string, init: RequestInit) => {
    requests.push({ key: JSON.parse(typeof init.body === "string" ? init.body : "{}").key, signal: init.signal });
    return new Promise<Response>(() => {});
  });
  const root = createRoot(document.createElement("div"));
  function Fixture() {
    useWatchTranscodeHeartbeat({ lease: () => current, attempt: () => 7, generation: () => 0, position: () => 30,
      frontier() {}, caughtUp() {}, hardwareStatus: () => false, visible() {}, cancelRecovery() {} });
    return null;
  }
  await act(async () => { await Promise.resolve(); root.render(<Fixture />); });
  await act(async () => { await vi.advanceTimersByTimeAsync(8000); });
  current = { key: "cpu", clientId: "viewer" };
  await act(async () => { await vi.advanceTimersByTimeAsync(8000); });
  expect(requests.map(request => request.key)).toEqual(["gpu", "cpu"]);
  expect(requests[0].signal?.aborted).toBe(true);
  await act(async () => { await Promise.resolve(); root.unmount(); });
});

it('retains final-tail proof and the greatest frontier when a sibling status observer returns an older snapshot', async () => {
  vi.useFakeTimers(); vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  const current = { key: 'tail', clientId: 'viewer', completedEnd: 1399.8 };
  const frontiers: number[] = [];
  vi.stubGlobal('fetch', () => Promise.resolve(new Response(JSON.stringify({ key: 'tail', status: 'running', ready: true, transcoded_until: 80 }), { headers: { 'Content-Type': 'application/json' } })));
  const root = createRoot(document.createElement('div'));
  function Fixture() {
    useWatchTranscodeHeartbeat({ lease: () => current, attempt: () => 1, generation: () => 0, position: () => 100,
      frontier: value => frontiers.push(value), caughtUp() {}, hardwareStatus: () => false, visible() {}, cancelRecovery() {} });
    return null;
  }
  await act(async () => { await Promise.resolve(); root.render(<Fixture />); });
  await act(async () => { await vi.advanceTimersByTimeAsync(8000); });
  // Another reader already published final EOF; a late running snapshot cannot revoke it.
  expect(current.completedEnd).toBe(1399.8);
  expect(frontiers).toEqual([1399.8]);
  await act(async () => { return await Promise.resolve(root.unmount()); });
});

it("notifies leaseLost when heartbeat observes a stopped or early-finalized transcode lease", async () => {
  vi.useFakeTimers(); vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  const current = { key: "60184ac69488", clientId: "viewer" };
  const lost: Array<{ status?: string; key: string; attempt: number }> = [];
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({
    ok: true, key: "60184ac69488", status: "stopped", ready: false, transcoded_until: 85.752,
    source: { duration: 3028.025, start_time: 0 },
  }), { headers: { "Content-Type": "application/json" } })));
  const root = createRoot(document.createElement("div"));
  function Fixture() {
    useWatchTranscodeHeartbeat({
      lease: () => current, attempt: () => 3, generation: () => 0, position: () => 80,
      frontier() {}, caughtUp() {}, hardwareStatus: () => false,
      leaseLost: (status, leaseArg, attempt) => lost.push({ status: status.status, key: leaseArg.key, attempt }),
      visible() {}, cancelRecovery() {},
    });
    return null;
  }
  await act(async () => { await Promise.resolve(); root.render(<Fixture />); });
  await act(async () => { await vi.advanceTimersByTimeAsync(8000); });
  expect(lost).toEqual([{ status: "stopped", key: "60184ac69488", attempt: 3 }]);
  await act(async () => { await Promise.resolve(); root.unmount(); });
});
