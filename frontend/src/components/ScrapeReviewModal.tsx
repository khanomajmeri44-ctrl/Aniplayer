import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Search, Sparkles } from "lucide-react";
import { Link } from "react-router-dom";
import { endpoints } from "../lib/api";
import { GlassButton, Modal, Skeleton } from "./Ui";
import { useT } from "../i18n";

export default function ScrapeReviewModal({ itemId, onClose }: { itemId: number; onClose: () => void }) {
  const queryClient = useQueryClient();
  const t = useT();
  const reviews = useQuery({ queryKey: ["scrape-reviews"], queryFn: endpoints.scrapeReviews });
  const group = reviews.data?.items.find((row) => row.item.id === itemId);
  const frameNote = (() => {
    const metadata = group?.item.metadata;
    if (!metadata || typeof metadata !== "object") return "";
    const note = (metadata as Record<string, Record<string, unknown>>).frame_identify;
    return typeof note?.note === "string" ? note.note : "";
  })();
  const [provider, setProvider] = useState<"bangumi" | "tmdb">("bangumi");
  const [providerId, setProviderId] = useState("");
  const providerState = reviews.data?.providers?.[provider];
  const providerEnabled = providerState?.enabled !== false;
  useEffect(() => {
    if (provider === "tmdb" && reviews.data?.providers?.tmdb?.enabled === false) {
      setProvider("bangumi");
      setProviderId("");
    }
  }, [provider, reviews.data?.providers?.tmdb?.enabled]);
  const resolve = useMutation({
    mutationFn: (payload: Record<string, unknown>) => endpoints.resolveScrapeReview(itemId, payload),
    onSuccess: async () => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["scrape-reviews"] }),
        queryClient.invalidateQueries({ queryKey: ["jobs"] }),
        queryClient.invalidateQueries({ queryKey: ["catalog"] }),
      ]);
      onClose();
    },
  });
  return <Modal title={t("detail.scrape.title")} className="scrape-review-modal" onClose={onClose} closeDisabled={resolve.isPending} wide>
    <div className="scrape-review">
      {reviews.isLoading && <Skeleton lines={6} />}
      {reviews.error && <div className="form-error">{reviews.error instanceof Error ? reviews.error.message : String(reviews.error)}</div>}
      {group && <>
        <header><span><Sparkles /></span><div><h3>{group.display_title || group.item.title || group.item.folder_name}</h3>{group.media_path && <p className="scrape-review-path">{group.media_path}</p>}<p>{t("detail.scrape.lowConfidenceNote")}</p>{frameNote && <p className="provider-configuration-note">{frameNote}</p>}</div></header>
        <div className="scrape-candidates">{group.candidates.map((candidate) => <article key={candidate.id}>
          <div><b>{candidate.title}</b><span>{candidate.provider.toUpperCase()} #{candidate.provider_id}{candidate.year ? ` · ${candidate.year}` : ""}</span>{candidate.llm_explanation && <small><Sparkles />{candidate.llm_explanation}</small>}</div>
          <em>{Math.round(candidate.score * 100)}%</em>
          <GlassButton className="primary" disabled={resolve.isPending} onClick={() => resolve.mutate({ action: "accept", candidate_id: candidate.id })}><Check />{t("detail.scrape.accept")}</GlassButton>
        </article>)}</div>
        <section className="provider-id-resolve"><h3>{t("detail.scrape.byIdTitle")}</h3><div><select value={provider} onChange={(event) => setProvider(event.target.value as "bangumi" | "tmdb")}><option value="bangumi">Bangumi</option><option value="tmdb" disabled={reviews.data?.providers?.tmdb?.enabled === false}>TMDB{reviews.data?.providers?.tmdb?.enabled === false ? t("detail.scrape.notConfiguredSuffix") : ""}</option></select><input value={providerId} onChange={(event) => setProviderId(event.target.value.replace(/\D+/g, ""))} placeholder={t("detail.scrape.idPlaceholder")} disabled={!providerEnabled} /><GlassButton disabled={!providerId || !providerEnabled || resolve.isPending} onClick={() => resolve.mutate({ action: "accept", provider, provider_id: providerId })}><Search />{t("detail.scrape.resolveById")}</GlassButton></div>{reviews.data?.providers?.tmdb?.enabled === false && <div className="provider-configuration-note"><span>{reviews.data.providers.tmdb.reason || t("detail.scrape.tmdbNotConfigured")}</span><Link to="/account?tab=metadata" onClick={onClose}>{t("detail.scrape.goToSettings")}</Link></div>}</section>
        {resolve.error && <div className="form-error">{resolve.error instanceof Error ? resolve.error.message : String(resolve.error)}</div>}
        <footer className="sheet-actions"><GlassButton disabled={resolve.isPending} onClick={() => resolve.mutate({ action: "ignore" })}>{t("detail.scrape.ignore")}</GlassButton><GlassButton disabled={resolve.isPending} onClick={() => resolve.mutate({ action: "rescrape" })}>{t("detail.scrape.rescrape")}</GlassButton></footer>
      </>}
      {!reviews.isLoading && !group && <p>{t("detail.scrape.alreadyHandled")}</p>}
    </div>
  </Modal>;
}
