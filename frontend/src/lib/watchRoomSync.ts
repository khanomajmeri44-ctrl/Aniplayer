import type { RoomSyncMedia } from "./watchRoomMedia";
export type { RoomSyncMedia } from "./watchRoomMedia";

type Anchor = {
  type: "room_sync"; revision: number; media: RoomSyncMedia; position: number;
  playback_rate: number; playing: boolean; server_time: number;
};
export type RoomSyncCommand = Anchor & (
  { phase: "prepare"; deadline: number }
  | { phase: "start"; start_at: number; ready_count: number; expected_count: number }
  | { phase: "pause" }
  | { phase: "cancel"; reason: string }
);
export type RoomSyncAction = "play" | "seek" | "pause";
export type RoomSyncTransport = { send(message: Record<string, unknown>): boolean };
type Ports = {
  prepare(command: RoomSyncCommand, signal: AbortSignal): Promise<boolean>;
  readyNow?(command: RoomSyncCommand): boolean;
  apply(command: RoomSyncCommand): void;
  canceled(command: RoomSyncCommand | null): void;
};

function sameMedia(value: unknown, media: RoomSyncMedia): boolean {
  return Array.isArray(value) && value.length === media.length && media.every((part, index) => value[index] === part);
}

function commandFor(value: Record<string, unknown>, media: RoomSyncMedia): RoomSyncCommand | null {
  if (value.type !== "room_sync" || !sameMedia(value.media, media) || !Number.isSafeInteger(value.revision)
    || Number(value.revision) < 1 || !Number.isFinite(value.position) || Number(value.position) < 0
    || !Number.isFinite(value.playback_rate) || Number(value.playback_rate) < 0.25 || Number(value.playback_rate) > 4
    || typeof value.playing !== "boolean" || !Number.isFinite(value.server_time)) return null;
  if (value.phase === "prepare" && Number.isFinite(value.deadline)
    || value.phase === "start" && Number.isFinite(value.start_at)
    || value.phase === "pause"
    || value.phase === "cancel" && typeof value.reason === "string") {
    return value as RoomSyncCommand;
  }
  return null;
}

type Pending = {
  revision: number; controller: AbortController; ready: boolean;
  start: Extract<RoomSyncCommand, { phase: "start" }> | null;
  expiry: ReturnType<typeof setTimeout>;
  timer: ReturnType<typeof setTimeout> | null;
};

/** One playback barrier per room and media generation. The monotonic local
 * clock maps server timestamps using a recent low-RTT sample. */
export class WatchRoomSync {
  private transport: RoomSyncTransport | null = null;
  private media: RoomSyncMedia | null = null;
  private room = "";
  private applied = 0;
  private pending: Pending | null = null;
  private capable = false;
  private clock: { at: number; server: number; rtt: number } | null = null;
  private ping: { nonce: number; at: number } | null = null;
  private nonce = 0;

  constructor(private ports: Ports = {
    prepare: () => Promise.resolve(false),
    apply: () => {},
    canceled: () => {},
  }) {}

  bind(ports: Ports): void { this.ports = ports; }

  get holding(): boolean { return this.pending !== null; }
  get supported(): boolean { return this.capable; }

  connect(room: string, media: RoomSyncMedia, transport: RoomSyncTransport): void {
    if (this.transport === transport && this.room === room && sameMedia(this.media, media)) return;
    if (this.room !== room || !sameMedia(this.media, media)) this.applied = 0;
    this.release();
    this.room = room;
    this.media = media;
    this.transport = transport;
    this.clock = null;
    this.ping = null;
    this.capable = false;
    transport.send({ type: "sync_hello", version: 1 });
  }

  disconnect(transport: RoomSyncTransport): void {
    if (this.transport !== transport) return;
    if (this.pending) this.ports.canceled(null);
    this.release();
    this.capable = false;
    this.transport = null;
    this.clock = null;
    this.ping = null;
  }

