import { parseMeasuredRecipe } from '../../lib/qualityEnvelope';
import type { PlaybackMode } from '../../lib/playbackPolicy';
import type { VideoMeta } from './videoTypes';

export type MeasuredStartupInput = { meta: VideoMeta; mode: PlaybackMode; room: boolean; burn: boolean };

/** Both measured and source-height masters need the auto prepare path. */
export function preferAdaptiveStartup({ meta, mode, room, burn }: MeasuredStartupInput): boolean {
  return mode === 'auto' && !room && !burn && meta.playback_profiles?.multi_variant_available === true
    && (Boolean(meta.playback_profiles.source_height_adaptive?.length)
      || parseMeasuredRecipe(meta.playback_profiles.measured_recipe, Number(meta.file.height || 0)) !== null);
}
