/** Only the owned authenticated proxy supports variants. Other URLs retain
 * their existing routing, fallback and animation behavior. */
export function imageVariant(url: string | undefined, size: 192 | 384 | 768): string | undefined {
  if (!url?.startsWith("/api/v1/media/image?")) return url;
  const parsed = new URL(url, "https://aniplayer.invalid");
  parsed.searchParams.set("size", String(size));
  return `${parsed.pathname}${parsed.search}${parsed.hash}`;
}