  request(action: RoomSyncAction, position: number, playing: boolean, playbackRate: number): boolean {
    return this.capable && Boolean(this.transport?.send({
      type: "sync_request", action, media: this.media, position, playing, playback_rate: playbackRate,
    }));
  }

  sampleClock(): void {
    const now = performance.now();
    if (!this.capable || (this.ping && now - this.ping.at < 2_000)) return;
    const nonce = ++this.nonce;
    if (this.transport?.send({ type: "sync_ping", nonce })) this.ping = { nonce, at: now };
  }

  serverNow(): number | null {
    return this.clock ? this.clock.server + (performance.now() - this.clock.at) / 1000 : null;
  }

  positionNow(command: RoomSyncCommand): number {
    if (command.phase !== "start" || !command.playing) return command.position;
    const elapsed = Math.max(0, (this.serverNow() ?? command.start_at) - command.start_at);
    return command.position + elapsed * command.playback_rate;
  }

  receive(value: unknown): void {
    if (!this.transport || !this.media || !value || typeof value !== "object") return;
    const message = value as Record<string, unknown>;
    const now = performance.now();
    if (message.type === "sync_supported" && message.version === 1 && Number.isFinite(message.server_time)) {
      this.capable = true;
      this.clock ??= { at: now, server: Number(message.server_time), rtt: Infinity };
      this.sampleClock();
      if (message.snapshot) this.receive(message.snapshot);
      return;
    }
    if (!this.capable) return;
    if (message.type === "sync_pong" && this.ping && message.nonce === this.ping.nonce && Number.isFinite(message.server_time)) {
      const rtt = Math.max(0, now - this.ping.at);
      this.ping = null;
      if (!this.clock || rtt <= this.clock.rtt || now - this.clock.at > 15_000) {
        this.clock = { at: now, server: Number(message.server_time) + rtt / 2_000, rtt };
        if (this.pending) this.schedule(this.pending);
      }
      return;
    }

    const command = commandFor(message, this.media);
    if (!command || command.revision <= this.applied || (this.pending && command.revision < this.pending.revision)) return;
    if (command.phase === "pause" || command.phase === "cancel") {
      this.release();
      this.applied = command.revision;
      if (command.phase === "pause") this.ports.apply(command);
      else this.ports.canceled(command);
      return;
    }

    let pending = this.pending;
    if (pending?.revision !== command.revision) {
      this.release();
      const controller = new AbortController();
      const expiry = setTimeout(() => {
        if (this.pending?.controller !== controller) return;
        this.release();
        this.ports.canceled(null);
      }, 25_000);
      pending = { revision: command.revision, controller, ready: false, start: null, timer: null, expiry };
      this.pending = pending;
      this.prepare(pending, command);
    }
    if (command.phase === "start") {
      pending.start = command;
      this.schedule(pending);
    }
  }

  private prepare(owner: Pending, command: RoomSyncCommand): void {
    void this.ports.prepare(command, owner.controller.signal).then(ready => {
      if (this.pending !== owner || !ready) return;
      owner.ready = true;
      if (!owner.start) this.transport?.send({ type: "sync_ready", revision: owner.revision });
      this.schedule(owner);
    }).catch(() => { /* The authoritative barrier owns cancellation and expiry. */ });
  }

  private schedule(pending: Pending): void {
    if (pending.timer !== null) clearTimeout(pending.timer);
    const command = pending.start;
    const now = this.serverNow();
    if (!pending.ready || !command || now === null) return;
    pending.timer = setTimeout(() => {
      if (this.pending !== pending) return;
      if (this.ports.readyNow?.(command) === false) {
        pending.ready = false;
        this.prepare(pending, command);
        return;
      }
      this.release();
      this.applied = command.revision;
      this.ports.apply(command);
    }, Math.max(0, Math.ceil((command.start_at - now) * 1000)));
  }

  private release(): void {
    const pending = this.pending;
    this.pending = null;
    if (!pending) return;
    pending.controller.abort();
    clearTimeout(pending.expiry);
    if (pending.timer !== null) clearTimeout(pending.timer);
  }
}
