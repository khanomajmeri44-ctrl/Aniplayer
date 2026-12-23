import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { CheckCircle2, LoaderCircle, Sparkles, ListChecks, Eye } from "lucide-react";
import { tNow, useT } from "../i18n";
import { api } from "../lib/api";
import { GlassButton, Modal } from "./Ui";
import type { AiSubsStatus } from "../types";

/** 把秒数估计转成「约 X–Y 分钟」; 没有可靠估计时如实说明, 不伪造精度。 */
export function formatEtaRange(estimate?: { min_seconds?: number; max_seconds?: number; note?: string | null } | null): string {
  const min = Number(estimate?.min_seconds || 0);
  const max = Number(estimate?.max_seconds || 0);
  if (max <= 0) return tNow("set.aisub.etaPending");
  const toMinutes = (seconds: number) => Math.max(1, Math.round(seconds / 60));
  const minLabel = toMinutes(min);
  const maxLabel = toMinutes(max);
  return minLabel === maxLabel
    ? tNow("set.aisub.etaMinutes", { min: minLabel })
    : tNow("set.aisub.etaRange", { min: minLabel, max: maxLabel });
}

export default function AiSubtitleDialog({
  bangumiId,
  episode,
  file,
  episodeKind = "tv",
  onClose,
  onSubtitleReady,
  onRefreshCatalog,
}: {
  bangumiId: number;
  episode: number;
  file: number;
  episodeKind?: "tv" | "sp";
  onClose: () => void;
  /** 字幕生成完成(或已存在被选择)时回调: 播放页刷新字幕列表并尽量自动挂载。 */
  onSubtitleReady: (subtitleId: string | null) => void;
  onRefreshCatalog: () => Promise<void>;
}) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const t = useT();
  const [selectedTrack, setSelectedTrack] = useState<number | null>(null);
  const [submitError, setSubmitError] = useState("");
  const [submittedJobId, setSubmittedJobId] = useState<string | null>(null);

  const status = useQuery({
    queryKey: ["ai-subs-status", bangumiId, episode, episodeKind, file],
    queryFn: () => api<AiSubsStatus>(`/api/v1/aisubs/status?bangumi_id=${bangumiId}&episode=${episode}&file=${file}&episode_kind=${episodeKind}`),
    refetchInterval: (query) => {
      const job = query.state.data?.active_job;
      return job && ["queued", "running", "canceling"].includes(job.status) ? 3000 : false;
    },
  });

  const submit = useMutation({
    mutationFn: (body: Record<string, unknown>) =>
      api<{ ok: boolean; job: { id: string } }>("/api/v1/aisubs/submit", { method: "POST", body: JSON.stringify({ ...body, episode_kind: episodeKind }) }),
    onSuccess: (payload) => {
      setSubmitError("");
      setSubmittedJobId(payload.job.id);
      void queryClient.invalidateQueries({ queryKey: ["jobs"] });
      void status.refetch();
    },
    onError: async (reason) => {
      // 409 多为「正在生成中/超限」: 拉一次最新状态让界面切换到对应分支。
      await status.refetch().catch(() => undefined);
      setSubmitError(reason instanceof Error ? reason.message : String(reason));
    },
  });

  const data = status.data;
  const activeJob = data?.active_job || null;
  const existing = data?.existing || [];
  const tracks = useMemo(() => data?.tracks || [], [data]);
  const effectiveTrack = selectedTrack ?? data?.default_track_index ?? null;

  const currentJobId = submittedJobId || activeJob?.id || null;
  const viewJob = activeJob;

  const goTasks = () => {
    onClose();
    navigate(currentJobId ? `/tasks?job=${currentJobId}` : "/tasks");
  };

  const loadExisting = async (subtitleId: string | null) => {
    await onRefreshCatalog();
    onSubtitleReady(subtitleId);
    onClose();
  };

  return (
    <Modal title={t("set.aisub.title")} onClose={onClose}>
      <div className="ai-subs-dialog">
        {status.isLoading && <div className="menu-note">{t("set.aisub.loading")}</div>}
        {status.error && <div className="menu-error">{status.error.message}<button type="button" onClick={() => void status.refetch()}>{t("set.aisub.retry")}</button></div>}

        {!status.isLoading && !status.error && data && !data.enabled && (
          <div className="ai-subs-card muted">
            <b>{t("set.aisub.notEnabledTitle")}</b>
            <p>{t("set.aisub.notEnabledBody")}</p>
          </div>
        )}

        {!status.isLoading && !status.error && data && data.enabled && !data.configured && (
          <div className="ai-subs-card muted">
            <b>{t("set.aisub.notConfiguredTitle")}</b>
            <p>{t("set.aisub.notConfiguredBody")}</p>
          </div>
        )}

        {data?.enabled && data?.configured && activeJob && (
          <div className="ai-subs-card">
            <div className="ai-subs-card-head"><Sparkles size={17} /><b>{t("set.aisub.generatingTitle")}</b></div>
            <p>{viewJob?.message || t("set.aisub.defaultJobMessage")}</p>
            {viewJob?.aisubs?.stage?.label && <p className="ai-subs-stage-now">{t("set.aisub.currentStage", { stage: viewJob.aisubs.stage.label })}</p>}
            <div className="sheet-actions">
              <GlassButton className="primary" onClick={goTasks}><ListChecks size={17} />{t("set.aisub.viewTasks")}</GlassButton>
              <GlassButton onClick={onClose}><Eye size={17} />{t("set.aisub.keepWatching")}</GlassButton>
            </div>
          </div>
        )}

        {data?.enabled && data?.configured && !activeJob && existing.length > 0 && (
          <div className="ai-subs-card">
            <div className="ai-subs-card-head"><CheckCircle2 size={17} /><b>{t("set.aisub.existingTitle")}</b></div>
            <ul className="ai-subs-existing">
              {existing.map((item) => <li key={item.id}><button type="button" className="glass-button" onClick={() => void loadExisting(item.id)}>{item.name}</button></li>)}
            </ul>
            <p className="settings-help">{t("set.aisub.existingHelp")}</p>
            <div className="sheet-actions">
              <GlassButton onClick={() => void loadExisting(existing[0]?.id ?? null)}>{t("set.aisub.loadExisting")}</GlassButton>
              <GlassButton disabled={submit.isPending} onClick={() => submit.mutate({ bangumi_id: bangumiId, episode, file, track_index: effectiveTrack })}>
                {submit.isPending ? t("set.aisub.submitting") : t("set.aisub.regenerate")}
              </GlassButton>
            </div>
          </div>
        )}

        {data?.enabled && data?.configured && !activeJob && existing.length === 0 && !submittedJobId && (
          <div className="ai-subs-form">
            <p className="settings-help">{t("set.aisub.formHelp1")}<b>{t("set.aisub.bilingualLayout")}</b>{t("set.aisub.formHelp2")}</p>
            {tracks.length > 1 && (
              <label className="field-block">
                <span>{t("set.aisub.trackLabel")}{data.default_track_index != null && !data.ambiguous_track ? t("set.aisub.autoJapanese") : t("set.aisub.pleaseSelect")}</span>
                <select value={effectiveTrack ?? ""} onChange={(event) => setSelectedTrack(Number(event.target.value))}>
                  {data.default_track_index == null && <option value="">{t("set.aisub.selectTrackOption")}</option>}
                  {tracks.map((track) => <option key={track.index} value={track.index}>{track.label || t("set.aisub.trackN", { index: track.index })}</option>)}
                </select>
              </label>
            )}
            <div className="ai-subs-meta">
              {data.duration ? <span>{t("set.aisub.trackDuration", { minutes: Math.round(data.duration / 60) })}</span> : null}
              <span>{t("set.aisub.etaPrefix")}{formatEtaRange(data.estimate)}</span>
            </div>
            {submitError && <div className="form-error">{submitError}</div>}
            <div className="sheet-actions">
              <GlassButton
                className="primary"
                disabled={submit.isPending || (tracks.length > 1 && effectiveTrack == null)}
                onClick={() => submit.mutate({ bangumi_id: bangumiId, episode, file, track_index: effectiveTrack })}
              >
                {submit.isPending ? <LoaderCircle size={17} className="spin" /> : <Sparkles size={17} />}
                {submit.isPending ? t("set.aisub.submitting") : t("set.aisub.generateButton")}
              </GlassButton>
              <GlassButton onClick={onClose}>{t("set.aisub.cancel")}</GlassButton>
            </div>
          </div>
        )}

        {submittedJobId && !activeJob && (
          <div className="ai-subs-card success">
            <div className="ai-subs-card-head"><CheckCircle2 size={17} /><b>{t("set.aisub.submittedTitle")}</b></div>
            <p>{t("set.aisub.submittedBody")}</p>
            <p>{t("set.aisub.etaTime", { eta: formatEtaRange(data?.estimate) })}</p>
            <div className="sheet-actions">
              <GlassButton className="primary" onClick={goTasks}><ListChecks size={17} />{t("set.aisub.viewTasks")}</GlassButton>
              <GlassButton onClick={onClose}><Eye size={17} />{t("set.aisub.keepWatching")}</GlassButton>
            </div>
          </div>
        )}
      </div>
    </Modal>
  );
}
