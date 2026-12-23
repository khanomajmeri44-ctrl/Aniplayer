import { useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import {
  AlertCircle,
  ArrowDownToLine,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Clock3,
  CloudDownload,
  CloudOff,
  HardDrive,
  RefreshCw,
  Repeat2,
  Settings2,
} from "lucide-react";
import { useLocale, useT } from "../i18n";
import { ApiError, endpoints } from "../lib/api";
import { formatSpeed, formatEta, formatSize } from "../lib/downloadMetrics";
import {
  needsAttention,
  reasonLabel,
  rescuePhase,
  retryLabel,
  type PikPakRescuePayload,
  type PikPakRescueTask,
  type PikPakTraffic,
} from "../lib/pikpak";
import { GlassButton, ProgressBar } from "./Ui";
import "./pikpak.css";

function accessDenied(error: unknown) {
  return error instanceof ApiError && [401, 403].includes(error.status);
}

export function useRescueTasks(userId: string, enabled = true) {
  const query = useQuery({
    queryKey: ["pikpak-rescue-tasks", userId],
    queryFn: ({ signal }) => endpoints.pikpakRescueTasks(signal),
    enabled,
    staleTime: 5000,
    retry: (count, error) => count < 1 && !accessDenied(error),
    refetchInterval: ({ state }) => {
      if (accessDenied(state.error)) return false;
      if (state.data?.items?.some((row) => row.retry_pending) || state.data?.failures?.some((row) => row.retry_pending)) {
        return 5000;
      }
      const active = state.data?.items?.some((row) => !needsAttention(row));
      return active || state.data?.cleanup_pending ? 10000 : 45000;
    },
    refetchIntervalInBackground: false,
  });
  return {
    data: enabled && !accessDenied(query.error) ? query.data : undefined,
    isLoading: query.isLoading,
    isError: query.isError,
    isFetching: query.isFetching,
    refetch: query.refetch,
  };
}

export function PikPakUsage({ traffic }: { traffic?: PikPakTraffic }) {
  const t = useT();
  if (!traffic) return null;
  const used = Number(traffic.used_bytes ?? Number(traffic.used_gb || 0) * 1024 ** 3);
  const limit = Number(traffic.limit_gb || 0);
  const metered = !traffic.unlimited && limit > 0;
  return (
    <span className="pp-usage">
      <ArrowDownToLine size={14} aria-hidden />
      {t("tasks.pikpak.traffic")}
      <b>
        {formatSize(used)} / {metered ? limit + " GB" : t("tasks.pikpak.noLimit")}
      </b>
    </span>
  );
}

export function PikPakCapacityNotice({ code }: { code: string }) {
  const t = useT();
  if (!["storage_full", "local_full"].includes(code)) return null;
  return (
    <div className="pp-notice">
      <HardDrive size={19} aria-hidden />
      <div>
        <strong>{reasonLabel(code, t)}</strong>
        <p>{code === "storage_full" ? t("tasks.pikpak.spaceHint") : t("tasks.pikpak.diskHint")}</p>
      </div>
    </div>
  );
}

function RetryAction({ id, stage }: { id: string; stage: string }) {
  const t = useT();
  const client = useQueryClient();
  const submitting = useRef(false);
  const retry = useMutation({
    mutationFn: endpoints.retryPikpakRescue,
    retry: false,
    onSettled: () => {
      submitting.current = false;
      // A lost response may still mean the worker received this request.
      void client.invalidateQueries({ queryKey: ["pikpak-rescue-tasks"] });
    },
  });
  const label = stage === "retrieve"
    ? t("tasks.pikpak.retryTransfer")
    : stage === "poll" ? t("tasks.pikpak.retryPoll") : t("tasks.pikpak.retrySubmit");
  return (
    <>
      <GlassButton
        type="button"
        className="pp-retry"
        disabled={retry.isPending}
        onClick={() => {
          if (submitting.current) return;
          submitting.current = true;
          retry.mutate(id);
        }}
      >
        <RefreshCw size={15} aria-hidden />
        {retry.isPending ? t("tasks.retrying") : label}
      </GlassButton>
      {retry.error && (
        <p role="alert" className="pp-retry-error">
          {retry.error instanceof ApiError ? retry.error.message : t("tasks.pikpak.unavailable")}
        </p>
      )}
    </>
  );
}

function RescueRow({ row, manage }: { row: PikPakRescueTask; manage: boolean }) {
  const t = useT();
  const locale = useLocale();
  const progress = Math.max(0, Math.min(100, Number(row.progress || 0)));
  const speed = formatSpeed(Number(row.download_speed || 0));
  const eta = formatEta(Number(row.eta_seconds || 0), t);
  const issue = row.failure;
  const attention = needsAttention(row);
  const updated = row.updated_at > 0 ? new Date(row.updated_at * 1000) : null;
  const time =
    updated && Number.isFinite(updated.getTime())
      ? updated.toLocaleString(locale, {
          month: "short",
          day: "numeric",
          hour: "2-digit",
          minute: "2-digit",
        })
      : "";
  const taking = row.retrieve === "running" || row.retrieve === "queued";
  const Icon = attention
    ? AlertCircle
    : taking
      ? ArrowDownToLine
      : row.phase === "submitted"
        ? Clock3
        : CloudDownload;
  return (
    <li className={attention ? "pp-row pp-attention" : "pp-row"} data-hash={row.hash}>
      <span className="pp-step" aria-hidden>
        <Icon size={18} />
      </span>
      <div className="pp-file">
        <strong dir="auto">{row.name}</strong>
        <div className="pp-meta">
          <span>{rescuePhase(row, t)}</span>
          {!attention && row.queue_position > 0 && (
            <span>{t("tasks.pikpak.queuePos", { pos: row.queue_position })}</span>
          )}
          {time && <time dateTime={updated?.toISOString()}>{t("tasks.pikpak.updated", { time })}</time>}
        </div>
      </div>
      {issue ? (
        <div className="pp-issue">
          <div className="pp-cause">
            <b>{reasonLabel(issue.code, t)}</b>
            {row.retry_pending
              ? <span className="pp-retry-queued" role="status">{t("tasks.pikpak.retryQueued")}</span>
              : <span>{retryLabel(issue.retry, t)}</span>}
            {issue.stage === "cleanup" && <span>{t("tasks.pikpak.localKept")}</span>}
            {issue.stage === "retrieve" && !["missing_source", "local_full"].includes(issue.code) && (
              <span>{t("tasks.pikpak.cloudKept")}</span>
            )}
          </div>
          {manage && row.retry_id && !row.retry_pending && issue.stage !== "cleanup" && (
            <RetryAction key={row.retry_id} id={row.retry_id} stage={issue.stage} />
          )}
        </div>
      ) : (
        <div className="pp-transfer">
          <div className="pp-metrics">
            <b>{progress.toFixed(1)}%</b>
            {speed && <span>{speed}</span>}
            {eta && <span>{eta}</span>}
            {row.size > 0 && (
              <span>
                {formatSize(row.completed_size || 0)} / {formatSize(row.size)}
              </span>
            )}
          </div>
          <ProgressBar value={progress / 100} />
        </div>
      )}
    </li>
  );
}

const PAGE_SIZE = 5;
function RescueGroup({ rows, attention, manage = false }: { rows: PikPakRescueTask[]; attention: boolean; manage?: boolean }) {
  const t = useT();
  const [expanded, setExpanded] = useState(false);
  if (!rows.length) return null;
  const label = attention
    ? t("tasks.pikpak.attention", { count: rows.length })
    : t("tasks.pikpak.active", { count: rows.length });
  return (
    <section className="pp-group" aria-label={label}>
      <h4>{label}</h4>
      <ul>
        {rows.slice(0, expanded ? rows.length : PAGE_SIZE).map((row) => (
          <RescueRow key={row.retry_id || row.hash} row={row} manage={manage} />
        ))}
      </ul>
      {rows.length > PAGE_SIZE && (
        <button type="button" className="pp-expand" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
          {expanded ? <ChevronUp size={16} /> : <ChevronDown size={16} />}
          {expanded ? t("tasks.pikpak.less") : t("tasks.pikpak.more", { count: rows.length - PAGE_SIZE })}
        </button>
      )}
    </section>
  );
}

export function PikPakRescueOverview({
  data,
  rows,
  loading,
  failed,
  refresh,
  refreshing,
  manage,
  summary,
}: {
  data?: PikPakRescuePayload;
  rows: PikPakRescueTask[];
  loading: boolean;
  failed: boolean;
  refresh: () => void;
  refreshing: boolean;
  manage: boolean;
  summary: boolean;
}) {
  const t = useT();
  const issues = rows.filter(needsAttention);
  const active = rows.filter((row) => !needsAttention(row));
  const showSummary = summary && !!data && (Boolean(data.cleanup_pending) || Boolean(data.released_videos));
  if (!rows.length && !failed && !loading && !showSummary) return null;
  const rolling = data?.rolling_enabled && data.enabled;
  return (
    <section className="glass-band pikpak-rescue" aria-label={t("tasks.pikpakRescue")}>
      <header className="pp-head">
        <div className="pp-title">
          <span className="pp-icon" aria-hidden>
            <CloudDownload size={22} />
          </span>
          <div>
            <h3>{t("tasks.pikpakRescue")}</h3>
            {data?.rolling_enabled != null && (
              <span className="pp-mode">
                <Repeat2 size={13} aria-hidden />
                {rolling
                  ? t("tasks.pikpak.rolling")
                  : data.enabled
                    ? t("tasks.pikpak.rollingOff")
                    : t("pikpak.retry.paused")}
              </span>
            )}
          </div>
        </div>
        <div className="pp-head-side">
          <PikPakUsage traffic={data?.traffic} />
          {manage && (
            <Link to="/account?tab=services&section=pikpak" className="pp-link">
              <Settings2 size={16} aria-hidden />
              {t("tasks.pikpak.openSettings")}
            </Link>
          )}
        </div>
      </header>
      {loading && (
        <p className="pp-loading" role="status">
          {t("tasks.pikpak.loading")}
        </p>
      )}
      {failed && (
        <div className="pp-read-error" role="alert">
          <CloudOff size={18} aria-hidden />
          <span>{data ? t("tasks.pikpak.stale") : t("tasks.pikpak.unavailable")}</span>
          <GlassButton onClick={refresh} disabled={refreshing}>
            <RefreshCw size={15} />
            {t("tasks.reload")}
          </GlassButton>
        </div>
      )}
      {["storage_full", "local_full"].map(
        (code) =>
          issues.some((row) => row.failure?.code === code) && <PikPakCapacityNotice key={code} code={code} />,
      )}
      <RescueGroup rows={active} attention={false} />
      <RescueGroup rows={issues} attention manage={manage && !failed} />
      {(showSummary || rolling) && (
        <footer className="pp-footer">
          {rolling && <span>{t("tasks.pikpak.rule")}</span>}
          {!!data?.cleanup_pending && (
            <span>
              <Clock3 size={14} />
              {t("tasks.pikpak.verifying", { count: data.cleanup_pending })}
            </span>
          )}
          {!!data?.released_videos && (
            <span>
              <CheckCircle2 size={14} />
              {t("tasks.pikpak.released", { count: data.released_videos })}
            </span>
          )}
        </footer>
      )}
    </section>
  );
}
