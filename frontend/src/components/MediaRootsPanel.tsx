import { SettingsHint } from "./SettingsHint";
import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, Check, Folder, FolderOpen, HardDrive, Pencil, Plug, PlugZap, Plus, RefreshCw, ScanSearch, Star, Trash2 } from "lucide-react";
import { tNow, useT } from "../i18n";
import { api, endpoints } from "../lib/api";
import { mediaRootDiagnosticMessage } from "../lib/mediaRootDiagnostics";
import type { MediaRoot, StorageDirectory } from "../types";
import { addManualShare, mergeShareOptions, smbMakePrimary, smbRootName, shareCreationQueue, toggleShare, type SmbShareOption } from "../lib/smbSharePicker";
import { smbMountPresentation } from "../lib/smbMountStatus";
import { GlassButton, Modal, Skeleton } from "./Ui";
import { SettingsSelect } from "./SettingsControls";
import "./mediaRootsPanel.css";

type RootDraft = Omit<MediaRoot, "id" | "status">;

const newRoot = (): RootDraft => ({
  name: tNow("set.roots.defaultName"),
  host_path: "",
  downloader_path: "",
  is_primary: false,
  enabled: true,
  layout_mode: "auto",
  scan_interval_seconds: 21600,
  recursive_depth: 5,
  source_priority: ["bangumi", "tmdb"],
  metadata_language: "zh-CN",
  ignore_patterns: [],
  llm_assist: true,
  scrape_sidecar: false,
  auto_scan_on_change: true,
});

function timeLabel(value?: number | null): string {
  if (!value) return tNow("set.roots.neverScanned");
  return new Date(value * 1000).toLocaleString();
}

function DirectoryPicker({ initialPath, onPick, onClose }: { initialPath: string; onPick: (path: string) => void; onClose: () => void }) {
  const t = useT();
  const [path, setPath] = useState(initialPath || "");
  const browser = useQuery({
    queryKey: ["storage-directories", path],
    queryFn: () => endpoints.storageDirectories(path),
    retry: false,
  });
  const open = (entry: StorageDirectory) => setPath(entry.path);
  return <Modal title={t("set.roots.pickTitle")} className="directory-picker-modal" onClose={onClose} wide>
    <div className="directory-picker">
      <div className="directory-location"><FolderOpen size={18} /><span>{browser.data?.path || t("set.roots.availableMounts")}</span></div>
      {browser.isLoading && <Skeleton lines={6} />}
      {browser.error && <div className="form-error">{browser.error instanceof Error ? browser.error.message : String(browser.error)}</div>}
      <div className="directory-list">
        {browser.data?.parent && <button type="button" onClick={() => setPath(browser.data?.parent || "")}><ArrowUp /><span><b>{t("set.roots.parent")}</b><small>{browser.data.parent}</small></span></button>}
        {(browser.data?.directories || []).map((entry) => <button type="button" key={entry.path} onClick={() => open(entry)}><Folder /><span><b>{entry.name || entry.path}</b><small>{entry.filesystem || entry.path}</small></span></button>)}
      </div>
      {!browser.isLoading && !(browser.data?.directories || []).length && <p className="settings-help">{t("set.roots.emptyDir")}</p>}
      <footer className="sheet-actions"><GlassButton onClick={onClose}>{t("set.roots.cancel")}</GlassButton><GlassButton className="primary" disabled={!browser.data?.path} onClick={() => browser.data?.path && onPick(browser.data.path)}><Check />{t("set.roots.pickCurrent")}</GlassButton></footer>
    </div>
  </Modal>;
}

