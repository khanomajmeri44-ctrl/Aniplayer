import { tNow, type MessageKey } from "../i18n";
import type { HardwareDevice } from "./hardwareSettings";

/** 状态说明表：label/explanation/suggestion 存消息键，调用时经 tNow 以当前语言
 * 解析（硬件卡片在组件渲染路径调用，语言切换经 useT 重渲染后重新求值）。 */

interface HardwareAvailability {
  state: "available" | "unavailable" | "unchecked";
  label: string;
  explanation: string;
  suggestion: string;
}

const failures: Record<string, { explanation: MessageKey; suggestion: MessageKey }> = {
  device_assigned: { explanation: "set.hw.reason.deviceAssigned", suggestion: "set.hw.suggest.deviceAssigned" },
  driver_unavailable: { explanation: "set.hw.reason.driverUnavailable", suggestion: "set.hw.suggest.driverUnavailable" },
  management_tool_missing: { explanation: "set.hw.reason.managementToolMissing", suggestion: "set.hw.suggest.managementToolMissing" },
  device_not_visible: { explanation: "set.hw.reason.deviceNotVisible", suggestion: "set.hw.suggest.deviceNotVisible" },
  cuda_library_missing: { explanation: "set.hw.reason.cudaLibraryMissing", suggestion: "set.hw.suggest.cudaLibraryMissing" },
  video_library_missing: { explanation: "set.hw.reason.videoLibraryMissing", suggestion: "set.hw.suggest.videoLibraryMissing" },
  decoder_unavailable: { explanation: "set.hw.reason.decoderUnavailable", suggestion: "set.hw.suggest.decoderUnavailable" },
  driver_mismatch: { explanation: "set.hw.reason.driverMismatch", suggestion: "set.hw.suggest.driverMismatch" },
  device_unavailable: { explanation: "set.hw.reason.deviceUnavailable", suggestion: "set.hw.suggest.deviceUnavailable" },
  capacity: { explanation: "set.hw.reason.capacity", suggestion: "set.hw.suggest.capacity" },
  probe_timeout: { explanation: "set.hw.reason.probeTimeout", suggestion: "set.hw.suggest.probeTimeout" },
  initialization_failed: { explanation: "set.hw.reason.initializationFailed", suggestion: "set.hw.suggest.initializationFailed" },
  probe_failed: { explanation: "set.hw.reason.probeFailed", suggestion: "set.hw.suggest.probeFailed" },
  hardware_failed: { explanation: "set.hw.reason.hardwareFailed", suggestion: "set.hw.suggest.hardwareFailed" },
  cache_unavailable: { explanation: "set.hw.reason.cacheUnavailable", suggestion: "set.hw.suggest.cacheUnavailable" },
};
const unchecked = new Set(["", "not_selected", "not_checked", "not_checked yet", "probe_deferred"]);

/** Device capability is independent of the saved policy, draft, and runtime phase. */
export function hardwareAvailability(device: Pick<HardwareDevice, "available" | "reason">): HardwareAvailability {
  if (device.available) return { state: "available", label: tNow("set.hw.state.available"), explanation: tNow("set.hw.reason.available"), suggestion: tNow("set.hw.suggest.available") };
  if (unchecked.has(device.reason)) return {
    state: "unchecked", label: tNow("set.hw.state.unchecked"),
    explanation: device.reason === "probe_deferred" ? tNow("set.hw.reason.probeDeferred") : tNow("set.hw.reason.unchecked"),
    suggestion: tNow("set.hw.suggest.unchecked"),
  };
  const failure = Object.hasOwn(failures, device.reason) ? failures[device.reason] : { explanation: "set.hw.reason.fallback" as MessageKey, suggestion: "set.hw.suggest.fallback" as MessageKey };
  return {
    state: "unavailable", label: tNow("set.hw.state.unavailable"),
    explanation: tNow(failure.explanation),
    suggestion: tNow(failure.suggestion),
  };
}

/** A successful cache TTL or an unverified device is never a failure cooldown. */
export function isHardwareFailure(reason: string): boolean {
  return Object.hasOwn(failures, reason) && reason !== "cache_unavailable";
}
