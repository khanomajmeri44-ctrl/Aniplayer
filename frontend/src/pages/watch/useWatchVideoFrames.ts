import { useEffect, useRef, type RefObject } from "react";
import { playerMetrics } from "../../lib/playerMetrics";
import type { PlaybackSeek } from "../../lib/playbackSeek";
import type { SourcePlaybackProgress } from "../../lib/startupPlayback";

type FrameDependencies = {
  acceptsFrame?: (video: HTMLVideoElement, mediaTime: number) => boolean;
  onAdvance?: () => void;
  onPresented?: (video: HTMLVideoElement, absoluteTime: number, presentedAt: number) => void;
  onPlaybackProgress?: (video: HTMLVideoElement) => void;
  seekRef?: RefObject<PlaybackSeek | null>;
  sourcePlaybackRef: RefObject<SourcePlaybackProgress>;
  firstFrameAtRef: RefObject<number>;
  hasPlayedRef: RefObject<boolean>;
  dataGateRef: RefObject<{ advanced(): void } | null>;
  sourceStartRef: RefObject<number>;
};

/** Owns native/fallback frame observations and cleanup. The shared progress
 * owner is reset by loadstart; seek/pause events also break a continuous run. */
export function useWatchVideoFrames(video: HTMLVideoElement | null, { sourcePlaybackRef, firstFrameAtRef, hasPlayedRef, dataGateRef, sourceStartRef, seekRef, onAdvance, onPlaybackProgress, acceptsFrame, onPresented }: FrameDependencies) {
  const onAdvanceRef = useRef(onAdvance);
  const presentedRef = useRef(onPresented);
  useEffect(() => { presentedRef.current = onPresented; }, [onPresented]);
  const onProgressRef = useRef(onPlaybackProgress);
  const acceptsRef = useRef(acceptsFrame);
  useEffect(() => { onAdvanceRef.current = onAdvance; }, [onAdvance]);
  useEffect(() => { onProgressRef.current = onPlaybackProgress; }, [onPlaybackProgress]);
  useEffect(() => { acceptsRef.current = acceptsFrame; }, [acceptsFrame]);
  useEffect(() => {
    if (!video) return;
    let frame: number | null = null;
    let disposed = false;
    let continuousRecorded = false;
    let generation = playerMetrics().sessionGeneration;
    const rendered = (_now?: number, metadata?: VideoFrameCallbackMetadata) => {
      if (disposed) return;
      seekRef?.current?.frame(metadata?.mediaTime ?? video.currentTime, metadata ? "presented-frame" : "timeupdate");
      const metrics = playerMetrics();
      const progress = sourcePlaybackRef.current;
      if (generation !== metrics.sessionGeneration) {
        generation = metrics.sessionGeneration;
        continuousRecorded = false;
        firstFrameAtRef.current = 0;
        progress.reset();
      }
      const time = metadata?.mediaTime ?? video.currentTime;
      const accepted = acceptsRef.current?.(video, time) !== false;
      if (accepted) presentedRef.current?.(video, sourceStartRef.current + time, metadata?.presentationTime ?? performance.now());
      const firstAdvance = progress.frame(time, video.paused || !accepted, video.seeking);
      if (firstAdvance || progress.continuousMs > 0) {
        try { onProgressRef.current?.(video); } catch { /* Feedback cannot interrupt frame observation. */ }
      }
      if (firstAdvance) {
        try { onAdvanceRef.current?.(); } catch { /* Optional delivery evidence cannot interrupt frame observation. */ }
        hasPlayedRef.current = true;
        metrics.record("playback_advanced");
        dataGateRef.current?.advanced();
        // Decoding a paused preview is not playback. Count only a subsequent
        // presented frame that actually advances while playing after resume.
        if (!firstFrameAtRef.current) {
          firstFrameAtRef.current = Date.now();
          metrics.record("first_frame", sourceStartRef.current + (metadata?.mediaTime ?? video.currentTime));
        }
      }
      if (!continuousRecorded && progress.continuousMs >= 30_000) {
        continuousRecorded = true;
        metrics.record("continuous_playback", progress.continuousMs);
      }
      frame = video.requestVideoFrameCallback?.(rendered) ?? null;
    };
    const interrupted = () => { sourcePlaybackRef.current.frame(video.currentTime, true, video.seeking); };
    const fallback = () => { if (!video.requestVideoFrameCallback) rendered(); };
    if (video.requestVideoFrameCallback) frame = video.requestVideoFrameCallback(rendered);
    const presentationEvents = ["timeupdate", "seeked", "loadeddata"];
    for (const event of presentationEvents) video.addEventListener(event, fallback);
    for (const event of ["pause", "seeking", "waiting"]) video.addEventListener(event, interrupted);
    return () => {
      disposed = true;
      if (frame !== null) video.cancelVideoFrameCallback?.(frame);
      for (const event of presentationEvents) video.removeEventListener(event, fallback);
      for (const event of ["pause", "seeking", "waiting"]) video.removeEventListener(event, interrupted);
    };
  }, [dataGateRef, firstFrameAtRef, hasPlayedRef, sourcePlaybackRef, sourceStartRef, seekRef, video]);
}
