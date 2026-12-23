/** Same-browser tab coordination for an account/media pair. Tabs share their
 * live playback position so a second tab resumes at the furthest active point
 * (keeping both tabs on one covering transcode) and progress saves never
 * regress to a lagging tab's position. */
export type WatchPeerQuery = { account: string; bangumiId: number; episode: number; file: number; kind?: "tv" | "sp" };
export type WatchPeerState = WatchPeerQuery & { position: number };

type Probe = { type: "probe"; id: string; query: WatchPeerQuery };
type Reply = { type: "reply"; id: string; tabId: string; position: number };
type Beat = { type: "beat"; tabId: string; query: WatchPeerQuery; position: number; at: number };
type Bye = { type: "bye"; tabId: string };
type Message = Probe | Reply | Beat | Bye;

type PeerPosition = { query: WatchPeerQuery; position: number; at: number };

const PRESENCE_PREFIX = "ab-watch-peer:";
// Hidden tabs throttle timers, so a live-but-backgrounded peer must stay
// discoverable well beyond the 5s heartbeat; close()/bye clears it immediately.
const PRESENCE_TTL_MS = 60_000;

type PresenceStorage = {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
  key(index: number): string | null;
  readonly length: number;
};

function sameMedia(left: WatchPeerQuery, right: WatchPeerQuery): boolean {
  return left.account === right.account && left.bangumiId === right.bangumiId
    && left.episode === right.episode && left.file === right.file && (left.kind ?? "tv") === (right.kind ?? "tv");
}

function validPosition(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value) && value > 0;
}

/** Injectable for tests and browsers without BroadcastChannel. */
export type PeerChannel = {
  postMessage(value: unknown): void;
  close(): void;
  onmessage: ((event: MessageEvent) => void) | null;
};

export class WatchProgressPeers {
  private channel: PeerChannel | null;
  private readonly pending = new Map<string, {
    query: WatchPeerQuery; best: number | null;
    resolve: (position: number | null) => void; timer: ReturnType<typeof setTimeout>;
  }>();
  private readonly peers = new Map<string, PeerPosition>();
  private nextId = 1;

  private readonly tabId = `${Date.now().toString(36)}:${Math.random().toString(36).slice(2)}`;
  private timer: ReturnType<typeof setInterval> | null = null;
  private readonly storage: PresenceStorage | null;
  private readonly onPageHide = () => { this.clearPresence(); };

  constructor(private readonly current: () => WatchPeerState | null,
    channelFactory: (() => PeerChannel | null) | null = null,
    storageFactory: (() => PresenceStorage | null) | null = null) {
    if (storageFactory) this.storage = storageFactory();
    else {
      try {
        this.storage = typeof localStorage === "undefined" ? null : localStorage;
      } catch {
        this.storage = null;
      }
    }
    if (channelFactory) this.channel = channelFactory();
    else {
      try {
        this.channel = typeof BroadcastChannel === "undefined"
          ? null : new BroadcastChannel("aniplayer-watch-progress");
      } catch {
        this.channel = null;
      }
    }
  }

  start(): void {
    if (!this.channel) return;
    this.channel.onmessage = (event: MessageEvent) => this.receive(event.data);
    if (typeof window !== "undefined") window.addEventListener("pagehide", this.onPageHide);
    const beat = () => this.announce();
    beat();
    this.timer = setInterval(beat, 5_000);
  }

  close(): void {
    if (this.timer) clearInterval(this.timer);
    this.timer = null;
    if (typeof window !== "undefined") window.removeEventListener("pagehide", this.onPageHide);
    this.clearPresence();
    this.post({ type: "bye", tabId: this.tabId });
    if (this.channel) this.channel.close();
    this.channel = null;
    this.peers.clear();
    for (const row of this.pending.values()) {
      clearTimeout(row.timer);
      row.resolve(row.best);
    }
    this.pending.clear();
  }

  /** Presence is a cheap synchronous gate so a single tab does not wait. */
  hasLivePeer(query: WatchPeerQuery, now = Date.now()): boolean {
    const target = this.storage;
    if (!target) return false;
    try {
      for (let index = 0; index < target.length; index += 1) {
        const key = target.key(index);
        if (!key?.startsWith(PRESENCE_PREFIX)) continue;
        const raw = target.getItem(key);
        if (!raw) continue;
        try {
          const value = JSON.parse(raw) as { tabId?: unknown; query?: WatchPeerQuery; at?: unknown };
          if (value.tabId === this.tabId || !value.query || !sameMedia(value.query, query)
            || typeof value.at !== "number" || now - value.at > PRESENCE_TTL_MS) continue;
          return true;
        } catch {
          continue;
        }
      }
    } catch {
      return false;
    }
    return false;
  }

