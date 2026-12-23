import { tNow } from "../i18n";

// bgm.tv 章节吐槽的网页端解析与集数匹配。
// 服务端 /api/v1/bgm/ep/{id}/comments 返回 bgm.tv 分集页 HTML + 当前账号
// 可删除的评论 id 集合（与安卓端 PortraitComments 同一契约与同一套解析
// 语义——post_N 分块、message clearit 正文、楼层小字、erasable 集合）。
// 解析用与安卓一致的正则策略：可在 node 测试环境运行，不依赖 DOM。

export interface BgmEpisodeRow {
  id: number;
  type?: number;
  ep?: number;
  sort?: number;
  name?: string;
  name_cn?: string;
}

export interface BgmComment {
  id: number;
  nickname: string;
  avatarUrl: string;
  date: string;
  floor: number | null;
  /** 已净化的正文 HTML（相对链接已绝对化，脚本与事件属性已剥离）。 */
  html: string;
  erasable: boolean;
}

export function selectBgmEpisodeId(
  rows: BgmEpisodeRow[],
  episode: number,
  originalName?: string,
  name?: string,
  kind: "tv" | "sp" = "tv",
): number {
  const type = kind === "sp" ? 1 : 0;
  const numbered = new Set<number>();
  const named = new Set<number>();
  for (const row of rows) {
    if ((row.type ?? 0) !== type || !Number.isSafeInteger(row.id) || row.id <= 0) continue;
    // Match the catalog's official number. Specials may have ep=0 and use sort.
    const official = row.sort && row.sort > 0 ? row.sort : row.ep;
    if (official != null && Math.abs(official - episode) < 0.001) numbered.add(row.id);
    if ((originalName?.trim() && row.name === originalName) || (name?.trim() && row.name_cn === name)) named.add(row.id);
  }
  if (numbered.size === 1) return [...numbered][0];
  const possible = [...named].filter(id => !numbered.size || numbered.has(id));
  return possible.length === 1 ? possible[0] : 0;
}

export function absoluteBgmUrl(value: string): string {
  if (value.startsWith("//")) return `https:${value}`;
  if (value.startsWith("/")) return `https://bgm.tv${value}`;
  return value;
}

/** bgm 站内静态 host 白名单（与后端 /api/v1/bgm/img 的 SSRF 校验一致）。 */
const BGM_IMAGE_HOSTS = /^(bgm\.tv|lain\.bgm\.tv)$/i;

const BGM_PROXY_MARKER = "/api/v1/bgm/img?u=";

/**
 * 代理图加载失败时的回退地址：还原出直连 https 地址；已是直连（或无法
 * 还原）返回 null。用于「代理 404/不可达 → 直连 → 隐藏」的容错链，兼容
 * 尚未部署图片代理的旧后端。
 */
export function bgmDirectImageFallback(src: string): string | null {
  if (!src.startsWith(BGM_PROXY_MARKER)) return null;
  try {
    const direct = new URL(src, "http://localhost").searchParams.get("u") || "";
    return /^https:\/\//.test(direct) ? direct : null;
  } catch {
    return null;
  }
}

/**
 * bgm 站内图片（表情 /img/smiles/**、头像、贴图）改走后端代理：评论 HTML
 * 由服务端抓取（必要时经 outbound_proxy），浏览器直连 bgm.tv 不保证可达；
 * 外站图片保持直连。输入允许 //、/ 相对形式，统一绝对化后再判断。
 */
