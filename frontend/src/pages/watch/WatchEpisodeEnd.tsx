import { useCallback, useEffect, useEffectEvent, useRef, useState, type SyntheticEvent } from "react";
import { useQuery } from "@tanstack/react-query";
import { useT } from "../../i18n";
import { api } from "../../lib/api";
import { episodeDisplayNumber } from "../../lib/episodeNumber";
import { playbackTimeLabel } from "../../lib/playerTimeline";
import { playerMetrics } from "../../lib/playerMetrics";
import type { EpisodeMedia } from "../../types";
import "./WatchEpisodeEnd.css";

const COUNTDOWN_SECONDS = 5;

export function useWatchEpisodeEnd(identity: string) {
  const [finished, setFinished] = useState<string | null>(null);
  const dismiss = useCallback(() => setFinished(null), []);
  return {
    visible: finished === identity,
    finish: (save: () => void) => {
      playerMetrics().record("ended");
      save();
      setFinished(identity);
    },
    dismiss,
  };
}

type NextEpisodeProps = {
  account: string;
  bangumiId: number;
  cover?: string;
  next: EpisodeMedia;
  onNext: () => void;
};

function NextEpisode({ account, bangumiId, cover, next, onNext }: NextEpisodeProps) {
  const t = useT();
  const [seconds, setSeconds] = useState(COUNTDOWN_SECONDS);
  const [failedImages, setFailedImages] = useState<string[]>([]);
  const navigated = useRef(false);
  const metadata = useQuery({
    queryKey: ["next-episode-preview", account, bangumiId, next.episode, next.file],
    queryFn: ({ signal }) => api<{ duration?: number; file?: { duration?: number }; cover?: string }>(
      `/api/video/meta?bangumi_id=${bangumiId}&episode=${next.episode}&file=${next.file}`, { signal },
    ),
    retry: false,
    staleTime: 60_000,
    refetchOnWindowFocus: false,
  });

  const advance = () => {
    if (navigated.current) return;
    navigated.current = true;
    onNext();
  };
  const advanceOnTimeout = useEffectEvent(advance);
  useEffect(() => {
    const deadline = Date.now() + COUNTDOWN_SECONDS * 1_000;
    const refresh = window.setInterval(() => setSeconds(Math.max(1, Math.ceil((deadline - Date.now()) / 1_000))), 1_000);
    const timeout = window.setTimeout(() => advanceOnTimeout(), COUNTDOWN_SECONDS * 1_000);
    return () => { window.clearInterval(refresh); window.clearTimeout(timeout); };
  }, []);

  const image = [next.thumbnail, cover, metadata.data?.cover].find(src => src && !failedImages.includes(src));
  const duration = metadata.data?.file?.duration || metadata.data?.duration || 0;
  return <div className="watch-episode-end-card">
    {image && <img className="watch-episode-end-cover" src={image} alt=""
      onError={() => setFailedImages(previous => [...previous, image])} />}
    <div className="watch-episode-end-details">
      <span className="watch-episode-end-meta">{t("watch.common.epLabel", { ep: episodeDisplayNumber(next) })}
        {Number.isFinite(duration) && duration > 0 && <> · {playbackTimeLabel(duration)}</>}
      </span>
      <strong className="watch-episode-end-name">{next.name}</strong>
      <div className="watch-episode-end-actions">
        <button type="button" onClick={advance}>{t("watch.epend.nextEpisode")}</button>
        <span>{t("watch.epend.autoplayIn", { seconds })}</span>
      </div>
    </div>
  </div>;
}

export default function WatchEpisodeEnd({
  account, bangumiId, episode, episodes, next, cover, onNext,
}: Omit<NextEpisodeProps, "next"> & { episode: number; episodes: EpisodeMedia[]; next?: EpisodeMedia }) {
  const t = useT();
  const current = episodes.find(row => row.episode === episode);
  const installment = episodes.filter(row => (row.kind === "sp") === (current?.kind === "sp"));
  const isLast = Boolean(current && installment.at(-1) === current);
  const stopGesture = (event: SyntheticEvent) => event.stopPropagation();

  return <section className="watch-episode-end" aria-label={t("watch.epend.aria")}>
    <div className="watch-episode-end-content" onClick={stopGesture} onDoubleClick={stopGesture}
      onPointerDown={stopGesture} onPointerMove={stopGesture} onPointerUp={stopGesture}>
      {next ? <NextEpisode key={`${bangumiId}:${next.episode}:${next.file}`} account={account} bangumiId={bangumiId} cover={cover} next={next} onNext={onNext} />
        : <div className="watch-episode-end-message" role="status">
          {isLast ? <><strong>{t("watch.epend.lastEpisode")}</strong><span>{t("watch.epend.kaomoji")}</span></>
            : current ? t("watch.epend.nextUnavailable") : t("watch.epend.ended")}
        </div>}
    </div>
  </section>;
}
