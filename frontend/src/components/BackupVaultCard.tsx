import { SettingsHint } from "./SettingsHint";
import { useRef, useState } from "react";
import { tNow, useT } from "../i18n";
import { GlassButton } from "./Ui";
import {
  BACKUP_TABLE_LABELS,
  exportBackupBundle,
  importBackupBundle,
  inspectBackupBundle,
  type BackupImportResult,
  type BackupSummary,
} from "../lib/backupVault";

const MIN_PASSWORD = 8;

/** 管理员全量备份卡：加密导出全部状态 / 在新设备导入恢复。 */
export default function BackupVaultCard() {
  const t = useT();
  const [exportPassword, setExportPassword] = useState("");
  const [exportConfirm, setExportConfirm] = useState("");
  const [exporting, setExporting] = useState(false);
  const [exportNote, setExportNote] = useState("");
  const [error, setError] = useState("");

  const fileInput = useRef<HTMLInputElement | null>(null);
  const [bundleFile, setBundleFile] = useState<File | null>(null);
  const [importPassword, setImportPassword] = useState("");
  const [stage, setStage] = useState<"idle" | "inspecting" | "ready" | "importing" | "done">("idle");
  const [summary, setSummary] = useState<BackupSummary | null>(null);
  const [result, setResult] = useState<BackupImportResult | null>(null);
  const [confirmed, setConfirmed] = useState(false);

  const exportMismatch = exportPassword.length >= MIN_PASSWORD && exportConfirm.length > 0 && exportPassword !== exportConfirm;
  const exportReady = exportPassword.length >= MIN_PASSWORD && exportPassword === exportConfirm && !exporting;

  const runExport = async () => {
    setError("");
    setExportNote("");
    setExporting(true);
    try {
      const { blob, filename } = await exportBackupBundle(exportPassword);
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = filename;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(url);
      setExportNote(tNow("set.bak.exported", { filename, size: (blob.size / 1024 / 1024).toFixed(1) }));
      setExportPassword("");
      setExportConfirm("");
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : tNow("set.bak.exportFailed"));
    } finally {
      setExporting(false);
    }
  };

  const pickFile = (file: File | null) => {
    setBundleFile(file);
    setSummary(null);
    setResult(null);
    setConfirmed(false);
    setStage(file ? "idle" : "idle");
    setError("");
  };

  const runInspect = async () => {
    if (!bundleFile) return;
    setError("");
    setStage("inspecting");
    try {
      const info = await inspectBackupBundle(bundleFile, importPassword);
      setSummary(info);
      setStage("ready");
    } catch (exc) {
      setStage("idle");
      setError(exc instanceof Error ? exc.message : tNow("set.bak.inspectFailed"));
    }
  };

  const runImport = async () => {
    if (!bundleFile || !confirmed) return;
    setError("");
    setStage("importing");
    try {
      const outcome = await importBackupBundle(bundleFile, importPassword);
      setResult(outcome);
      setStage("done");
    } catch (exc) {
      setStage("ready");
      setError(exc instanceof Error ? exc.message : tNow("set.bak.importFailed"));
    }
  };

  const busy = exporting || stage === "inspecting" || stage === "importing";
  const inspectReady = bundleFile !== null && importPassword.length > 0 && !busy;
  const counts = Object.entries(summary?.tables || {});

  return <section className="media-roots-panel" aria-label={t("set.bak.aria")}>
    <header><div><h2>{t("set.bak.title")}<SettingsHint label={t("set.bak.title")}>{t("set.bak.desc")}</SettingsHint></h2></div></header>
    <div className="settings-form">
      <h3 className="preference-heading">{t("set.bak.exportTitle")}<SettingsHint label={t("set.bak.exportTitle")}>{t("set.help.backupPassword")}</SettingsHint></h3>
      <label className="settings-field">
        <span>{t("set.bak.exportPasswordLabel", { min: MIN_PASSWORD })}</span>
        <input type="password" autoComplete="new-password" value={exportPassword} disabled={exporting} onChange={(event) => setExportPassword(event.target.value)} />
      </label>
      <label className="settings-field">
        <span>{t("set.bak.confirmPasswordLabel")}</span>
        <input type="password" autoComplete="new-password" value={exportConfirm} disabled={exporting} onChange={(event) => setExportConfirm(event.target.value)} />
      </label>
      {exportMismatch && <p className="form-error" role="alert">{t("set.bak.mismatch")}</p>}
      {exportPassword.length > 0 && exportPassword.length < MIN_PASSWORD && <p className="settings-help">{t("set.bak.tooShort", { min: MIN_PASSWORD })}</p>}
      <GlassButton className="primary" disabled={!exportReady} onClick={() => { void runExport(); }}>{exporting ? t("set.bak.exporting") : t("set.bak.exportButton")}</GlassButton>
      {exportNote && <p className="success-note" role="status">{exportNote}</p>}

      <h3 className="preference-heading">{t("set.bak.importTitle")}<SettingsHint label={t("set.bak.importTitle")}>{t("set.help.import")}</SettingsHint></h3>
      <label className="settings-field">
        <span>{t("set.bak.fileLabel")}</span>
        <input ref={fileInput} type="file" accept=".anipbk,application/octet-stream" disabled={busy || stage === "done"} onChange={(event) => pickFile(event.target.files?.[0] ?? null)} />
      </label>
      <label className="settings-field">
        <span>{t("set.bak.importPasswordLabel")}</span>
        <input type="password" autoComplete="off" value={importPassword} disabled={busy || stage === "done"} onChange={(event) => { setImportPassword(event.target.value); setSummary(null); setStage("idle"); }} />
      </label>
      <GlassButton disabled={!inspectReady || stage === "done"} onClick={() => { void runInspect(); }}>{stage === "inspecting" ? t("set.bak.inspecting") : t("set.bak.inspectButton")}</GlassButton>

      {summary && stage !== "done" && <div className="openlist-settings">
        <div className="preference-heading"><div><h3>{t("set.bak.confirmTitle")}</h3><p>{t("set.bak.summaryMeta", { created: summary.created_at || t("set.bak.unknown"), version: summary.app_version || t("set.bak.unknown"), files: (summary.secret_files || []).length })}</p></div></div>
        {counts.length > 0 && <ul>
          {counts.map(([table, count]) => <li key={table}>{t("set.bak.tableLine", { table: BACKUP_TABLE_LABELS[table] ? t(BACKUP_TABLE_LABELS[table]) : table, count })}</li>)}
        </ul>}
        <p className="settings-help">{t("set.bak.overwriteWarning")}</p>
        <label className="settings-field">
          <span><input type="checkbox" checked={confirmed} disabled={stage === "importing"} onChange={(event) => setConfirmed(event.target.checked)} />{t("set.bak.confirmOverwrite")}</span>
        </label>
        <GlassButton className="primary" disabled={!confirmed || busy} onClick={() => { void runImport(); }}>{stage === "importing" ? t("set.bak.importing") : t("set.bak.importButton")}</GlassButton>
      </div>}

      {result && stage === "done" && <div className="openlist-settings">
        <div className="preference-heading"><div><h3>{t("set.bak.doneTitle")}</h3><p>{t("set.bak.doneMeta", { created: result.created_at || t("set.bak.unknown"), files: (result.secret_files || []).length })}</p></div></div>
        <p className="success-note" role="status">{t("set.bak.importedAll")}<strong>{t("set.bak.restartNow")}</strong>{t("set.bak.loginAfterRestart")}</p>
        {result.safety_backup && <p className="settings-help">{t("set.bak.safetyBackup", { path: result.safety_backup })}</p>}
      </div>}

      {error && <p className="form-error" role="alert">{error}</p>}
      {stage !== "done" && <p className="settings-help">{t("set.bak.securityWarning")}</p>}
    </div>
  </section>;
}