export function proxiedBgmImageUrl(value: string): string {
  const absolute = absoluteBgmUrl(value.trim());
  const host = /^https:\/\/([^/?#]+)(?:[/?#].*)?$/i.exec(absolute)?.[1];
  if (host && BGM_IMAGE_HOSTS.test(host)) {
    return `/api/v1/bgm/img?u=${encodeURIComponent(absolute)}`;
  }
  return absolute;
}

/** 评论正文的纯文本（去标签 + 解实体），用于乐观置顶与刷新结果的去重比对。 */
export function bgmCommentPlainText(messageHtml: string): string {
  return decodeEntities(messageHtml.replace(/<[^>]+>/g, "")).replace(/\s+/g, " ").trim();
}

const ENTITY_MAP: Array<[string, string]> = [
  ["&lt;", "<"], ["&gt;", ">"], ["&quot;", '"'], ["&#39;", "'"], ["&apos;", "'"], ["&nbsp;", " "], ["&amp;", "&"],
];

function decodeEntities(text: string): string {
  if (!text.includes("&")) return text;
  let out = text;
  for (const [raw, character] of ENTITY_MAP) out = out.split(raw).join(character);
  return out;
}

/** 安卓端同款正文提取：message clearit 块截止于子回复/点赞区。 */
function extractMessageHtml(block: string): string | null {
  const marker = "message clearit";
  const markerIndex = block.indexOf(marker);
  if (markerIndex < 0) return null;
  const from = block.indexOf(">", markerIndex);
  if (from < 0) return null;
  let to = block.length;
  for (const stop of ['<div class="likes_grid"', '<div class="topic_sub_reply"', '<div class="cmt_sub_content"']) {
    const position = block.indexOf(stop, from);
    if (position >= from && position < to) to = position;
  }
  let content = block.substring(from + 1, to).trim();
  if (content.endsWith("</div>")) content = content.slice(0, -"</div>".length).trim();
  return content || null;
}

/** 解析层正则预过滤（纵深防御之一层；浏览器渲染前还会过 DOMPurify 白名单）。 */
function sanitizeMessageHtml(html: string): string {
  let out = html
    .replace(/<(script|style|iframe|form)\b[^>]*>[\s\S]*?<\/\1>/gi, "")
    .replace(/<(script|style|iframe|link|meta|input|button|textarea|select)\b[^>]*\/?>/gi, "")
    // `/` 也是合法属性分隔符 (<img src=x/onerror=...>), 不能要求事件属性前有空白。
    .replace(/(?:\s|\/)+on[a-z]+\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)/gi, "")
    .replace(/(href|src)\s*=\s*("|')\s*javascript:[^"']*\2/gi, "");
  out = out.replace(/(href|src)\s*=\s*("|')([^"']+)\2/gi, (match, attribute: string, quote: string, value: string) => {
    const trimmed = value.trim();
    // 以解码并去掉控制字符后的值判断 scheme —— 浏览器解析 URL 时会忽略
    // scheme 内的制表/换行, 故 jav&#x09;ascript: 与 javascript: 等价;
    // 带未知 scheme 的属性一律清空, 不再原样放行。
    const decoded = decodeEntities(trimmed)
      .replace(/&#x([0-9a-f]+);/gi, (_, hex: string) => String.fromCodePoint(Number.parseInt(hex, 16)))
      .replace(/&#(\d+);/g, (_, dec: string) => String.fromCodePoint(Number.parseInt(dec, 10)));
    // 控制字符正是要剥离的目标(含 \x00-\x1f), no-control-regex 在此不适用。
    // eslint-disable-next-line no-control-regex
    const compact = decoded.replace(/[\s\x00-\x1f]/g, "");
    if (/^[a-z][a-z0-9+.-]*:/i.test(compact)) {
      // http:// 图片会被浏览器按混合内容整段拦截（破图+alt 的直接来源）：
      // 升级为 https，bgm 站内地址随后走图片代理，外站直连。href 链接只升级
      // 不代理；实体混淆的 scheme 形式无法可靠升级，维持清空。
      if (/^http:/i.test(compact) && /^http:/i.test(trimmed)) {
        const upgraded = trimmed.replace(/^http:/i, "https:");
        const resolved = /^src$/i.test(attribute) ? proxiedBgmImageUrl(upgraded) : upgraded;
        return `${attribute}=${quote}${resolved}${quote}`;
      }
      return /^(https:|mailto:|#)/i.test(compact) ? match : `${attribute}=""`;
    }
    if (trimmed.startsWith("//") || trimmed.startsWith("/")) {
      // src 指向 bgm 站内时改走图片代理；href 保持站内绝对地址不代理。
      const resolved = /^src$/i.test(attribute)
        ? proxiedBgmImageUrl(trimmed)
        : absoluteBgmUrl(trimmed);
      return `${attribute}=${quote}${resolved}${quote}`;
    }
    return match;
  });
  return out.trim();
}

export function parseBgmEpComments(pageHtml: string, erasable: Array<number> = []): BgmComment[] {
  if (!pageHtml) return [];
  const erasableSet = new Set(erasable);
  const starts = [...pageHtml.matchAll(/<div id="post_\d+"/g)].map((match) => match.index ?? 0);
  const comments: BgmComment[] = [];
  for (const [index, start] of starts.entries()) {
    const end = index + 1 < starts.length ? starts[index + 1] : pageHtml.length;
    const block = pageHtml.substring(start, end);
    const id = Number.parseInt((block.match(/id="post_(\d+)"/) || [])[1] || "", 10) || 0;
    if (!id) continue;
    let message = extractMessageHtml(block);
    if (!message) continue;
    message = sanitizeMessageHtml(message);
    const hasMedia = /<img\b/i.test(message);
    const text = message.replace(/<[^>]+>/g, "").trim();
    if (!text && !hasMedia) continue;
    const nickname = (block.match(/<strong><a href="[^"]*"[^>]*>([\s\S]*?)<\/a><\/strong>/) || [])[1];
    const avatar = (block.match(/class="avatar"[\s\S]*?background-image:url\('([^']+)'\)/) || [])[1];
    const small = (block.match(/floor-anchor">#\d+<\/a> - ([^<]+)<\/small>/) || [])[1] || "";
    const floor = Number.parseInt((block.match(/floor-anchor">#(\d+)<\/a>/) || [])[1] || "", 10) || null;
    comments.push({
      id,
      nickname: nickname ? decodeEntities(nickname).trim() || tNow("detail.bgmComments.anonymous") : tNow("detail.bgmComments.anonymous"),
      avatarUrl: avatar ? proxiedBgmImageUrl(avatar) : "",
      date: small.trim(),
      floor,
      html: message,
      erasable: erasableSet.has(id),
    });
  }
  return comments;
}

/** 回复引用（与安卓端同款 BBCode；正文取纯文本前 120 字）。 */
export function buildReplyQuote(nickname: string, messageHtml: string): string {
  const text = messageHtml
    .replace(/<img\b[^>]*>/gi, " ")
    .replace(/<[^>]+>/g, "")
    .replace(/\s+/g, " ")
    .trim();
  return `[quote]${nickname}：${decodeEntities(text).slice(0, 120)}[/quote]\n`;
}