function RootEditor({ current, roots, onClose }: { current: MediaRoot | null; roots: MediaRoot[]; onClose: () => void }) {
  const t = useT();
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState<RootDraft>(() => current ? { ...current } : newRoot());
  const [picker, setPicker] = useState(false);
  const [confirmPrimary, setConfirmPrimary] = useState(false);
  const [ignoreText, setIgnoreText] = useState((current?.ignore_patterns || []).join("\n"));
  const update = <K extends keyof RootDraft>(key: K, value: RootDraft[K]) => setDraft((valueBefore) => ({ ...valueBefore, [key]: value }));
  const save = useMutation({
    mutationFn: async () => {
      const payload = { ...draft, ignore_patterns: ignoreText.split(/\r?\n/).map((value) => value.trim()).filter(Boolean) };
      if (current) return endpoints.patchMediaRoot(current.id, payload);
      return endpoints.createMediaRoot(payload);
    },
    onSuccess: async () => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["media-roots"] }),
        queryClient.invalidateQueries({ queryKey: ["jobs"] }),
      ]);
      onClose();
    },
  });
  const makePrimary = draft.is_primary && !current?.is_primary && roots.some((root) => root.is_primary);
  const submit = () => makePrimary ? setConfirmPrimary(true) : save.mutate();
  const moveSource = (source: "bangumi" | "tmdb", direction: -1 | 1) => {
    const sources = [...draft.source_priority];
    const index = sources.indexOf(source);
    const next = index + direction;
    if (index < 0 || next < 0 || next >= sources.length) return;
    [sources[index], sources[next]] = [sources[next], sources[index]];
    update("source_priority", sources);
  };
  return <>
    <Modal title={current ? t("set.roots.editTitle") : t("set.roots.addTitle")} className="media-root-modal" onClose={onClose} closeDisabled={save.isPending} wide>
      <div className="media-root-editor">
        <section className="mre-section">
          <h4>{t("set.roots.basicTitle")}</h4>
          <label className="mre-field"><span>{t("set.roots.nameLabel")}</span><input value={draft.name} maxLength={120} onChange={(event) => update("name", event.target.value)} /></label>
          <label className="mre-field root-path-field"><span>{t("set.roots.hostPathLabel")}<SettingsHint label={t("set.roots.hostPathLabel")}>{t("set.help.root")}</SettingsHint></span><div><input value={draft.host_path || ""} readOnly placeholder={t("set.roots.hostPathPlaceholder")} /><GlassButton onClick={() => setPicker(true)}><FolderOpen />{t("set.roots.choose")}</GlassButton></div></label>
          <label className="mre-field"><span>{t("set.roots.qbPathLabel")}<SettingsHint label={t("set.roots.qbPathLabel")}>{t("set.help.qbPath")}</SettingsHint></span><input value={draft.downloader_path || ""} placeholder={draft.is_primary ? "/downloads" : t("set.roots.optionalPlaceholder")} onChange={(event) => update("downloader_path", event.target.value)} /></label>
        </section>
        <section className="mre-section">
          <h4>{t("set.roots.scanTitle")}</h4>
          <div className="root-toggle-row"><label><input type="checkbox" checked={draft.enabled} onChange={(event) => update("enabled", event.target.checked)} />{t("set.roots.enableScan")}</label><label><input type="checkbox" checked={draft.is_primary} disabled={current?.is_primary} onChange={(event) => update("is_primary", event.target.checked)} />{t("set.roots.makePrimary")}<SettingsHint label={t("set.roots.makePrimary")}>{t("set.roots.primaryHelp")}</SettingsHint></label><label><input type="checkbox" checked={draft.scrape_sidecar} onChange={(event) => update("scrape_sidecar", event.target.checked)} />{t("set.roots.scrapeSidecar")}<SettingsHint label={t("set.roots.scrapeSidecar")}>{t("set.help.sidecar")}</SettingsHint></label><label><input type="checkbox" checked={draft.auto_scan_on_change} onChange={(event) => update("auto_scan_on_change", event.target.checked)} />{t("set.roots.autoScan")}<SettingsHint label={t("set.roots.autoScan")}>{t("set.help.autoScan")}</SettingsHint></label></div>
          <div className="root-editor-grid">
            <SettingsSelect label={t("set.roots.layoutLabel")} hint={t("set.help.layout")} ariaLabel={t("set.roots.layoutLabel")} value={draft.layout_mode} options={[{ value: "auto", label: t("set.roots.layoutAuto") }, { value: "library", label: t("set.roots.layoutLibrary") }, { value: "single", label: t("set.roots.layoutSingle") }]} onChange={(next) => update("layout_mode", next as RootDraft["layout_mode"])} />
            <SettingsSelect label={t("set.roots.intervalLabel")} hint={t("set.help.interval")} ariaLabel={t("set.roots.intervalLabel")} value={String(draft.scan_interval_seconds)} options={[{ value: "0", label: t("set.roots.intervalOff") }, { value: "3600", label: t("set.roots.intervalHourly") }, { value: "21600", label: t("set.roots.interval6h") }, { value: "86400", label: t("set.roots.intervalDaily") }, { value: "604800", label: t("set.roots.intervalWeekly") }]} onChange={(next) => update("scan_interval_seconds", Number(next))} />
            <label><span>{t("set.roots.depthLabel")}<SettingsHint label={t("set.roots.depthLabel")}>{t("set.help.depth")}</SettingsHint></span><input type="number" min={1} max={16} value={draft.recursive_depth} onChange={(event) => update("recursive_depth", Number(event.target.value))} /></label>
            <label><span>{t("set.roots.metadataLangLabel")}<SettingsHint label={t("set.roots.metadataLangLabel")}>{t("set.help.metadataLanguage")}</SettingsHint></span><input value={draft.metadata_language} onChange={(event) => update("metadata_language", event.target.value)} /></label>
          </div>
        </section>
        <section className="mre-section source-priority"><h4>{t("set.roots.sourcePriorityTitle")}<SettingsHint label={t("set.roots.sourcePriorityTitle")}>{t("set.help.sources")}</SettingsHint></h4>{draft.source_priority.map((source, index) => <div key={source}><b>{index + 1}. {source === "bangumi" ? "Bangumi" : "TMDB"}</b><span><button type="button" disabled={index === 0} onClick={() => moveSource(source, -1)} aria-label={t("set.roots.moveUp")}><ArrowUp /></button><button type="button" disabled={index === draft.source_priority.length - 1} onClick={() => moveSource(source, 1)} aria-label={t("set.roots.moveDown")}><ArrowDown /></button><button type="button" onClick={() => update("source_priority", draft.source_priority.filter((value) => value !== source))}>{t("set.roots.disableSource")}</button></span></div>)}
          {(["bangumi", "tmdb"] as const).filter((source) => !draft.source_priority.includes(source)).map((source) => <button type="button" key={source} onClick={() => update("source_priority", [...draft.source_priority, source])}><Plus />{t("set.roots.enableSource", { source: source === "bangumi" ? "Bangumi" : "TMDB" })}</button>)}
        </section>
        <label className="mre-field"><span>{t("set.roots.ignoreLabel")}<SettingsHint label={t("set.roots.ignoreLabel")}>{t("set.help.ignore")}</SettingsHint></span><textarea rows={4} value={ignoreText} placeholder={t("set.roots.ignorePlaceholder")} onChange={(event) => setIgnoreText(event.target.value)} /></label>
        {save.error && <div className="form-error">{save.error instanceof Error ? save.error.message : String(save.error)}</div>}
        <footer className="sheet-actions"><GlassButton onClick={onClose}>{t("set.roots.cancel")}</GlassButton><GlassButton className="primary" disabled={save.isPending || !draft.name.trim() || !draft.host_path || !draft.source_priority.length || (draft.is_primary && !draft.downloader_path?.trim())} onClick={submit}>{save.isPending ? t("set.roots.saving") : t("set.roots.saveButton")}</GlassButton></footer>
      </div>
    </Modal>
    {picker && <DirectoryPicker initialPath={draft.host_path || ""} onClose={() => setPicker(false)} onPick={(path) => { update("host_path", path); setPicker(false); }} />}
    {confirmPrimary && <Modal title={t("set.roots.switchPrimaryTitle")} onClose={() => setConfirmPrimary(false)}><p>{t("set.roots.switchPrimaryIntro")}{draft.name}{t("set.roots.switchPrimaryTail")}</p><div className="sheet-actions"><GlassButton onClick={() => setConfirmPrimary(false)}>{t("set.roots.backCheck")}</GlassButton><GlassButton className="primary" onClick={() => { setConfirmPrimary(false); save.mutate(); }}>{t("set.roots.confirmSwitch")}</GlassButton></div></Modal>}
  </>;
}


