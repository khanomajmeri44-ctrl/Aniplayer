import { roomJoinHref } from "../lib/watchRoomMedia";
import { progressRows } from "../lib/watchProgress";
import { episodeDisplayNumber } from "../lib/episodeNumber";
import { watchPlaybackHref } from "../lib/watchPlaybackHref";
import { coverOf, nextImageFallback } from "../lib/coverImage";
import { useEffect, useMemo, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, ChevronRight, Download, Heart, History, Play, RefreshCw, Search, UsersRound, Waves, X } from "lucide-react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { endpoints } from "../lib/api";
import { useCatalogQuery, useWatchProgressQuery } from "../lib/catalogQuery";
import { applySearchParam } from "../lib/searchParams";
import { catalogBadge, followedByCurrentUser, officialCompleted, pendingMovie } from "../lib/catalog";
import { groupName } from "../lib/catalogText";
import { useT } from "../i18n";
import { loadPinyinConverter, type PinyinConvert } from "../lib/titleSearch";
import { buildSeriesIndex, selectSeriesCards, type LibraryCard } from "../lib/librarySeries";
import { libraryHref } from "../lib/libraryNavigation";
import type { BangumiItem, Preferences, WatchProgress } from "../types";
import { EmptyState, GlassButton, ProgressBar } from "../components/Ui";

export { collapseSeries } from "../lib/librarySeries";

export interface ResumeEntry {
  progress: WatchProgress;
  item: BangumiItem;
  cover: string;
  /** 新集更新条目: progress 是指向首个未看新集的合成指针(位置 0)。 */
  isNewEpisode?: boolean;
}

/** 内容更新时间: 目录富化注入的本地最新一集文件 mtime; 缺省视为未知。 */
function latestEpisodeAt(item: BangumiItem): number {
  const value = Number(item.latest_episode_at || 0);
  return Number.isFinite(value) ? value : 0;
}

/** 最新一集的播出日期(airdate/official_airdate 取更全者); 无日期返回 null。 */
function latestAirdate(item: BangumiItem): Date | null {
  let latest: Date | null = null;
  for (const row of [...(item.episode_statuses || []), ...(item.special_episode_statuses || [])]) {
    const raw = String(row.official_airdate || "").trim();
    if (!raw) continue;
    const parsed = new Date(raw);
    if (Number.isNaN(parsed.getTime())) continue;
    if (latest === null || parsed > latest) latest = parsed;
  }
  return latest;
}

/** 新集徽章口径: 番剧未完结, 或完结后一周内; 已完结且超出一周的番剧
 * 不再因"看完旧集后目录里还有更高集号"而亮新集(如十年前的完结番)。
 * 完结时间取最后一集播出日; 缺播出日时退化用本地最新文件落地时间;
 * 两者都未知则视为不可标(保守, 宁缺勿滥)。 */
const NEW_EPISODE_TAIL_MS = 7 * 24 * 60 * 60 * 1000;

function newEpisodeEligible(item: BangumiItem, now: number = Date.now()): boolean {
  if (!item.official_completed) {
    // 元数据富化失败时后端把 official_completed 落成显式 false; 此时用
    // expected/aired 计数兜底复核(与 officialCompleted 的兜底同源), 元数据
    // 缺失的老完结番不再因本地还有未看集而长期亮「新集」徽章
    // (2026-12-03 审查 F-4); 计数也无法判定时维持放送中口径。
    const expected = Number(item.bangumi_tv?.expected_count || item.summary?.expected_count || 0);
    const airedCount = Number(item.bangumi_tv?.aired_count || 0);
    if (!(expected > 0 && airedCount >= expected)) return true;
  }
  const airedDate = latestAirdate(item);
  if (airedDate) return now - airedDate.getTime() <= NEW_EPISODE_TAIL_MS;
  const landed = latestEpisodeAt(item);
  if (landed > 0) return now - landed * 1000 <= NEW_EPISODE_TAIL_MS;
  return false;
}

