import { useEffect, useMemo, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Check, ChevronRight, ExternalLink, Plus, Rss, Search, Sparkles, Waypoints, X } from "lucide-react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { endpoints } from "../lib/api";
import { clientActionKey } from "../lib/actionKey";
import { discoveryQueryKey, discoveryQueryOptions } from "../lib/discoverQuery";
import { safeAgentLink } from "../lib/agentChat";
import type { MikanCard, MikanDetail, MikanGroup, Preferences } from "../types";
import { EmptyState, GlassButton, Skeleton } from "../components/Ui";
import ManualRssDialog from "../components/ManualRssDialog";
import { useDiscoverPreferences } from "./discover/useDiscoverPreferences";
import { tNow, useT, type MessageKey, type TranslateFn } from "../i18n";

const days: ReadonlyArray<readonly [string, MessageKey]> = [
  ["Sun", "discover.day.Sun"], ["Sat", "discover.day.Sat"], ["Fri", "discover.day.Fri"],
  ["Thu", "discover.day.Thu"], ["Wed", "discover.day.Wed"], ["Tue", "discover.day.Tue"],
  ["Mon", "discover.day.Mon"], ["Mov", "discover.day.Mov"], ["OVA", "discover.day.OVA"],
];
const defaultRequirements = "1080p 及以上；有简体中文字幕，繁体中文字幕可接受；避免生肉、低清 720p/480p、合集或总集篇资源。";

/** 封面地址。size 传入时走 `/api/v1/media/image` 的 WebP 变体（192/384/768，
 * 与后端 SIZES 对齐）：mikan-cover 缓存存的是原尺寸图（单张可达数 MB），
 * 列表卡与详情预览的显示位只有一两百像素，直接原图会显著拖慢加载。 */
export function imageOf(item: MikanCard, size?: 192 | 384 | 768): string {
  const cached = item.cover || item.image_local || item.image || "";
  // cover_remote 是可回源的原始地址：改走带缩放变体的认证图片路由，
  // 避免命中静态原图；已是变体路由的 cover（代理模式）只补 size 参数。
  const route = item.cover_remote ? `/api/v1/media/image?purpose=mikan&url=${encodeURIComponent(item.cover_remote)}` : "";
  const base = cached.startsWith("/api/v1/media/image?") ? cached : route || cached;
  if (!base) return "/static/monitor-hero.png";
  return size && base.startsWith("/api/v1/media/image?") ? `${base}&size=${size}` : base;
}

export function ratingOf(item: MikanCard): { score?: number; total?: number } {
  return {
    score: item.bangumi?.score ?? item.bangumi?.rating_score,
    total: item.bangumi?.total ?? item.bangumi?.rating_total,
  };
}

export function ratingPending(item: MikanCard): boolean {
  if (item.rating_state) return item.rating_state === "pending";
  return !item.bangumi || (Boolean(item.bangumi.id) && ratingOf(item).score == null);
}

export { clientActionKey } from "../lib/actionKey";

/** 深链（?q= / ?subject= / ?mikan=）在列表里定位目标卡片。
 * mikan= 是 Agent 卡片「选择字幕组」的入口；列表未命中时不兜底 items[0]，
 * 否则日历页会随机选中第一个作品误导用户。首结果兜底只属于搜索深链。 */
export function matchRouteCard(
  items: MikanCard[],
  routeSubject: number,
  routeMikan: number,
  routeSearch: string,
  allowFirstResult = true,
): MikanCard | undefined {
  const normalize = (value: string) => value.replace(/[\s!！?？:：·・~～\-—_]/g, "").toLowerCase();
  return (routeMikan ? items.find((item) => Number(item.id) === routeMikan) : undefined)
    || (routeSubject ? items.find((item) => Number(item.bangumi?.id || 0) === routeSubject) : undefined)
    || (routeSearch
      ? items.find((item) => normalize(item.title) === normalize(routeSearch))
        || (allowFirstResult ? items[0] : undefined)
      : undefined);
}

/** 已订阅字幕组不可选的原因提示；未标记的组返回空串。
 * already_subscribed = 该字幕组 RSS 已在本机订阅（可能同季或同 RSS 订了别的作品）；
 * subscribed = 本次会话刚订阅成功的标记。 */
export function takenGroupNotice(
  group?: Pick<MikanGroup, "id" | "name" | "already_subscribed" | "subscribed"> | null,
  t: TranslateFn = tNow,
): string {
  if (!group) return "";
  if (group.already_subscribed) return t("discover.groupAlreadySubscribed", { name: group.name });
  if (group.subscribed) return t("discover.groupSubscribed", { name: group.name });
  return "";
}

