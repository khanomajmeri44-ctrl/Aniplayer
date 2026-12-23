import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowRight, Check, HardDrive, ListChecks, Plug, Sparkles, X } from "lucide-react";
import type { MessageKey } from "../i18n";
import { tNow, useT } from "../i18n";
import MediaRootsPanel from "../components/MediaRootsPanel";
import { GlassButton } from "../components/Ui";
import { api, endpoints } from "../lib/api";

type Step = "welcome" | "media" | "downloader" | "ai" | "done";

const STEP_INDEX: Record<Step, number> = { welcome: -1, media: 0, downloader: 1, ai: 2, done: 3 };
const STEP_LABELS: Array<[Step, MessageKey]> = [["media", "set.wizard.stepMedia"], ["downloader", "set.wizard.stepDownloader"], ["ai", "set.wizard.stepAi"], ["done", "set.wizard.stepDone"]];

const errorMessage = (error: unknown) => (error instanceof Error ? error.message : String(error));

/** 首次安装引导: 建号后引导管理员完成 媒体目录 / 下载器 qB / 智能追番 AI
 *  三步基础配置。每一步都可跳过, AI 整步可选; 关闭后从「账户 → 服务连接」
 *  可重新运行。配置状态来自 GET /api/v1/setup/status 聚合。 */
