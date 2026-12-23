import { tNow } from "../i18n";

export interface MediaRootDiagnostics {
  ok: boolean;
  enabled?: boolean;
  readable: boolean;
  writable: boolean | null;
  downloader_mapping: boolean;
  ab_sync_ready: boolean;
  smb_mount_verified?: boolean;
}

/** 诊断结论在调用时经 tNow 以当前语言解析（媒体目录面板渲染路径调用）。 */
export function mediaRootDiagnosticMessage(result: MediaRootDiagnostics, primary: boolean): string {
  if (result.enabled === false) return tNow("set.rootdiag.disabled");
  if (result.smb_mount_verified === false) return tNow("set.rootdiag.smbMountFailed");
  if (!result.readable) return tNow("set.rootdiag.notReadable");
  if (primary && result.writable === false) return tNow("set.rootdiag.primaryNotWritable");
  if (primary && !result.downloader_mapping) return tNow("set.rootdiag.invalidDownloaderMapping");
  return result.ok ? tNow("set.rootdiag.passed") : tNow("set.rootdiag.failed");
}
