// 精准空降分享链接 (2026-11-04 右键菜单): 在当前页 URL 上写入/清除 t= 秒参数。
// 语义与页内改参惯例一致(new URL + searchParams.set, WatchPage.tsx 换源处先例)。
export function withTimeParam(href: string, seconds: number | null | undefined): string {
  const target = new URL(href, typeof window === "undefined" ? "http://local" : window.location.href);
  const value = Number(seconds);
  if (Number.isFinite(value) && value > 0) target.searchParams.set("t", String(Math.floor(value)));
  else target.searchParams.delete("t");
  return target.toString();
}
