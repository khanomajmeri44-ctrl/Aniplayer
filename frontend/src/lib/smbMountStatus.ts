import { tNow } from "../i18n";

export interface SmbMountStatus {
  mounted?: boolean;
  writable?: boolean;
  endpoint?: string;
  mount_state?: "mounted" | "unmounted" | "mismatch" | "unknown";
}

/** label 在调用时经 tNow 以当前语言解析（媒体目录面板渲染路径调用）。 */
export function smbMountPresentation(status?: SmbMountStatus): { label: string; canChangeMount: boolean } {
  switch (status?.mount_state) {
    case "mismatch":
      return { label: tNow("set.smb.mismatch"), canChangeMount: false };
    case "unknown":
      return { label: tNow("set.smb.stateUnknown"), canChangeMount: false };
    default:
      return { label: status?.mounted ? tNow("set.smb.mounted") : tNow("set.smb.unmounted"), canChangeMount: true };
  }
}
