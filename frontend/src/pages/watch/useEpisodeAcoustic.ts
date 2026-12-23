import { useEffect, useState } from "react";
import { endpoints } from "../../lib/api";
import type { AcousticSegment, AcousticTimelineSegment } from "../../types";

export interface EpisodeAcousticData {
  segments: AcousticSegment[];
  timelineSegments: AcousticTimelineSegment[];
}

const EMPTY_ACOUSTIC: EpisodeAcousticData = { segments: [], timelineSegments: [] };

/**
 * 播放页按需拉取/触发当前剧集的声学歌曲区间与网易云 NCM-AFP 识曲结果。
 * - `segments`：已识别出曲名的片段，用于右上角液态玻璃歌曲提示条；
 * - `timelineSegments`：全部高置信 OP / ED / 剧中曲区间（即使未识别曲名或关闭提示条也保留），用于进度条标注；
 * - 任何失败静默降级，不影响视频/字幕/弹幕播放。
 */
export function useEpisodeAcoustic({
  bangumiId,
  episode,
  file,
  episodeKind,
  enabled,
  isGuest,
}: {
  bangumiId: number;
  episode: number;
  file: number;
  episodeKind: "tv" | "sp";
  enabled: boolean;
  isGuest: boolean;
}): EpisodeAcousticData {
  const [data, setData] = useState<EpisodeAcousticData>(EMPTY_ACOUSTIC);

  useEffect(() => {
    setData(EMPTY_ACOUSTIC);
    if (bangumiId <= 0) return;

    let canceled = false;
    let pollTimer = 0;
    const controller = new AbortController();
    const MAX_POLL_ATTEMPTS = 24;

    const applyPayload = (res: {
      segments?: AcousticSegment[];
      timeline_segments?: AcousticTimelineSegment[];
    }) => {
      const segs = res.segments || [];
      const timelineSegs = res.timeline_segments ?? segs;
      setData({ segments: segs, timelineSegments: timelineSegs });
    };

    const pollEpisode = async (attempt: number) => {
      if (canceled || attempt > MAX_POLL_ATTEMPTS) return;
      try {
        const res = await endpoints.acousticEpisode(bangumiId, episode, file, episodeKind, controller.signal);
        if (canceled) return;
        applyPayload(res);
        if (res.state === "recognizing" && attempt < MAX_POLL_ATTEMPTS) {
          const delayMs = attempt <= 10 ? 2000 : 3000;
          pollTimer = window.setTimeout(() => { void pollEpisode(attempt + 1); }, delayMs);
        }
      } catch {
        // 识曲为增强层，静默降级
      }
    };

    const start = async () => {
      try {
        const initial = await endpoints.acousticEpisode(bangumiId, episode, file, episodeKind, controller.signal);
        if (canceled) return;
        applyPayload(initial);
        if (!initial.enabled || !initial.song_recognize_enabled || initial.state === "ready" || initial.state === "unavailable") {
          return;
        }
        if (enabled && !isGuest && (initial.state === "pending" || initial.state === "unrecognized")) {
          const triggered = await endpoints.recognizeAcousticEpisode({
            bangumi_id: bangumiId,
            episode,
            file,
            episode_kind: episodeKind,
          });
          if (canceled) return;
          applyPayload(triggered);
          if (triggered.state === "recognizing") {
            pollTimer = window.setTimeout(() => { void pollEpisode(1); }, 2200);
          }
        } else if (initial.state === "recognizing") {
          pollTimer = window.setTimeout(() => { void pollEpisode(1); }, 2200);
        }
      } catch {
        // 静默降级
      }
    };

    void start();
    return () => {
      canceled = true;
      window.clearTimeout(pollTimer);
      controller.abort();
    };
  }, [bangumiId, enabled, episode, episodeKind, file, isGuest]);

  return data;
}
