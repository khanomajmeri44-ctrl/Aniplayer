import { automaticProfilesForSource, initialProfileForMode, ladderForSource, type PlaybackMode } from "./playbackPolicy";
// Old values included queue/first-byte wait and must not steer a new session.
const KEY = "ab-player-throughput-v2";
const MAX_AGE = 15 * 60_000;
type Connection = { effectiveType?: string; type?: string; downlink?: number; saveData?: boolean };
function connection(): Connection { return (navigator as Navigator & { connection?: Connection }).connection || {}; }
function fingerprint(): string { const c = connection(); return `${c.type || ""}:${c.effectiveType || ""}:${c.downlink || ""}:${Boolean(c.saveData)}`; }
export function readNetworkHint(): number | null {
  try {
    const hint = JSON.parse(localStorage.getItem(KEY) || "null") as { kbps: number; at: number; network: string } | null;
    if (hint && Number.isFinite(hint.kbps) && hint.kbps > 0 && Date.now() >= hint.at && Date.now() - hint.at < MAX_AGE && hint.network === fingerprint()) return hint.kbps;
    // NetworkInformation estimates general connectivity, not throughput to this
    // media origin. In particular it can report 1.5Mbps on a fast local network.
    // Only an actual media transfer may justify skipping a compatible original.
    return null;
  } catch { return null; }
}
export function saveNetworkHint(kbps: number | null): void {
  if (!kbps || !Number.isFinite(kbps)) return;
  try { localStorage.setItem(KEY, JSON.stringify({ kbps, at: Date.now(), network: fingerprint() })); } catch { /* unavailable storage */ }
}
export function clearNetworkHint(): void { try { localStorage.removeItem(KEY); } catch { /* unavailable storage */ } }
/** Units: file bytes, source seconds, network kilobits per second. */
export function constrainedStartupProfile(bytes: number, seconds: number, height: number, kbps: number | null): string | null {
  if (!kbps || seconds <= 0 || bytes <= 0 || bytes * 8 / seconds / 1000 <= kbps * 0.7) return null;
  const ladder = automaticProfilesForSource(ladderForSource(height), height);
  return [...ladder].reverse().find((p) => p.totalKbps <= kbps * 0.65)?.id ?? ladder[0]?.id ?? null;
}

/** A throughput hint selects the starting rendition, never removes ABR choices. */
export function startupProfile(mode: PlaybackMode, height: number, multiVariant: boolean, constrained: string | null, bandwidthKbps: number | null = null): string | null {
  if (mode === "manual" || mode === "original") return null;
  if (mode === "auto" && multiVariant) return "auto";
  const automatic = automaticProfilesForSource(ladderForSource(height), height);
  if (mode === "auto" && constrained) return automatic.find((tier) => tier.id === constrained)?.id ?? automatic[0]?.id ?? null;
  if (mode === "auto" && bandwidthKbps !== null && Number.isFinite(bandwidthKbps) && bandwidthKbps > 0) {
    const affordable = automatic.filter((tier) => tier.totalKbps <= bandwidthKbps * 0.65);
    return affordable.at(-1)?.id ?? automatic[0]?.id ?? null;
  }
  if (mode === "auto") return automatic.at(-1)?.id ?? null;
  return initialProfileForMode(mode, ladderForSource(height))?.id ?? null;
}
