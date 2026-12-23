import { useEffect, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { Play, RotateCcw, Search, Waypoints, X } from "lucide-react";
import { endpoints } from "../../lib/api";
import { libraryHref } from "../../lib/libraryNavigation";
import { useT } from "../../i18n";
import { EmptyState, GlassButton, Skeleton } from "../../components/Ui";
import { DEFAULT_VISIBLE_COUNT, MIN_VISIBLE_COUNT, buildGraphModel, displayName, searchNodeIds, sharedSubjectsOf, visibleSlice } from "./model";
import VaGraphCanvas from "./VaGraphCanvas";
import VaDetailPanel from "./VaDetailPanel";
import "./va-graph.css";

interface EdgeFocus { a: number; b: number; x: number; y: number }

export default function VaGraphPage() {
  const t = useT();
  const navigate = useNavigate();
  const query = useQuery({
    queryKey: ["voice-graph"],
    queryFn: ({ signal }) => endpoints.voiceGraph(signal),
    staleTime: 2 * 60 * 60_000,
    gcTime: 24 * 60 * 60_000,
  });
  const [visibleCount, setVisibleCount] = useState(DEFAULT_VISIBLE_COUNT);
  const [searchText, setSearchText] = useState("");
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [resetSignal, setResetSignal] = useState(0);
  const [edgeFocus, setEdgeFocus] = useState<EdgeFocus | null>(null);
  const reducedMotion = useMemo(
    () => (typeof window !== "undefined" && typeof window.matchMedia === "function" ? window.matchMedia("(prefers-reduced-motion: reduce)").matches : false),
    [],
  );
  const model = useMemo(() => (query.data ? buildGraphModel(query.data) : null), [query.data]);
  const visible = useMemo(() => (model ? visibleSlice(model, visibleCount) : null), [model, visibleCount]);
  const searchIds = useMemo(() => (model ? searchNodeIds(model, searchText) : []), [model, searchText]);
  useEffect(() => { setEdgeFocus(null); }, [selectedId, visibleCount]);

  const selectNode = (id: number | null) => {
    setSelectedId(id);
    if (id == null) setEdgeFocus(null);
  };
  const edgeSubjects = edgeFocus && visible ? sharedSubjectsOf(visible, edgeFocus.a, edgeFocus.b) : [];
  const sliderMax = Math.max(MIN_VISIBLE_COUNT, visible?.nodes.length ?? MIN_VISIBLE_COUNT);

  return (
    <section className="page va-graph-page">
      <header className="page-heading">
        <div>
          <span className="eyebrow"><Waypoints size={15} /> VA Constellation</span>
          <h1>{t("vaGraph.title")}</h1>
          <p>{t("vaGraph.subtitle", { count: model?.totalNodes ?? 0, subjects: model?.subjectCount ?? 0 })}</p>
        </div>
      </header>
      {query.isLoading && <div className="va-graph-loading"><Skeleton lines={6} /></div>}
      {query.error && (
        <EmptyState
          title={t("vaGraph.errorTitle")}
          body={query.error instanceof Error ? query.error.message : String(query.error)}
          action={<GlassButton onClick={() => query.refetch()}>{t("vaGraph.retry")}</GlassButton>}
        />
      )}
      {model && model.nodes.length === 0 && (
        <EmptyState
          title={model.state === "warming" ? t("vaGraph.warmingTitle") : t("vaGraph.emptyTitle")}
          body={model.state === "warming" ? t("vaGraph.warmingBody") : t("vaGraph.emptyBody")}
          action={<GlassButton onClick={() => query.refetch()}>{t("vaGraph.retry")}</GlassButton>}
        />
      )}
      {visible && model && model.nodes.length > 0 && (
        <>
          <div className="va-graph-toolbar glass-surface">
            <form
              className="va-graph-search"
              onSubmit={(event) => {
                event.preventDefault();
                if (searchIds.length > 0) selectNode(searchIds[0]);
              }}
            >
              <Search size={17} />
              <input
                value={searchText}
                onChange={(event) => setSearchText(event.target.value)}
                placeholder={t("vaGraph.searchPlaceholder")}
                aria-label={t("vaGraph.searchPlaceholder")}
              />
              {searchText && <button type="button" className="va-search-clear" aria-label={t("vaGraph.clearSearch")} onClick={() => setSearchText("")}><X size={14} /></button>}
            </form>
            <label className="va-visible-slider">
              <span>{t("vaGraph.visibleLabel", { count: visible.nodes.length })}</span>
              <input
                type="range"
                min={MIN_VISIBLE_COUNT}
                max={sliderMax}
                step={2}
                value={Math.min(visibleCount, sliderMax)}
                onChange={(event) => setVisibleCount(Number(event.target.value))}
              />
            </label>
            <GlassButton type="button" onClick={() => setResetSignal((signal) => signal + 1)}>
              <RotateCcw size={15} />{t("vaGraph.resetLayout")}
            </GlassButton>
          </div>
          <div className="va-graph-holder">
            <VaGraphCanvas
              model={visible}
              selectedId={selectedId}
              searchIds={searchIds}
              reducedMotion={reducedMotion}
              resetSignal={resetSignal}
              onSelect={selectNode}
              onEdgeSelect={(a, b, x, y) => setEdgeFocus({ a, b, x, y })}
            />
            {selectedId != null && (
              <VaDetailPanel
                personId={selectedId}
                model={visible}
                onSelect={(id) => setSelectedId(id)}
                onClose={() => setSelectedId(null)}
              />
            )}
            {edgeFocus && (
              <div className="va-edge-pop glass-surface" style={{ left: edgeFocus.x, top: edgeFocus.y }} role="dialog">
                <header>
                  <b>{displayName(visible.nodeById.get(edgeFocus.a) ?? { id: edgeFocus.a, name: `#${edgeFocus.a}`, works: 0, lead_roles: 0, top_works: [] })}</b>
                  <span>×</span>
                  <b>{displayName(visible.nodeById.get(edgeFocus.b) ?? { id: edgeFocus.b, name: `#${edgeFocus.b}`, works: 0, lead_roles: 0, top_works: [] })}</b>
                  <button type="button" className="va-detail-close" aria-label={t("vaGraph.close")} onClick={() => setEdgeFocus(null)}><X size={14} /></button>
                </header>
                <p>{t("vaGraph.sharedWorks", { count: edgeSubjects.length })}</p>
                {edgeSubjects.length === 0
                  ? <EmptyState title={t("vaGraph.sharedEmpty")} body="" />
                  : (
                    <div className="va-edge-works">
                      {edgeSubjects.map((subject) => (
                        <button key={subject.id} type="button" className="va-edge-work-card" data-middle-href={libraryHref(subject.id, "installment")} onClick={() => { setEdgeFocus(null); navigate(libraryHref(subject.id, "installment")); }}>
                          <img src={subject.cover || "/static/monitor-hero.png"} alt="" loading="lazy" onError={(event) => { event.currentTarget.src = "/static/monitor-hero.png"; }} />
                          <span><strong>{subject.title}</strong><em><Play size={12} />{t("vaGraph.openLibrary")}</em></span>
                        </button>
                      ))}
                    </div>
                  )}
              </div>
            )}
          </div>
          <p className="va-graph-hint">{t("vaGraph.hint")}</p>
        </>
      )}
    </section>
  );
}