/** 可播放集号(落地完成=complete), 升序去重。 */
function playableEpisodes(item: BangumiItem): number[] {
  const rows = (item.episode_statuses || []).filter(row => row.episode_kind !== "sp");
  const numbers = new Set<number>();
  for (const row of rows) {
    const number = Number(row.episode);
    if (!Number.isFinite(number)) continue;
    if (row.status === "complete") numbers.add(number);
  }
  return Array.from(numbers).sort((left, right) => left - right);
}

export function buildResumeEntries(
  progressItems: Record<string, WatchProgress>,
  catalogItems: BangumiItem[],
  limit = 8,
): ResumeEntry[] {
  const byId = new Map(catalogItems.map((item) => [Number(item.id), item]));
  const byBangumi = new Map<number, WatchProgress[]>();
  for (const row of progressRows(progressItems)) {
    const id = Number(row.bangumi_id);
    byBangumi.set(id, [...(byBangumi.get(id) || []), row]);
  }
  const entries: Array<ResumeEntry & { sortAt: number }> = [];
  for (const [bangumiId, rows] of byBangumi) {
    const item = byId.get(bangumiId);
    if (!item) continue;
    const newestWatchAt = Math.max(...rows.map((row) => Number(row.updated_at || 0)));
    // 1) 看了一半的集: 保持原有断点语义, 取最近一集未看完的。
    const resumeRow = [...rows]
      .sort((left, right) => Number(right.updated_at || 0) - Number(left.updated_at || 0))
      .find((row) => Number(row.duration) > 0 && !row.completed && Number(row.position) > 5 && Number(row.position) < Number(row.duration) * 0.96);
    if (resumeRow) {
      entries.push({
        progress: resumeRow,
        item,
        cover: coverOf(item),
        sortAt: Math.max(Number(resumeRow.updated_at || 0), latestEpisodeAt(item)),
      });
      continue;
    }
    // 2) 已有集数全部看完(或只剩几秒的噪声进度): 目录出现了更高集号的
    //    可播放新集时重新进入继续观看, 指向第一个未看的新集; 没有新集
    //    的看完结目不再出现。
    const maxWatched = Math.max(
      ...rows
        .filter((row) => row.episode_kind !== "sp" && (row.completed || Number(row.position) > 5))
        .map((row) => Number(row.episode))
        .filter((number) => Number.isFinite(number))
        .concat(0),
    );
    if (maxWatched <= 0) continue;
    if (!newEpisodeEligible(item)) continue;
    const nextEpisode = playableEpisodes(item).find((number) => number > maxWatched);
    if (nextEpisode === undefined) continue;
    const sortAt = Math.max(newestWatchAt, latestEpisodeAt(item));
    entries.push({
      progress: { bangumi_id: bangumiId, episode: nextEpisode, file: 0, position: 0, duration: 0, updated_at: sortAt },
      item,
      cover: coverOf(item),
      sortAt,
      isNewEpisode: true,
    });
  }
  return entries
    .sort((left, right) => right.sortAt - left.sortAt)
    .slice(0, limit)
    .map(({ sortAt: _sortAt, ...entry }) => {
      void _sortAt; // 排序已消费 sortAt, 此处仅剥离该字段
      return entry;
    });
}

export type LibrarySort = "default" | "title" | "rating" | "updated" | "watched";

function itemLastUpdated(item: BangumiItem): string {
  let latest = "";
  for (const status of item.episode_statuses || []) {
    const airdate = String(status.official_airdate || "");
    if (airdate > latest) latest = airdate;
  }
  return latest;
}

