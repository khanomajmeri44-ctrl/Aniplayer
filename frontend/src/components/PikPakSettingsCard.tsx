import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { ArrowUpRight, CheckCircle2, ChevronDown, TestTube2 } from "lucide-react";
import { isMessageKey, useT } from "../i18n";
import { api, ApiError } from "../lib/api";
import { formatSize } from "../lib/downloadMetrics";
import { reasonLabel, type PikPakTraffic } from "../lib/pikpak";
import { pikpakOffloadStatusLabel } from "../lib/pikpakStatus";
import { SettingsField, SettingsSecretField, SettingsToggle } from "./SettingsControls";
import { GlassButton } from "./Ui";
import { PikPakCapacityNotice, PikPakUsage } from "./PikPakRescuePanel";

interface Status {
  status?: string;
  tracked?: number;
  running?: number;
  complete?: number;
  retrieved?: number;
  failed?: number;
  traffic?: PikPakTraffic;
  failure_counts?: Record<string, number>;
}

type Action = "bind" | "test" | "unbind";
type ConnectionResult = {
  username?: string;
  elapsed_ms?: number;
  storage?: { used_bytes: number; limit_bytes: number; available_bytes: number } | null;
};

function CloudStorage({ storage }: Pick<ConnectionResult, "storage">) {
  const t = useT();
  if (!storage || storage.limit_bytes <= 0) return null;
  const { used_bytes: used, limit_bytes: total, available_bytes: free } = storage;
  if (![used, total, free].every((n) => Number.isFinite(n) && n >= 0)) return null;
  return (
    <div className="pp-storage" data-full={free === 0} role="status">
      <b>{t("tasks.pikpak.spaceFree", { free: formatSize(free), total: formatSize(total) })}</b>
      <meter aria-label={t("tasks.pikpak.storage")} min={0} max={total} value={Math.min(used, total)} />
      {free === 0 && <span>{t("tasks.pikpak.spaceHint")}</span>}
    </div>
  );
}

function ServiceStatus({ status }: { status: Status }) {
  const t = useT();
  const counts = Object.entries(status.failure_counts ?? {}).filter(([, count]) => count > 0);
  if (!status.status && !counts.length) return null;
  const attention =
    counts.length > 0 ||
    Number(status.failed) > 0 ||
    ["proxy_off", "poll_failed", "quota_exhausted", "qb_unavailable"].includes(status.status || "");
  return (
    <div className="pp-dashboard" data-attention={attention}>
      <div className="pp-head">
        <strong>
          {attention && counts.length
            ? t("tasks.pikpak.attention", {
                count: counts.reduce((sum, [, value]) => sum + value, 0),
              })
            : pikpakOffloadStatusLabel(status.status)}
        </strong>
        <Link to="/tasks" className="pp-link">
          {t("tasks.pikpak.inspect")}
          <ArrowUpRight size={16} />
        </Link>
      </div>
      {counts.map(([code, count]) => (
        <div className="pp-summary-item" key={code}>
          {["storage_full", "local_full"].includes(code) ? (
            <PikPakCapacityNotice code={code} />
          ) : (
            <span>{reasonLabel(code, t)}</span>
          )}
          <b>{t("tasks.pikpak.rowCount", { count })}</b>
        </div>
      ))}
      {status.status && (
        <p className="pp-scheduler">
          {t("acct.pikpak.statusLine", {
            status: pikpakOffloadStatusLabel(status.status),
            tracked: Number(status.tracked || 0),
            running: Number(status.running || 0),
            complete: Number(status.complete || 0),
            retrieved: Number(status.retrieved || 0),
            failed: Number(status.failed || 0),
          })}
        </p>
      )}
      <PikPakUsage traffic={status.traffic} />
    </div>
  );
}