// 共享名选项类型见 ../lib/smbSharePicker (SmbShareOption)。

function SmbRootEditor({ roots, onClose }: { roots: MediaRoot[]; onClose: () => void }) {
  const t = useT();
  const queryClient = useQueryClient();
  const [step, setStep] = useState<"connection" | "settings">("connection");
  const [draft, setDraft] = useState<RootDraft>(() => ({ ...newRoot(), name: tNow("set.roots.smbDefaultName") }));
  const [smb, setSmb] = useState({ server: "", username: "", password: "", domain: "", vers: "auto" });
  const [selectedShares, setSelectedShares] = useState<string[]>([]);
  const [manualShareText, setManualShareText] = useState("");
  const [ignoreText, setIgnoreText] = useState("");
  const [confirmPrimary, setConfirmPrimary] = useState(false);
  const update = <K extends keyof RootDraft>(key: K, value: RootDraft[K]) => setDraft((before) => ({ ...before, [key]: value }));
  const updateSmb = (key: keyof typeof smb, value: string) => setSmb((before) => ({ ...before, [key]: value }));

  // 批量挂载状态: 逐个共享调用创建, 已成功的记录下来, 重试只补失败的。
  const [addStatus, setAddStatus] = useState<{ running: boolean; succeeded: string[]; failed: { share: string; error: string }[] }>({ running: false, succeeded: [], failed: [] });

  const runAdd = async () => {
    const targets = shareCreationQueue(selectedShares, addStatus.succeeded);
    if (!targets.length) return;
    setAddStatus({ running: true, succeeded: addStatus.succeeded, failed: [] });
    const succeeded: string[] = [];
    const failed: { share: string; error: string }[] = [];
    const multiple = selectedShares.length > 1;
    for (const share of targets) {
      try {
        await endpoints.createSmbMediaRoot({
          ...draft,
          make_primary: smbMakePrimary(selectedShares, draft.is_primary),
          name: smbRootName(draft.name, share, multiple),
          ignore_patterns: ignoreText.split(/\r?\n/).map((value) => value.trim()).filter(Boolean),
          server: smb.server.trim(),
          username: smb.username.trim(),
          password: smb.password,
          domain: smb.domain.trim(),
          vers: smb.vers,
          share,
        });
        succeeded.push(share);
      } catch (reason) {
        failed.push({ share, error: reason instanceof Error ? reason.message : String(reason) });
      }
      setAddStatus({ running: true, succeeded: [...succeeded], failed: [...failed] });
    }
    setAddStatus({ running: false, succeeded, failed });
    if (!failed.length) {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["media-roots"] }),
        queryClient.invalidateQueries({ queryKey: ["jobs"] }),
      ]);
      onClose();
    }
  };

  // 共享名自动发现: 连接信息每次变化后去抖 2 秒(期间任意输入都会重置
  // 计时), 到期只拉取一次; 凭据未就绪或手动输入模式下不自动拉取。
  const [shares, setShares] = useState<SmbShareOption[]>([]);
  const [shareState, setShareState] = useState<"idle" | "loading" | "ready" | "error">("idle");
  const [shareError, setShareError] = useState("");
  const [manualShare, setManualShare] = useState(false);
  const fetchedFor = useRef("");
  const fetchGen = useRef(0);
  const credentialsReady = smb.server.trim() && smb.username.trim() && smb.password;
  const fetchShares = (target: string, user: string, pass: string, domain: string) => {
    const generation = ++fetchGen.current;
    setShareState("loading");
    setShareError("");
    api<{ ok: boolean; shares: SmbShareOption[] }>("/api/v1/media-roots/smb/shares", { method: "POST", body: JSON.stringify({ server: target, username: user, password: pass, domain }) })
      .then((data) => {
        if (generation !== fetchGen.current) return;
        setShares(data.shares || []);
        setShareState("ready");
        fetchedFor.current = `${target}|${user}|${pass}|${domain}`;
      })
      .catch((reason) => {
        if (generation !== fetchGen.current) return;
        setShareState("error");
        setShareError(reason instanceof Error ? reason.message : String(reason));
        setManualShare(true);
        fetchedFor.current = "";
      });
  };
  useEffect(() => {
    if (step !== "connection" || manualShare) return;
    if (!credentialsReady) return;
    const signature = `${smb.server.trim()}|${smb.username.trim()}|${smb.password}|${smb.domain.trim()}`;
    if (signature === fetchedFor.current) return;
    const timer = window.setTimeout(() => {
      fetchShares(smb.server.trim(), smb.username.trim(), smb.password, smb.domain.trim());
    }, 2_000);
    return () => window.clearTimeout(timer);
  }, [smb.server, smb.username, smb.password, smb.domain, credentialsReady, manualShare, step]);

  const shareOptions = mergeShareOptions(shares, selectedShares);
  const acceptManualShare = () => {
    const result = addManualShare(selectedShares, manualShareText);
    if (result.accepted) setManualShareText("");
    setSelectedShares(result.selected);
  };

  const moveSource = (source: "bangumi" | "tmdb", direction: -1 | 1) => {
    const sources = [...draft.source_priority];
    const index = sources.indexOf(source);
    const next = index + direction;
    if (index < 0 || next < 0 || next >= sources.length) return;
    [sources[index], sources[next]] = [sources[next], sources[index]];
    update("source_priority", sources);
  };

  const connectionReady = draft.name.trim() && smb.server.trim() && smb.username.trim() && smb.password && selectedShares.length > 0;
  const multipleShares = selectedShares.length > 1;
  const primaryLocked = multipleShares;
  const makePrimary = smbMakePrimary(selectedShares, draft.is_primary) && roots.some((root: MediaRoot) => root.is_primary);
  const submit = () => makePrimary ? setConfirmPrimary(true) : void runAdd();

  return <>
    <Modal title={t("set.roots.smbAddTitle")} className="media-root-modal" onClose={onClose} closeDisabled={addStatus.running} wide>
      <div className="media-root-editor">
        {step === "connection" && <>
          <label><span>{t("set.roots.nameLabel")}</span><input value={draft.name} maxLength={120} onChange={(event) => update("name", event.target.value)} /></label>
          <label><span>{t("set.roots.serverAddress")}<SettingsHint label={t("set.roots.serverAddress")}>{t("set.roots.step1Help")}</SettingsHint></span><input value={smb.server} placeholder={t("set.roots.serverAddressPlaceholder")} onChange={(event) => updateSmb("server", event.target.value.trim())} /></label>
          <label><span>{t("set.roots.usernameLabel")}</span><input value={smb.username} autoComplete="off" onChange={(event) => updateSmb("username", event.target.value.trim())} /></label>
          <label><span>{t("set.roots.passwordLabel")}</span><input type="password" value={smb.password} autoComplete="new-password" onChange={(event) => updateSmb("password", event.target.value)} /></label>
          <label><span>{t("set.roots.domainLabel")}<SettingsHint label={t("set.roots.domainLabel")}>{t("set.help.smbDomain")}</SettingsHint></span><input value={smb.domain} onChange={(event) => updateSmb("domain", event.target.value.trim())} /></label>
          <div className="settings-field"><span>{t("set.roots.shareName")}</span>
            {shareState === "loading" && <p className="settings-help">{t("set.roots.fetchingShares")}</p>}
            {shareState === "error" && <div className="form-error">{shareError}</div>}
            {shareState === "ready" && shares.length === 0 && selectedShares.length === 0 && <p className="settings-help">{t("set.roots.noShares")}</p>}
            {(shareOptions.length > 0 || selectedShares.length > 0) && <div className="smb-share-picker">
              {shareOptions.map((share) => {
                const active = selectedShares.includes(share.name);
                return <button key={share.name} type="button" className={active ? "active" : ""} aria-pressed={active} title={active ? t("set.roots.deselectHint") : t("set.roots.selectHint")} onClick={() => setSelectedShares((before) => toggleShare(before, share.name))}><b>{share.name}</b>{share.comment && <small>{share.comment}</small>}</button>;
              })}
            </div>}
            {selectedShares.length > 0 && <p className="smb-share-summary" role="status">{t("set.roots.selectedShares", { count: selectedShares.length, names: selectedShares.join("、") })}{multipleShares ? t("set.roots.batchSuffix") : ""}</p>}
            {(manualShare || !credentialsReady) && <div className="smb-manual-row"><input value={manualShareText} placeholder={t("set.roots.manualSharePlaceholder")} onChange={(event) => setManualShareText(event.target.value)} onKeyDown={(event) => { if (event.key === "Enter") { event.preventDefault(); acceptManualShare(); } }} /><button type="button" className="link-like" onClick={acceptManualShare}>{t("set.roots.addShare")}</button></div>}
            {credentialsReady && shareState === "ready" && !manualShare && <button type="button" className="link-like" onClick={() => setManualShare(true)}>{t("set.roots.manualShareButton")}</button>}
            {credentialsReady && manualShare && <button type="button" className="link-like" onClick={() => { setManualShare(false); fetchShares(smb.server.trim(), smb.username.trim(), smb.password, smb.domain.trim()); }}>{t("set.roots.refetchShares")}</button>}
          </div>
          <SettingsSelect label={t("set.roots.smbVersionLabel")} ariaLabel={t("set.roots.smbVersionLabel")} value={smb.vers} options={[{ value: "auto", label: t("set.roots.smbAuto") }, { value: "3.0", label: "SMB 3.0" }, { value: "3.1.1", label: "SMB 3.1.1" }, { value: "2.1", label: "SMB 2.1" }]} onChange={(next) => updateSmb("vers", next)} />
          <footer className="sheet-actions"><GlassButton onClick={onClose}>{t("set.roots.cancel")}</GlassButton><GlassButton className="primary" disabled={!connectionReady || addStatus.running} onClick={() => setStep("settings")}>{t("set.roots.nextScanSettings")}</GlassButton></footer>
        </>}
        {step === "settings" && <>
          <p className="settings-help">{t("set.roots.step2Help", { target: `${smb.server}/${selectedShares.join("、")}` })}{multipleShares ? t("set.roots.batchCreateSuffix", { count: selectedShares.length }) : ""}</p>
          <label><span>{t("set.roots.nameLabel")}</span><input value={draft.name} maxLength={120} onChange={(event) => update("name", event.target.value)} /></label>
          <label><span>{t("set.roots.qbPathLabel")}<SettingsHint label={t("set.roots.qbPathLabel")}>{t("set.help.qbPath")}</SettingsHint></span><input value={draft.downloader_path || ""} placeholder={draft.is_primary ? "/downloads" : t("set.roots.optionalPlaceholder")} onChange={(event) => update("downloader_path", event.target.value)} /></label>
          <div className="root-toggle-row"><label><input type="checkbox" checked={draft.enabled} onChange={(event) => update("enabled", event.target.checked)} />{t("set.roots.enableScan")}</label><label><input type="checkbox" checked={draft.is_primary && !primaryLocked} disabled={primaryLocked} title={primaryLocked ? t("set.roots.primaryLockedHint") : undefined} onChange={(event) => update("is_primary", event.target.checked)} />{t("set.roots.makePrimary")}<SettingsHint label={t("set.roots.makePrimary")}>{t("set.roots.primaryHelp")}</SettingsHint></label><label><input type="checkbox" checked={draft.scrape_sidecar} onChange={(event) => update("scrape_sidecar", event.target.checked)} />{t("set.roots.scrapeSidecar")}<SettingsHint label={t("set.roots.scrapeSidecar")}>{t("set.help.sidecar")}</SettingsHint></label><label><input type="checkbox" checked={draft.auto_scan_on_change} onChange={(event) => update("auto_scan_on_change", event.target.checked)} />{t("set.roots.autoScan")}<SettingsHint label={t("set.roots.autoScan")}>{t("set.help.autoScan")}</SettingsHint></label></div>
          {primaryLocked && <p className="settings-help">{t("set.roots.primaryLockedHelp")}</p>}
          <div className="root-editor-grid">
            <SettingsSelect label={t("set.roots.layoutLabel")} hint={t("set.help.layout")} ariaLabel={t("set.roots.layoutLabel")} value={draft.layout_mode} options={[{ value: "auto", label: t("set.roots.layoutAuto") }, { value: "library", label: t("set.roots.layoutLibrary") }, { value: "single", label: t("set.roots.layoutSingle") }]} onChange={(next) => update("layout_mode", next as RootDraft["layout_mode"])} />
            <SettingsSelect label={t("set.roots.intervalLabel")} hint={t("set.help.interval")} ariaLabel={t("set.roots.intervalLabel")} value={String(draft.scan_interval_seconds)} options={[{ value: "0", label: t("set.roots.intervalOff") }, { value: "3600", label: t("set.roots.intervalHourly") }, { value: "21600", label: t("set.roots.interval6h") }, { value: "86400", label: t("set.roots.intervalDaily") }, { value: "604800", label: t("set.roots.intervalWeekly") }]} onChange={(next) => update("scan_interval_seconds", Number(next))} />
            <label><span>{t("set.roots.depthLabel")}<SettingsHint label={t("set.roots.depthLabel")}>{t("set.help.depth")}</SettingsHint></span><input type="number" min={1} max={16} value={draft.recursive_depth} onChange={(event) => update("recursive_depth", Number(event.target.value))} /></label>
            <label><span>{t("set.roots.metadataLangLabel")}<SettingsHint label={t("set.roots.metadataLangLabel")}>{t("set.help.metadataLanguage")}</SettingsHint></span><input value={draft.metadata_language} onChange={(event) => update("metadata_language", event.target.value)} /></label>
          </div>
          <section className="source-priority"><h3>{t("set.roots.sourcePriorityTitle")}<SettingsHint label={t("set.roots.sourcePriorityTitle")}>{t("set.help.sources")}</SettingsHint></h3>{draft.source_priority.map((source, index) => <div key={source}><b>{index + 1}. {source === "bangumi" ? "Bangumi" : "TMDB"}</b><span><button type="button" disabled={index === 0} onClick={() => moveSource(source, -1)} aria-label={t("set.roots.moveUp")}><ArrowUp /></button><button type="button" disabled={index === draft.source_priority.length - 1} onClick={() => moveSource(source, 1)} aria-label={t("set.roots.moveDown")}><ArrowDown /></button><button type="button" onClick={() => update("source_priority", draft.source_priority.filter((value) => value !== source))}>{t("set.roots.disableSource")}</button></span></div>)}
            {(["bangumi", "tmdb"] as const).filter((source) => !draft.source_priority.includes(source)).map((source) => <button type="button" key={source} onClick={() => update("source_priority", [...draft.source_priority, source])}><Plus />{t("set.roots.enableSource", { source: source === "bangumi" ? "Bangumi" : "TMDB" })}</button>)}
          </section>
          <label><span>{t("set.roots.ignoreLabel")}<SettingsHint label={t("set.roots.ignoreLabel")}>{t("set.help.ignore")}</SettingsHint></span><textarea rows={4} value={ignoreText} placeholder={t("set.roots.ignorePlaceholder")} onChange={(event) => setIgnoreText(event.target.value)} /></label>
          {addStatus.running && <p className="settings-help" role="status">{t("set.roots.mountingProgress", { current: Math.min(addStatus.succeeded.length + addStatus.failed.length + 1, selectedShares.length), total: selectedShares.length })}</p>}
          {addStatus.failed.length > 0 && <div className="form-error">{addStatus.failed.map((item) => <div key={item.share}>{item.share}：{item.error}</div>)}{addStatus.succeeded.length > 0 && <div>{t("set.roots.retryHint")}</div>}</div>}
          <footer className="sheet-actions"><GlassButton onClick={() => setStep("connection")}>{t("set.roots.back")}</GlassButton><GlassButton className="primary" disabled={addStatus.running || !draft.name.trim()} onClick={submit}>{addStatus.running ? t("set.roots.mounting") : addStatus.failed.length > 0 ? t("set.roots.retryFailed", { count: addStatus.failed.length }) : multipleShares ? t("set.roots.addMultiple", { count: selectedShares.length }) : t("set.roots.addButton")}</GlassButton></footer>
        </>}
      </div>
    </Modal>
    {step === "settings" && confirmPrimary && <Modal title={t("set.roots.switchPrimaryTitle")} onClose={() => setConfirmPrimary(false)}><p>{t("set.roots.switchPrimarySmbBody")}</p><div className="sheet-actions"><GlassButton onClick={() => setConfirmPrimary(false)}>{t("set.roots.backCheck")}</GlassButton><GlassButton className="primary" disabled={addStatus.running} onClick={() => { setConfirmPrimary(false); runAdd(); }}>{t("set.roots.confirmSwitch")}</GlassButton></div></Modal>}
  </>;
}


