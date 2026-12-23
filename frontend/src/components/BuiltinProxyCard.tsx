import { SettingsHint } from "./SettingsHint";
import { useCallback, useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Globe } from "lucide-react";
import { tNow, useT } from "../i18n";
import { endpoints } from "../lib/api";
import { proxyPayload, type ProxyDraft } from "../lib/proxySettings";
import type { ProxyTestResult } from "../types";
import { GlassButton, Skeleton } from "./Ui";
import { SettingsSegmented, SettingsToggle } from "./SettingsControls";

export default function BuiltinProxyCard({ onDirtyChange, registerSave }: {
  onDirtyChange?: (dirty: boolean) => void; registerSave?: (save: () => Promise<unknown>) => void;
}) {
  const t = useT();
  const queryClient = useQueryClient();
  const status = useQuery({ queryKey: ["proxy-settings"], queryFn: endpoints.proxySettings });
  const [draft, setDraft] = useState<ProxyDraft>({});
  const [target, setTarget] = useState("bangumi");
  const [result, setResult] = useState<ProxyTestResult | null>(null);
  const [fileError, setFileError] = useState("");
  const [note, setNote] = useState("");
  const data = status.data;
  const dirty = Object.keys(draft).length > 0;
  useEffect(() => { onDirtyChange?.(dirty); }, [dirty, onDirtyChange]);
  useEffect(() => () => onDirtyChange?.(false), [onDirtyChange]);
  const merge = (patch: ProxyDraft) => { setDraft((old) => ({ ...old, ...patch })); setResult(null); setNote(""); };
  const save = useMutation({
    mutationFn: () => {
      if (!data) throw new Error(tNow("set.proxy.notLoaded"));
      return endpoints.saveProxySettings(proxyPayload(data, draft));
    },
    onSuccess: (value) => { queryClient.setQueryData(["proxy-settings"], value); void queryClient.invalidateQueries({ queryKey: ["settings"] }); setDraft({}); setResult(null); setNote(tNow("set.proxy.saved")); },
  });
  const saveAsync = save.mutateAsync;
  const saveCurrent = useCallback(() => saveAsync(), [saveAsync]);
  useEffect(() => { registerSave?.(saveCurrent); }, [registerSave, saveCurrent]);
  const test = useMutation({
    mutationFn: () => {
      if (!data) throw new Error(tNow("set.proxy.notLoaded"));
      return endpoints.testProxySettings({ ...proxyPayload(data, draft), target });
    },
    onSuccess: (value) => setResult(value.result),
  });
  const legacy = useMutation({
    mutationFn: endpoints.importLegacyProxy,
    onSuccess: (value) => { setDraft({ enabled: false, protocol: value.protocol, host: value.host, port: String(value.port), username: value.username, import_token: value.import_token }); setNote(tNow("set.proxy.legacyImported")); setResult(null); },
  });
  const busy = save.isPending || test.isPending || legacy.isPending;
  const protocol = draft.protocol ?? data?.protocol ?? "http";
  const port = String(draft.port ?? data?.port ?? "");
  const error = save.error || test.error || legacy.error || status.error;
  const visibleResult = result ?? (!dirty ? data?.last_test : null);
  return <section className="media-roots-panel proxy-network" aria-label={t("set.proxy.aria")}>
    <header><div><h2>{t("set.proxy.title")}<SettingsHint label={t("set.proxy.title")}>{t("set.proxy.desc")}</SettingsHint></h2></div><Globe size={22} /></header>
    {status.isLoading && <Skeleton lines={4} />}
    {error && <div className="form-error" role="alert">{error instanceof Error ? error.message : String(error)}</div>}
    {data && <div className="settings-form">
      {data.via_core && <p className="settings-help" role="status">{t("set.proxy.coreTakeoverHelp")}</p>}
      <SettingsToggle label={t("set.proxy.enableProxy")} hint={t("set.proxy.directHelp")}
        checked={draft.enabled ?? data.enabled} disabled={busy} onChange={enabled => merge({ enabled })} />
      <SettingsSegmented label={t("set.proxy.protocolLabel")} ariaLabel={t("set.proxy.protocolLabel")} value={protocol} disabled={busy} options={[{ value: "http", label: "HTTP" }, { value: "https", label: "HTTPS" }, { value: "socks5", label: "SOCKS5" }]} onChange={(next) => merge({ protocol: next })} hint={protocol === "socks5" ? t("set.proxy.socksHelp") : t("set.proxy.httpsHint")} />
      <div className="settings-field-grid">
        <label className="field-block"><span>{t("set.proxy.serverHost")}<SettingsHint label={t("set.proxy.serverHost")}>{t("set.proxy.hostPlaceholder")}</SettingsHint></span><input value={draft.host ?? data.host} disabled={busy} placeholder={t("set.proxy.hostPlaceholder")} onChange={(e) => merge({ host: e.target.value })} /></label>
        <label className="field-block"><span>{t("set.proxy.serverPort")}<SettingsHint label={t("set.proxy.serverPort")}>{t("set.help.proxyPort")}</SettingsHint></span><input inputMode="numeric" value={port} disabled={busy} onChange={(e) => merge({ port: e.target.value })} /></label>
        <label className="field-block"><span>{t("set.proxy.usernameOptional")}<SettingsHint label={t("set.proxy.usernameOptional")}>{t("set.help.proxyLogin")}</SettingsHint></span><input autoComplete="off" value={draft.username ?? data.username} disabled={busy} onChange={(e) => merge({ username: e.target.value })} /></label>
        <label className="field-block"><span>{t("set.proxy.passwordLabel")}<SettingsHint label={t("set.proxy.passwordLabel")}>{t("set.help.proxyLogin")}</SettingsHint>{data.password_set ? t("set.proxy.passwordSetSuffix") : t("set.proxy.passwordOptionalSuffix")}</span><input type="password" autoComplete="new-password" value={draft.password ?? ""} disabled={busy} onChange={(e) => merge({ password: e.target.value, clear_password: false })} /></label>
      </div>
      <label><input type="checkbox" checked={!!draft.clear_password} disabled={busy} onChange={(e) => merge({ clear_password: e.target.checked, password: "" })} />{t("set.proxy.clearPassword")}</label>
      {protocol === "https" && <>
        <label className="field-block"><span>{t("set.proxy.caLabel")}<SettingsHint label={t("set.proxy.caLabel")}>{t("set.proxy.tlsAlwaysVerify")}</SettingsHint></span><input type="file" accept=".pem,.crt,.cer" disabled={busy} onChange={async (e) => { const file = e.target.files?.[0]; if (!file) return; if (file.size > 128 * 1024) { setFileError(tNow("set.proxy.certTooLarge")); return; } try { merge({ ca_pem: await file.text(), clear_ca: false }); setFileError(""); } catch { setFileError(tNow("set.proxy.certReadFailed")); } }} /></label>
        <p className="settings-help">{draft.ca_pem ? t("set.proxy.caSelected") : data.ca_set ? t("set.proxy.caSaved") : t("set.proxy.caDefault")}</p>
        <label><input type="checkbox" checked={!!draft.clear_ca} disabled={busy} onChange={(e) => merge({ clear_ca: e.target.checked, ca_pem: "" })} />{t("set.proxy.clearCa")}</label>
      </>}
      {fileError && <p className="form-error" role="alert">{fileError}</p>}
      <h3>{t("set.proxy.routingTitle")}
        <SettingsHint label={t("set.proxy.routingTitle")}>
          {t("set.proxy.routingItem1")}<br />{t("set.proxy.routingItem2")}<br />
          {t("set.proxy.routingItem3")}<br />{t("set.proxy.routingItem4")}<br />{t("set.proxy.aiModelHelp")}
        </SettingsHint>
      </h3>
      <SettingsSegmented label={t("set.proxy.testTargetLabel")} hint={t("set.proxy.testHelp")} ariaLabel={t("set.proxy.testTargetLabel")} value={target} disabled={busy} options={[{ value: "bangumi", label: "Bangumi" }, { value: "mikan", label: "Mikan" }, { value: "tmdb", label: "TMDB" }, { value: "opensubtitles", label: "OpenSubtitles" }]} onChange={(next) => { setTarget(next); setResult(null); }} />
      <div className="sheet-actions"><GlassButton disabled={busy} onClick={() => test.mutate()}>{test.isPending ? t("set.proxy.testing") : t("set.proxy.testButton")}</GlassButton><GlassButton className="primary" disabled={busy || !/^\d+$/.test(port) || +port < 1 || +port > 65535} onClick={() => save.mutate()}>{save.isPending ? t("set.proxy.applying") : t("set.proxy.saveButton")}</GlassButton><GlassButton disabled={busy} onClick={() => legacy.mutate()}>{t("set.proxy.importLegacy")}</GlassButton></div>
      {note && <p className="success-note" role="status">{note}</p>}
      <p className="settings-help">{t("set.proxy.versionPrefix")}{data.version} · {data.enabled ? t("set.proxy.proxyEnabled") : t("set.proxy.proxyDisabled")} · {dirty ? t("set.proxy.hasUnsaved") : t("set.proxy.currentlySaved")}</p>
      {visibleResult ? <p role="status" className={visibleResult.success ? "success-note" : "form-error"}>{visibleResult.draft ? t("set.proxy.draftTest") : t("set.proxy.connectTest")} · {visibleResult.target} · {({ connection: t("set.proxy.stageConnection"), certificate: t("set.proxy.stageCertificate"), authentication: t("set.proxy.stageAuthentication"), target: t("set.proxy.stageTarget") } as Record<string, string>)[visibleResult.stage] ?? visibleResult.stage}{t("set.proxy.stageSuffix", { message: visibleResult.message })} · {visibleResult.elapsed_ms} ms · {new Date(visibleResult.tested_at * 1000).toLocaleString()}</p> : <p className="settings-help">{t("set.proxy.notTested")}</p>}
    </div>}
  </section>;
}
