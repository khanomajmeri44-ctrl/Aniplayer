import { tNow } from "../i18n";
import { api } from "./api";

export interface HardwarePreferences {
  enabled: boolean;
  device_id: string | null;
}

export interface HardwareDevice {
  id: string;
  label: string;
  backend: string;
  available: boolean;
  reason: string;
}

export interface HardwareSnapshot {
  preferences: HardwarePreferences;
  devices: HardwareDevice[];
  status: { phase: string; reason: string; next_probe_in_ms: number };
  pending: boolean;
}

export const HARDWARE_SETTINGS_QUERY_KEY = ["hardware-settings"] as const;
const path = "/api/v1/settings/hardware";

function snapshot(value: HardwareSnapshot): HardwareSnapshot {
  if (typeof value?.preferences?.enabled !== "boolean"
    || !(value.preferences.device_id === null || typeof value.preferences.device_id === "string")
    || !Array.isArray(value.devices) || !value.devices.every((device) => typeof device.id === "string" && typeof device.label === "string" && typeof device.backend === "string" && typeof device.available === "boolean" && typeof device.reason === "string")
    || typeof value.status?.phase !== "string" || typeof value.status.reason !== "string"
    || !Number.isFinite(value.status.next_probe_in_ms) || typeof value.pending !== "boolean") {
    throw new Error(tNow("set.hwcfg.invalidResponse"));
  }
  return value;
}

export async function readHardwareSettings(signal?: AbortSignal): Promise<HardwareSnapshot> {
  return snapshot(await api<HardwareSnapshot>(path, { signal }));
}

export async function saveHardwareSettings(preferences: HardwarePreferences): Promise<HardwareSnapshot> {
  return snapshot(await api<HardwareSnapshot>(path, { method: "PUT", body: JSON.stringify({ enabled: preferences.enabled, device_id: preferences.device_id }) }));
}

export async function refreshHardwareSettings(): Promise<HardwareSnapshot> {
  return snapshot(await api<HardwareSnapshot>(`${path}/refresh`, { method: "POST" }));
}
