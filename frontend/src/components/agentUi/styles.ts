import type { CSSProperties } from "react";

const UNSAFE_CSS = /(?:url\s*\(|expression\s*\(|javascript:|@import|behavior\s*:|-moz-binding|[;{}<>])/i;

const ALLOWED_FLEX_ALIGN = new Set(["flex-start", "flex-end", "center", "stretch", "baseline", "start", "end"]);
const ALLOWED_JUSTIFY = new Set(["flex-start", "flex-end", "center", "space-between", "space-around", "space-evenly", "start", "end"]);
const ALLOWED_TEXT_ALIGN = new Set(["left", "center", "right"]);
const ALLOWED_OBJECT_FIT = new Set(["cover", "contain", "fill", "scale-down"]);
const ALLOWED_WRAP = new Set(["nowrap", "wrap", "wrap-reverse"]);

function safeString(value: unknown, limit = 80): string | undefined {
  if (typeof value !== "string") return undefined;
  const trimmed = value.trim();
  if (!trimmed || trimmed.length > limit || UNSAFE_CSS.test(trimmed)) return undefined;
  return trimmed;
}

function clampPx(value: unknown, min: number, max: number): string | undefined {
  if (typeof value === "number" && Number.isFinite(value)) {
    return `${Math.max(min, Math.min(max, value))}px`;
  }
  const str = safeString(value, 24);
  if (!str) return undefined;
  if (/^\d+(?:\.\d+)?(?:px|rem|em|%)$/.test(str)) return str;
  return undefined;
}

function safeColor(value: unknown): string | undefined {
  const str = safeString(value, 64);
  if (!str) return undefined;
  if (/^(?:#[0-9a-fA-F]{3,8}|(?:rgb|rgba|hsl|hsla)\([0-9.,%\s/+-]+\)|[a-zA-Z]{3,24})$/.test(str)) {
    return str;
  }
  return undefined;
}

function safeBackground(value: unknown): string | undefined {
  const color = safeColor(value);
  if (color) return color;
  const str = safeString(value, 180);
  if (!str) return undefined;
  if (/^(?:linear|radial)-gradient\([^;{}<>]+\)$/i.test(str)) return str;
  return undefined;
}

export function sanitizeNodeStyle(props: Record<string, unknown>): CSSProperties {
  const style: CSSProperties = {};
  const rawStyle = props.style && typeof props.style === "object" && !Array.isArray(props.style)
    ? props.style as Record<string, unknown>
    : {};
  const merged = { ...rawStyle, ...props };

  const gap = clampPx(merged.gap, 0, 48);
  if (gap) style.gap = gap;

  const padding = clampPx(merged.padding, 0, 48);
  if (padding) style.padding = padding;

  const margin = clampPx(merged.margin, 0, 32);
  if (margin) style.margin = margin;

  const borderRadius = clampPx(merged.borderRadius, 0, 32);
  if (borderRadius) style.borderRadius = borderRadius;

  const fontSize = clampPx(merged.fontSize, 10, 36);
  if (fontSize) style.fontSize = fontSize;

  if (typeof merged.fontWeight === "number" && merged.fontWeight >= 300 && merged.fontWeight <= 900) {
    style.fontWeight = merged.fontWeight;
  } else if (merged.fontWeight === "bold" || merged.fontWeight === "normal" || merged.fontWeight === "600" || merged.fontWeight === "700") {
    style.fontWeight = merged.fontWeight;
  }

  if (typeof merged.lineHeight === "number" && merged.lineHeight >= 1 && merged.lineHeight <= 2.4) {
    style.lineHeight = merged.lineHeight;
  }

  const alignItems = safeString(merged.alignItems ?? merged.align, 24);
  if (alignItems && ALLOWED_FLEX_ALIGN.has(alignItems)) style.alignItems = alignItems;

  const justifyContent = safeString(merged.justifyContent ?? merged.justify, 24);
  if (justifyContent && ALLOWED_JUSTIFY.has(justifyContent)) style.justifyContent = justifyContent;

  const flexWrap = safeString(merged.flexWrap ?? (merged.wrap === true ? "wrap" : undefined), 20);
  if (flexWrap && ALLOWED_WRAP.has(flexWrap)) style.flexWrap = flexWrap as CSSProperties["flexWrap"];

  const textAlign = safeString(merged.textAlign, 16);
  if (textAlign && ALLOWED_TEXT_ALIGN.has(textAlign)) style.textAlign = textAlign as CSSProperties["textAlign"];

  const objectFit = safeString(merged.objectFit, 16);
  if (objectFit && ALLOWED_OBJECT_FIT.has(objectFit)) style.objectFit = objectFit as CSSProperties["objectFit"];

  const color = safeColor(merged.color);
  if (color) style.color = color;

  const bg = safeBackground(merged.background ?? merged.backgroundColor);
  if (bg) style.background = bg;

  const borderColor = safeColor(merged.borderColor);
  if (borderColor) style.borderColor = borderColor;

  if (typeof merged.opacity === "number" && Number.isFinite(merged.opacity)) {
    style.opacity = Math.max(0, Math.min(1, merged.opacity));
  }

  const maxWidth = clampPx(merged.maxWidth, 40, 1200);
  if (maxWidth) style.maxWidth = maxWidth;

  const maxHeight = clampPx(merged.maxHeight, 40, 900);
  if (maxHeight) style.maxHeight = maxHeight;

  const aspectRatio = safeString(merged.aspectRatio, 20);
  if (aspectRatio && /^\d+(?:\.\d+)?\s*\/\s*\d+(?:\.\d+)?$/.test(aspectRatio)) {
    style.aspectRatio = aspectRatio;
  }

  return style;
}
