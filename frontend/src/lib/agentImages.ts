// 小寻会话附图: 客户端压缩到上限尺寸/体积, 避免大图塞满请求与缓存。
import { tNow } from "../i18n";

export const AGENT_IMAGE_LIMIT = 3;
export const AGENT_IMAGE_MAX_CHARS = 1_500_000;

export async function compressAgentImage(file: File, maxSide = 1024, quality = 0.82): Promise<string> {
  if (!file.type.startsWith("image/")) throw new Error(tNow("agent.images.invalidFile"));
  const bitmap = await createImageBitmap(file);
  try {
    const scale = Math.min(1, maxSide / Math.max(bitmap.width, bitmap.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(bitmap.width * scale));
    canvas.height = Math.max(1, Math.round(bitmap.height * scale));
    const context = canvas.getContext("2d");
    if (!context) throw new Error(tNow("agent.images.compressUnsupported"));
    context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    let dataUrl = canvas.toDataURL("image/jpeg", quality);
    let adjusted = quality;
    while (dataUrl.length > AGENT_IMAGE_MAX_CHARS && adjusted > 0.4) {
      adjusted -= 0.15;
      dataUrl = canvas.toDataURL("image/jpeg", adjusted);
    }
    if (dataUrl.length > AGENT_IMAGE_MAX_CHARS) throw new Error(tNow("agent.images.stillTooLarge"));
    return dataUrl;
  } finally {
    bitmap.close?.();
  }
}

export function canAttachAgentImages(vision: { capable: boolean | null } | undefined): boolean {
  return vision?.capable === true;
}

/** 从剪贴板或拖拽 DataTransfer 中提取所有图片 File（兼容截图粘贴、网页复制图片与本地拖入）。 */
export function extractClipboardImages(data: DataTransfer | null | undefined): File[] {
  if (!data) return [];
  const files: File[] = [];
  if (data.items && data.items.length > 0) {
    for (const item of Array.from(data.items)) {
      if (item.kind !== "file" || !item.type.startsWith("image/")) continue;
      const file = item.getAsFile();
      if (file) files.push(file);
    }
  }
  if (files.length === 0 && data.files && data.files.length > 0) {
    for (const file of Array.from(data.files)) {
      if (file.type.startsWith("image/")) files.push(file);
    }
  }
  return files;
}
