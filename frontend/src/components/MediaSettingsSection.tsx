import { SettingsHint } from "./SettingsHint";
import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { ListRestart, RefreshCw, ScanSearch } from "lucide-react";
import type { MessageKey } from "../i18n";
import { useT } from "../i18n";
import { endpoints } from "../lib/api";
import { GlassButton, Modal } from "./Ui";
import MediaRootsPanel from "./MediaRootsPanel";

type Action = "incremental" | "full" | "rescrape";

const ACTIONS: Record<Action, { titleKey: MessageKey; bodyKey: MessageKey; buttonKey: MessageKey }> = {
  incremental: {
    titleKey: "set.msection.incremental.title",
    bodyKey: "set.msection.incremental.body",
    buttonKey: "set.msection.incremental.button",
  },
  full: {
    titleKey: "set.msection.full.title",
    bodyKey: "set.msection.full.body",
    buttonKey: "set.msection.full.button",
  },
  rescrape: {
    titleKey: "set.msection.rescrape.title",
    bodyKey: "set.msection.rescrape.body",
    buttonKey: "set.msection.rescrape.button",
  },
};

export default function MediaSettingsSection() {
  const t = useT();
  const [confirm, setConfirm] = useState<Action | null>(null);
  const [notice, setNotice] = useState("");
  const run = useMutation({
    mutationFn: (action: Action) =>
      action === "incremental" ? endpoints.scanAllMediaRoots(false)
        : action === "full" ? endpoints.scanAllMediaRoots(true)
          : endpoints.rescrapeAllMedia(),
    onSuccess: (data, action) => {
      setConfirm(null);
      const job = (data as { job?: { title?: string; status?: string } }).job;
      setNotice(t("set.msection.submitted", { action: t(ACTIONS[action].titleKey), job: job?.title || t("set.msection.backgroundJob"), status: job?.status || "queued" }));
    },
    onError: (error) => {
      setConfirm(null);
      setNotice(error instanceof Error ? error.message : String(error));
    },
  });

  return <section className="settings-section">
    <div className="settings-section-head"><div><h2>{t("set.msection.title")}<SettingsHint label={t("set.msection.title")}>{t("set.msection.desc")}</SettingsHint></h2></div></div>
    <div className="settings-groups">
      <div id="media-maintenance" className="settings-anchor-block settings-group">
        <div className="settings-group-head"><div><strong>{t("set.msection.groupTitle")}<SettingsHint label={t("set.msection.groupTitle")}>{t("set.msection.groupHint")}</SettingsHint></strong></div></div>
        <div className="sheet-actions">
          <GlassButton disabled={run.isPending} onClick={() => setConfirm("incremental")}><ScanSearch size={16} />{t(ACTIONS.incremental.titleKey)}</GlassButton>
          <GlassButton disabled={run.isPending} onClick={() => setConfirm("full")}><RefreshCw size={16} />{t(ACTIONS.full.titleKey)}</GlassButton>
          <GlassButton disabled={run.isPending} onClick={() => setConfirm("rescrape")}><ListRestart size={16} />{t(ACTIONS.rescrape.titleKey)}</GlassButton>
        </div>
        {notice && <p className="settings-help">{notice}</p>}
      </div>
      <div id="media-roots" className="settings-anchor-block"><MediaRootsPanel /></div>
    </div>
    {confirm && <Modal title={t(ACTIONS[confirm].titleKey)} onClose={() => setConfirm(null)}>
      <p>{t(ACTIONS[confirm].bodyKey)}</p>
      <div className="sheet-actions">
        <GlassButton onClick={() => setConfirm(null)}>{t("set.msection.cancel")}</GlassButton>
        <GlassButton className="primary" disabled={run.isPending} onClick={() => run.mutate(confirm)}>
          {run.isPending ? t("set.msection.submitting") : t(ACTIONS[confirm].buttonKey)}
        </GlassButton>
      </div>
    </Modal>}
  </section>;
}
