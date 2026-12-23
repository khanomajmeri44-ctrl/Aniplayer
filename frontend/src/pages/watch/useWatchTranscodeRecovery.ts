import { useCallback, useEffect, useRef } from 'react';
import { api } from '../../lib/api';
import { playerMetrics } from '../../lib/playerMetrics';
import { videoBufferedAhead } from '../../lib/prebufferGate';
import { transcodeLeaseAlive, type ActiveTranscode } from '../../lib/playerRuntime';
import type { HlsRecoveryController } from '../../lib/hlsRecovery';
import type { TranscodeStatus } from './videoTypes';

type Ports = {
  identity: string;
  lease: () => ActiveTranscode | null;
  video: () => HTMLVideoElement | null;
  loading: () => boolean;
  terminal: () => boolean;
  retryableGiveUp: () => boolean;
  resetGiveUp: () => void;
  intent: () => boolean;
  updateIntent: (value: boolean) => void;
  attempt: () => number;
  generation: () => number;
  hardwareStatus: (status: TranscodeStatus, lease: ActiveTranscode, attempt: number, generation: number) => boolean;
  publish: (lease: ActiveTranscode, status: TranscodeStatus) => number;
  position: () => number;
  rebuild: () => Promise<unknown>;
  retry: () => void;
  failed: (reason: unknown) => void;
  hls: () => boolean;
  recovery: () => HlsRecoveryController | null;
};

/** Reconnect has a single finite request budget. Cancellation and superseding
 * are fenced even when a transport ignores abort and delivers its body late. */
export function useWatchTranscodeRecovery(ports: Ports) {
  const live = useRef(ports);
  useEffect(() => { live.current = ports; });
  const { identity } = ports;
  const requestRef = useRef<AbortController | null>(null);
  const cancel = useCallback(() => { requestRef.current?.abort(); requestRef.current = null; }, []);
  useEffect(() => cancel, [identity, cancel]);
  const recover = useCallback((fromVisibility = false) => {
    const owner = live.current, lease = owner.lease(), video = owner.video();
    if (!lease?.key || !video || owner.loading() || video.seeking || video.ended || !navigator.onLine) return;
    if (owner.terminal()) {
      if (fromVisibility && owner.retryableGiveUp() && !requestRef.current) {
        owner.resetGiveUp();
        owner.updateIntent(owner.intent() || !video.paused);
        playerMetrics().record('give_up_auto_retry', undefined, `pos=${owner.position().toFixed(1)}`);
        void owner.rebuild().catch(reason => {
          if (live.current.lease() !== lease || live.current.identity !== owner.identity) return;
          playerMetrics().record('give_up_auto_retry_failed', undefined, String(reason).slice(0, 160));
          live.current.failed(reason);
          live.current.retry();
        });
      }
      return;
    }
    if (requestRef.current && !requestRef.current.signal.aborted) return;
    const attempt = owner.attempt(), generation = owner.generation(), controller = new AbortController();
    requestRef.current = controller;
    const timeout = window.setTimeout(() => {
      controller.abort();
      if (requestRef.current === controller) requestRef.current = null;
    }, 10_000);
    const aborted = () => {
      window.clearTimeout(timeout);
      if (requestRef.current === controller) requestRef.current = null;
    };
    controller.signal.addEventListener('abort', aborted, { once: true });
    const current = () => !controller.signal.aborted && requestRef.current === controller
      && live.current.identity === owner.identity && live.current.lease() === lease && live.current.attempt() === attempt;
    void api<TranscodeStatus>(`/api/transcode/status?key=${encodeURIComponent(lease.key)}&client_id=${encodeURIComponent(lease.clientId)}`, { signal: controller.signal })
      .then(status => {
        if (!current() || live.current.terminal()) return;
        if (live.current.hardwareStatus(status, lease, attempt, generation)) return;
        const frontier = live.current.publish(lease, status);
        if (!transcodeLeaseAlive(status)) {
          const video = live.current.video();
          if (!video) return;
          live.current.updateIntent(live.current.intent() || !video.paused);
          void live.current.rebuild().catch(() => {
            if (live.current.identity === owner.identity) live.current.retry();
          });
          return;
        }
        const video = live.current.video(), recovery = live.current.recovery();
        if (video && live.current.hls() && recovery && !recovery.isGivenUp && live.current.intent()
          && (video.paused || videoBufferedAhead(video) < 0.5 || recovery.hasActiveEpisode)) {
          recovery.notifyOnline();
          playerMetrics().record('hls_resume_after_offline', undefined, `frontier=${frontier}`);
        }
      }).catch(() => { if (current()) live.current.retry(); }).finally(() => {
        controller.signal.removeEventListener('abort', aborted);
        window.clearTimeout(timeout);
        if (requestRef.current === controller) requestRef.current = null;
      });
  }, []);
  return { recover, cancel };
}
