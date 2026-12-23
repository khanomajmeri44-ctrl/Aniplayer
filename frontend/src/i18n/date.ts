/**
 * 语言感知的日期/时长格式化（B1）。
 *
 * 既有页面的硬编码 "zh-CN"（TasksPage 等）在各自批次迁移；此处提供统一入口，
 * locale 由调用时的界面语言决定。日期保持与旧输出一致的「数值+短单位」风格，
 * 避免各语言下突然变长撑破卡片。
 */
import type { UiLocale } from "./index";
import { i18nStore } from "./index";

const DATE_LOCALES: Record<UiLocale, string> = {
  "zh-Hans": "zh-CN",
  "zh-Hant": "zh-TW",
  ja: "ja-JP",
  en: "en-US",
};

function dateLocale(locale: UiLocale): string {
  return DATE_LOCALES[locale];
}

/** 当前界面语言下的本地化日期（无年份部分，与旧 MM-DD 风格接近）。 */
export function formatLocaleDate(value: string | number | Date, options?: Intl.DateTimeFormatOptions): string {
  const date = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return new Intl.DateTimeFormat(dateLocale(i18nStore.locale), options ?? { month: "2-digit", day: "2-digit" }).format(date);
}

/** 当前界面语言下的本地化日期时间（TasksPage 创建/结束时间等）。 */
export function formatLocaleDateTime(value: string | number | Date): string {
  return formatLocaleDate(value, {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}