export default function SetupWizard({ onClose }: { onClose: () => void }) {
  const t = useT();
  const queryClient = useQueryClient();
  const status = useQuery({ queryKey: ["setup-status"], queryFn: endpoints.setupStatus });
  const settings = useQuery({ queryKey: ["settings"], queryFn: endpoints.settings });
  const [step, setStep] = useState<Step>("welcome");
  const value = settings.data || {};

  const go = (next: Step) => {
    // 离开配置步骤时刷新完成度, 欢迎/完成页的清单即时反映刚才的配置。
    if (step === "media" || step === "downloader" || step === "ai") {
      void queryClient.invalidateQueries({ queryKey: ["setup-status"] });
    }
    setStep(next);
  };

  // ---- 步骤 2: 下载器 qBittorrent ----
  const [qbUrl, setQbUrl] = useState("");
  const [qbUsername, setQbUsername] = useState("");
  const [qbPassword, setQbPassword] = useState("");
  const [qbNote, setQbNote] = useState<{ kind: "ok" | "err"; text: string } | null>(null);
  useEffect(() => {
    if (!settings.data || qbUrl) return;
    setQbUrl(String(value.qb_url || value.effective_qb_url || "http://127.0.0.1:8080"));
    setQbUsername(String(value.qb_username || value.effective_qb_username || ""));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [settings.data]);
  const qbSaveTest = useMutation({
    mutationFn: async () => {
      const services = { qb_url: qbUrl.trim(), qb_username: qbUsername.trim(), ...(qbPassword ? { qb_password: qbPassword } : {}) };
      const result = await endpoints.testQb(services);
      await endpoints.saveSettings({ services });
      return result;
    },
    onSuccess: (data) => {
      setQbPassword("");
      setQbNote({ kind: "ok", text: tNow("set.wizard.qbOk", { version: data.version, ms: data.elapsed_ms }) });
      void queryClient.invalidateQueries({ queryKey: ["setup-status"] });
      void queryClient.invalidateQueries({ queryKey: ["settings"] });
    },
    onError: (error) => setQbNote({ kind: "err", text: errorMessage(error) }),
  });

  // ---- 步骤 3: 智能追番 AI(可选) ----
  const [aiBaseUrl, setAiBaseUrl] = useState("");
  const [aiModel, setAiModel] = useState("");
  const [aiApiKey, setAiApiKey] = useState("");
  const [aiNote, setAiNote] = useState<{ kind: "ok" | "err"; text: string } | null>(null);
  const existingProviders: Array<Record<string, unknown>> = Array.isArray(value.ai?.providers) ? value.ai.providers : [];
  useEffect(() => {
    if (!settings.data || aiBaseUrl) return;
    const primary = existingProviders[0] || {};
    setAiBaseUrl(String(primary.base_url || value.ai?.base_url || ""));
    setAiModel(String(primary.model || value.ai?.model || ""));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [settings.data]);
  const aiSaveTest = useMutation({
    mutationFn: async () => {
      const rawId = existingProviders[0]?.id;
      const card: Record<string, unknown> = {
        id: typeof rawId === "string" && rawId ? rawId : "primary",
        base_url: aiBaseUrl.trim(),
        model: aiModel.trim(),
        enabled: true,
      };
      if (aiApiKey.trim()) card.api_key = aiApiKey.trim();
      const providers = existingProviders.length
        ? existingProviders.map((provider, index) => (index === 0 ? { ...provider, ...card } : provider))
        : [card];
      const ai = { ...(value.ai || {}), providers };
      await endpoints.saveSettings({ ai });
      return api("/api/settings/test-ai", { method: "POST", body: JSON.stringify({ ai }) });
    },
    onSuccess: () => {
      setAiApiKey("");
      setAiNote({ kind: "ok", text: tNow("set.wizard.aiOk") });
      void queryClient.invalidateQueries({ queryKey: ["setup-status"] });
      void queryClient.invalidateQueries({ queryKey: ["settings"] });
    },
    onError: (error) => setAiNote({ kind: "err", text: errorMessage(error) }),
  });

  const activeIndex = STEP_INDEX[step];
  const mediaReady = Boolean(status.data?.media_ready);
  const qbConfigured = Boolean(status.data?.qb_configured);
  const aiReady = Boolean(status.data?.ai_configured);
  const chip = (ready: boolean, label: string) => (
    <div className={`setup-check ${ready ? "ready" : ""}`}><span className="setup-check-icon">{ready ? <Check size={15} /> : <span />}</span>{label}<em>{ready ? t("set.wizard.ready") : t("set.wizard.pending")}</em></div>
  );
  return (
    <div className="setup-card" role="dialog" aria-modal="true" aria-label={t("set.wizard.aria")}>
      <header className="setup-head">
        <div>
          <span className="eyebrow"><ListChecks size={14} /> {t("set.wizard.eyebrow")}</span>
          <h2>{step === "welcome" ? t("set.wizard.welcomeTitle") : step === "done" ? t("set.wizard.doneTitle") : (() => { const found = STEP_LABELS.find(([key]) => key === step); return found ? t(found[1]) : ""; })()}</h2>
        </div>
        <button type="button" className="setup-close" title={t("set.wizard.laterTitle")} onClick={onClose}><X size={18} /></button>
      </header>
      {step !== "welcome" && step !== "done" && (
        <nav className="setup-steps" aria-label={t("set.wizard.stepsAria")}>
          {STEP_LABELS.map(([key, label], index) => (
            <span key={key} className={`${index === activeIndex ? "active" : ""} ${index < activeIndex ? "past" : ""}`}>{index + 1}. {t(label)}</span>
          ))}
        </nav>
      )}

      {step === "welcome" && (
        <div className="setup-body">
          <p>{t("set.wizard.welcomeIntro")}</p>
          {chip(mediaReady, t("set.wizard.chipMediaDesc"))}
          {chip(qbConfigured, t("set.wizard.chipQbDesc"))}
          {chip(aiReady, t("set.wizard.chipAiDesc"))}
          <p className="settings-help">{t("set.wizard.skipHelp")}</p>
          <div className="setup-actions">
            <GlassButton className="primary" onClick={() => go("media")}>{t("set.wizard.nextMedia")}<ArrowRight size={16} /></GlassButton>
            <GlassButton onClick={onClose}>{t("set.wizard.later")}</GlassButton>
          </div>
        </div>
      )}

      {step === "media" && (
        <div className="setup-body">
          <p className="settings-help">{t("set.wizard.mediaHelp")}</p>
          <MediaRootsPanel />
          <div className="setup-actions">
            <GlassButton onClick={() => go("welcome")}>{t("set.wizard.prev")}</GlassButton>
            <GlassButton className="primary" onClick={() => go("downloader")}>{t("set.wizard.nextDownloader")}<ArrowRight size={16} /></GlassButton>
          </div>
        </div>
      )}

      {step === "downloader" && (
        <div className="setup-body">
          <p className="settings-help">{t("set.wizard.qbHelp")}</p>
          <label className="setup-field"><span>{t("set.wizard.qbAddress")}</span><input value={qbUrl} placeholder="http://127.0.0.1:8080" autoComplete="url" onChange={(event) => setQbUrl(event.target.value)} /></label>
          <label className="setup-field"><span>{t("set.wizard.username")}</span><input value={qbUsername} autoComplete="off" onChange={(event) => setQbUsername(event.target.value)} /></label>
          <label className="setup-field"><span>{qbPassword ? t("set.wizard.passwordKeep") : t("set.wizard.password")}</span><input type="password" value={qbPassword} autoComplete="new-password" onChange={(event) => setQbPassword(event.target.value)} /></label>
          {qbNote && <div role="status" className={qbNote.kind === "ok" ? "success-note" : "form-error"}>{qbNote.text}</div>}
          <div className="setup-actions">
            <GlassButton onClick={() => go("media")}>{t("set.wizard.prev")}</GlassButton>
            <GlassButton disabled={qbSaveTest.isPending || !qbUrl.trim()} onClick={() => { setQbNote(null); qbSaveTest.mutate(); }}><Plug size={16} />{qbSaveTest.isPending ? t("set.wizard.connecting") : t("set.wizard.testSave")}</GlassButton>
            <GlassButton className="primary" onClick={() => go("ai")}>{qbConfigured ? t("set.wizard.nextAi") : t("set.wizard.skipForNow")}<ArrowRight size={16} /></GlassButton>
          </div>
        </div>
      )}

      {step === "ai" && (
        <div className="setup-body">
          {aiReady ? (
            <p className="success-note">{t("set.wizard.aiConfigured")}</p>
          ) : (
            <>
              <p className="settings-help">{t("set.wizard.aiHelp")}</p>
              <label className="setup-field"><span>{t("set.wizard.apiAddress")}</span><input value={aiBaseUrl} placeholder="https://api.example.com/v1" autoComplete="off" onChange={(event) => setAiBaseUrl(event.target.value)} /></label>
              <label className="setup-field"><span>{t("set.wizard.modelLabel")}</span><input value={aiModel} placeholder="model-name" autoComplete="off" onChange={(event) => setAiModel(event.target.value)} /></label>
              <label className="setup-field"><span>{t("set.wizard.apiKeyLabel")}</span><input type="password" value={aiApiKey} autoComplete="new-password" onChange={(event) => setAiApiKey(event.target.value)} /></label>
              {aiNote && <div role="status" className={aiNote.kind === "ok" ? "success-note" : "form-error"}>{aiNote.text}</div>}
              <div className="setup-actions">
                <GlassButton disabled={aiSaveTest.isPending || !aiBaseUrl.trim() || !aiModel.trim()} onClick={() => { setAiNote(null); aiSaveTest.mutate(); }}><Sparkles size={16} />{aiSaveTest.isPending ? t("set.wizard.testing") : t("set.wizard.saveTest")}</GlassButton>
              </div>
            </>
          )}
          <div className="setup-actions">
            <GlassButton onClick={() => go("downloader")}>{t("set.wizard.prev")}</GlassButton>
            <GlassButton className="primary" onClick={() => go("done")}>{aiReady ? t("set.wizard.nextDone") : t("set.wizard.skipTemporarily")}<ArrowRight size={16} /></GlassButton>
          </div>
        </div>
      )}

      {step === "done" && (
        <div className="setup-body">
          {chip(mediaReady, t("set.wizard.stepMedia"))}
          {chip(qbConfigured, t("set.wizard.chipQbShort"))}
          {chip(aiReady, t("set.wizard.chipAiShort"))}
          {!mediaReady || !qbConfigured ? (
            <p className="settings-help">{t("set.wizard.donePartialHelp")}</p>
          ) : (
            <p className="success-note">{t("set.wizard.doneAllHelp")}</p>
          )}
          <div className="setup-actions">
            <GlassButton className="primary" onClick={onClose}><HardDrive size={16} />{t("set.wizard.finishButton")}</GlassButton>
          </div>
        </div>
      )}
    </div>
  );
}
