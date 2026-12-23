import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { CheckCircle2, LoaderCircle, ScanText, ListChecks, Eye } from "lucide-react";
import { useT } from "../i18n";
import { api } from "../lib/api";
import { GlassButton, Modal } from "./Ui";
import type { HardsubStatus } from "../types";

/** 画面文字翻译弹窗: 把识别出的中文译文按位置合并进外挂 ASS 字幕。 */
export default function HardsubDialog({
  bangumiId,
  episode,
  file,
  episodeKind = "tv",
  onClose,
}: {
  bangumiId: number;
  episode: number;
  file: number;
  episodeKind?: "tv" | "sp";
  onClose: () => void;
}) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const t = useT();
  const [submitError, setSubmitError] = useState("");
  const [submittedJobId, setSubmittedJobId] = useState<string | null>(null);

  const status = useQuery({
    queryKey: ["hardsub-status", bangumiId, episode, episodeKind, file],
    queryFn: () => api<HardsubStatus>(`/api/v1/hardsub/status?bangumi_id=${bangumiId}&episode=${episode}&file=${file}&episode_kind=${episodeKind}`),
    refetchInterval: (query) => {
      const job = query.state.data?.active_job;
      const awaitingStatus = submittedJobId && query.state.data?.last_job?.id !== submittedJobId;
      return awaitingStatus || (job && ["queued", "running", "canceling"].includes(job.status)) ? 4000 : false;
    },
  });

  const submit = useMutation({
    mutationFn: (mode: "generate" | "regenerate") =>
      api<{ ok: boolean; job: { id: string } }>("/api/v1/hardsub/submit", {
        method: "POST", body: JSON.stringify({ bangumi_id: bangumiId, episode, episode_kind: episodeKind, file, mode }),
      }),
    onSuccess: (payload) => {
      setSubmitError("");
      setSubmittedJobId(payload.job.id);
      void queryClient.invalidateQueries({ queryKey: ["jobs"] });
      void status.refetch();
    },
    onError: async (reason) => {
      await status.refetch().catch(() => undefined);
      setSubmitError(reason instanceof Error ? reason.message : String(reason));
    },
  });

  const data = status.data;
  const activeJob = data?.active_job || null;
  const lastJob = data?.last_job || null;
  const pendingStatus = Boolean(submittedJobId && !activeJob && lastJob?.id !== submittedJobId);
  const currentJobId = activeJob?.id || submittedJobId || lastJob?.id || null;
  const stageLabel = activeJob?.hardsub?.stage?.label || "";

  const goTasks = () => {
    onClose();
    navigate(currentJobId ? `/tasks?job=${currentJobId}` : "/tasks");
  };

  return (
    <Modal title={t("set.hardsub.title")} onClose={onClose}>
      <div className="ai-subs-dialog">
        {status.isLoading && <div className="menu-note">{t("set.hardsub.loading")}</div>}
        {status.error && <div className="menu-error">{status.error.message}<button type="button" onClick={() => void status.refetch()}>{t("set.hardsub.retry")}</button></div>}

        {!status.isLoading && !status.error && data && !data.enabled && (
          <div className="ai-subs-card muted">
            <b>{t("set.hardsub.notEnabledTitle")}</b>
            <p>{t("set.hardsub.notEnabledBody")}</p>
          </div>
        )}

        {!status.isLoading && !status.error && data && data.enabled && !data.engine_available && (
          <div className="ai-subs-card muted">
            <b>{t("set.hardsub.ocrUnavailableTitle")}</b>
            <p>{t("set.hardsub.ocrUnavailableBody")}</p>
          </div>
        )}

        {data?.enabled && data?.engine_available && activeJob && (
          <div className="ai-subs-card">
            <div className="ai-subs-card-head"><ScanText size={17} /><b>{t("set.hardsub.runningTitle")}</b></div>
            <p>{activeJob.message || t("set.hardsub.defaultJobMessage")}</p>
            {stageLabel && <p className="ai-subs-stage-now">{t("set.hardsub.currentStage", { stage: stageLabel })}</p>}
            <div className="sheet-actions">
              <GlassButton className="primary" onClick={goTasks}><ListChecks size={17} />{t("set.hardsub.viewTasks")}</GlassButton>
              <GlassButton onClick={onClose}><Eye size={17} />{t("set.hardsub.keepWatching")}</GlassButton>
            </div>
          </div>
        )}

        {data?.enabled && data?.engine_available && !activeJob && !pendingStatus && data.existing_output && (
          <div className="ai-subs-card">
            <div className="ai-subs-card-head"><CheckCircle2 size={17} /><b>{t("set.hardsub.existingTitle")}</b></div>
            <p className="settings-help">{t("set.hardsub.existingHelp")}</p>
            <div className="sheet-actions">
              <GlassButton disabled={submit.isPending} onClick={() => submit.mutate("regenerate")}>
                {submit.isPending ? t("set.hardsub.submitting") : t("set.hardsub.regenerate")}
              </GlassButton>
              <GlassButton onClick={onClose}><Eye size={17} />{t("set.hardsub.close")}</GlassButton>
            </div>
            {submitError && <div className="form-error">{submitError}</div>}
          </div>
        )}

        {data?.enabled && data?.engine_available && !activeJob && !data.existing_output && !pendingStatus && (
          <div className="ai-subs-form">
            <p className="settings-help">{t("set.hardsub.formHelp1")}<b>{t("set.hardsub.keepOriginal")}</b>{t("set.hardsub.formHelp2")}</p>
            {submitError && <div className="form-error">{submitError}</div>}
            <div className="sheet-actions">
              <GlassButton
                className="primary"
                disabled={submit.isPending}
                onClick={() => submit.mutate("generate")}
              >
                {submit.isPending ? <LoaderCircle size={17} className="spin" /> : <ScanText size={17} />}
                {submit.isPending ? t("set.hardsub.submitting") : t("set.hardsub.startButton")}
              </GlassButton>
              <GlassButton onClick={onClose}>{t("set.hardsub.cancel")}</GlassButton>
            </div>
          </div>
        )}

        {!activeJob && !pendingStatus && lastJob && (
          <div className="ai-subs-card">
            <p>{lastJob.error || lastJob.result_message || lastJob.message}</p>
            <GlassButton onClick={goTasks}><ListChecks size={17} />{t("set.hardsub.viewTasks")}</GlassButton>
          </div>
        )}

        {pendingStatus && (
          <div className="ai-subs-card success">
            <div className="ai-subs-card-head"><CheckCircle2 size={17} /><b>{t("set.hardsub.submittedTitle")}</b></div>
            <p>{t("set.hardsub.submittedBody")}</p>
            <div className="sheet-actions">
              <GlassButton className="primary" onClick={goTasks}><ListChecks size={17} />{t("set.hardsub.viewTasks")}</GlassButton>
              <GlassButton onClick={onClose}><Eye size={17} />{t("set.hardsub.keepWatching")}</GlassButton>
            </div>
          </div>
        )}
      </div>
    </Modal>
  );
}
