import { useEffect, useMemo, useRef, type RefObject, type SyntheticEvent } from "react";
import { playbackDuration, type SourceActionPosition } from "../../lib/playerTimeline";
import { tNow } from "../../i18n";

type SourceLifecyclePorts = {
  resume: RefObject<number>; action: SourceActionPosition;
  guest: () => boolean; intent: () => boolean; position: () => number;
  sourceStart: () => number; duration: () => number; preparing: () => boolean; hls: () => boolean;
  metadata: () => boolean; terminal: () => boolean;
  completeSource: () => void; schedule: () => void; retry: () => void;
  prepare: (position: number) => Promise<boolean>;
  setPosition: (position: number) => void; setDuration: (duration: number) => void;
  loading: (loading: boolean) => void; fail: (message: string) => void;
  record: (kind: string, value?: number, detail?: string) => void;
};

/** Native metadata is an opportunity to apply a seek, never proof it landed.
 * Keep absolute action authority through decoder resets until actual advancing
 * frames confirm it. Explicit accepted seeks replace that authority. */
export function useWatchSourceLifecycle(identity: string, ports: SourceLifecyclePorts) {
  const latest = useRef(ports);
  const frames = useRef(new Set<number>());
  const generation = useRef(0);
  useEffect(() => { latest.current = ports; });
  useEffect(() => () => {
    generation.current += 1;
    frames.current.forEach(frame => window.cancelAnimationFrame(frame));
    frames.current.clear();
  }, [identity]);
  return useMemo(() => ({
    selected(this: void, position: number) {
      const p = latest.current;
      p.resume.current = position;
      p.action.begin(position);
    },
    preserve(this: void) {
      const p = latest.current;
      if (p.guest()) return;
      p.resume.current = p.action.recovery(p.position());
      p.action.begin(p.resume.current);
    },
    observed(this: void, video: HTMLVideoElement) {
      const p = latest.current;
      if (!p.guest() && p.sourceStart() + video.currentTime + 0.25 < p.resume.current) return;
      p.action.confirm(p.sourceStart() + video.currentTime);
      p.resume.current = 0;
    },
    acceptsFrame(this: void, _video: HTMLVideoElement, mediaTime: number) {
      const p = latest.current;
      return p.guest() || p.sourceStart() + mediaTime + 0.25 >= p.resume.current;
    },
    metadataLoaded(this: void, event: SyntheticEvent<HTMLVideoElement>) {
      const video = event.currentTarget, p = latest.current;
      if (!p.preparing() && !p.hls() && p.duration() > 0) p.completeSource();
      let local = p.resume.current - p.sourceStart();
      // Only a complete direct resource can prove an old saved position is
      // beyond the actual end. EVENT HLS duration is merely its current frontier.
      if (!p.hls() && Number.isFinite(video.duration) && video.duration > 0 && local >= video.duration) {
        p.resume.current = 0;
        p.action.begin(0);
        p.setPosition(0);
        local = 0;
      }
      if (!p.guest() && local > 0 && local < video.duration) {
        video.currentTime = local;
        p.setPosition(p.resume.current);
      }
      // A genuine from-head source has no nonzero resume to protect through a
      // later decoder reset. Keep the existing live-clock behavior while paused.
      if (p.resume.current === 0) p.action.applied();
      p.loading(false);
      p.setDuration(playbackDuration(p.duration(), video.duration, p.hls()));
      if (p.intent() && !p.guest()) {
        const frame = window.requestAnimationFrame(() => {
          frames.current.delete(frame);
          const current = latest.current;
          if (current.intent() && !current.guest()) current.schedule();
        });
        frames.current.add(frame);
      }
    },
    mediaError(this: void, event: SyntheticEvent<HTMLVideoElement>) {
      const p = latest.current;
      if (!p.metadata() || p.terminal()) return;
      const error = event.currentTarget.error, code = error?.code ?? 0;
      p.record("video_error", code, error?.message?.slice(0, 80));
      if (code === MediaError.MEDIA_ERR_ABORTED) return;
      if (code === MediaError.MEDIA_ERR_NETWORK || !navigator.onLine) { p.retry(); return; }
      if (code !== MediaError.MEDIA_ERR_DECODE && code !== MediaError.MEDIA_ERR_SRC_NOT_SUPPORTED) {
        p.fail(error?.message || tNow("watch.sourceLifecycle.playbackError")); return;
      }
      // The native clock may already be zero after a decoder failure. All
      // source actions read the shared absolute owner, including pending resume.
      const owner = generation.current;
      void p.prepare(p.action.recovery(p.position())).catch((reason: unknown) => {
        if (owner !== generation.current) return;
        if (!navigator.onLine) { latest.current.retry(); return; }
        latest.current.fail(reason instanceof Error ? reason.message : String(reason));
      });
    },
  }), []);
}