export default function PikPakSettingsCard({
  value,
  update,
}: {
  value: Record<string, unknown>;
  update: (key: string, next: unknown) => void;
}) {
  const t = useT();
  const queryClient = useQueryClient();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [refreshToken, setRefreshToken] = useState("");
  const bound = Boolean(value.pikpak_refresh_token_set || value.pikpak_password_set);
  const canBind = Boolean(refreshToken.trim()) || Boolean(username.trim() && password);
  const rolling = value.pikpak_rolling_enabled !== false;
  const status = value.pikpak_offload_status as Status | undefined;
  const connection = useMutation({
    mutationFn: (action: Action) =>
      api<ConnectionResult>("/api/v1/pikpak/" + action, {
        method: "POST",
        body: JSON.stringify(
          action === "bind" ? { username: username.trim(), password, refresh_token: refreshToken.trim() } : {},
        ),
      }),
    onSuccess: (_, action) => {
      if (action !== "test") {
        setPassword("");
        setRefreshToken("");
        setUsername("");
        void queryClient.invalidateQueries({ queryKey: ["settings"] });
      }
      void queryClient.invalidateQueries({ queryKey: ["pikpak-rescue-tasks"] });
    },
  });
  const { isPending, variables, error, data } = connection;
  const failed =
    error instanceof ApiError && error.code && isMessageKey(error.code)
      ? t(error.code, error.params)
      : error?.message;
  return (
    <div className="settings-subcard pp-settings">
      {bound && status && <ServiceStatus status={status} />}
      {bound && (
        <div className="pp-account">
          <span>
            <CheckCircle2 size={17} />
            {t("tasks.pikpak.linked")} ·{" "}
            {(typeof value.pikpak_username === "string" && value.pikpak_username) || t("acct.pikpak.tokenSaved")}
          </span>
          <GlassButton disabled={isPending} onClick={() => connection.mutate("test")}>
            <TestTube2 size={16} />
            {isPending && variables === "test" ? t("acct.pikpak.testing") : t("acct.common.testConnection")}
          </GlassButton>
        </div>
      )}
      <details className="pp-credentials" open={!bound}>
        <summary>
          {bound ? t("acct.pikpak.rebind") : t("tasks.pikpak.auth")}
          <ChevronDown size={16} />
        </summary>
        <div className="pp-form">
          <SettingsField label={t("acct.pikpak.accountLabel")}>
            <input
              value={username}
              placeholder="you@example.com"
              autoComplete="off"
              onChange={(event) => setUsername(event.target.value)}
            />
          </SettingsField>
          <SettingsSecretField label={t("acct.pikpak.passwordLabel")} hint={!bound ? t("acct.pikpak.notBoundHint") : undefined} value={password} onChange={setPassword} />
          <SettingsSecretField
            label={t("acct.pikpak.refreshTokenLabel")} hint={t("acct.pikpak.riskControlHelp")}
            value={refreshToken}
            onChange={setRefreshToken}
          />
          <div className="openlist-test">
            <GlassButton disabled={isPending || !canBind} onClick={() => connection.mutate("bind")}>
              {isPending && variables === "bind"
                ? t("acct.common.binding")
                : bound
                  ? t("acct.pikpak.rebind")
                  : t("acct.pikpak.bind")}
            </GlassButton>
            {bound && (
              <GlassButton disabled={isPending} onClick={() => connection.mutate("unbind")}>
                {isPending && variables === "unbind" ? t("acct.common.unbinding") : t("acct.common.unbind")}
              </GlassButton>
            )}
          </div>
        </div>
      </details>
      {failed && (
        <div className="form-error" role="alert">
          {failed}
        </div>
      )}
      {connection.isSuccess && (
        <div className="success-note" role="status">
          {variables === "unbind"
            ? t("acct.pikpak.unbindSuccess")
            : variables === "test"
              ? t("acct.pikpak.testSuccess") + t("acct.pikpak.testElapsed", { ms: data?.elapsed_ms ?? "-" })
              : t("acct.pikpak.bindSuccess") +
                (data?.username ? t("acct.pikpak.bindSuccessUser", { username: data.username }) : "")}
        </div>
      )}
      {connection.isSuccess && variables === "test" && <CloudStorage storage={data?.storage} />}
      <SettingsToggle
        label={t("acct.pikpak.offloadToggle")} hint={t("acct.pikpak.cardDesc")}
        checked={!!value.pikpak_enabled}
        onChange={(checked) => update("pikpak_enabled", checked)}
      />
      <SettingsToggle
        id="services-pikpak-rolling"
        label={t("tasks.pikpak.rolling")}
        checked={rolling}
        description={rolling ? t("tasks.pikpak.adminHint") : t("tasks.pikpak.keepHint")}
        onChange={(checked) => update("pikpak_rolling_enabled", checked)}
      />
      {!value.pikpak_enabled && rolling && <p className="settings-help">{t("tasks.pikpak.pauseHint")}</p>}
      <div className="pp-field-grid">
        <SettingsField label={t("acct.pikpak.stalledHoursLabel")} hint={t("acct.pikpak.stalledHoursHint")}>
          <input
            type="number"
            min="1"
            max="720"
            step="1"
            value={Number(value.pikpak_stalled_hours ?? 360)}
            onChange={(event) => update("pikpak_stalled_hours", Number(event.target.value))}
          />
        </SettingsField>
        <SettingsField label={t("acct.pikpak.dailyQuotaLabel")} hint={t("acct.pikpak.offloadHelp")}>
          <input
            type="number"
            min="0"
            max="100000"
            step="0.1"
            value={Number(value.pikpak_daily_traffic_gb ?? 0)}
            onChange={(event) => update("pikpak_daily_traffic_gb", Number(event.target.value))}
          />
        </SettingsField>
      </div>
    </div>
  );
}
