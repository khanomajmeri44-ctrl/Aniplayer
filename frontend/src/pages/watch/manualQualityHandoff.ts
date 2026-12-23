import { abortableDelay } from "../../lib/abortable";
import { api } from "../../lib/api";
import { playbackClientId, type ActiveTranscode } from "../../lib/playerRuntime";
import { preparedStartupMedia } from "../../lib/startupPlayback";
import { LeaseSession } from "../../lib/transcodeLease";
import { prepareTranscode } from "./transcodePreparation";
import type { TranscodeStatus } from "./videoTypes";

export type PreparedQualityHandoff = { status: TranscodeStatus; session: LeaseSession; sourceVersion?: string };
type Cutover = { position: number; prepared: PreparedQualityHandoff };
type Input = {
  bangumiId: number; episode: number; file: number; height: number; profile: string | null;
  episodeKind?: "tv" | "sp"; sourceVersion?: string;
  subtitle: string | null; audioStream?: number; video: HTMLVideoElement; signal: AbortSignal;
  position(): number; duration: number; current(): boolean; weak: boolean;
  stop(this: void, lease: ActiveTranscode): void;
  commit(cutover: Cutover): Promise<boolean>;
};

/** Prepare under an independent lease, with no authority to replace the active encoder. */
export async function prepareManualQualityHandoff(input: Input): Promise<boolean> {
  const session = new LeaseSession(playbackClientId());
  const rate = Math.max(1, input.video.playbackRate);
  const now = input.position();
  const target = Math.min(now + 6 * rate, input.duration > 0 ? input.duration - 1 : Infinity);
  if (target - now < 2) return false;

  const deadline = Date.now() + 30_000;
  const controller = new AbortController();
  const abort = () => controller.abort();
  input.signal.addEventListener("abort", abort, { once: true });
  input.video.addEventListener("seeking", abort, { once: true });
  const timeout = window.setTimeout(abort, 30_000);
  if (input.signal.aborted) abort();
  let lease: ActiveTranscode | null = null;
  let adopted = false;
  const canceled = () => controller.signal.aborted || !input.current();
  const stopKey = (status: TranscodeStatus) => input.stop({ key: status.key, clientId: session.clientId });

  try {
    let status = await prepareTranscode({
      body: session.buildStartBody({
        bangumiId: input.bangumiId, episode: input.episode, file: input.file,
        episodeKind: input.episodeKind, sourceVersion: input.sourceVersion,
        startTime: target, profileId: input.profile, qualityHeight: input.height, burnSubtitleId: input.subtitle, audioStream: input.audioStream,
      }),
      signal: controller.signal, deadline, startTime: target, weakStartup: input.weak,
      playbackRate: rate, canceled, stop: input.stop,
      started: response => { lease = { key: response.key, clientId: session.clientId }; },
      lateStarted: stopKey,
    });
    while (status && !canceled() && Date.now() < deadline) {
      const height = Number(status.quality?.height || 0);
      if (status.status === "failed" || (height > 0 && height !== input.height)) return false;
      const position = input.position();
      if (position >= target && !input.video.paused && !input.video.seeking && status.playlist_url
        && Number.isFinite(status.transcoded_until) && Number(status.source?.start_time ?? 0) <= position
        && preparedStartupMedia(status, position, input.weak, input.video.playbackRate)) {
        // commit() now owns the lease, including attachment failure cleanup.
        adopted = true;
        return await input.commit({ position, prepared: { status, session, sourceVersion: input.sourceVersion } });
      }
      await abortableDelay(200, controller.signal);
      if (!canceled() && input.position() >= target) {
        status = await api<TranscodeStatus>(
          `/api/transcode/status?key=${encodeURIComponent(status.key)}&client_id=${encodeURIComponent(session.clientId)}`,
          { signal: controller.signal },
        );
      }
    }
    return false;
  } finally {
    if (lease && !adopted) input.stop(lease);
    window.clearTimeout(timeout);
    input.signal.removeEventListener("abort", abort);
    input.video.removeEventListener("seeking", abort);
  }
}
