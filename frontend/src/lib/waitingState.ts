/** A waiting event queued before the latest append is not a current stall. */
export function ignoreTransientWaiting(state: { hasPlayed: boolean; paused: boolean; seeking: boolean; readyState: number; ahead: number }): boolean {
  return state.hasPlayed && !state.paused && !state.seeking && state.readyState >= 3 && state.ahead >= 1;
}

/** A buffered seek performed by HLS must finish before a rebuffer pause can be
 * considered. User controls retain their existing explicit seek gate. */
export function deferInternalSeekWaiting(state: { hlsAttached: boolean; mediaSeeking: boolean; controlledSeeking: boolean; paused: boolean; ahead: number }): boolean {
  return state.hlsAttached && state.mediaSeeking && !state.controlledSeeking && !state.paused && state.ahead >= 1;
}
