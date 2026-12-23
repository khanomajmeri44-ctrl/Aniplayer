/**
 * 后台任务文案的查看时渲染（B1 全栈 i18n 样板）。
 *
 * 载荷语言中立：GET /api/v1/jobs 与 SSE 共用同一投影，title/message 携带
 * 消息键+参数；Web 在查看边界按当前界面语言渲染。旧任务行无键 → 按已存
 * 规范文本兜底（显示存储语言，登记为接受态）。
 */
import { isMessageKey, type TranslateFn } from "../i18n";
import type { Job } from "../types";

function renderWithFallback(text: string | null | undefined, key: string | null | undefined, params: Record<string, string | number> | null | undefined, t: TranslateFn): string {
  if (key && isMessageKey(key)) return t(key, params || undefined);
  return text || "";
}

export function jobTitle(job: Pick<Job, "title" | "title_key" | "title_params">, t: TranslateFn): string {
  return renderWithFallback(job.title, job.title_key, job.title_params, t);
}

export function jobMessage(job: Pick<Job, "message" | "message_key" | "message_params">, t: TranslateFn): string {
  return renderWithFallback(job.message, job.message_key, job.message_params, t);
}

export function jobError(job: Pick<Job, "error" | "error_key" | "error_params">, t: TranslateFn): string {
  return renderWithFallback(job.error, job.error_key, job.error_params, t);
}
