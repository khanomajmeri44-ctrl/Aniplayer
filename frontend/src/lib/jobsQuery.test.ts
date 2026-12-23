import { QueryClient } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { connectJobEvents, jobsPollingInterval, jobsQueryKey, jobsQueryOptions } from "./jobsQuery";

class Events {
  static current: Events;
  handlers = new Map<string, (event: { data: string }) => void>();
  closed = false;
  constructor() { Events.current = this; }
  addEventListener(type: string, listener: (event: { data: string }) => void) { this.handlers.set(type, listener); }
  close() { this.closed = true; }
  send(type: string, data = "") { this.handlers.get(type)?.({ data }); }
}
let client: QueryClient;
beforeEach(() => { client = new QueryClient(); vi.stubGlobal("EventSource", Events); });
afterEach(() => { client.clear(); vi.unstubAllGlobals(); });
const job = { id: "job-1", type: "refresh", status: "running", title: "refresh", percent: 40 };

describe("job event fallback", () => {
  it("uses live events instead of polling and restores polling after a disconnect", () => {
    let live = false;
    const stop = connectJobEvents(client, "a", (healthy) => { live = healthy; });
    const events = Events.current;
    events.send("jobs", JSON.stringify([job]));
    expect(client.getQueryData(jobsQueryKey("a"))).toEqual({ ok: true, jobs: [job] });
    expect(jobsPollingInterval([job], live)).toBe(false);
    events.send("error");
    expect(jobsPollingInterval([job], live)).toBe(3000);
    expect(jobsPollingInterval([{ ...job, status: "succeeded" }], live)).toBe(30000);
    stop();
    expect(events.closed).toBe(true);
  });

  it("keeps fallback polling and last data when an event is malformed", () => {
    let live = false;
    const stop = connectJobEvents(client, "a", (healthy) => { live = healthy; });
    Events.current.send("jobs", JSON.stringify([job]));
    Events.current.send("jobs", '{"not":"jobs"}');
    expect(client.getQueryData(jobsQueryKey("a"))).toEqual({ ok: true, jobs: [job] });
    expect(jobsPollingInterval([job], live)).toBe(3000);
    stop();
  });

  it("ignores a late event from a closed account stream", () => {
    const stop = connectJobEvents(client, "a", () => {});
    const old = Events.current;
    stop();
    const stopNew = connectJobEvents(client, "b", () => {});
    old.send("jobs", JSON.stringify([job]));
    expect(client.getQueryData(jobsQueryKey("a"))).toBeUndefined();
    expect(client.getQueryData(jobsQueryKey("b"))).toBeUndefined();
    stopNew();
  });
});


it("keeps a newer event snapshot when an older polling response arrives later", async () => {
  let finish!: (response: Response) => void;
  vi.stubGlobal("fetch", () => new Promise<Response>((resolve) => { finish = resolve; }));
  const pending = client.fetchQuery(jobsQueryOptions("a", client));
  const stop = connectJobEvents(client, "a", () => {});
  Events.current.send("jobs", JSON.stringify([{ ...job, status: "succeeded", percent: 100 }]));
  finish(new Response(JSON.stringify({ ok: true, jobs: [job] }), { headers: { "Content-Type": "application/json" } }));
  await pending;
  expect(client.getQueryData(jobsQueryKey("a"))).toEqual({ ok: true, jobs: [{ ...job, status: "succeeded", percent: 100 }] });
  stop();
});
