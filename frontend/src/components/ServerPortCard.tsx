import { SettingsHint } from "./SettingsHint";
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { RefreshCw } from "lucide-react";
import { tNow, useT } from "../i18n";
import { endpoints } from "../lib/api";
import { GlassButton, Modal } from "./Ui";

/** Admin card: change the web service port. Saving persists the port and
 * triggers a guarded automatic restart (health-checked, auto-rollback). */
export default function ServerPortCard() {
  const t = useT();
  const queryClient = useQueryClient();
  const port = useQuery({ queryKey: ["server-port"], queryFn: endpoints.getServerPort });
  const [draft, setDraft] = useState("");
  const [confirming, setConfirming] = useState(false);
  const [phase, setPhase] = useState<"idle" | "restarting">("idle");
  const [note, setNote] = useState("");

  const save = useMutation({
    mutationFn: () => endpoints.setServerPort(Number(draft.trim())),
    onSuccess: (data) => {
      setConfirming(false);
      void queryClient.invalidateQueries({ queryKey: ["server-port"] });
      setNote(data.message || tNow("set.port.savedDefault"));
      if (data.restarting) {
        setPhase("restarting");
        // The very process serving this page is going away; give the helper a
        // moment, then try the new port. Either way the user gets guidance.
        const target = `${window.location.protocol}//${window.location.hostname}:${data.port}`;
        let attempts = 0;
        const timer = window.setInterval(() => {
          attempts += 1;
          fetch(`${target}/health`, { mode: "no-cors" })
            .then(() => {
              window.clearInterval(timer);
              window.location.href = `${target}${window.location.pathname}`;
            })
            .catch(() => {
              if (attempts >= 20) {
                window.clearInterval(timer);
                setPhase("idle");
                setNote(tNow("set.port.rollbackNote"));
              }
            });
        }, 1500);
      }
    },
  });

  const effective = port.data?.effective_port;
  const pending = port.data?.restart_pending;
  const ready = /^\d{1,5}$/.test(draft.trim())
    && Number(draft.trim()) >= 1024
    && Number(draft.trim()) <= 65535
    && Number(draft.trim()) !== effective;

  return <section className="media-roots-panel">
    <header><div><h2>{t("set.port.title")}<SettingsHint label={t("set.port.title")}>{t("set.port.desc")}</SettingsHint></h2></div></header>
    <div className="settings-form">
      <label><span>{t("set.port.newPortLabel")}<SettingsHint label={t("set.port.newPortLabel")}>{t("set.help.port")}</SettingsHint></span><input inputMode="numeric" value={draft} placeholder={String(effective ?? "")} onChange={(event) => setDraft(event.target.value.trim())} /></label>
      <p className="settings-help">
        {t("set.port.currentPort", { port: effective ?? "…" })}{pending ? t("set.port.pendingSuffix") : ""}{t("set.port.restartHelp")}
        <strong>{t("set.port.noteLabel")}</strong>{t("set.port.proxyHelp")}
      </p>
      <GlassButton disabled={!ready || save.isPending || phase === "restarting"} onClick={() => setConfirming(true)}>
        <RefreshCw size={16} />{phase === "restarting" ? t("set.port.restarting") : t("set.port.saveAndRestart")}
      </GlassButton>
      {!port.data?.helper_installed && <p className="settings-help">{t("set.port.helperMissing")}</p>}
      {note && <div className={save.error ? "form-error" : "success-note"}>{save.error instanceof Error ? save.error.message : note}</div>}
    </div>
    {confirming && <Modal title={t("set.port.confirmTitle")} onClose={() => setConfirming(false)}>
      <p>{t("set.port.confirmIntro")}<strong>{effective}</strong>{t("set.port.confirmSwitch")}<strong>{draft}</strong>{t("set.port.confirmRestart", { port: effective ?? "" })}{t("set.port.confirmProxy")}</p>
      <div className="sheet-actions"><GlassButton onClick={() => setConfirming(false)}>{t("set.port.cancel")}</GlassButton><GlassButton className="primary" disabled={save.isPending} onClick={() => save.mutate()}>{t("set.port.confirmButton")}</GlassButton></div>
    </Modal>}
  </section>;
}
