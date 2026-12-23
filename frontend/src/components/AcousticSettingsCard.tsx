import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AudioLines, RefreshCw } from "lucide-react";
import { tNow, useT } from "../i18n";
import { endpoints } from "../lib/api";
import { GlassButton, ProgressBar } from "./Ui";
import { SettingsToggle } from "./SettingsControls";

function stateBadge(state: string, reason: string, currentTitle: string): string {
  if (state === "disabled") return tNow("set.acoustic.stateDisabled");
  if (state === "yielding") return reason ? tNow("set.acoustic.stateYieldingReason", { reason }) : tNow("set.acoustic.stateYielding");
  if (state === "scanning") return currentTitle ? tNow("set.acoustic.stateScanningTitle", { title: currentTitle }) : tNow("set.acoustic.stateScanning");
  return tNow("set.acoustic.stateIdle");
}

export default function AcousticSettingsCard() {
  const t = useT();
  const queryClient = useQueryClient();
  const statusQuery = useQuery({
    queryKey: ["acoustic-status"],
    queryFn: endpoints.acousticStatus,
    refetchInterval: (query) => (query.state.data?.progress?.state === "scanning" ? 4000 : false),
  });

  const updateMutation = useMutation({
    mutationFn: (patch: { enabled?: boolean; song_recognize_enabled?: boolean }) =>
      endpoints.updateAcousticSettings(patch),
    onSuccess: (next) => {
      queryClient.setQueryData(["acoustic-status"], next);
      void queryClient.invalidateQueries({ queryKey: ["acoustic-capabilities"] });
    },
  });

  const scanMutation = useMutation({
    mutationFn: () => endpoints.triggerAcousticScan(),
    onSuccess: (next) => {
      queryClient.setQueryData(["acoustic-status"], next);
      void queryClient.invalidateQueries({ queryKey: ["acoustic-capabilities"] });
    },
  });

  const settings = statusQuery.data?.settings;
  const progress = statusQuery.data?.progress;
  const enabled = Boolean(settings?.enabled);
  const songEnabled = Boolean(settings?.song_recognize_enabled);
  const total = Number(progress?.total || 0);
  const scanned = Number(progress?.scanned || 0);
  const ratio = total > 0 ? Math.min(1, scanned / total) : 0;

  return (
    <section id="subtitles-acoustic" className="settings-group">
      <header className="settings-group-head">
        <div className="settings-group-title">
          <span className="settings-group-icon"><AudioLines size={18} /></span>
          <div>
            <h3>{t("set.acoustic.title")}</h3>
          </div>
        </div>
        {enabled && (
          <div className="settings-group-actions">
            <GlassButton
              type="button"
              disabled={scanMutation.isPending || statusQuery.isLoading}
              onClick={() => scanMutation.mutate()}
            >
              <RefreshCw size={15} className={progress?.state === "scanning" || scanMutation.isPending ? "spin" : ""} />
              {progress?.state === "scanning" ? t("set.acoustic.scanning") : t("set.acoustic.scanNow")}
            </GlassButton>
          </div>
        )}
      </header>
      <div className="settings-group-body">
        <SettingsToggle
          id="acoustic-enabled"
          label={t("set.acoustic.toggleLabel")} hint={t("set.acoustic.toggleHelp")}
          checked={enabled}
          onChange={(checked) => updateMutation.mutate({ enabled: checked })}
        />
        <div
          className="acoustic-subswitch"
          style={{
            marginLeft: 18,
            paddingLeft: 14,
            borderLeft: "2px solid rgba(var(--accent-rgb), 0.28)",
            opacity: enabled ? 1 : 0.55,
          }}
        >
          <SettingsToggle
            id="acoustic-song-recognize"
            label={t("set.acoustic.songToggleLabel")} hint={t("set.acoustic.songToggleHelp")}
            checked={enabled && songEnabled}
            disabled={!enabled || updateMutation.isPending}
            onChange={(checked) => updateMutation.mutate({ song_recognize_enabled: checked })}
          />
        </div>

        {progress && (
          <div
            className="acoustic-progress-box"
            style={{
              display: "grid",
              gap: 8,
              padding: "11px 14px",
              borderRadius: 14,
              border: "1px solid rgba(var(--accent-rgb), 0.22)",
              background: "rgba(var(--accent-wash-rgb), 0.42)",
            }}
          >
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, fontSize: 12 }}>
              <b>{t("set.acoustic.scanStatus")}{stateBadge(progress.state, progress.reason, progress.current_title)}</b>
              <span style={{ color: "var(--accent-text)", fontVariantNumeric: "tabular-nums" }}>
                {t("set.acoustic.progressStats", { scanned, total, segments: progress.segments_found || 0, songs: progress.songs_matched || 0 })}
              </span>
            </div>
            {enabled && total > 0 && (
              <ProgressBar value={ratio} label={t("set.acoustic.coverage", { percent: Math.round(ratio * 100) })} />
            )}
          </div>
        )}

        {(updateMutation.error || scanMutation.error) && (
          <div className="form-error">
            {String((updateMutation.error || scanMutation.error) instanceof Error
              ? ((updateMutation.error || scanMutation.error) as Error).message
              : (updateMutation.error || scanMutation.error))}
          </div>
        )}
      </div>
    </section>
  );
}
