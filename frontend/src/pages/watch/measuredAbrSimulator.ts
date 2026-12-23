export type SimRendition = {
  id: string;
  kbps: number;
  quality: number;
  fragmentBytes?: readonly number[];
};
export type SimNetworkPoint = { atMs: number; kbps: number; rttMs?: number };
export type SimDecisionInput = {
  timeMs: number;
  bufferSeconds: number;
  segmentIndex: number;
  segments: number;
  throughputKbps: number | null;
  lastLevel: number;
  stallsSeconds: number;
  playbackRate: number;
};
export type SimOptions = {
  renditions: readonly SimRendition[];
  segments: number;
  segmentSeconds: number;
  network: readonly SimNetworkPoint[] | ((timeMs: number) => { kbps: number; rttMs?: number });
  decide: (state: SimDecisionInput) => number;
  playbackRate?: number;
  startBufferSeconds?: number;
  maxBufferSeconds: number;
  maxTimeMs?: number;
  /** EVENT-style availability: a segment cannot be requested before this wall time. */
  availabilityMs?: (segmentIndex: number) => number;
};
export type SimSegmentRecord = { index: number; level: number; bufferedAtMs: number;
  /** Wall time when playback actually reaches this segment, including later stalls. */
  playedAtMs: number };
export type SimResult = {
  segments: number;
  finishTimeMs: number;
  stallSeconds: number;
  switches: number;
  oscillations: number;
  meanQuality: number;
  bufferEndSeconds: number;
  firstLevelBufferedMs: Record<string, number>;
  firstLevelPlayedMs: Record<string, number>;
  records: SimSegmentRecord[];
};

function networkAt(source: SimOptions["network"], timeMs: number): { kbps: number; rttMs: number } {
  if (typeof source === "function") {
    const value = source(timeMs);
    return { kbps: Number.isFinite(value.kbps) ? value.kbps : 0, rttMs: Number.isFinite(value.rttMs) ? value.rttMs! : 0 };
  }
  let current: SimNetworkPoint | null = null;
  for (const point of source) {
    if (point.atMs > timeMs) break;
    current = point;
  }
  if (!current) return { kbps: source[0]?.kbps ?? 0, rttMs: source[0]?.rttMs ?? 0 };
  return { kbps: current.kbps, rttMs: current.rttMs ?? 0 };
}

function nextNetworkAt(source: SimOptions["network"], timeMs: number): number | null {
  if (typeof source === "function") return null;
  return source.find(point => point.atMs > timeMs)?.atMs ?? null;
}

function fragmentBytes(rendition: SimRendition, index: number, segmentSeconds: number): number {
  const explicit = rendition.fragmentBytes?.[index];
  return explicit !== undefined && Number.isFinite(explicit) && explicit > 0
    ? explicit : rendition.kbps * 1000 * segmentSeconds / 8;
}

type PendingPlayback = { startOffset: number; record: SimSegmentRecord };

/** Event-driven closed-loop ABR simulator. Decisions consume simulated
 * downloads; old trace buffer curves are never reused. Download time is
 * integrated across network changes, and played timestamps follow the real
 * playback clock (including rebuffer stalls and EVENT availability waits). */
