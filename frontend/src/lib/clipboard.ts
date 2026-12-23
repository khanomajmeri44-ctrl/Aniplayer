import { tNow } from "../i18n";

export type CopyTextResult = {
  ok: boolean;
  method?: "clipboard" | "selection";
  reason?: string;
};

function selectionCopy(text: string): boolean {
  if (typeof document === "undefined" || !document.body) return false;
  const textarea = document.createElement("textarea");
  textarea.value = text;
  textarea.readOnly = true;
  textarea.setAttribute("aria-hidden", "true");
  textarea.style.position = "fixed";
  textarea.style.left = "-9999px";
  textarea.style.top = "0";
  textarea.style.opacity = "0";
  document.body.appendChild(textarea);
  try {
    textarea.focus({ preventScroll: true });
    textarea.select();
    textarea.setSelectionRange(0, textarea.value.length);
    return document.execCommand("copy");
  } catch {
    return false;
  } finally {
    textarea.remove();
  }
}

export async function copyText(text: string): Promise<CopyTextResult> {
  const value = text.trim();
  if (!value) return { ok: false, reason: tNow("agent.clipboard.empty") };
  const reasons: string[] = [];

  if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(value);
      return { ok: true, method: "clipboard" };
    } catch (reason) {
      reasons.push(reason instanceof Error ? reason.message : String(reason));
    }
  } else {
    reasons.push(tNow("agent.clipboard.apiUnavailable"));
  }

  if (selectionCopy(value)) return { ok: true, method: "selection" };
  reasons.push(tNow("agent.clipboard.fallbackBlocked"));
  return { ok: false, reason: reasons.filter(Boolean).join("；") };
}

/** 将聊天中的图片转成 PNG Blob 并写入系统剪贴板（ClipboardItem 通用标准格式）。 */
export async function copyImageFromSrc(src: string): Promise<CopyTextResult> {
  if (!src) return { ok: false, reason: tNow("agent.clipboard.noImage") };
  if (
    typeof navigator === "undefined"
    || typeof ClipboardItem === "undefined"
    || !navigator.clipboard?.write
  ) {
    return { ok: false, reason: tNow("agent.clipboard.imageEnvBlocked") };
  }
  try {
    const response = await fetch(src, { credentials: "same-origin" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const sourceBlob = await response.blob();
    let pngBlob: Blob = sourceBlob;
    if (sourceBlob.type !== "image/png" && typeof createImageBitmap === "function" && typeof document !== "undefined") {
      const bitmap = await createImageBitmap(sourceBlob);
      try {
        const canvas = document.createElement("canvas");
        canvas.width = Math.max(1, bitmap.width);
        canvas.height = Math.max(1, bitmap.height);
        const ctx = canvas.getContext("2d");
        if (ctx) {
          ctx.drawImage(bitmap, 0, 0);
          const converted = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, "image/png"));
          if (converted) pngBlob = converted;
        }
      } finally {
        bitmap.close?.();
      }
    }
    await navigator.clipboard.write([new ClipboardItem({ [pngBlob.type || "image/png"]: pngBlob })]);
    return { ok: true, method: "clipboard" };
  } catch (reason) {
    return {
      ok: false,
      reason: reason instanceof Error ? reason.message : tNow("agent.clipboard.imageCopyFailed"),
    };
  }
}
