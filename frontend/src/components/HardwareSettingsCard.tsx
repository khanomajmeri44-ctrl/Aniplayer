import { SettingsHint } from "./SettingsHint";
import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { tNow, useT } from "../i18n";
import { GlassButton } from "./Ui";
import { hardwareAvailability, isHardwareFailure } from "../lib/hardwareAvailability";
import { SettingsBetaBadge, SettingsSelect, SettingsToggle } from "./SettingsControls";
import { HARDWARE_SETTINGS_QUERY_KEY as queryKey, readHardwareSettings, refreshHardwareSettings, saveHardwareSettings, type HardwarePreferences } from "../lib/hardwareSettings";

/** Administrator-only mount is owned by AccountPage; policy has its own endpoint and save. */
export default function HardwareSettingsCard({ onDirtyChange, registerSave }: {
  onDirtyChange?: (dirty: boolean) => void;
  registerSave?: (save: () => Promise<unknown>) => void;
}) {
  const t = useT();
  const client = useQueryClient();
  const callbacks = useRef({ onDirtyChange, registerSave });
  useEffect(() => { callbacks.current = { onDirtyChange, registerSave }; });
  const query = useQuery({ queryKey, queryFn: ({ signal }) => readHardwareSettings(signal), retry: false, refetchOnWindowFocus: false, staleTime: 30_000 });
  const [draft, setDraft] = useState<HardwarePreferences | null>(null);
  const [note, setNote] = useState("");
  const [refreshGeneration, setRefreshGeneration] = useState(0);
  const data = query.data;
  const preferences = draft ?? data?.preferences;
  const dirty = Boolean(draft && data && (draft.enabled !== data.preferences.enabled || draft.device_id !== data.preferences.device_id));
  const invalid = Boolean(preferences?.enabled && !preferences.device_id);
  const save = useMutation({
    retry: false,
    mutationFn: () => {
      if (!preferences || invalid || query.isError) throw new Error(tNow("set.hw.selectGpuRequired"));
      return saveHardwareSettings(preferences);
    },
    onSuccess: (actual) => { client.setQueryData(queryKey, actual); setDraft(null); setNote(tNow("set.hw.saved")); },
  });
  const refresh = useMutation({
    retry: false,
    mutationFn: refreshHardwareSettings,
    onSuccess: (actual) => {
      client.setQueryData(queryKey, actual);
      setRefreshGeneration((value) => value + 1);
    },
  });
  const busy = query.isFetching || save.isPending || refresh.isPending;
  const pending = data?.pending;
  const refetch = query.refetch;
  // One delayed read per pending transition/explicit refresh. A still-pending reply
  // does not schedule another read, and neither focus nor failed requests retry.
  useEffect(() => {
    if (!pending) return;
    const timer = window.setTimeout(() => { void refetch(); }, 4000);
    return () => window.clearTimeout(timer);
  }, [pending, refreshGeneration, refetch]);
  useEffect(() => { callbacks.current.onDirtyChange?.(dirty); }, [dirty]);
  useEffect(() => { callbacks.current.registerSave?.(() => save.mutateAsync()); });
  useEffect(() => () => callbacks.current.onDirtyChange?.(false), []);
  const update = (patch: Partial<HardwarePreferences>) => {
    if (!preferences) return;
    setDraft({ ...preferences, ...patch }); setNote(""); save.reset();
  };
  const selected = data?.devices.find((device) => device.id === preferences?.device_id);
  const activeDevice = data?.devices.find((device) => device.id === data.preferences.device_id);
  const selectedUsable = data?.preferences.enabled && data.status.phase === "ready" && !pending && activeDevice?.available;
  const options = [{ value: "", label: t("set.hw.selectGpuPlaceholder") }, ...(data?.devices ?? []).map((device) => {
    const availability = hardwareAvailability(device);
    return { value: device.id, label: t("set.hw.deviceWithState", { device: device.label, state: availability.label }), hint: `${availability.explanation}${availability.suggestion}` };
  })];
  if (preferences?.device_id && !selected) options.push({ value: preferences.device_id, label: t("set.hw.deviceUnavailable", { device: preferences.device_id }), hint: t("set.hw.deviceUnavailableHint") });
  const cooldown = !pending && activeDevice && !activeDevice.available
    && isHardwareFailure(activeDevice.reason) && isHardwareFailure(data?.status.reason ?? "")
    && data?.status.phase === "software" && data.status.next_probe_in_ms > 0;
  return <section className="media-roots-panel" aria-label={t("set.hw.aria")}>
    <header><div><h2>{t("set.hw.title")}<SettingsBetaBadge anchor="services-hardware" /><SettingsHint label={t("set.hw.title")}>{t("set.hw.desc")}</SettingsHint></h2></div></header>
    {query.isFetching && <p role="status">{t("set.hw.reading")}</p>}
    {query.isError && <p role="alert" className="form-error">{t("set.hw.readError")}</p>}
    {preferences && <div className="settings-form">
      <SettingsToggle label={t("set.hw.toggleLabel")} checked={preferences.enabled} disabled={busy || query.isError} onChange={(enabled) => update({ enabled })} hint={t("set.hw.toggleDesc")} />
      <SettingsSelect ariaLabel={t("set.hw.selectGpu")} label={t("set.hw.selectGpu")} value={preferences.device_id ?? ""} options={options} disabled={busy || query.isError} onChange={(id) => update({ device_id: id || null })} />
      {invalid && <p role="alert" className="form-error">{t("set.hw.selectGpuRequiredHint")}</p>}
      <div aria-label={t("set.hw.statusAria")} className="settings-help">
        {(data?.devices ?? []).map((device) => {
          const availability = hardwareAvailability(device);
          return <p key={device.id}><strong>{t("set.hw.deviceWithState", { device: device.label, state: availability.label })}</strong>{t("set.hw.deviceStateSuffix")}{availability.explanation}{availability.suggestion}</p>;
        })}
        {data?.devices.length === 0 && data.status.reason !== "playback_active" && <p>{t("set.hw.noDevice")}</p>}
        {data?.devices.length === 0 && ["cache_unavailable", "probe_failed", "unavailable"].includes(data.status.reason) && <p>{hardwareAvailability({ available: false, reason: data.status.reason }).explanation}{hardwareAvailability({ available: false, reason: data.status.reason }).suggestion}</p>}
      </div>
      <p role="status" className="settings-help">{!data?.preferences.enabled ? t("set.hw.policyOff")
        : selectedUsable ? t("set.hw.policyGpuOk")
          : t("set.hw.policyCpuFallback")}</p>
      {dirty && <p className="settings-help">{t("set.hw.draftHint")}</p>}
      {pending && <p role="status" className="settings-help">{t("set.hw.pendingHint")}</p>}
      {data?.status.reason === "playback_active" && <p role="status" className="settings-help">{t("set.hw.playbackDeferred")}</p>}
      {cooldown && <p className="settings-help">{t("set.hw.cooldown", { seconds: Math.ceil(data.status.next_probe_in_ms / 1000) })}</p>}
      <GlassButton className="primary" disabled={busy || query.isError || !dirty || invalid} onClick={() => save.mutate()}>{save.isPending ? t("set.hw.saving") : t("set.hw.saveButton")}</GlassButton>
      {save.isError && <p role="alert" className="form-error">{t("set.hw.saveError")}</p>}
      {note && <p role="status" className="success-note">{note}</p>}
    </div>}
    <GlassButton disabled={busy} onClick={() => { setNote(""); refresh.mutate(); }}>{refresh.isPending ? t("set.hw.refreshing") : t("set.hw.refreshButton")}</GlassButton>
    {refresh.isError && <p role="alert" className="form-error">{t("set.hw.refreshError")}</p>}
    {dirty && <p className="settings-help">{t("set.hw.dirtyHint")}</p>}
  </section>;
}
