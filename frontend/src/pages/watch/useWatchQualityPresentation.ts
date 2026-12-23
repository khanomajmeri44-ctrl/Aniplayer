import { useCallback, useSyncExternalStore } from "react";
import { profileById, type PlaybackMode } from "../../lib/playbackPolicy";
import { tNow } from "../../i18n";

type Stream = { isHls: boolean; pending: boolean; profileId: string | null;
  hls: { levels?: { height?: number }[]; currentLevel: number; autoLevelEnabled: boolean; loadLevel?: number;
    config?: { maxBufferLength?: number; maxMaxBufferLength?: number } } | null };
type Ports = { setQuality(height: number): void; setMode(mode: PlaybackMode): void;
  readStream: () => Stream; fallbackHeight: number | null; requestManual: (height: number) => Promise<void>;
  persistManualHeight?: (height: number) => void };
function fixedOutput(stream: Stream, height: number): boolean {
  if (!stream.isHls) return true;
  const hls = stream.hls;
  if (hls?.levels?.length === 1) return true;
  if (hls) return !hls.autoLevelEnabled && hls.levels?.[hls.loadLevel ?? -1]?.height === height;
  // Native HLS has no exposed level controller. Only a confirmed fixed server
  // profile establishes the lock; an automatic master must be replaced.
  return profileById(stream.profileId)?.height === height;
}
function decodedHeight(media: HTMLVideoElement | null): number | null {
  const height = Number(media?.videoHeight);
  return media && media.readyState >= 2 && Number.isFinite(height) && height > 0 ? height : null;
}

/** Owns output resolution presentation. Requested profiles and planned HLS
 * levels must not relabel the decoder's current output during a transition. */
export function useWatchQualityPresentation(media: HTMLVideoElement | null, mode: PlaybackMode, preparing: boolean, ports: Ports) {
  const subscribe = useCallback((listener: () => void) => {
    if (!media) return () => {};
    for (const event of ["loadeddata", "resize", "emptied"]) media.addEventListener(event, listener);
    return () => {
      for (const event of ["loadeddata", "resize", "emptied"]) media.removeEventListener(event, listener);
    };
  }, [media]);
  const readHeight = useCallback(() => decodedHeight(media), [media]);
  const actualHeight = useSyncExternalStore(subscribe, readHeight, () => null);
  const lockManual = async () => {
    const current = decodedHeight(media) ?? ports.fallbackHeight;
    const early = ports.readStream().hls;
    // Automatic mode may have capped forward prefetch; manual mode keeps the
    // traditional deep buffer on the same HLS instance.
    if (early?.config) { early.config.maxBufferLength = 60; early.config.maxMaxBufferLength = 120; }
    if (current === null || current <= 0) { ports.setMode("manual"); return; }
    ports.persistManualHeight?.(current);
    const stream = ports.readStream(), hls = stream.hls;
    if (!preparing && !stream.pending && hls && hls.levels?.[hls.currentLevel]?.height === current && typeof hls.loadLevel === "number") {
      // The supported conservative manual setter keeps this HLS/MSE instance
      // and its buffer. currentLevel would flush the currently playing buffer.
      hls.loadLevel = hls.currentLevel;
    }
    if (!preparing && !stream.pending && fixedOutput(stream, current)) {
      ports.setQuality(current); ports.setMode("manual"); return;
    }
    await ports.requestManual(current);
  };
  const alreadyPlaying = (height: number, pending = preparing) => {
    const stream = ports.readStream();
    return mode === "manual" && !pending && !stream.pending && decodedHeight(media) === height && fixedOutput(stream, height);
  };
  const output = actualHeight ? `${actualHeight}P${preparing ? tNow("watch.qualityPresentation.preparingSuffix") : ""}` : tNow("watch.qualityPresentation.preparing");
  return { actualHeight, label: mode === "auto" ? tNow("watch.qualityPresentation.autoLabel", { output }) : output, lockManual, alreadyPlaying };
}
