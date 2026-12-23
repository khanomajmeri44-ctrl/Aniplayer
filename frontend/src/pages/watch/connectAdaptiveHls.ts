import type Hls from "hls.js";
import type { Events, FragBufferedData, FragChangedData, FragLoadedData, FragLoadingData, FragLoadEmergencyAbortedData, LevelSwitchedData } from "hls.js";
import type { fragmentTransfer } from "../../lib/mediaTransfer";

export type AdaptiveAttachment = { profileId: string | null; attempt: number; measuredRecipe?: unknown; sourceHeightAdaptive?: number };
export type AdaptiveHlsCallbacks = {
  configure: (hls: Hls, attachment: AdaptiveAttachment & { manifestUrl: string }) => void;
  levelSwitched: (hls: Hls, index: number) => void;
  fragmentLoading: (hls: Hls, data: Parameters<typeof fragmentTransfer>[0]) => void;
  fragmentEmergencyAborted: (hls: Hls, data: Parameters<typeof fragmentTransfer>[0]) => void;
  fragmentLoaded: (hls: Hls, data: Parameters<typeof fragmentTransfer>[0]) => void;
  fragmentBuffered: (hls: Hls, data: Parameters<typeof fragmentTransfer>[0]) => void;
  fragmentChanged: (hls: Hls, index: number, data?: FragChangedData) => void;
  detach: (hls: Hls) => void;
};
type Options = {
  attachment: AdaptiveAttachment; manifestUrl: string; startPosition: number;
  isCurrent: () => boolean; onBuffered: () => void;
};

/** Owns every automatic-quality listener for one request and one HLS instance. */
export function connectAdaptiveHls(hls: Hls, events: typeof Hls.Events, callbacks: AdaptiveHlsCallbacks, options: Options) {
  let alive = true, started = false;
  const current = () => alive && options.isCurrent();
  const manifest = () => {
    if (!current()) return;
    callbacks.configure(hls, { ...options.attachment, manifestUrl: options.manifestUrl });
    if (current() && !started && hls.config.autoStartLoad === false) {
      started = true; hls.startLoad(options.startPosition);
    }
  };
  const level = (_event: Events.LEVEL_SWITCHED, data: LevelSwitchedData) => {
    if (current()) callbacks.levelSwitched(hls, data.level);
  };
  const loading = (_event: Events.FRAG_LOADING, data: FragLoadingData) => {
    if (current() && String(data.frag.type) === "main") {
      callbacks.fragmentLoading(hls, { frag: data.frag, part: data.part, stats: data.part?.stats ?? data.frag.stats });
    }
  };
  const emergency = (_event: Events.FRAG_LOAD_EMERGENCY_ABORTED, data: FragLoadEmergencyAbortedData) => {
    if (current() && String(data.frag.type) === "main") {
      callbacks.fragmentEmergencyAborted(hls, { frag: data.frag, part: data.part, stats: data.stats });
    }
  };
  const loaded = (_event: Events.FRAG_LOADED, data: FragLoadedData) => {
    if (current() && String(data.frag.type) === "main") {
      callbacks.fragmentLoaded(hls, { frag: data.frag, part: data.part, stats: data.part?.stats ?? data.frag.stats });
    }
  };
  const buffered = (_event: Events.FRAG_BUFFERED, data: FragBufferedData) => {
    if (!current()) return;
    callbacks.fragmentBuffered(hls, data);
    if (current()) options.onBuffered();
  };
  const changed = (_event: Events.FRAG_CHANGED, data: FragChangedData) => {
    if (current() && String(data.frag.type) === "main") callbacks.fragmentChanged(hls, data.frag.level, data);
  };
  const disconnect = () => {
    if (!alive) return;
    alive = false;
    hls.off(events.MANIFEST_PARSED, manifest);
    hls.off(events.LEVEL_SWITCHED, level);
    hls.off(events.FRAG_LOADING, loading);
    hls.off(events.FRAG_LOAD_EMERGENCY_ABORTED, emergency);
    hls.off(events.FRAG_LOADED, loaded);
    hls.off(events.FRAG_BUFFERED, buffered);
    hls.off(events.FRAG_CHANGED, changed);
    hls.off(events.DESTROYING, disconnect);
    callbacks.detach(hls);
  };
  hls.on(events.MANIFEST_PARSED, manifest);
  hls.on(events.LEVEL_SWITCHED, level);
  hls.on(events.FRAG_LOADING, loading);
  hls.on(events.FRAG_LOAD_EMERGENCY_ABORTED, emergency);
  hls.on(events.FRAG_LOADED, loaded);
  hls.on(events.FRAG_BUFFERED, buffered);
  hls.on(events.FRAG_CHANGED, changed);
  hls.on(events.DESTROYING, disconnect);
  return disconnect;
}
