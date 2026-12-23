import { useEffect, useRef, type RefObject } from "react";
import { DirectPresentationRecovery } from "../../lib/directPresentation";
import { tNow } from "../../i18n";

/**
 * Treat a resumed/seeked direct playback position (currentTime > 0, unpaused,
 * buffered with readyState >= 3) as active presentation even before the very
 * first frame paints, so resuming directly into a container PTS hole cannot
 * hang silently forever.
 */
export function isDirectPresentationActive(input: {
  hasPlayed: boolean;
  paused: boolean;
  currentTime: number;
  readyState: number;
}): boolean {
  return (
    input.hasPlayed
    || (!input.paused && Number.isFinite(input.currentTime) && input.currentTime > 0 && input.readyState >= 3)
  );
}

/**
 * Bounded one-shot gate: permits at most one automatic direct -> compatible HLS
 * transcode fallback per media identity so a genuinely broken stream never loops.
 */
export class DirectPresentationFallbackGate {
  private attemptedIdentity: string | null = null;

  consume(identity: string): boolean {
    if (!identity || this.attemptedIdentity === identity) return false;
    this.attemptedIdentity = identity;
    return true;
  }

  reset(): void {
    this.attemptedIdentity = null;
  }
}

export type WatchDirectPresentationPorts = {
  identity: string;
  video: HTMLVideoElement | null;
  directUrl: string;
  controllerRef: RefObject<DirectPresentationRecovery | null>;
  ownsDirectSource: (video: HTMLVideoElement, expectedSource: string) => boolean;
  absolutePosition: () => number;
  intent: () => boolean;
  terminal: () => boolean;
  controlledSeeking: () => boolean;
  loading: () => boolean;
  guest: () => boolean;
  hasPlayed: () => boolean;
  bufferGateActive: () => boolean;
  reload: (position: number) => void;
  fallbackToTranscode: (position: number) => Promise<unknown>;
  terminalError: (message: string) => void;
  record: (kind: string, value?: number, detail?: string) => void;
};

/** 直连画面停推进的终判文案：与 watch.page.stallRecoveryFailed 同句，调用时取当前语言。 */
const directPresentationGiveUpMessage = () => tNow("watch.page.stallRecoveryFailed");

/**
 * Owns direct-play silent-stall detection (`nudge` -> native `reload` -> one
 * automatic server-transcode fallback for container/PTS discontinuities before
 * surfacing a terminal error).
 */
export function useWatchDirectPresentationRecovery(ports: WatchDirectPresentationPorts): void {
  const live = useRef(ports);
  useEffect(() => { live.current = ports; });
  const fallbackGateRef = useRef(new DirectPresentationFallbackGate());
  const { identity, video, directUrl, controllerRef } = ports;
  useEffect(() => { fallbackGateRef.current.reset(); }, [identity]);

  useEffect(() => {
    if (!video) return;
    let disposed = false;
    const expectedSource = new URL(directUrl, window.location.origin).href;
    const recovery = new DirectPresentationRecovery(
      () => {
        const p = live.current;
        const ownsDirect = p.ownsDirectSource(video, expectedSource);
        return {
          source: ownsDirect ? identity : null,
          time: video.currentTime,
          frames: video.getVideoPlaybackQuality?.().totalVideoFrames ?? null,
          absolutePosition: p.absolutePosition(),
          buffered: video.buffered,
          readyState: video.readyState,
          intent: p.intent(),
          terminal: p.terminal(),
          paused: video.paused,
          seeking: video.seeking,
          controlledSeeking: p.controlledSeeking(),
          loading: p.loading(),
          online: navigator.onLine,
          ended: video.ended,
          visible: document.visibilityState === "visible",
          guest: p.guest(),
          presented: isDirectPresentationActive({
            hasPlayed: p.hasPlayed(),
            paused: video.paused,
            currentTime: video.currentTime,
            readyState: video.readyState,
          }),
          bufferGate: p.bufferGateActive(),
        };
      },
      {
        nudge: (position) => { video.currentTime = position; },
        reload: (position) => { live.current.reload(position); },
        giveUp: () => {
          const p = live.current;
          const pos = p.absolutePosition();
          if (!disposed && !p.guest() && navigator.onLine && fallbackGateRef.current.consume(identity)) {
            p.record("direct_presentation_transcode_fallback", pos);
            void p.fallbackToTranscode(pos).catch((reason) => {
              if (disposed || live.current.identity !== identity) return;
              const message = reason instanceof Error ? reason.message : String(reason || directPresentationGiveUpMessage());
              live.current.terminalError(message || directPresentationGiveUpMessage());
            });
            return;
          }
          p.terminalError(directPresentationGiveUpMessage());
        },
        record: (action, position) => live.current.record("direct_presentation_recovery", position, action),
      },
      {
        now: () => performance.now(),
        schedule: (callback, intervalMs) => {
          const timer = window.setInterval(callback, intervalMs);
          return () => window.clearInterval(timer);
        },
      },
    );
    controllerRef.current = recovery;
    return () => {
      disposed = true;
      recovery.detach();
      if (controllerRef.current === recovery) controllerRef.current = null;
    };
  }, [controllerRef, directUrl, identity, video]);
}
