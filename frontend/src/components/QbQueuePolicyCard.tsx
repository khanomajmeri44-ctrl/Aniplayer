import { SettingsHint } from "./SettingsHint";
import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type { MessageKey } from "../i18n";
import { tNow, useT } from "../i18n";
import { GlassButton } from "./Ui";
import { SettingsToggle } from "./SettingsControls";
import { QB_QUEUE_POLICY_QUERY_KEY as queryKey, QB_QUEUE_FIELDS, readQbQueuePolicy, saveQbQueuePolicy, type QbQueueField, type QbQueuePreferences, type QbLegacyReport, QbQueueReadError } from "../lib/qbQueuePolicy";

const labels: Record<QbQueueField, MessageKey> = {
  queueing_enabled: "set.qbq.field.enableQueue",
  dont_count_slow_torrents: "set.qbq.field.slowExclude",
  slow_torrent_dl_rate_threshold: "set.qbq.field.slowDlThreshold",
  slow_torrent_ul_rate_threshold: "set.qbq.field.slowUlThreshold",
  slow_torrent_inactive_timer: "set.qbq.field.slowTimer",
};
const isBoolean = (field: QbQueueField) => field === "queueing_enabled" || field === "dont_count_slow_torrents";

/** Dedicated explicit save: these preferences never enter the services form. */
export default function QbQueuePolicyCard({ onDirtyChange }: { onDirtyChange?: (dirty: boolean) => void }) {
  const t = useT();
  const client = useQueryClient();
  const dirtyCallback = useRef(onDirtyChange);
  useEffect(() => { dirtyCallback.current = onDirtyChange; }, [onDirtyChange]);
  const query = useQuery({ queryKey, queryFn: ({ signal }) => readQbQueuePolicy(signal), retry: false, refetchOnWindowFocus: false, staleTime: 0, refetchOnMount: "always" });
  const [drafts, setDrafts] = useState<Partial<Record<QbQueueField, boolean | string>>>({});
  const [note, setNote] = useState("");
  const data = query.data;
  const supported = (field: QbQueueField) => {
    const value = data?.preferences[field];
    return Boolean(data?.supported_fields.includes(field)) && (isBoolean(field)
      ? typeof value === "boolean"
      : typeof value === "number" && Number.isSafeInteger(value) && value >= 0);
  };
  const delta: QbQueuePreferences = {};
  let invalid = false;
  let unavailableDraft = false;
  for (const field of QB_QUEUE_FIELDS) {
    if (!Object.hasOwn(drafts, field)) continue;
    if (!supported(field)) { unavailableDraft = true; continue; }
    const value = drafts[field];
    if (isBoolean(field)) {
      if (value !== data?.preferences[field]) delta[field] = value as boolean;
    } else {
      const text = String(value);
      const numeric = Number(text);
      if (!/^\d+$/.test(text) || !Number.isSafeInteger(numeric) || numeric <= 0) invalid = true;
      else if (numeric !== data?.preferences[field]) delta[field] = numeric;
    }
  }
  const save = useMutation({
    mutationFn: () => saveQbQueuePolicy(delta),
    onSuccess: (actual) => {
      client.setQueryData(queryKey, actual);
      setDrafts({});
      setNote(tNow("set.qbq.saved"));
    },
  });
  const update = (field: QbQueueField, value: string | boolean) => {
    setDrafts((previous) => ({ ...previous, [field]: value })); setNote(""); save.reset();
  };
  const busy = query.isFetching || save.isPending;
  const dirty = Object.keys(delta).length > 0 || invalid || unavailableDraft;
  useEffect(() => { if (query.isFetching) setNote(""); }, [query.isFetching]);
  useEffect(() => { dirtyCallback.current?.(dirty); }, [dirty]);
  useEffect(() => () => dirtyCallback.current?.(false), []);
  const history = query.isError
    ? query.error instanceof QbQueueReadError && query.error.legacyReport ? query.error.legacyReport
      : data && { legacy_query_status: "unavailable" as const, legacy_managed_paused: data.legacy_managed_paused.map((item) => ({ ...item, status: "unknown" as const })) }
    : data;
  const reload = async () => {
    setNote(""); save.reset();
    const result = await query.refetch();
    if (result.isSuccess) setDrafts({});
  };
  return <section className="media-roots-panel" aria-label={t("set.qbq.aria")}>
    <header><div><h2>{t("set.qbq.title")}<SettingsHint label={t("set.qbq.title")}>{t("set.qbq.desc")}</SettingsHint></h2></div></header>
    {query.isFetching && <p role="status">{t("set.qbq.reading")}</p>}
    {query.isError && <p className="form-error" role="alert">{t("set.qbq.readError")}</p>}
    {data && <div className="settings-form">
      {!query.isError && data.queue_enabled === false && <p className="form-error" role="status">{t("set.qbq.queueDisabled")}</p>}
      {!query.isError && data.queue_enabled === null && <p className="settings-help">{t("set.qbq.queueUnknown")}</p>}
      {QB_QUEUE_FIELDS.map((field) => {
        const available = supported(field);
        const value = drafts[field] ?? (available ? data.preferences[field] : undefined);
        if (isBoolean(field)) {
          return <SettingsToggle key={field} label={t(labels[field])} hint={field === "queueing_enabled" ? t("set.qbq.desc") : t("set.help.slow")} checked={value === true} disabled={!available || busy || query.isError} description={!available ? t("set.qbq.notAvailable") : undefined} onChange={(checked) => update(field, checked)} />;
        }
        return <label key={field} className="settings-field" data-setting-label={t(labels[field])}>
          <span>{t(labels[field])}<SettingsHint label={t(labels[field])}>{t("set.qbq.unitsHelp")}</SettingsHint></span><input type="number" aria-label={t(labels[field])} min="1" step="1" inputMode="numeric" disabled={!available || busy || query.isError} value={value === undefined ? "" : String(value)} onChange={(event) => update(field, event.target.value)} />
          {!available && <span className="settings-help">{t("set.qbq.notAvailable")}</span>}
        </label>;
      })}
      {unavailableDraft && <p className="form-error" role="alert">{t("set.qbq.unavailableDraft")}</p>}
      {invalid && <p className="form-error" role="alert">{t("set.qbq.invalidNumber")}</p>}
      <GlassButton className="primary" disabled={busy || query.isError || invalid || unavailableDraft || !dirty} onClick={() => save.mutate()}>{save.isPending ? t("set.qbq.saving") : t("set.qbq.saveButton")}</GlassButton>
      {save.isError && <p className="form-error" role="alert">{t("set.qbq.saveError")}</p>}
      {note && <p className="success-note" role="status">{note}</p>}
    </div>}
    {history && <QbLegacyHistory report={history} />}
    <GlassButton disabled={busy} onClick={() => { void reload(); }}>{t("set.qbq.reload")}</GlassButton>
    {dirty && <p className="settings-help">{t("set.qbq.dirtyHint")}</p>}
  </section>;
}

function QbLegacyHistory({ report }: { report: QbLegacyReport }) {
  const t = useT();
  return <div className="openlist-settings"><div className="preference-heading"><div><h3>{t("set.qbq.historyTitle")}</h3>{Boolean(report.legacy_managed_paused?.length) && <p>{t("set.qbq.historyDesc")}</p>}</div></div>
    {report.legacy_query_status === "unavailable" && <p className="form-error" role="status">{t("set.qbq.historyUnavailable")}</p>}
    {report.legacy_managed_paused?.length ? <ul>{report.legacy_managed_paused.map((item, index) => <li key={item.hash || index}>{item.name || t("set.qbq.unnamed")} · {({ paused: t("set.qbq.statusPaused"), running: t("set.qbq.statusRunning"), unknown: t("set.qbq.statusUnknown") })[item.status] || t("set.qbq.statusUnknown")}</li>)}</ul>
      : report.legacy_query_status === "available" && <p className="settings-help">{t("set.qbq.historyEmpty")}</p>}
  </div>;
}
