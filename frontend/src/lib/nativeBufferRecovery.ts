import type { PlaybackMode } from './playbackPolicy';
import { startupProfile } from './networkHint';

/** Recovery keeps the same auto choices as startup; explicit modes retain
 * their existing recovery profile rather than opting into adaptive encoding. */
export function nativeRecoveryProfile(input: { mode: PlaybackMode; sourceHeight: number; multiVariant: boolean;
  bandwidthKbps: number | null; fallbackProfile: string | null }): string | null {
  return input.mode === 'auto'
    ? startupProfile(input.mode, input.sourceHeight, input.multiVariant, null, input.bandwidthKbps)
    : input.fallbackProfile;
}

export type SlowNativeInput = {
  waitedMs: number; firstFrame: boolean; mode: PlaybackMode; activeSource: boolean;
  preparing: boolean; ahead: number; guest: boolean; burn: boolean;
  source?: { codec_name?: string; pix_fmt?: string; audio_codec?: string; height?: number };
  qualityHeight: number | null; fallbackProfile?: string;
};
export type SlowNativeDecision = { kind: 'original-hls' } | { kind: 'profile'; profile: string } | null;
/** Keep recovery policy outside the page. A packaging change does not select a
 * lower resolution; unsupported originals retain the existing auto fallback. */
export function slowNativeRecovery(input: SlowNativeInput): SlowNativeDecision {
  if (input.waitedMs < 4000 || input.activeSource || input.preparing || input.ahead >= 2 || input.guest || input.burn) return null;
  const source = input.source;
  if ((input.mode === 'manual' || input.mode === 'original') && source?.codec_name === 'h264' && source.pix_fmt === 'yuv420p' && source.audio_codec === 'aac'
      && Number(source.height) > 0 && (!input.qualityHeight || input.qualityHeight === source.height)) {
    return { kind: 'original-hls' };
  }
  if (!input.firstFrame && input.mode === 'auto' && input.fallbackProfile) {
    return { kind: 'profile', profile: input.fallbackProfile };
  }
  return null;
}

/** Formal request intent survives a pending attachment or lease loss. It is
 * independent of speculative lease builders and late async responses. */
export class OriginalPackagingSelection {
  private media: string | null = null;
  private original = false;
  selected(media: string): boolean { return this.original && this.media === media; }
  clear(): void { this.media = null; this.original = false; }
  select(input: { media: string; requested?: 'original-hls'; profile?: string | null;
    burn?: string | null; height?: number | null; sourceHeight?: number }): 'original-hls' | undefined {
    if (input.media !== this.media) { this.media = input.media; this.original = false; }
    if (input.requested) this.original = true;
    if (input.profile || input.burn || (input.height && input.height !== input.sourceHeight)) this.original = false;
    return this.original ? 'original-hls' : undefined;
  }
}