export function sortLibraryItems(items: LibraryCard[], sort: LibrarySort, progress: Record<string, WatchProgress> = {}): LibraryCard[] {
  if (sort === "default") return items;
  const sorted = [...items];
  if (sort === "title") return sorted.sort((left, right) => left.title.localeCompare(right.title, "zh-CN", { numeric: true }));
  if (sort === "rating") return sorted.sort((left, right) => Number(right.bangumi_tv?.subject?.rating?.score || 0) - Number(left.bangumi_tv?.subject?.rating?.score || 0));
  if (sort === "updated") return sorted.sort((left, right) => itemLastUpdated(right).localeCompare(itemLastUpdated(left)));
  // 上次观看: 取该作品全部观看进度中最新一次的时间戳, 未看过或无进度记录的排最后。
  const lastWatch = new Map<number, number>();
  for (const progressEntry of Object.values(progress)) {
    const id = Number(progressEntry.bangumi_id);
    const at = Number(progressEntry.updated_at || 0);
    if (!id || !at) continue;
    lastWatch.set(id, Math.max(lastWatch.get(id) || 0, at));
  }
  return sorted.sort((left, right) => (lastWatch.get(Number(right.id)) || 0) - (lastWatch.get(Number(left.id)) || 0));
}

export default function LibraryPage({ userId, preferences, onPreferences, readOnly = false }: { userId: string; preferences: Preferences; onPreferences: (patch: Partial<Preferences>) => void; readOnly?: boolean }) {
  const navigate = useNavigate();
  // B2 目录码: 卡片上的目录数据文案(角标/季度/来源/进度)经 useT 订阅语言切换。
  const t = useT();
  const queryClient = useQueryClient();
  const [routeParams, setRouteParams] = useSearchParams();
  const routeQuery = routeParams.get("q") || "";
  // 搜索框由本地 state 直接控制：URL 参数更新走 React Router 的 transition，
  // 受控值经它往返会在中文输入法组合期间被打断（候选框关闭、拼音丢失）。
  // 本地值同步回填输入框，URL 只做单向同步，保住分享链接与刷新恢复。
  const [query, setLocalQuery] = useState(routeQuery);
  const searchInput = useRef<HTMLInputElement>(null);
  useEffect(() => {
    // 焦点在搜索框时不回采 URL：组合期间迟到提交的 transition 携带旧值，
    // 回采会把输入框内容弹回。
    if (document.activeElement === searchInput.current) return;
    setLocalQuery(routeQuery);
  }, [routeQuery]);
  const setQuery = (value: string) => {
    setLocalQuery(value);
    setRouteParams((params) => applySearchParam(params, value), { replace: true });
  };
  // 排序随账号偏好持久化（与状态筛选同一通道）：刷新/重开页面不再回落默认顺序。
  // 派生读取 + onPreferences 写回（乐观更新，服务端跨设备生效）。
  const sort: LibrarySort = preferences.library_sort || "default";
  const resetFilters = () => {
    setQuery("");
    onPreferences({ status_filter: "all", mine_only: false });
  };
  const catalog = useCatalogQuery(userId);
  const watchProgress = useWatchProgressQuery(userId);
  const rooms = useQuery({
    queryKey: ["watch-rooms"],
    queryFn: endpoints.watchRooms,
    enabled: !readOnly,
    staleTime: 1_500,
    refetchInterval: 3_000,
    refetchIntervalInBackground: false,
  });
  const watchRooms = rooms.data?.rooms || [];
  const resumeEntries = useMemo(
    () => buildResumeEntries(watchProgress.data?.items || {}, catalog.data?.items || []),
    [watchProgress.data?.items, catalog.data?.items],
  );
  const followMutation = useMutation({
    mutationFn: ({ id, follow }: { id: number; follow: boolean }) => endpoints.follow(id, follow),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["catalog"] }),
  });
  const status = preferences.status_filter || "all";
  // Pinyin matching needs a ~dictionary-sized chunk; fetch it only after the
  // user actually types, and keep alias/romaji matching working meanwhile.
  const [pinyinConvert, setPinyinConvert] = useState<PinyinConvert | null>(null);
  useEffect(() => {
    if (!query.trim() || pinyinConvert) return;
    let alive = true;
    void loadPinyinConverter().then((convert) => {
      // 必须包成 updater 函数：setState(函数值) 会被 React 当作 updater
      // 调用，convert(null) 的返回值（数组）会被存成状态，后续
      // pinyinKeysFor 里调用数组导致整页白屏。
      if (alive) setPinyinConvert(() => convert);
    });
    return () => { alive = false; };
  }, [query, pinyinConvert]);
  const index = useMemo(() => buildSeriesIndex(catalog.data?.items || [], pinyinConvert), [catalog.data?.items, pinyinConvert]);
  const cards = useMemo(() => selectSeriesCards(index, query), [index, query]);
  const items = useMemo(() => sortLibraryItems(cards.filter(({ item, matches }) => {
    if (!matches) return false;
    if (preferences.mine_only && !followedByCurrentUser(item)) return false;
    if (status === "completed" && !officialCompleted(item)) return false;
    if (status === "ongoing" && (pendingMovie(item) || officialCompleted(item))) return false;
    return true;
  }).map(card => card.item), sort, watchProgress.data?.items || {}), [cards, preferences.mine_only, status, sort, watchProgress.data?.items]);
  return (
    <section className="page library-page">
      <header className="page-heading library-art-heading">
        <img className="library-heading-art" src="/static/liquid-glass-library-art.png" alt="" width={1536} height={1024} decoding="async" onError={(event) => { event.currentTarget.hidden = true; }} />
        <div><span className="eyebrow"><Waves size={15} /> Sync Library</span><h1>{readOnly ? t("library.titleGuest") : t("library.title")}</h1><p>{readOnly ? t("library.subtitleGuest") : t("library.subtitle")}</p></div>
        <GlassButton onClick={() => catalog.refetch()} disabled={catalog.isFetching}><RefreshCw className={catalog.isFetching ? "spin" : ""} size={18} />{t("library.refresh")}</GlassButton>
      </header>
      <div className="library-tools glass-band">
        <div className="segmented" role="group" aria-label={t("library.filterAria")}>
          {(["all", "ongoing", "completed"] as const).map((value) => <button key={value} aria-pressed={status === value} className={status === value ? "active" : ""} onClick={() => onPreferences({ status_filter: value })}>{value === "all" ? t("library.filterAll") : value === "ongoing" ? t("library.filterOngoing") : t("library.filterCompleted")}</button>)}
        </div>
        {!readOnly && <label className="mine-toggle"><input type="checkbox" checked={!!preferences.mine_only} onChange={(event) => onPreferences({ mine_only: event.target.checked })} /><Heart size={17} />{t("library.mineOnly")}</label>}
        <label className="search-box"><Search size={18} /><input ref={searchInput} value={query} onChange={(event) => setQuery(event.target.value)} placeholder={t("library.searchPlaceholder")} aria-label={t("library.searchAria")} />{query && <button type="button" aria-label={t("library.clearSearch")} onClick={() => setQuery("")}><X size={16} /></button>}</label>
      </div>
      {resumeEntries.length > 0 && <section className="resume-shelf glass-band" aria-label={t("library.resumeTitle")}>
        <header><span><History size={17} /><b>{t("library.resumeTitle")}</b></span><small>{t("library.resumeHint")}</small></header>
        <div className="resume-row">
          {resumeEntries.map(({ progress, item, cover, isNewEpisode }) => {
            const ratio = Math.max(0, Math.min(1, Number(progress.position) / Number(progress.duration || 1)));
            const watchHref = watchPlaybackHref(progress.bangumi_id, progress.episode, progress.file, progress.episode_kind);
            const statuses = progress.episode_kind === "sp" ? item.special_episode_statuses : item.episode_statuses;
            const display = episodeDisplayNumber(statuses?.find(row => row.episode === progress.episode), progress.episode);
            const ep = progress.episode_kind === "sp" ? `SP${display}` : display;
            return (
              <button key={watchHref} type="button" className={`resume-card ${isNewEpisode ? "resume-new" : ""}`} data-middle-href={watchHref} onClick={() => navigate(watchHref)}>
                <span className="resume-cover">
                  <img src={cover} alt="" loading="lazy" onError={(event) => { const next = nextImageFallback(event.currentTarget.src, coverOf(item), "/static/monitor-hero.png"); if (next) event.currentTarget.src = next; }} />
                  <i><Play size={16} /></i>
                  <em style={{ width: `${ratio * 100}%` }} />
                  {isNewEpisode && <b className="resume-new-badge">{t("library.resumeNewBadge")}</b>}
                </span>
                <span className="resume-title"><b>{item.title}</b><small>{isNewEpisode ? t("library.resumeNewEp", { ep }) : t("library.resumeProgress", { ep, percent: Math.round(ratio * 100) })}</small></span>
              </button>
            );
          })}
        </div>
      </section>}
      {watchRooms.length > 0 && <section className="watch-room-lobby glass-band" aria-label={t("library.watchTogetherAria")}>
        <header>
          <span><UsersRound /><b>{t("library.watchTogetherTitle")}</b></span>
          <small>{t("library.watchTogetherCount", { count: watchRooms.length })}</small>
        </header>
        <div className="watch-room-list">
          {watchRooms.map((room) => (
            <button
              key={room.id}
              type="button"
              disabled={!room.host_connected}
              data-middle-href={room.host_connected ? roomJoinHref(room) : undefined}
              onClick={() => navigate(roomJoinHref(room))}
            >
              <i><Play /></i>
              <span><b>{room.name}</b><small>{room.title || (room.episode_kind === "sp" ? t("watch.common.spLabel", { ep: room.episode }) : t("library.watchTogetherEpFallback", { ep: room.episode }))} · {room.host_username} · {t("library.watchTogetherMembers", { count: room.members })}</small></span>
              <em>{room.host_connected ? t("library.watchTogetherJoin") : t("library.watchTogetherWaiting")}</em>
            </button>
          ))}
        </div>
      </section>}
      <div className="library-results-bar">
        <div aria-live="polite"><strong>{query ? t("library.resultsSearch") : t("library.resultsAll")}</strong><span>{catalog.isPending ? t("library.loading") : t("library.countSummary", { shown: items.length, total: cards.length })}</span></div>
        <label className="library-sort">{t("library.sortLabel")}<select aria-label={t("library.sortAria")} value={sort} onChange={(event) => onPreferences({ library_sort: event.target.value as LibrarySort })}><option value="default">{t("library.sortDefault")}</option><option value="title">{t("library.sortTitle")}</option><option value="rating">{t("library.sortRating")}</option><option value="updated">{t("library.sortUpdated")}</option><option value="watched">{t("library.sortWatched")}</option></select></label>
        {(query || preferences.mine_only || status !== "all") && <button className="clear-filters" onClick={resetFilters}><X size={14} />{t("library.clearFilters")}</button>}
      </div>
      {followMutation.error && <p className="error-note" role="alert">{followMutation.error.message}</p>}
      {catalog.isPending && <div className="library-skeleton">{Array.from({ length: 8 }).map((_, index) => <div className="anime-card-skeleton" key={index} aria-label={t("library.loadingAria")}><span className="skeleton-shimmer skeleton-cover" /><span className="skeleton-shimmer skeleton-line" style={{ width: "72%" }} /><span className="skeleton-shimmer skeleton-line" style={{ width: "46%" }} /></div>)}</div>}
      {catalog.error && <EmptyState title={t("library.errorTitle")} body={catalog.error instanceof Error ? catalog.error.message : String(catalog.error)} action={<GlassButton onClick={() => catalog.refetch()}>{t("library.reload")}</GlassButton>} />}
      {!catalog.isPending && !catalog.error && items.length === 0 && <EmptyState title={t("library.emptyTitle")} body={readOnly ? t("library.emptyGuest") : t("library.emptyDefault")} action={(query || preferences.mine_only || status !== "all") ? <GlassButton onClick={resetFilters}>{t("library.clearFilters")}</GlassButton> : readOnly ? undefined : <GlassButton onClick={() => navigate("/discover")}>{t("library.goDiscover")}</GlassButton>} />}
      <div className="masonry-library">
        {items.map((item) => {
          const followed = followedByCurrentUser(item);
          const detailHref = libraryHref(item.id, item.exactInstallment ? "installment" : "series");
          const expected = Number(item.summary?.expected_count || item.bangumi_tv?.expected_count || 0);
          const landed = Number(item.summary?.landed_count || 0);
          const ratio = expected ? landed / expected : Number(item.qb?.progress_ratio || 0);
          const badge = catalogBadge(item);
          const cover = coverOf(item);
          const minimal = !!preferences.library_minimal_cards;
          return (
            <article className={`anime-card ${badge.tone}${minimal ? " minimal" : ""}`} key={item.id}>
              <Link to={detailHref} className="anime-cover" aria-label={t("library.viewItem", { title: item.title })}><img src={cover} alt="" loading="lazy" decoding="async" onError={(event) => { const next = nextImageFallback(event.currentTarget.src, coverOf(item), "/static/monitor-hero.png"); if (next) event.currentTarget.src = next; }} />
                {!minimal && <div className="card-badges"><span>{pendingMovie(item) ? t("catalog.installment.movie") : officialCompleted(item) ? t("catalog.finished") : t("catalog.airing")}</span><span className={badge.tone}>{badge.label}</span></div>}
              </Link>
              <div className="anime-card-body">
                <Link className="anime-title-link" to={detailHref} title={item.title}>{item.title}</Link>
                {!minimal && <>
                  <div className="card-meta"><span>{Number(item.series_entry_count || item.series_entries?.length || 1) > 1 ? t("catalog.seriesCount", { count: Number(item.series_entries?.length || item.series_entry_count) }) : groupName(item.group_name, item.group_kind, t)}</span><span>{item.bangumi_tv?.subject?.rating?.score ? `★ ${item.bangumi_tv.subject.rating.score}` : item.scrape_state ? t("catalog.localMedia") : "Bangumi"}</span></div>
                  <ProgressBar value={ratio} label={expected ? t("catalog.progressCountTotal", { landed, expected }) : t("catalog.progressCount", { landed })} />
                  <div className="episode-preview">
                    {(item.episode_statuses || []).slice(-12).map((episode) => <i key={episode.episode} className={episode.status} title={t("catalog.tooltip.episode", { n: episodeDisplayNumber(episode) })}>{episode.status === "complete" ? <Check size={12} /> : episodeDisplayNumber(episode)}</i>)}
                  </div>
                  <div className="card-actions">
                    {!readOnly && <button disabled={followMutation.isPending} aria-pressed={followed} className={followed ? "followed" : ""} onClick={(event) => { event.stopPropagation(); followMutation.mutate({ id: item.id, follow: !followed }); }}><Heart className="follow-heart" fill={followed ? "currentColor" : "none"} size={16} />{followed ? t("library.followed") : t("library.follow")}</button>}
                    <span>{Number(item.qb?.active_count || 0) > 0 && <><Download size={15} />{Math.round(Number(item.qb?.progress_ratio || 0) * 100)}%</>}<Link to={detailHref} className="card-detail-link" aria-label={t("library.detailAria", { title: item.title })}>{t("library.detail")}<ChevronRight size={16} /></Link></span>
                  </div>
                </>}
              </div>
            </article>
          );
        })}
      </div>
    </section>
  );
}
