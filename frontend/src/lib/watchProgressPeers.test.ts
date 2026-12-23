// @vitest-environment happy-dom
import { afterEach, expect, it, vi } from "vitest";
import { WatchProgressPeers, type PeerChannel } from "./watchProgressPeers";
import { mergePeerResume } from "../pages/watch/useWatchStartupReads";

class FakeChannel implements PeerChannel {
  static all: FakeChannel[] = [];
  onmessage: ((event: MessageEvent) => void) | null = null;
  constructor() { FakeChannel.all.push(this); }
  postMessage(value: unknown): void {
    for (const peer of FakeChannel.all) {
      if (peer !== this) peer.onmessage?.({ data: structuredClone(value) } as MessageEvent);
    }
  }
  close(): void { FakeChannel.all = FakeChannel.all.filter(peer => peer !== this); }
}

class FakeStorage {
  private readonly rows = new Map<string, string>();
  get length(): number { return this.rows.size; }
  key(index: number): string | null { return [...this.rows.keys()][index] ?? null; }
  getItem(key: string): string | null { return this.rows.get(key) ?? null; }
  setItem(key: string, value: string): void { this.rows.set(key, value); }
  removeItem(key: string): void { this.rows.delete(key); }
}

const query = { account: "u1", bangumiId: 7, episode: 2, file: 0 };
const sharedStorage = () => new FakeStorage();

afterEach(() => { FakeChannel.all = []; vi.useRealTimers(); });

it("returns the furthest live same-browser peer position for the same media", async () => {
  vi.useFakeTimers();
  const storage = sharedStorage();
  const first = new WatchProgressPeers(() => ({ ...query, position: 45 }), () => new FakeChannel(), () => storage);
  const second = new WatchProgressPeers(() => ({ ...query, position: 90 }), () => new FakeChannel(), () => storage);
  const other = new WatchProgressPeers(() => ({ ...query, bangumiId: 8, position: 300 }), () => new FakeChannel(), () => storage);
  first.start(); second.start(); other.start();
  const pending = first.furthest(query);
  await vi.advanceTimersByTimeAsync(120);
  await expect(pending).resolves.toBe(90);
  first.close(); second.close(); other.close();
});

it("does not wait for other accounts/media and returns null without peers", async () => {
  vi.useFakeTimers();
  const storage = sharedStorage();
  const peer = new WatchProgressPeers(() => ({ ...query, account: "u2", position: 500 }), () => new FakeChannel(), () => storage);
  const querying = new WatchProgressPeers(() => null, () => new FakeChannel(), () => storage);
  peer.start(); querying.start();
  await expect(querying.furthest(query)).resolves.toBeNull();
  peer.close(); querying.close();
  const channel = new FakeChannel();
  await expect(new WatchProgressPeers(() => null, () => channel, () => sharedStorage()).furthest(query)).resolves.toBeNull();
});

it("tracks live positions from periodic beats without a probe", () => {
  vi.useFakeTimers();
  const storage = sharedStorage();
  const first = new WatchProgressPeers(() => ({ ...query, position: 45 }), () => new FakeChannel(), () => storage);
  const second = new WatchProgressPeers(() => ({ ...query, position: 90 }), () => new FakeChannel(), () => storage);
  first.start(); second.start();
  vi.advanceTimersByTime(5_000);
  expect(second.furthestKnown(query)).toBe(45);
  expect(first.hasLivePeer(query)).toBe(true);
  first.close(); second.close();
});

it("expires stale peer positions and forgets closed peers", () => {
  vi.useFakeTimers();
  const storage = sharedStorage();
  const first = new WatchProgressPeers(() => ({ ...query, position: 45 }), () => new FakeChannel(), () => storage);
  const second = new WatchProgressPeers(() => ({ ...query, position: 90 }), () => new FakeChannel(), () => storage);
  first.start(); second.start();
  expect(second.furthestKnown(query, Date.now() + 61_000)).toBeNull();
  first.close();
  expect(second.furthestKnown(query)).toBeNull();
  second.close();
});

it("clears presence as soon as the page is gone", () => {
  const storage = sharedStorage();
  const first = new WatchProgressPeers(() => ({ ...query, position: 45 }), () => new FakeChannel(), () => storage);
  const second = new WatchProgressPeers(() => ({ ...query, position: 90 }), () => new FakeChannel(), () => storage);
  first.start(); second.start();
  try {
    expect(second.hasLivePeer(query)).toBe(true);
    window.dispatchEvent(new Event("pagehide"));
    expect(second.hasLivePeer(query)).toBe(false);
  } finally {
    first.close(); second.close();
  }
});

it("merges a live peer only when the persisted resume point is usable", () => {
  expect(mergePeerResume(40, 95)).toBe(95);
  expect(mergePeerResume(100, 60)).toBe(100);
  expect(mergePeerResume(40, null)).toBe(40);
  expect(mergePeerResume(0, 95)).toBe(0);
});

it("keeps SP and TV peers independent across old and new tabs", async () => {
  const storage = new FakeStorage();
  const special = { ...query, kind: "sp" as const };
  const tv = new WatchProgressPeers(() => ({ ...query, position: 80 }), () => new FakeChannel(), () => storage);
  const sp = new WatchProgressPeers(() => ({ ...special, position: 43 }), () => new FakeChannel(), () => storage);
  tv.start(); sp.start(); tv.announce();
  try {
    expect(tv.furthestKnown({ ...query, kind: "tv" })).toBeNull();
    expect(sp.furthestKnown(special)).toBeNull();
    expect(tv.furthestKnown(special)).toBe(43);
    expect(sp.furthestKnown(query)).toBe(80);
    await expect(tv.furthest(query, 5)).resolves.toBeNull();
  } finally { tv.close(); sp.close(); }
});

it("does not attribute a simultaneous reply from another tab to the wrong query", async () => {
  vi.useFakeTimers();
  const storage = sharedStorage();
  const special = { ...query, kind: "sp" as const };
  const make = (current: ConstructorParameters<typeof WatchProgressPeers>[0]) =>
    new WatchProgressPeers(current, () => new FakeChannel(), () => storage);
  const [first, second, tv, sp] = [make(() => null), make(() => null),
    make(() => ({ ...query, position: 30 })), make(() => ({ ...special, position: 91 }))];
  const all = [first, second, tv, sp];
  all.forEach(tab => tab.start());
  try {
    const firstProbe = first.furthest(query);
    const secondProbe = second.furthest(special);
    await vi.advanceTimersByTimeAsync(120);
    await expect(firstProbe).resolves.toBe(30);
    await expect(secondProbe).resolves.toBe(91);
  } finally { all.forEach(tab => tab.close()); }
});
