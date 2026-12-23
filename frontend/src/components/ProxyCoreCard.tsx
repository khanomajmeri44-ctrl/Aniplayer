import { SettingsHint } from "./SettingsHint";
import { useCallback, useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Radar } from "lucide-react";
import type { MessageKey } from "../i18n";
import { tNow, useT } from "../i18n";
import { endpoints } from "../lib/api";
import type { ProxyCoreSubscriptionInfo } from "../types";
import { GlassButton, Skeleton } from "./Ui";
import { SettingsBetaBadge, SettingsSelect, SettingsToggle } from "./SettingsControls";

const UPDATE_HOUR_OPTIONS = [6, 12, 24, 48, 72, 168];
const MODE_LABEL_KEYS: Record<string, MessageKey> = {
  rule: "set.pcore.mode.rule",
  global: "set.pcore.mode.global",
  direct: "set.pcore.mode.direct",
};

function formatTraffic(value?: number): string {
  if (value === undefined) return "—";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let size = value;
  let unit = 0;
  while (size >= 1024 && unit < units.length - 1) { size /= 1024; unit += 1; }
  return `${size.toFixed(size >= 100 || unit === 0 ? 0 : 1)} ${units[unit]}`;
}

export default function ProxyCoreCard({ onDirtyChange, registerSave }: {
  onDirtyChange?: (dirty: boolean) => void; registerSave?: (save: () => Promise<unknown>) => void;
}) {
  const t = useT();
  const queryClient = useQueryClient();
  const status = useQuery({ queryKey: ["proxy-core"], queryFn: endpoints.proxyCoreState });
  const nodes = useQuery({ queryKey: ["proxy-core-nodes"], queryFn: endpoints.proxyCoreNodes, enabled: status.data?.runtime.running === true });
  const [draft, setDraft] = useState<Record<string, string | number | boolean>>({});
  const [subscriptionUrl, setSubscriptionUrl] = useState("");
  const [clearSubscription, setClearSubscription] = useState(false);
  const [manualConfig, setManualConfig] = useState("");
  const [clearManualConfig, setClearManualConfig] = useState(false);
  const [directDomains, setDirectDomains] = useState<string | null>(null);
  const [note, setNote] = useState("");
  const [testNote, setTestNote] = useState("");
  const [subInfo, setSubInfo] = useState<ProxyCoreSubscriptionInfo | null>(null);
  const data = status.data;
  const settings = data?.settings;
  const runtime = data?.runtime;
  const dirty = Object.keys(draft).length > 0 || subscriptionUrl.trim() !== "" || clearSubscription || manualConfig.trim() !== "" || clearManualConfig || directDomains !== null;
  useEffect(() => { onDirtyChange?.(dirty); }, [dirty, onDirtyChange]);
  useEffect(() => () => onDirtyChange?.(false), [onDirtyChange]);
  const resetDrafts = () => { setDraft({}); setSubscriptionUrl(""); setClearSubscription(false); setManualConfig(""); setClearManualConfig(false); setDirectDomains(null); };
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: ["proxy-core"] });
    void queryClient.invalidateQueries({ queryKey: ["proxy-core-nodes"] });
    // Core takeover changes the effective egress and the AI availability gate.
    void queryClient.invalidateQueries({ queryKey: ["proxy-settings"] });
    void queryClient.invalidateQueries({ queryKey: ["settings"] });
  };
  const buildPayload = (): Record<string, unknown> => {
    const body: Record<string, unknown> = { ...draft };
    for (const key of ["port", "controller_port"] as const) {
      const value = body[key];
      if (typeof value === "string" && /^\d+$/.test(value)) body[key] = Number(value);
    }
    if (subscriptionUrl.trim()) body.subscription_url = subscriptionUrl.trim();
    if (clearSubscription) body.clear_subscription_url = true;
    if (manualConfig.trim()) body.manual_config = manualConfig;
    if (clearManualConfig) body.clear_manual_config = true;
    if (directDomains !== null) body.direct_domains = directDomains.split(/[\s,，;；]+/).map((item) => item.trim()).filter(Boolean);
    // 「下载核心 → 粘贴节点配置 → 保存」即直接可用: 首次提交节点来源时
    // 自动带上启用开关, 用户不必再单独勾选「启用内建代理核心」; 用户在本
    // 次编辑里明确拨动过 enabled 时(draft.enabled 已定义)尊重其选择。
    const providingNodes = subscriptionUrl.trim() !== "" || manualConfig.trim() !== "";
    if (providingNodes && runtime?.binary_installed && settings && !settings.enabled && draft.enabled === undefined) {
      body.enabled = true;
    }
    return body;
  };
  const save = useMutation({
    mutationFn: () => endpoints.saveProxyCore(buildPayload()),
    onSuccess: (value) => {
      queryClient.setQueryData(["proxy-core"], value);
      resetDrafts();
      setNote(tNow("set.pcore.saved"));
      refresh();
    },
    onError: () => refresh(),
  });
  const saveAsync = save.mutateAsync;
  const saveCurrent = useCallback(() => saveAsync(), [saveAsync]);
  useEffect(() => { registerSave?.(saveCurrent); }, [registerSave, saveCurrent]);
  const install = useMutation({
    mutationFn: () => endpoints.installProxyCore({}),
    onSuccess: (value) => { setNote(tNow("set.pcore.installed", { version: value.binary.version })); refresh(); },
  });
  const start = useMutation({ mutationFn: endpoints.startProxyCore, onSuccess: refresh });
  const stop = useMutation({ mutationFn: endpoints.stopProxyCore, onSuccess: refresh });
  const restart = useMutation({ mutationFn: endpoints.restartProxyCore, onSuccess: refresh });
  const test = useMutation({ mutationFn: endpoints.testProxyCore, onSuccess: (value) => setTestNote(tNow("set.pcore.testResult", { outcome: value.result.success ? tNow("set.pcore.success") : tNow("set.pcore.failed"), message: value.result.message, ms: value.result.elapsed_ms })) });
  const selectNode = useMutation({ mutationFn: endpoints.selectProxyCoreNode, onSuccess: refresh });
  const delayAll = useMutation({ mutationFn: () => endpoints.proxyCoreNodeDelay(), onSuccess: refresh });
  const refreshSub = useMutation({
    mutationFn: endpoints.refreshProxyCoreSubscription,
    onSuccess: (value) => { setSubInfo(value.subscription); setNote(tNow("set.pcore.subRefreshed")); },
  });
  const merge = (patch: Record<string, string | number | boolean>) => { setDraft((old) => ({ ...old, ...patch })); setNote(""); };
  const busy = save.isPending || install.isPending || start.isPending || stop.isPending || restart.isPending || test.isPending || selectNode.isPending || delayAll.isPending || refreshSub.isPending;
  const error = save.error || install.error || start.error || stop.error || restart.error || test.error || selectNode.error || delayAll.error || refreshSub.error || status.error;
  const port = String(draft.port ?? settings?.port ?? "");
  const controllerPort = String(draft.controller_port ?? settings?.controller_port ?? "");
  const mode = String(draft.mode ?? settings?.mode ?? "rule");
  const updateHours = Number(draft.subscription_update_hours ?? settings?.subscription_update_hours ?? 24);
  const nodeData = nodes.data;
  return <section className="media-roots-panel proxy-network" aria-label={t("set.pcore.aria")}>
    <header><div><h2>{t("set.pcore.title")}<SettingsHint label={t("set.pcore.title")}>{t("set.pcore.desc")}</SettingsHint></h2></div><Radar size={22} /></header>
    {status.isLoading && <Skeleton lines={4} />}
    {error && <div className="form-error" role="alert">{error instanceof Error ? error.message : String(error)}</div>}
    {settings && runtime && <div className="settings-form">
      <p className="settings-help">{t("set.pcore.statusPrefix")}{runtime.running ? t("set.pcore.runningWithVersion", { version: runtime.core_version || t("set.pcore.connectedFallback") }) : !runtime.enabled ? t("set.pcore.notEnabled") : runtime.manually_stopped ? t("set.pcore.manuallyStopped") : t("set.pcore.enabledNotRunning")} · {runtime.binary_installed ? t("set.pcore.binaryWithVersion", { version: runtime.binary_version || t("set.pcore.installedFallback") }) : t("set.pcore.coreNotInstalled")}{runtime.listener ? ` · ${runtime.listener}` : ""}{t("set.pcore.modeLine", { mode: runtime.mode })}{t("set.pcore.sourceLine", { source: settings.manual_config_set ? t("set.pcore.sourceManual") : settings.subscription_url_set ? t("set.pcore.sourceSubscription") : t("set.pcore.sourceNotConfigured") })}</p>
      {!runtime.binary_installed && <div className="sheet-actions"><GlassButton className="primary" disabled={busy} onClick={() => install.mutate()}>{install.isPending ? t("set.pcore.downloading") : t("set.pcore.installButton")}</GlassButton><SettingsHint label={t("set.pcore.installButton")}>{t("set.pcore.installHelp")}</SettingsHint></div>}
      <h3>{t("set.pcore.nodesTitle")}<SettingsHint label={t("set.pcore.nodesTitle")}>{t("set.pcore.manualConfigHelp")}</SettingsHint></h3>
      <label className="field-block"><span>{t("set.pcore.manualConfigLabel")}{settings.manual_config_set ? t("set.pcore.manualConfigSetSuffix") : ""}</span><textarea rows={6} value={manualConfig} disabled={busy} autoComplete="off" spellCheck={false} placeholder={"proxies:\n  - name: 🇯🇵 JP-1\n    type: vless\n    server: …\n    port: 443\n    " + t("set.pcore.manualConfigPlaceholderTail")} onChange={(e) => { setManualConfig(e.target.value); setClearManualConfig(false); }} /></label>
      <label><input type="checkbox" checked={clearManualConfig} disabled={busy || !settings.manual_config_set} onChange={(e) => { setClearManualConfig(e.target.checked); if (e.target.checked) setManualConfig(""); }} />{t("set.pcore.clearManualConfig")}</label>
      <h3 id="services-proxy-subscription" className="settings-anchor-block">{t("set.pcore.subscriptionTitle")}<SettingsBetaBadge anchor="services-proxy-subscription" /></h3>
      <label className="field-block"><span>{t("set.pcore.subscriptionLabel")}{settings.subscription_url_set ? t("set.pcore.subscriptionSetSuffix", { host: settings.subscription_host || "" }) : ""}</span><input type="password" autoComplete="new-password" value={subscriptionUrl} disabled={busy || settings.manual_config_set} placeholder={settings.manual_config_set ? t("set.pcore.manualActivePlaceholder") : settings.subscription_url_set ? t("set.pcore.keepSubscriptionPlaceholder") : t("set.pcore.subscriptionPlaceholder")} onChange={(e) => { setSubscriptionUrl(e.target.value); setClearSubscription(false); }} /></label>
      <label><input type="checkbox" checked={clearSubscription} disabled={busy || !settings.subscription_url_set || settings.manual_config_set} onChange={(e) => { setClearSubscription(e.target.checked); if (e.target.checked) setSubscriptionUrl(""); }} />{t("set.pcore.clearSubscription")}</label>
      <SettingsSelect label={t("set.pcore.updateIntervalLabel")} hint={t("set.help.proxyRefresh")} ariaLabel={t("set.pcore.updateIntervalLabel")} value={String(updateHours)} disabled={busy || settings.manual_config_set} options={UPDATE_HOUR_OPTIONS.map((hours) => ({ value: String(hours), label: t("set.pcore.hours", { n: hours }) }))} onChange={(next) => merge({ subscription_update_hours: Number(next) })} />
      <div className="sheet-actions"><GlassButton disabled={busy || !settings.subscription_url_set} onClick={() => refreshSub.mutate()}>{refreshSub.isPending ? t("set.pcore.refreshing") : t("set.pcore.refreshSubButton")}</GlassButton>{subInfo && <p role="status" className="settings-help">{t("set.pcore.panelPrefix")}{subInfo.fetchable ? t("set.pcore.reachable") : t("set.pcore.unreachable")}{subInfo.total !== undefined ? t("set.pcore.trafficUsed", { used: formatTraffic((subInfo.upload ?? 0) + (subInfo.download ?? 0)), total: formatTraffic(subInfo.total) }) : ""}{subInfo.expire ? t("set.pcore.expires", { date: new Date(subInfo.expire * 1000).toLocaleDateString() }) : ""}</p>}</div>
      <h3>{t("set.pcore.nodeListTitle")}</h3>
      {runtime.running ? (nodeData
        ? (nodeData.nodes.length > 0
          ? <>
            <SettingsSelect label={t("set.pcore.currentNode", { count: nodeData.nodes.length })} ariaLabel={t("set.pcore.selectNodeAria")} value={nodeData.selected} disabled={busy || selectNode.isPending} searchable options={nodeData.nodes.map((node) => ({ value: node.name, label: node.name, hint: node.delay ? `${node.delay} ms` : node.delay === 0 ? t("set.pcore.timeout") : undefined }))} onChange={(name) => selectNode.mutate(name)} />
            <div className="sheet-actions"><GlassButton disabled={busy || delayAll.isPending} onClick={() => delayAll.mutate()}>{delayAll.isPending ? t("set.pcore.testingAll") : t("set.pcore.testAllButton")}</GlassButton></div>
          </>
          : <p className="settings-help" role="status">{t("set.pcore.noNodes")}</p>)
        : <p className="settings-help" role="status">{t("set.pcore.listUnavailable")}{nodes.error instanceof Error ? nodes.error.message : t("set.pcore.controllerNoResponse")}</p>)
        : <p className="settings-help">{runtime.enabled ? t("set.pcore.startToSelect") : t("set.pcore.enableToSelect")}</p>}
      <h3>{t("set.pcore.accessTitle")}<SettingsHint label={t("set.pcore.accessTitle")}>{t("set.pcore.securityNote")}</SettingsHint></h3>
      <SettingsToggle label={t("set.pcore.enableCore")} hint={t("set.pcore.desc")}
        checked={typeof draft.enabled === "boolean" ? draft.enabled : settings.enabled} disabled={busy}
        onChange={checked => merge({ enabled: checked })} />
      <SettingsToggle label={t("set.pcore.useForApp")} hint={t("set.pcore.takeoverHelp")}
        checked={typeof draft.use_for_app === "boolean" ? draft.use_for_app : settings.use_for_app} disabled={busy}
        onChange={checked => merge({ use_for_app: checked })} />
      <div className="settings-field-grid">
        <label className="field-block"><span>{t("set.pcore.proxyPort")}<SettingsHint label={t("set.pcore.proxyPort")}>{t("set.help.proxyPort")}</SettingsHint></span><input inputMode="numeric" value={port} disabled={busy} onChange={(e) => merge({ port: e.target.value })} /></label>
        <label className="field-block"><span>{t("set.pcore.controllerPort")}<SettingsHint label={t("set.pcore.controllerPort")}>{t("set.help.controller")}</SettingsHint></span><input inputMode="numeric" value={controllerPort} disabled={busy} onChange={(e) => merge({ controller_port: e.target.value })} /></label>
      </div>
      <SettingsSelect label={t("set.pcore.modeSelectLabel")} ariaLabel={t("set.pcore.modeSelectLabel")} value={mode} disabled={busy} options={(settings.modes ?? ["rule", "global", "direct"]).map((item) => ({ value: item, label: MODE_LABEL_KEYS[item] ? t(MODE_LABEL_KEYS[item]) : item }))} onChange={(next) => merge({ mode: next })} />
      <label className="field-block"><span>{t("set.pcore.directDomains")}<SettingsHint label={t("set.pcore.directDomains")}>{t("set.help.direct")}</SettingsHint></span><textarea rows={2} value={directDomains ?? (settings.direct_domains || []).join(", ")} disabled={busy} onChange={(e) => setDirectDomains(e.target.value)} placeholder={t("set.pcore.directDomainsPlaceholder")} /></label>
      <div className="sheet-actions">
        <GlassButton className="primary" disabled={busy || !/^\d+$/.test(port) || !/^\d+$/.test(controllerPort)} onClick={() => save.mutate()}>{save.isPending ? t("set.pcore.applying") : t("set.pcore.saveButton")}</GlassButton>
        <GlassButton disabled={busy || !runtime.enabled} onClick={() => start.mutate()}>{start.isPending ? t("set.pcore.starting") : t("set.pcore.startButton")}</GlassButton>
        <GlassButton disabled={busy || !runtime.running} onClick={() => restart.mutate()}>{restart.isPending ? t("set.pcore.restarting") : t("set.pcore.restartButton")}</GlassButton>
        <GlassButton disabled={busy || !runtime.enabled} onClick={() => stop.mutate()}>{stop.isPending ? t("set.pcore.stopping") : t("set.pcore.stopButton")}</GlassButton>
        <GlassButton disabled={busy || !runtime.running} onClick={() => test.mutate()}>{t("set.pcore.testButton")}</GlassButton>
      </div>
      {runtime.enabled && <p className="settings-help">{t("set.pcore.stopWarning")}</p>}
      {note && <p className="success-note" role="status">{note}</p>}
      {testNote && <p role="status" className="settings-help">{testNote}</p>}
    </div>}
  </section>;
}
