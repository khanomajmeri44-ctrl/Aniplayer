import { memo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { episodeDisplayNumber, episodeEntryKey, episodeRange, sameEpisodeRow } from "../../lib/episodeNumber";
import { endpoints } from "../../lib/api";
import { imageVariant } from "../../lib/imageVariant";
import { captureWatchNavigation } from "../../lib/playerNavigation";
import { watchPlaybackHref } from "../../lib/watchPlaybackHref";
import { installmentResumeTarget } from "./installmentNavigation";
import { seriesEntryLabels } from "../../lib/catalogText";
import { useT } from "../../i18n";
import type { VideoMeta } from "./videoTypes";
import type { BangumiItem, EpisodeMedia, Preferences, ProductionStaff, ProductionStaffPayload, SeriesEntry, VoiceActor, VoiceCastPayload, WatchProgress } from "../../types";

/** 从发布文件名前缀解析 [组名]/【组名】标签。
 * 条目级 group_name 永远指向订阅组: 换源(集级动作)后不会跟随更新,
 * 生产实证 LoliHouse 换源后播放页仍显示订阅桶「生肉/不明字幕」。
 * 文件名前缀是每集实际来源的第一手信号, 优先于条目订阅组展示。 */
export function releaseGroupFromName(name: string | undefined): string {
  const match = /^\s*[[【]([^[\]【】]{1,40})[\]】]/.exec(name || "");
  return (match?.[1] || "").trim();
}

/** Each source instance starts unresolved, including a return to an older URL. */
function CastPortrait({ actor, roleSrc, roleName }: { actor: VoiceActor; roleSrc: string; roleName?: string }) {
  const t = useT();
  const [roleImage, setRoleImage] = useState<"ready" | "failed" | null>(null);
  const roleAvatarReady = Boolean(roleSrc && roleImage === "ready");
  return (
    <span className={`cast-avatar-swap${roleAvatarReady ? " is-ready" : ""}`}>
      <img
        className="cast-actor-avatar"
        src={imageVariant(actor.avatar, 192) || "/static/app-icon-192.png"}
        alt={t("watch.details.actorAvatarAlt", { name: actor.name })}
        loading="eager"
        onError={(event) => { event.currentTarget.src = "/static/app-icon-192.png"; }}
      />
      {roleSrc && roleImage !== "failed" && (
        <img
          className="cast-role-avatar"
          src={roleSrc}
          alt={t("watch.details.roleAvatarAlt", { name: roleName ?? "" })}
          loading="eager"
          onLoad={() => setRoleImage("ready")}
          onError={() => setRoleImage("failed")}
        />
      )}
    </span>
  );
}

function VoiceCastCard({ actor, onOpen }: { actor: VoiceActor; onOpen: () => void }) {
  const t = useT();
  const role = actor.roles.find((item) => Boolean(item.avatar));
  const roleSrc = imageVariant(role?.avatar, 192) || "";
  return (
    <button type="button" className="cast-card" data-middle-href={`/people/${actor.id}`} onClick={onOpen}>
      <CastPortrait key={roleSrc} actor={actor} roleSrc={roleSrc} roleName={role?.name} />
      <strong>{actor.name}</strong>
      <span>{actor.roles.slice(0, 2).map((item) => t("watch.details.roleTag", { name: item.name })).join(" · ") || t("watch.details.rolePending")}</span>
    </button>
  );
}

type MetadataProps = { meta: VideoMeta | null; catalogItem?: BangumiItem; episode: number; currentEpisode?: EpisodeMedia; fallbackCover?: string; isAdmin: boolean; onRate?: () => void };
export const WatchMetadata = memo(function WatchMetadata({ meta, catalogItem, episode, currentEpisode, fallbackCover, isAdmin, onRate }: MetadataProps) {
  const t = useT();
  const cover = meta?.cover || catalogItem?.cover || fallbackCover;
  return (
    <section className="watch-meta glass-surface" aria-label={t("watch.details.metaAria")} data-page-region="metadata" data-load-state={catalogItem ? "ready" : "loading"}>
      {cover && cover !== "/static/monitor-hero.png"
        ? <img className="watch-meta-cover" src={imageVariant(cover, 384)} alt="" loading="eager" />
        : <div className="watch-cover-placeholder" aria-hidden="true" />}
      <div className="watch-meta-body">
        <h1>{meta?.title || catalogItem?.title}</h1>
        <p>{meta?.raw_title || catalogItem?.raw_title}</p>
        <div className="watch-meta-facts">
          <span>{t("watch.common.epLabel", { ep: episodeDisplayNumber(currentEpisode, episode) })}</span>
          <span>{meta?.group_name || releaseGroupFromName(meta?.file.name) || catalogItem?.group_name || t("watch.details.groupUnknown")}</span>
          {isAdmin && meta?.file.name ? <span className="watch-meta-file">{meta.file.name}</span> : null}
        </div>
        {(catalogItem?.bangumi_tv?.subject?.summary || catalogItem?.bangumi_tv?.subject?.rating?.score) && (
          <section className="watch-synopsis" aria-label={t("watch.details.synopsis")}>
            <header>
              <strong>{t("watch.details.synopsis")}</strong>
              {catalogItem?.bangumi_tv?.subject?.rating?.score != null && (
                catalogItem.bangumi_tv.subject.id && onRate
                  ? <button type="button" className="watch-bgm-rate" onClick={onRate}>{t("watch.details.rate", { score: catalogItem.bangumi_tv.subject.rating.score })}</button>
                  : <span>★ {catalogItem.bangumi_tv.subject.rating.score}</span>
              )}
            </header>
            <p>{catalogItem?.bangumi_tv?.subject?.summary || t("watch.details.noSummary")}</p>
          </section>
        )}
      </div>
    </section>

  );
});

type SidebarProps = {
  bangumiId: number; episode: number; episodeKind?: "tv" | "sp"; episodes: EpisodeMedia[]; seriesEntries: SeriesEntry[];
  seriesKey: string; installmentLabel: string; seriesInstallments?: Preferences["series_installments"];
  roomRole: "host" | "guest" | null; roomId?: string; softFullscreen: boolean; watchProgress: Record<string, WatchProgress>;
  episodesReady: boolean;
  staffData?: ProductionStaffPayload; staffError: Error | null; staffPending: boolean; staffRefetch: () => unknown;
  castData?: VoiceCastPayload; castError: Error | null; castPending: boolean; castRefetch: () => unknown;
  onPreferences: (patch: Partial<Preferences>) => void; onSelectPerson: (id: number) => void;
};
export const WatchSidebar = memo(function WatchSidebar({ bangumiId, episode, episodeKind, episodes, seriesEntries, seriesKey, installmentLabel, seriesInstallments, roomRole, roomId, softFullscreen, watchProgress, episodesReady, staffData, staffError, staffPending, staffRefetch, castData, castError, castPending, castRefetch, onPreferences, onSelectPerson }: SidebarProps) {
  const navigate = useNavigate();
  const hostRoomId = roomRole === "host" && roomId ? roomId : "";
  // B2 目录码: 季度按钮标签按 kind/season/arc 渲染(传入了已渲染的篇章标签)。
  const t = useT();
  const [seasonSwitchError, setSeasonSwitchError] = useState<string | null>(null);
  const [seasonSwitching, setSeasonSwitching] = useState(false);
  return (
    <aside className="watch-side">
      <section className="watch-episode-picker glass-surface" aria-label={t("watch.details.pickerTitle")} data-page-region="episodes" data-load-state={episodesReady ? "ready" : "loading"}>
        <header><strong>{t("watch.details.pickerTitle")}</strong><span>({episodes.findIndex((item) => sameEpisodeRow(item, episode, episodeKind)) + 1 || 1}/{episodes.length || "-"})</span></header>
        {seriesEntries.length > 1 && (() => { const entryLabels = seriesEntryLabels(seriesEntries, t); return <div className="watch-episode-tabs" aria-label={t("watch.details.seasonSelect")}>{seriesEntries.map((entry, index) => <button key={entry.id} type="button" disabled={seasonSwitching} className={entry.id === bangumiId ? "active" : ""} onClick={async () => {
          if (entry.id === bangumiId || roomRole === "guest") return;
          setSeasonSwitchError(null);
          setSeasonSwitching(true);
          try {
            const recordNavigation = captureWatchNavigation();
            const payload = await endpoints.episodeMedia(entry.id);
            const target = installmentResumeTarget(payload.items, watchProgress, entry.id);
            if (!target) return;
            if (seriesKey) onPreferences({ series_installments: { ...(seriesInstallments || {}), [seriesKey]: entry.id } });
            const watchHref = watchPlaybackHref(entry.id, target.episode, target.file, target.kind, hostRoomId);
            recordNavigation(watchHref);
            navigate(watchHref);
          } catch (error) {
            // 断网/5xx 曾静默无反馈并产生 unhandled rejection (审计 P3-7)。
            setSeasonSwitchError(error instanceof Error ? error.message : t("watch.details.seasonSwitchFailed"));
          } finally {
            setSeasonSwitching(false);
          }
        }}>{entryLabels[index]}</button>)}</div>; })()}
        {seasonSwitchError && <div className="cast-empty" role="alert"><span>{seasonSwitchError}</span></div>}
        {seriesEntries.length <= 1 && <div className="watch-episode-tabs"><b>{installmentLabel}</b></div>}
        <div className="watch-episode-grid">
          {episodes.map((item) => {
            const rowKind = item.kind || "tv";
            const progress = watchProgress[`${bangumiId}:${item.episode}:${item.file}${rowKind === "sp" ? "::sp" : ""}`];
            const percent = progress?.duration ? Math.min(100, progress.position / progress.duration * 100) : 0;
            const watchHref = watchPlaybackHref(bangumiId, item.episode, item.file, rowKind === "sp" ? "sp" : "tv", hostRoomId);
            return <button key={episodeEntryKey(item)} type="button" className={sameEpisodeRow(item, episode, episodeKind) ? "active" : ""} disabled={!item.playable || roomRole === "guest"} data-middle-href={item.playable && roomRole !== "guest" ? watchHref : undefined} title={roomRole === "guest" ? t("watch.details.guestProgressTitle") : item.name} onClick={() => navigate(watchHref)}><span>{rowKind === "sp" ? t("watch.common.spLabel", { ep: episodeDisplayNumber(item) }) : episodeRange(item) ?? episodeDisplayNumber(item)}</span>{percent > 0 && <i style={{ width: `${percent}%` }} />}</button>;
          })}
        </div>
      </section>
      {!softFullscreen && (
        <section className="watch-cast production-staff glass-surface" aria-label={t("watch.details.staffAria")} data-page-region="staff" data-load-state={staffData && staffData.state !== "warming" ? "ready" : "loading"}>
          <header>
            <div><span className="eyebrow">Creative Staff</span><h2>{t("watch.details.staffTitle")}</h2></div>
            {staffData?.cache && <small>{staffData.cache.hit ? t("watch.details.cacheHit") : t("watch.details.cacheBackfilled")}</small>}
          </header>
          {staffPending || (staffData?.state === "warming" && !staffData.items.length) ? (
            <div className="cast-skeleton">{Array.from({ length: 4 }).map((_, index) => <i key={index} />)}</div>
          ) : staffError && !staffData ? (
            <div className="cast-empty"><span>{t("watch.details.staffUnavailable")}</span><button type="button" onClick={() => staffRefetch()}>{t("watch.common.retry")}</button></div>
          ) : (staffData?.items.length || 0) === 0 ? (
            <div className="cast-empty">{t("watch.details.staffEmpty")}</div>
          ) : (
            <div className="cast-list">
              {staffData?.items.map((person: ProductionStaff) => (
                <button key={person.id} type="button" className="cast-card" data-middle-href={`/people/${person.id}`} onClick={() => onSelectPerson(person.id)}>
                  <img src={imageVariant(person.avatar, 192) || "/static/app-icon-192.png"} alt="" loading="eager" onError={(event) => { event.currentTarget.src = "/static/app-icon-192.png"; }} />
                  <strong>{person.name}</strong>
                  <span>{person.credits.slice(0, 2).map((credit) => `${credit.relation}${credit.episodes ? `【${credit.episodes}】` : ""}`).join(" · ")}</span>
                </button>
              ))}
            </div>
          )}
        </section>
      )}
      {!softFullscreen && (
        <section className="watch-cast glass-surface" aria-label={t("watch.details.castAria")} data-page-region="cast" data-load-state={castData && castData.state !== "warming" ? "ready" : "loading"}>
          <header>
            <div><span className="eyebrow">Voice Cast</span><h2>{t("watch.details.castTitle")}</h2></div>
            {castData?.cache && <small>{castData.cache.hit ? t("watch.details.cacheHit") : t("watch.details.cacheBackfilled")}</small>}
          </header>
          {castPending || (castData?.state === "warming" && !castData.items.length) ? (
            <div className="cast-skeleton">{Array.from({ length: 4 }).map((_, index) => <i key={index} />)}</div>
          ) : castError && !castData ? (
            <div className="cast-empty"><span>{t("watch.details.castUnavailable")}</span><button type="button" onClick={() => castRefetch()}>{t("watch.common.retry")}</button></div>
          ) : (castData?.items.length || 0) === 0 ? (
            <div className="cast-empty">{t("watch.details.castEmpty")}</div>
          ) : (
            <div className="cast-list">
              {castData?.items.map((actor: VoiceActor) => (
                <VoiceCastCard key={actor.id} actor={actor} onOpen={() => onSelectPerson(actor.id)} />
              ))}
            </div>
          )}
        </section>
      )}
    </aside>

  );
});
