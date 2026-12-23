import type { PlaybackMode } from './playbackPolicy';

type Source = { source_id?: string; size: number; height?: number; codec_name?: string; pix_fmt?: string; audio_codec?: string };
export type PackagingMedia = { account: string; bangumiId: number; episode: number; file: number; kind?: "tv" | "sp"; source: Source };
type OptionalMedia = Omit<PackagingMedia, 'source'> & { source?: Source };
type Storage = Pick<globalThis.Storage, 'getItem' | 'setItem'>;
type Entry = { identity: string; at: number };
const KEY = 'aniplayer:original-packaging-v1';
const TTL = 86400000;

function identity(media: PackagingMedia): string | null {
  const s = media.source;
  if (!media.account || !s.source_id || !(s.size > 0) || !Number.isFinite(s.size) || !(Number(s.height) > 0) || !Number.isFinite(s.height)
    || s.codec_name !== 'h264' || s.pix_fmt !== 'yuv420p' || s.audio_codec !== 'aac') return null;
  return JSON.stringify([media.account, media.bangumiId, media.episode, media.file, s.source_id, s.size, s.height, s.codec_name, s.pix_fmt, s.audio_codec, ...(media.kind === "sp" ? ["sp"] : [])]);
}
function storage(explicit?: Storage): Storage | null {
  try { return explicit ?? window.localStorage; } catch { return null; }
}
function entries(store: Storage): Entry[] {
  const raw = store.getItem(KEY);
  if (!raw || raw.length > 65536) return [];
  const parsed: unknown = JSON.parse(raw);
  if (!Array.isArray(parsed)) return [];
  return parsed.filter((entry): entry is Entry => typeof entry === 'object' && entry !== null
    && typeof entry.identity === 'string' && entry.identity.length < 2048 && typeof entry.at === 'number' && Number.isFinite(entry.at)).slice(-32);
}

/** This is delivery evidence, never a cached encoder/source/authorization result.
 * The backend revalidates the current file and copy compatibility on every start.
 * An in-place replacement with identical identity/codecs may still be remuxed;
 * its actual stat selects a new backend output. No stale media is reused here. */
export function rememberOriginalPackaging(media: PackagingMedia, explicit?: Storage, now = Date.now()): void {
  const key = identity(media); const store = storage(explicit);
  if (!key || !store || !Number.isFinite(now)) return;
  try {
    const current = entries(store).filter(entry => entry.identity !== key && entry.at <= now && now - entry.at <= TTL);
    store.setItem(KEY, JSON.stringify([...current, { identity: key, at: now }].slice(-32)));
  } catch { /* Full/disabled storage must not interrupt actual playback. */ }
}
export function rememberAdvancingOriginalPackaging(media: OptionalMedia, selected: boolean, hls: boolean, explicit?: Storage): void {
  if (selected && hls && media.source) rememberOriginalPackaging({ ...media, source: media.source }, explicit);
}
export function hintedOriginalPackaging(media: PackagingMedia, mode: PlaybackMode, burn: boolean, explicit?: Storage, now = Date.now()): 'original-hls' | undefined {
  if (burn || (mode !== 'manual' && mode !== 'original')) return undefined;
  const key = identity(media); const store = storage(explicit);
  if (!key || !store) return undefined;
  try { if (entries(store).some(entry => entry.identity === key && entry.at <= now && now - entry.at <= TTL)) return 'original-hls'; }
  catch { /* Corrupt/disabled hints keep normal native startup. */ }
  return undefined;
}
export function startupOriginalPackaging(input: { media: PackagingMedia; mode: PlaybackMode; burn: boolean; room: boolean }, explicit?: Storage, now = Date.now()): 'original-hls' | undefined {
  return input.room ? undefined : hintedOriginalPackaging(input.media, input.mode, input.burn, explicit, now);
}
export function forgetOriginalPackaging(media: PackagingMedia, explicit?: Storage): void {
  const key = identity(media); const store = storage(explicit);
  if (!key || !store) return;
  try { store.setItem(KEY, JSON.stringify(entries(store).filter(entry => entry.identity !== key))); } catch { /* Ignore storage failure. */ }
}
