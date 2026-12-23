import type Hls from "hls.js";
import type { FragChangedData } from "hls.js";

type Presentation = {
  fragment?: FragChangedData["frag"];
  audioCodec?: string;
  videoCodec?: string;
};
const presentations = new WeakMap<Hls, Presentation>();

/** Observe each HLS instance before it loads, even when the panel is closed. */
export function observeHlsPresentation(hls: Hls, events: typeof Hls.Events): void {
  const state: Presentation = {};
  presentations.set(hls, state);
  hls.on(events.MANIFEST_LOADING, () => {
    state.fragment = undefined;
    state.audioCodec = undefined;
    state.videoCodec = undefined;
  });
  hls.on(events.BUFFER_CREATED, (_event, { tracks }) => {
    if (tracks.audio) state.audioCodec = tracks.audio.codec || tracks.audio.levelCodec;
    if (tracks.video) state.videoCodec = tracks.video.codec || tracks.video.levelCodec;
  });
  hls.on(events.FRAG_CHANGED, (_event, { frag }) => {
    if (String(frag.type) === "main") state.fragment = frag;
  });
  hls.once(events.DESTROYING, () => presentations.delete(hls));
}

export function readHlsPresentation(hls: Hls) {
  const state = presentations.get(hls);
  const frag = state?.fragment;
  const stats = frag?.stats;
  const bitrate = frag && frag.level === hls.currentLevel && typeof frag.sn === "number"
    && Number.isFinite(frag.duration) && frag.duration > 0 && stats && !stats.aborted
    && stats.loading.end > 0 && Number.isFinite(stats.loaded) && stats.loaded > 0
    ? stats.loaded * 8 / frag.duration : null;
  return { bitrate, audioCodec: state?.audioCodec, videoCodec: state?.videoCodec };
}