export default function MediaRootsPanel() {
  const t = useT();
  const queryClient = useQueryClient();
  const roots = useQuery({ queryKey: ["media-roots"], queryFn: endpoints.mediaRoots });
  const [editing, setEditing] = useState<MediaRoot | null | undefined>(undefined);
  const [remove, setRemove] = useState<MediaRoot | null>(null);
  const [smbAdding, setSmbAdding] = useState(false);
  const list = roots.data?.items || [];
  const validation = useMutation({ mutationFn: endpoints.validateMediaRoot });
  const mutation = useMutation({
    mutationFn: async ({ action, root }: { action: "scan" | "full" | "delete" | "mount" | "unmount"; root: MediaRoot }) => {
      if (action === "scan") return endpoints.scanMediaRoot(root.id, false);
      if (action === "full") return endpoints.scanMediaRoot(root.id, true);
      if (action === "mount") return endpoints.smbMediaRootMount(root.id);
      if (action === "unmount") return endpoints.smbMediaRootUnmount(root.id);
      return endpoints.deleteMediaRoot(root.id);
    },
    onSuccess: async (_result, { action, root }) => {
      if (action !== "scan" && action !== "full" && validation.variables === root.id) validation.reset();
      setRemove(null);
      await queryClient.invalidateQueries({ queryKey: ["media-roots"] });
      await queryClient.invalidateQueries({ queryKey: ["jobs"] });
    },
  });
  const statusText = (root: MediaRoot) => root.status === "scanning" ? t("set.roots.statusScanning") : root.status === "online" ? t("set.roots.statusOnline") : root.status === "offline" ? t("set.roots.statusOffline") : t("set.roots.statusPending");
  return <section className="media-roots-panel">
    <header><div><h2>{t("set.roots.title")}<SettingsHint label={t("set.roots.title")}>{t("set.roots.desc")}</SettingsHint></h2></div><div className="media-root-add-actions"><GlassButton onClick={() => setSmbAdding(true)}><Plug />{t("set.roots.addSmb")}</GlassButton><GlassButton className="primary" onClick={() => setEditing(null)}><Plus />{t("set.roots.addRoot")}</GlassButton></div></header>
    {roots.isLoading && <Skeleton lines={5} />}
    {roots.error && <div className="form-error">{roots.error instanceof Error ? roots.error.message : String(roots.error)}</div>}
    <div className="media-root-list">{list.map((root) => {
      const selected = validation.variables === root.id;
      const result = selected ? validation.data : undefined;
      const validationError = validation.isError || result?.ok === false;
      const smb = smbMountPresentation(root.smb_status);
      const smbStatus = smb.canChangeMount && result?.enabled !== false && result?.smb_mount_verified === false
        ? t("set.roots.smbMountError") : smb.label;
      return <article key={root.id} className={`${root.status} ${root.is_primary ? "primary" : ""}`}>
        <div className="media-root-icon"><HardDrive /></div>
        <div className="media-root-main">
          <div>
            <strong>{root.name}</strong>
            {root.is_primary && <span><Star fill="currentColor" />{t("set.roots.primaryBadge")}</span>}
            {root.mount_type === "smb" && <span className="smb-badge">{smbStatus}</span>}
            <em>{statusText(root)}</em>
          </div>
          <p>{root.host_path}</p>
          <small>{t("set.roots.lastScanPrefix")}{timeLabel(root.last_scan_at)} · {root.scan_interval_seconds ? t("set.roots.intervalHours", { n: Math.round(root.scan_interval_seconds / 3600) }) : t("set.roots.scheduleOff")}</small>
          {root.last_error && <small className="root-error">{root.last_error}</small>}
          {selected && <small role="status" className={`root-validation${validationError ? " root-error" : ""}`}>
            {validation.isPending && t("set.roots.validating")}
            {validation.error?.message}
            {result && mediaRootDiagnosticMessage(result, root.is_primary)}
          </small>}
        </div>
        <div className="media-root-actions">
          {root.mount_type === "smb" && (root.smb_status?.mounted
            ? <button type="button" title={t("set.roots.unmountSmb")} onClick={() => mutation.mutate({ action: "unmount", root })}><PlugZap /></button>
            : <button type="button" title={t("set.roots.remountSmb")} disabled={!smb.canChangeMount} onClick={() => mutation.mutate({ action: "mount", root })}><Plug /></button>)}
          <button type="button" title={t("set.roots.validateTitle")} disabled={validation.isPending} onClick={() => validation.mutate(root.id)}><Check /></button>
          <button type="button" title={t("set.roots.incrementalScan")} onClick={() => mutation.mutate({ action: "scan", root })}><ScanSearch /></button>
          <button type="button" title={t("set.roots.fullScan")} onClick={() => mutation.mutate({ action: "full", root })}><RefreshCw /></button>
          <button type="button" title={t("set.roots.edit")} onClick={() => setEditing(root)}><Pencil /></button>
          <button type="button" title={t("set.roots.remove")} disabled={root.is_primary} onClick={() => setRemove(root)}><Trash2 /></button>
        </div>
      </article>;
    })}</div>
    {!roots.isLoading && list.length === 0 && <p className="settings-help">{t("set.roots.empty")}</p>}
    {mutation.error && <div className="form-error">{mutation.error instanceof Error ? mutation.error.message : String(mutation.error)}</div>}
    {editing !== undefined && <RootEditor current={editing} roots={list} onClose={() => {
      if (editing && validation.variables === editing.id) validation.reset();
      setEditing(undefined);
    }} />}
    {smbAdding && <SmbRootEditor roots={list} onClose={() => setSmbAdding(false)} />}
    {remove && <Modal title={t("set.roots.removeTitle")} onClose={() => setRemove(null)}><p>{t("set.roots.removeBody")}{remove.mount_type === "smb" ? t("set.roots.removeSmbTail") : ""}</p><div className="sheet-actions"><GlassButton onClick={() => setRemove(null)}>{t("set.roots.cancel")}</GlassButton><GlassButton className="danger" disabled={mutation.isPending} onClick={() => mutation.mutate({ action: "delete", root: remove })}>{t("set.roots.confirmRemove")}</GlassButton></div></Modal>}
  </section>;
}