export default function DiscoverPage({ userId, preferences, preferencesReady = true, onPreferences, canManualRss = false }: { userId: string; preferences: Preferences; preferencesReady?: boolean; onPreferences: (patch: Partial<Preferences>) => void; canManualRss?: boolean }) {
  const t = useT();
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const [routeParams] = useSearchParams();
  const [manualRssOpen, setManualRssOpen] = useState(false);
  const routeSearch = routeParams.get("q")?.trim() || "";
  const routeSubject = Number(routeParams.get("subject") || 0);
  const routeMikan = Number(routeParams.get("mikan") || 0);
  const { day, quick, chooseDay, chooseQuick } = useDiscoverPreferences(preferences, preferencesReady);
  const [searchText, setSearchText] = useState(routeSearch);
  const [searchQuery, setSearchQuery] = useState(routeSearch);
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [requirements, setRequirements] = useState(defaultRequirements);
  const [groupId, setGroupId] = useState<number | null>(null);
  const [groupNotice, setGroupNotice] = useState("");
  const [filters, setFilters] = useState<string[]>(["720p", "繁体", "\\d+-\\d+"]);
  const filtersInitIdRef = useRef<number | null>(null);
  const [filterInput, setFilterInput] = useState("");
  const listing = useQuery({
    ...discoveryQueryOptions(userId, searchQuery ? "search" : "calendar", searchQuery || day),
    refetchInterval: (query) => {
      const data = query.state.data as { items?: MikanCard[] } | undefined;
      return data?.items?.some(ratingPending) ? 8_000 : false;
    },
  });
  const detail = useQuery({
    queryKey: ["mikan-detail", userId, selectedId],
    queryFn: async () => {
      const payload = await endpoints.mikanDetail(selectedId!);
      return (payload.item || payload.detail || payload) as MikanDetail;
    },
    enabled: !!selectedId,
    staleTime: 5 * 60_000,
    gcTime: 60 * 60_000,
  });
  const current = detail.data;
  useEffect(() => {
    if (!current || !selectedId || filtersInitIdRef.current === selectedId) return;
    filtersInitIdRef.current = selectedId;
    const defaults = (current as MikanDetail & { default_filters?: string[] }).default_filters;
    if (Array.isArray(defaults)) setFilters(defaults);
  }, [current, selectedId]);
  useEffect(() => {
    if (!current || !selectedId) return;
    const rating = ratingOf(current);
    queryClient.setQueryData<{ ok: boolean; items: MikanCard[] }>(
      discoveryQueryKey(userId, searchQuery ? "search" : "calendar", searchQuery || day),
      (existing) => {
        if (!existing?.items) return existing;
        return {
          ...existing,
          items: existing.items.map((item) => Number(item.id) === Number(selectedId)
            ? {
              ...item,
              bangumi: current.bangumi || item.bangumi,
              rating_state: rating.score == null ? "unavailable" : "ready",
            }
            : item),
        };
      },
    );
  }, [current, day, queryClient, searchQuery, selectedId, userId]);
  const groups = useMemo<MikanGroup[]>(() => current?.groups || [], [current?.groups]);
  const alreadySubscribed = Boolean(current?.already_subscribed);
  const selectedGroup = groups.find((group: any) => Number(group.id) === Number(groupId));
  const selectedGroupTaken = Boolean(takenGroupNotice(selectedGroup));
  useEffect(() => {
    setGroupNotice("");
    if (!groups.length) { setGroupId(null); return; }
    const available = groups.find((group: any) => !group.already_subscribed && !group.subscribed) || groups[0];
    setGroupId(Number(available.id));
  }, [groups]);
  const subscribe = useMutation({
    mutationFn: () => endpoints.subscribe({
      mikan_bangumi_id: selectedId,
      subgroup_id: quick ? null : groupId,
      filters,
      quick_auto: quick,
      requirements,
      dry_run: false,
      display_title: current?.title || "",
      client_action_key: clientActionKey(),
    }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["jobs"] });
      queryClient.invalidateQueries({ queryKey: ["catalog"] });
      if (selectedId) queryClient.invalidateQueries({ queryKey: ["mikan-detail", userId, selectedId] });
    },
  });
  const { reset: resetSubscribe } = subscribe;
  useEffect(() => {
    resetSubscribe();
  }, [selectedId, resetSubscribe]);
  const items = useMemo(() => listing.data?.items || [], [listing.data?.items]);
  useEffect(() => {
    // 页面已挂载时从人物页等入口再次深链：本地搜索状态必须跟着 URL 走，
    // 否则列表还是旧数据，按 items[0] 兜底会选错作品。
    setSearchText(routeSearch);
    setSearchQuery(routeSearch);
  }, [routeSearch]);
  // 「首结果兜底」只在列表确实是当前深链搜索的已就绪响应时生效，
  // 避免请求在途时对旧日历数据误选 items[0]。
  const routeListingReady = searchQuery === routeSearch && !listing.isFetching;
  useEffect(() => {
    if ((!routeSubject && !routeMikan) || selectedId || !items.length) return;
    const exact = matchRouteCard(items, routeSubject, routeMikan, routeSearch, routeListingReady);
    if (exact) setSelectedId(exact.id);
  }, [items, routeListingReady, routeMikan, routeSearch, routeSubject, selectedId]);
  const selectedCard = items.find((item) => Number(item.id) === Number(selectedId));
  const prefetchDetail = (id: number) => queryClient.prefetchQuery({
    queryKey: ["mikan-detail", userId, id],
    queryFn: async () => {
      const payload = await endpoints.mikanDetail(id);
      return (payload.item || payload.detail || payload) as MikanDetail;
    },
    staleTime: 5 * 60_000,
  });
  const addDiscoverFilter = () => {
    const value = filterInput.trim();
    if (value && !filters.includes(value)) setFilters([...filters, value]);
    setFilterInput("");
  };
  return (
    <section className="page discover-page">
      <header className="page-heading"><div><span className="eyebrow"><Sparkles size={15} /> Mikan Discovery</span><h1>{t("discover.title")}</h1><p>{t("discover.subtitlePrefix")} <button type="button" className="linklike" onClick={() => navigate("/agent")}>{t("nav.agent")}</button>{t("discover.subtitleSuffix")}</p></div></header>
      {canManualRss && <button type="button" className="manual-rss-entry glass-band" onClick={() => setManualRssOpen(true)}>
        <span className="manual-rss-entry-icon"><Rss size={20} /></span>
        <span><b>{t("discover.manualRssTitle")}</b><small>{t("discover.manualRssHint")}</small></span>
        <ChevronRight size={18} aria-hidden="true" />
      </button>}
      <div className="discover-layout">
        <div className="discover-browser">
          <div className="day-tabs">{days.map(([value, labelKey]) => <button key={value} className={!searchQuery && day === value ? "active" : ""} onClick={() => { chooseDay(value); setSearchQuery(""); onPreferences({ last_discover_day: value }); }}>{t(labelKey)}</button>)}</div>
          <form className="discover-search" onSubmit={(event) => { event.preventDefault(); setSearchQuery(searchText.trim()); }}><Search size={19} /><input value={searchText} onChange={(event) => setSearchText(event.target.value)} placeholder={t("discover.searchPlaceholder")} /><GlassButton>{t("discover.search")}</GlassButton></form>
          {listing.isLoading && <div className="discover-skeleton">{Array.from({ length: 8 }).map((_, index) => <Skeleton key={index} lines={3} />)}</div>}
          {listing.error && <EmptyState title={t("discover.errorTitle")} body={listing.error instanceof Error ? listing.error.message : String(listing.error)} action={<GlassButton onClick={() => listing.refetch()}>{t("discover.retry")}</GlassButton>} />}
          {!listing.isLoading && !listing.error && items.length === 0 && <EmptyState title={t("discover.emptyTitle")} body={searchQuery ? t("discover.emptySearch") : t("discover.emptyCategory")} />}
          <div className="discover-grid">{items.map((item) => {
            const rating = ratingOf(item);
            return <button className={selectedId === item.id ? "mikan-card active" : "mikan-card"} key={item.id} onPointerEnter={() => prefetchDetail(item.id)} onFocus={() => prefetchDetail(item.id)} onClick={() => setSelectedId(item.id)}><img src={imageOf(item, 192)} alt="" loading="lazy" onError={(event) => { event.currentTarget.src = "/static/monitor-hero.png"; }} /><span><strong>{item.title}</strong><small>{rating.score != null ? t("discover.ratingSummary", { score: rating.score, total: rating.total || 0 }) : ratingPending(item) ? t("discover.ratingPending") : t("discover.ratingNone")}</small></span></button>;
          })}</div>
        </div>
        <aside className={`discover-detail ${selectedId ? "open" : ""}`}>
          {!selectedId && <EmptyState title={t("discover.selectTitle")} body={t("discover.selectBody")} />}
          {selectedId && detail.isLoading && selectedCard && <div className="discover-detail-loading"><div className="discover-title"><img src={imageOf(selectedCard, 384)} alt="" /><div><h2>{selectedCard.title}</h2><p>{ratingOf(selectedCard).score != null ? t("discover.ratingSummary", { score: ratingOf(selectedCard).score!, total: ratingOf(selectedCard).total || 0 }) : t("discover.ratingPending")}</p></div></div><div className="detail-loading-note">{t("discover.loadingGroups")}</div><Skeleton lines={4} /></div>}
          {selectedId && detail.isLoading && !selectedCard && <Skeleton lines={8} />}
          {selectedId && detail.error && <EmptyState title={t("discover.detailErrorTitle")} body={detail.error instanceof Error ? detail.error.message : String(detail.error)} action={<GlassButton onClick={() => detail.refetch()}>{t("discover.detailReload")}</GlassButton>} />}
          {current && <>
            <button className="mobile-detail-back" onClick={() => setSelectedId(null)}><ArrowLeft />{t("discover.backToList")}</button>
            <div className="discover-title"><img src={imageOf(current, 384)} alt="" decoding="async" onError={(event) => { event.currentTarget.src = "/static/monitor-hero.png"; }} /><div><h2>{current.title}</h2><p>{ratingOf(current).score != null ? t("discover.ratingSummary", { score: ratingOf(current).score!, total: ratingOf(current).total || 0 }) : t("discover.ratingNone")}</p>{current.bangumi?.url && safeAgentLink(current.bangumi.url) && <a href={safeAgentLink(current.bangumi.url)} target="_blank" rel="noreferrer"><ExternalLink size={15} />{t("discover.openBangumi")}</a>}</div></div>
            <label className="quick-follow"><input type="checkbox" checked={quick} onChange={(event) => { chooseQuick(event.target.checked); onPreferences({ follow_quick_auto: event.target.checked }); }} /><span><b><Sparkles size={16} />{t("discover.quickFollowTitle")}</b><small>{t("discover.quickFollowHint")}</small></span></label>
            {quick ? <label className="field-block"><span>{t("discover.requirements")}</span><textarea rows={4} value={requirements} onChange={(event) => setRequirements(event.target.value)} /></label> : <>
              <div className="field-block"><span>{t("discover.groups")}</span><div className="group-list">{groups.map((group: any) => {
                const taken = Boolean(group.already_subscribed || group.subscribed);
                return <button key={group.id} type="button" aria-disabled={taken} title={taken ? takenGroupNotice(group, t) : undefined} className={`${Number(groupId) === Number(group.id) ? "active" : ""}${taken ? " subscribed" : ""}`} onClick={() => {
                  const notice = takenGroupNotice(group, t);
                  if (notice) { setGroupNotice(notice); return; }
                  setGroupNotice("");
                  setGroupId(Number(group.id));
                }}><span><b>{group.name}</b><small>{group.updated_text || group.latest || ""}</small></span>{Number(groupId) === Number(group.id) && <Check size={17} />}</button>;
              })}</div></div>
              <div className="field-block"><span>{t("discover.filters")}</span><div className="filter-tags">{filters.map((filter) => <button key={filter} onClick={() => setFilters(filters.filter((value) => value !== filter))}>{filter}<X size={13} /></button>)}</div><div className="filter-input"><input value={filterInput} onChange={(event) => setFilterInput(event.target.value)} onKeyDown={(event) => { if (event.key === "Enter") { event.preventDefault(); addDiscoverFilter(); } }} placeholder={t("discover.addFilterPlaceholder")} /><GlassButton type="button" onClick={addDiscoverFilter}><Plus size={16} />{t("discover.add")}</GlassButton></div></div>
            </>}
            {alreadySubscribed && <div className="success-note">{t("discover.alreadySubscribedNote")}</div>}
            {!quick && (groupNotice || takenGroupNotice(selectedGroup, t)) && <div className="form-error" role="status">{groupNotice || takenGroupNotice(selectedGroup, t)}</div>}
            {subscribe.error && <div className="form-error">{subscribe.error instanceof Error ? subscribe.error.message : String(subscribe.error)}</div>}
            {subscribe.isSuccess && <div className="success-note">{t("discover.submittedNote")}</div>}
            <GlassButton className="primary sticky-submit" disabled={alreadySubscribed || subscribe.isPending || (!quick && (!groupId || selectedGroupTaken))} onClick={() => subscribe.mutate()}>{alreadySubscribed ? t("discover.subscribed") : subscribe.isPending ? t("discover.submitting") : t("discover.follow")}</GlassButton>
          </>}
        </aside>
      </div>
      <button type="button" className="va-graph-entry glass-band" onClick={() => navigate("/va-graph")}>
        <span className="va-graph-entry-icon"><Waypoints size={20} /></span>
        <span><b>{t("vaGraph.entryTitle")}</b><small>{t("vaGraph.entryHint")}</small></span>
        <svg className="va-graph-entry-deco" viewBox="0 0 86 44" aria-hidden="true">
          <line x1="14" y1="14" x2="46" y2="30" />
          <line x1="46" y1="30" x2="72" y2="12" />
          <circle className="pulse" cx="14" cy="14" r="4" />
          <circle className="pulse d2" cx="46" cy="30" r="5.5" />
          <circle className="pulse d3" cx="72" cy="12" r="3.5" />
        </svg>
        <ChevronRight size={18} aria-hidden="true" />
      </button>
      {manualRssOpen && <ManualRssDialog saved={preferences.manual_rss} onClose={() => setManualRssOpen(false)} />}
    </section>
  );
}
