import { automaticProfilesForSource, ladderForSource, profileById } from '../../lib/playbackPolicy';
import type { AdaptiveAttachment } from './connectAdaptiveHls';
import type { TranscodeStatus } from './videoTypes';

/** Resolve the final response, not the requested master. Subtitle burns can
 * legitimately return an unmeasured fixed encode. Never transplant source R-D
 * scores or let a malformed response bypass the automatic HD/source bounds. */
export function transcodeAttachment(input: { requestedProfile: string | null;
  quality: TranscodeStatus['quality']; sourceHeight: number; attempt: number }): AdaptiveAttachment {
  const { quality, requestedProfile, attempt } = input;
  const evidence = quality?.measured;
  const unmeasured = evidence === undefined || (evidence !== null && typeof evidence === 'object'
    && 'status' in evidence && evidence.status === 'unmeasured');
  const single = quality?.multi_variant === undefined
    || (Array.isArray(quality.multi_variant) && quality.multi_variant.length === 0);
  const sourceHeight = typeof quality?.source_height === 'number' && Number.isFinite(quality.source_height) && quality.source_height > 0
    ? quality.source_height : input.sourceHeight;
  if (requestedProfile === "auto" && quality?.source_height_adaptive === true && sourceHeight > 0) {
    return { profileId: "auto", attempt, sourceHeightAdaptive: sourceHeight };
  }
  const fixed = profileById(typeof quality?.profile?.id === 'string' ? quality.profile.id : null);
  const allowed = automaticProfilesForSource(ladderForSource(sourceHeight), sourceHeight);
  // Legacy auto responses can use a fixed bitrate profile at a different HD
  // output height. The decoder owns the label; neither field may admit SD or upsampling.
  const floor = sourceHeight > 0 && sourceHeight < 720 ? Math.min(...allowed.map(tier => tier.height)) : 720;
  const ceiling = sourceHeight > 0 ? Math.min(sourceHeight, 1080) : 1080;
  const outputBounded = quality?.height === undefined || (typeof quality.height === 'number'
    && Number.isFinite(quality.height) && quality.height >= floor && quality.height <= ceiling);
  if (requestedProfile === 'auto' && single && unmeasured && outputBounded && fixed && quality?.profile?.height === fixed.height
    && allowed.some(tier => tier.id === fixed.id)) {
    return { profileId: fixed.id, attempt, measuredRecipe: undefined };
  }
  return { profileId: requestedProfile, attempt, measuredRecipe: evidence };
}