  heartbeat(query: WatchPeerQuery, now = Date.now()): void {
    if (!this.storage) return;
    try {
      this.storage.setItem(`${PRESENCE_PREFIX}${this.tabId}`,
        JSON.stringify({ tabId: this.tabId, query, at: now }));
    } catch {
      // Storage full or unavailable: no cross-tab hint, normal resume remains.
    }
  }

  clearPresence(): void {
    try { this.storage?.removeItem(`${PRESENCE_PREFIX}${this.tabId}`); } catch { /* ignore */ }
  }

  /** Share the current position with peers and refresh the presence record. */
  announce(now = Date.now()): void {
    const state = this.current();
    if (!state || !validPosition(state.position)) return;
    const query = { account: state.account, bangumiId: state.bangumiId, episode: state.episode, file: state.file, kind: state.kind };
    this.heartbeat(query, now);
    this.post({ type: "beat", tabId: this.tabId, query, position: state.position, at: now });
  }

  /** Furthest position reported by a live same-browser peer, without waiting. */
  furthestKnown(query: WatchPeerQuery, now = Date.now()): number | null {
    let best: number | null = null;
    for (const [tabId, peer] of this.peers) {
      if (tabId === this.tabId) {
        this.peers.delete(tabId);
        continue;
      }
      if (now - peer.at > PRESENCE_TTL_MS) {
        this.peers.delete(tabId);
        continue;
      }
      if (!sameMedia(peer.query, query) || !validPosition(peer.position)) continue;
      best = best === null ? peer.position : Math.max(best, peer.position);
    }
    return best;
  }

  /** Furthest currently reported position among live same-browser peers. */
  furthest(query: WatchPeerQuery, timeoutMs = 120): Promise<number | null> {
    const known = this.furthestKnown(query);
    if (!this.channel || !Number.isFinite(timeoutMs) || timeoutMs <= 0
      || !this.hasLivePeer(query)) return Promise.resolve(known);
    const id = `${this.tabId}:${this.nextId++}`;
    return new Promise(resolve => {
      const timer = setTimeout(() => {
        const row = this.pending.get(id);
        this.pending.delete(id);
        const reported = row?.best ?? null;
        resolve(known === null ? reported : reported === null ? known : Math.max(known, reported));
      }, timeoutMs);
      this.pending.set(id, { query, best: null, resolve, timer });
      try {
        this.channel!.postMessage({ type: "probe", id, query } satisfies Probe);
      } catch {
        clearTimeout(timer);
        this.pending.delete(id);
        resolve(known);
      }
    });
  }

  private post(message: Message): void {
    try { this.channel?.postMessage(message); } catch { /* a closed peer is equivalent to no peer */ }
  }

  private receive(value: unknown): void {
    if (!value || typeof value !== "object") return;
    const message = value as {
      type?: unknown; id?: unknown; tabId?: unknown; query?: WatchPeerQuery;
      position?: unknown; at?: unknown;
    };
    if (message.type === "probe" && typeof message.id === "string" && message.query) {
      const state = this.current();
      if (!state || !sameMedia(state, message.query) || !validPosition(state.position)) return;
      this.post({ type: "reply", id: message.id, tabId: this.tabId, position: state.position } satisfies Reply);
      return;
    }
    if (message.type === "reply" && typeof message.id === "string" && validPosition(message.position)) {
      const row = this.pending.get(message.id);
      if (row) {
        row.best = Math.max(row.best ?? 0, message.position);
        if (typeof message.tabId === "string" && message.tabId !== this.tabId) {
          this.peers.set(message.tabId, { query: row.query, position: message.position, at: Date.now() });
        }
      }
      return;
    }
    if (message.type === "beat" && typeof message.tabId === "string" && message.tabId !== this.tabId
      && message.query && validPosition(message.position)) {
      const at = typeof message.at === "number" && Number.isFinite(message.at) ? message.at : Date.now();
      this.peers.set(message.tabId, { query: message.query, position: message.position, at });
      return;
    }
    if (message.type === "bye" && typeof message.tabId === "string") this.peers.delete(message.tabId);
  }
}
