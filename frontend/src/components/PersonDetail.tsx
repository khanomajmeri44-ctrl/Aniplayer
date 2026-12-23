import { useQuery } from "@tanstack/react-query";
import { ExternalLink, Play, Sparkles } from "lucide-react";
import { useNavigate } from "react-router-dom";
import { endpoints } from "../lib/api";
import { libraryHref } from "../lib/libraryNavigation";
import { safeAgentLink } from "../lib/agentChat";
import type { VoiceActorWork } from "../types";
import { EmptyState, GlassButton, Skeleton } from "./Ui";
import { useT } from "../i18n";

export function personWorkDestination(work: VoiceActorWork): string {
  if (work.local_bangumi_id) return libraryHref(work.local_bangumi_id, "installment");
  const query = new URLSearchParams({ q: work.title, subject: String(work.subject_id) });
  return `/discover?${query.toString()}`;
}

export default function PersonDetail({ personId, onNavigate }: { personId: number; onNavigate?: () => void }) {
  const navigate = useNavigate();
  const t = useT();
  const query = useQuery({
    queryKey: ["voice-actor-works", personId],
    queryFn: () => endpoints.voiceActorWorks(personId),
    enabled: personId > 0,
    staleTime: 24 * 60 * 60_000,
    gcTime: 7 * 24 * 60 * 60_000,
  });
  if (!personId) return <EmptyState title={t("detail.person.invalidTitle")} body={t("detail.person.invalidBody")} />;
  if (query.isLoading) return <div className="person-detail-loading"><Skeleton lines={8} /></div>;
  if (query.error || !query.data) {
    return <EmptyState title={t("detail.person.loadFailedTitle")} body={query.error instanceof Error ? query.error.message : t("detail.person.cachePreparing")} action={<GlassButton onClick={() => query.refetch()}>{t("detail.person.retry")}</GlassButton>} />;
  }
  const { person, items } = query.data;
  const openWork = (work: VoiceActorWork) => {
    onNavigate?.();
    navigate(personWorkDestination(work));
  };
  return <div className="person-detail-content">
    <header className="person-hero glass-surface">
      <img src={person.avatar || "/static/app-icon-192.png"} alt="" onError={(event) => { event.currentTarget.src = "/static/app-icon-192.png"; }} />
      <div>
        <span className="eyebrow"><Sparkles size={15} /> {person.kind === "staff" ? t("detail.person.creativeStaff") : t("detail.person.voiceArtist")}</span>
        <h1>{person.name}</h1>
        {person.name_cn && person.name_cn !== person.name && <p>{person.name_cn}</p>}
        {!person.name_cn && person.name_original && person.name_original !== person.name && <p>{person.name_original}</p>}
        {person.summary && <small>{person.summary}</small>}
        {person.bangumi_url && safeAgentLink(person.bangumi_url) && <a href={safeAgentLink(person.bangumi_url)} target="_blank" rel="noreferrer"><ExternalLink />{t("detail.person.bangumiPage")}</a>}
      </div>
    </header>
    <div className="person-section-title"><div><h2>{t("detail.person.worksTitle")}</h2><p>{t("detail.person.worksIntro")}</p></div><span>{t("detail.person.worksCount", { count: items.length })}</span></div>
    {items.length === 0 ? <EmptyState title={t("detail.person.noWorksTitle")} body={t("detail.person.noWorksBody")} /> : <div className="person-work-grid">
      {items.map((work) => <button key={work.subject_id} type="button" className="person-work-card" data-middle-href={personWorkDestination(work)} onClick={() => openWork(work)}>
        <img src={work.cover || "/static/monitor-hero.png"} alt="" loading="lazy" onError={(event) => { event.currentTarget.src = "/static/monitor-hero.png"; }} />
        <span><strong>{work.title}</strong>{work.name_original && work.name_original !== work.title && <small>{work.name_original}</small>}{!!work.roles?.length && <small className="person-work-roles">{work.roles.slice(0, 2).map((role) => t("detail.person.roleIn", { name: role.name })).join(" · ")}</small>}{!work.roles?.length && work.staff && <small className="person-work-roles">{t("detail.person.staffIn", { staff: work.staff })}{work.participation ? ` · ${work.participation}` : ""}</small>}<em>{work.local_bangumi_id ? <><Play />{t("detail.person.openLocal")}</> : <><Sparkles />{t("detail.person.chooseFansub")}</>}</em></span>
      </button>)}
    </div>}
  </div>;
}
