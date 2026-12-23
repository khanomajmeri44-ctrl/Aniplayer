import { tNow, type MessageKey } from "../i18n";

const PIKPAK_STATUS_KEYS: Record<string, MessageKey> = {
  active: "acct.pikpak.status.active",
  monitor_only: "acct.pikpak.status.monitorOnly",
  unbound: "acct.pikpak.status.unbound",
  proxy_off: "acct.pikpak.status.proxyOff",
  poll_failed: "acct.pikpak.status.pollFailed",
  qb_unavailable: "acct.pikpak.status.qbUnavailable",
  quota_exhausted: "acct.pikpak.status.quotaExhausted",
  idle: "acct.pikpak.status.idle",
};

export function pikpakOffloadStatusLabel(status: unknown): string {
  const value = typeof status === "string" && status ? status : "";
  const key = PIKPAK_STATUS_KEYS[value];
  return key ? tNow(key) : value;
}
