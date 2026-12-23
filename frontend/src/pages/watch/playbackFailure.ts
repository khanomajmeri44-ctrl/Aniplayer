import { ApiError } from "../../lib/api";

export type PlaybackFailureAction = "sign-in" | "wait-network" | "source" | "compatibility" | "retry";
export type PlaybackFailure = string | Error;

const TECHNICAL_EXCEPTION_PREFIX = /^(?:ValueError|RuntimeError|OSError|FileNotFoundError|PermissionError|TimeoutError|KeyError|TypeError):\s*/;

export function formatPlaybackErrorMessage(error: PlaybackFailure): string {
  const raw = (error instanceof Error ? error.message : error) || "";
  const cleaned = raw.replace(TECHNICAL_EXCEPTION_PREFIX, "").trim();
  return cleaned || raw;
}

export function playbackFailureActions(error: PlaybackFailure, online: boolean, hasOtherSource: boolean): PlaybackFailureAction[] {
  const status = error instanceof ApiError ? error.status : undefined;
  const message = formatPlaybackErrorMessage(error);
  if (status === 401 || /登录状态已过期/.test(message)) return ["sign-in"];
  if (!online) return ["wait-network"];
  if (status === 403 || /权限不足|流量额度/.test(message)) return [];
  // 截断/损坏的本地源文件重试同一片源不会恢复: 有其他源时引导换源, 否则不提供无效重试按钮。
  if (/源文件不完整|文件不完整/.test(message)) return hasOtherSource ? ["source"] : [];
  if (status === 404 || /片源|源文件|媒体文件/.test(message)) return hasOtherSource ? ["source", "retry"] : ["retry"];
  if (/解码|不支持.*格式/.test(message)) return ["compatibility", "retry"];
  if (/转码|兼容播放/.test(message) && hasOtherSource) return ["source", "retry"];
  return ["retry"];
}
