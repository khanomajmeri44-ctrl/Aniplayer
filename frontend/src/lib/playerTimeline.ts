export type TimelineSnapshot = { position: number; duration: number };

/** EVENT HLS exposes the encoded frontier as native duration, not the episode
 * length. Only direct media may supply a missing whole-content duration. */
export function playbackDuration(knownDuration: unknown, nativeDuration: unknown, isHls: boolean): number {
  const known = Number(knownDuration);
  if (Number.isFinite(known) && known > 0) return known;
  const native = Number(nativeDuration);
  return !isHls && Number.isFinite(native) && native > 0 ? native : 0;
}

/** A live media clock subscribes only its progress display, not the page that
 * owns encoders, recovery, rooms, menus and optional metadata. */
export class PlayerTimeline {
  private snapshot: TimelineSnapshot = { position: 0, duration: 0 };
  private readonly listeners = new Set<() => void>();
  getSnapshot = (): TimelineSnapshot => this.snapshot;
  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => { this.listeners.delete(listener); };
  };
  update(position: number, duration = this.snapshot.duration): void {
    if (!Number.isFinite(position) || !Number.isFinite(duration)) return;
    position = Math.max(0, position);
    duration = Math.max(0, duration);
    if (position === this.snapshot.position && duration === this.snapshot.duration) return;
    this.snapshot = { position, duration };
    this.listeners.forEach((listener) => listener());
  }
}

/** Read actions from the video even when the visible clock is unsubscribed. */
export function absolutePlaybackPosition(media: { currentTime: number } | null, sourceStart: number, fallback: number, sourceReady = true): number {
  return sourceReady && media && Number.isFinite(media.currentTime) && Number.isFinite(sourceStart)
    ? Math.max(0, sourceStart + media.currentTime)
    : Math.max(0, Number.isFinite(fallback) ? fallback : 0);
}


/** A source change may reset the media element before its resume seek lands.
 * The requested absolute position stays authoritative for intervening actions. */
export class SourceActionPosition {
  constructor(readonly identity = "") {}
  private pending: number | null = null;
  private confirmed: number | null = null;
  begin(position: number): void { this.pending = Math.max(0, Number.isFinite(position) ? position : 0); }
  applied(): void {
    if (this.pending !== null) this.confirmed = this.pending;
    this.pending = null;
  }
  /** Only observed advancing frames confirm the native clock after a source
   * transition. Keep that authority when the decoder later resets its clock. */
  confirm(position: number): void {
    if (!Number.isFinite(position)) return;
    this.confirmed = Math.max(0, position);
    this.pending = null;
  }
  recovery(fallback = 0): number {
    return this.pending ?? this.confirmed ?? Math.max(0, Number.isFinite(fallback) ? fallback : 0);
  }
  read(media: { currentTime: number } | null, sourceStart: number, fallback: number, sourceReady = true): number {
    return this.pending ?? absolutePlaybackPosition(media, sourceStart, fallback, sourceReady);
  }
}

export function playbackTimeLabel(value: number): string {
  const total = Math.max(0, Math.floor(value || 0));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor(total / 60) % 60;
  const seconds = total % 60;
  return hours
    ? `${hours}:${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`
    : `${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
}

/**
 * Map a pointer X coordinate inside a horizontal seek track to a quantized
 * playback timestamp in seconds. Shared by hover preview tooltips and pointer
 * seek commits so clicking a previewed time always jumps to that exact point
 * regardless of native `<input type="range">` thumb inset.
 */
export function timelineTimeFromClientX(
  clientX: number,
  rect: Pick<DOMRect, "left" | "width">,
  duration: number,
  step = 0.1,
): number | null {
  if (
    !Number.isFinite(clientX)
    || !Number.isFinite(duration)
    || duration <= 0
    || !Number.isFinite(rect.width)
    || rect.width <= 0
  ) {
    return null;
  }
  const ratio = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
  const raw = ratio * duration;
  if (Number.isFinite(step) && step > 0) {
    const quantized = Math.round(raw / step) * step;
    return Number(Math.max(0, Math.min(duration, quantized)).toFixed(3));
  }
  return Math.max(0, Math.min(duration, raw));
}