export function simulateAbr(options: SimOptions): SimResult {
  const { renditions, segmentSeconds, decide } = options;
  if (!renditions.length || !Number.isFinite(options.segments) || options.segments <= 0
    || !Number.isFinite(segmentSeconds) || segmentSeconds <= 0
    || !Number.isFinite(options.maxBufferSeconds) || options.maxBufferSeconds <= 0) {
    throw new Error("invalid ABR simulation input");
  }
  const rate = Number.isFinite(options.playbackRate) && (options.playbackRate ?? 0) > 0 ? options.playbackRate! : 1;
  const maxTimeMs = Number.isFinite(options.maxTimeMs) ? options.maxTimeMs!
    : options.segments * segmentSeconds / rate * 1000 + 600_000;
  let timeMs = 0;
  let buffer = Math.max(0, options.startBufferSeconds ?? 0);
  let mediaPlayed = 0;
  let segment = 0;
  let stallSeconds = 0;
  let lastLevel = -1;
  let throughputKbps: number | null = null;
  let qualitySum = 0;
  let playedSeconds = 0;
  let switches = 0;
  const switchTimes: Array<{ atMs: number; level: number }> = [];
  const records: SimSegmentRecord[] = [];
  const pending: PendingPlayback[] = [];
  const firstLevelBufferedMs: Record<string, number> = {};

  const recordPlayback = (): void => {
    while (pending.length && pending[0].startOffset <= mediaPlayed + 1e-9) {
      const row = pending.shift()!;
      row.record.playedAtMs = timeMs;
    }
  };
  const advance = (durationMs: number): void => {
    let remaining = Math.max(0, durationMs);
    if (remaining > 0 && buffer > 0.01) {
      const wallMs = Math.min(remaining, buffer / rate * 1000);
      const consumed = wallMs / 1000 * rate;
      const from = mediaPlayed;
      mediaPlayed += consumed;
      buffer = Math.max(0, buffer - consumed);
      timeMs += wallMs;
      remaining -= wallMs;
      while (pending.length && pending[0].startOffset <= mediaPlayed + 1e-9) {
        const row = pending.shift()!;
        const offsetMs = Math.max(0, (row.startOffset - from) / rate * 1000);
        row.record.playedAtMs = timeMs - wallMs + Math.min(wallMs, offsetMs);
      }
    }
    if (remaining > 0) {
      if (buffer <= 0.01) stallSeconds += remaining / 1000;
      timeMs += remaining;
    }
  };
  const download = (bytes: number): number => {
    const start = timeMs;
    let remaining = Math.max(0, bytes);
    let guard = 0;
    while (remaining > 1e-6 && timeMs < maxTimeMs && guard < 10_000) {
      guard += 1;
      const point = networkAt(options.network, timeMs);
      if (!(point.kbps > 0)) {
        const next = nextNetworkAt(options.network, timeMs);
        if (next === null) { advance(maxTimeMs - timeMs); break; }
        advance(Math.max(1, Math.min(next, maxTimeMs) - timeMs));
        continue;
      }
      const next = nextNetworkAt(options.network, timeMs);
      const capacityMs = remaining * 8 / (point.kbps * 1000) * 1000;
      const boundaryMs = next === null ? Number.POSITIVE_INFINITY : Math.max(1, next - timeMs);
      const stepMs = Math.min(capacityMs, boundaryMs, maxTimeMs - timeMs);
      if (!(stepMs > 0)) break;
      remaining -= point.kbps * 1000 * stepMs / 1000 / 8;
      advance(stepMs);
    }
    return Math.max(1, timeMs - start);
  };

  while (segment < options.segments && timeMs < maxTimeMs) {
    const network = networkAt(options.network, timeMs);
    if (!(network.kbps > 0)) {
      const next = nextNetworkAt(options.network, timeMs);
      advance(Math.max(1, Math.min(next ?? maxTimeMs, maxTimeMs) - timeMs));
      continue;
    }
    if (buffer >= options.maxBufferSeconds) {
      const wait = Math.min(Math.max(1, (buffer - options.maxBufferSeconds) / rate * 1000),
        maxTimeMs - timeMs);
      if (!(wait > 0)) break;
      advance(wait);
      continue;
    }
    const availableAt = options.availabilityMs?.(segment);
    if (availableAt !== undefined && Number.isFinite(availableAt) && timeMs < availableAt) {
      advance(Math.min(availableAt, maxTimeMs) - timeMs);
      continue;
    }
    const requested = decide({ timeMs, bufferSeconds: buffer, segmentIndex: segment,
      segments: options.segments, throughputKbps, lastLevel, stallsSeconds: stallSeconds,
      playbackRate: rate });
    const level = Math.max(0, Math.min(renditions.length - 1,
      Number.isFinite(requested) ? Math.trunc(requested) : 0));
    if (lastLevel !== -1 && level !== lastLevel) {
      switches += 1;
      switchTimes.push({ atMs: timeMs, level });
    }
    const bytes = fragmentBytes(renditions[level], segment, segmentSeconds);
    const rttMs = networkAt(options.network, timeMs).rttMs;
    if (rttMs > 0) advance(rttMs);
    const downloadMs = download(bytes);
    const bufferedAtMs = timeMs;
    const record: SimSegmentRecord = { index: segment, level, bufferedAtMs, playedAtMs: Number.NaN };
    const startOffset = mediaPlayed + buffer;
    buffer += segmentSeconds;
    pending.push({ startOffset, record });
    recordPlayback();
    // Completed payload delivery bounds the smoothed throughput sample; RTT
    // is not payload time and must not inflate the estimate.
    throughputKbps = throughputKbps === null ? bytes * 8 / downloadMs / 1000
      : throughputKbps * 0.7 + bytes * 8 / downloadMs / 1000 * 0.3;
    qualitySum += renditions[level].quality * segmentSeconds;
    playedSeconds += segmentSeconds;
    if (firstLevelBufferedMs[renditions[level].id] === undefined) firstLevelBufferedMs[renditions[level].id] = bufferedAtMs;
    records.push(record);
    lastLevel = level;
    segment += 1;
  }
  // Segments still buffered when the simulated window ends get their actual
  // future playback time (no fabricated early estimate for past stalls).
  for (const row of pending) {
    row.record.playedAtMs = timeMs + Math.max(0, row.startOffset - mediaPlayed) / rate * 1000;
  }
  const firstLevelPlayedMs: Record<string, number> = {};
  for (const record of records) {
    const id = renditions[record.level].id;
    if (firstLevelPlayedMs[id] === undefined) firstLevelPlayedMs[id] = record.playedAtMs;
  }

  let oscillations = 0;
  for (let index = 1; index < switchTimes.length - 1; index += 1) {
    const previous = switchTimes[index - 1], current = switchTimes[index], next = switchTimes[index + 1];
    if (current.level < previous.level && next.level > current.level && next.atMs - current.atMs <= 8000) {
      oscillations += 1;
    }
  }
  return { segments: segment, finishTimeMs: timeMs, stallSeconds, switches, oscillations,
    meanQuality: playedSeconds > 0 ? qualitySum / playedSeconds : 0, bufferEndSeconds: buffer,
    firstLevelBufferedMs, firstLevelPlayedMs, records };
}
