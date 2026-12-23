// URL predicates avoid Playwright-version-dependent '?' glob semantics.
export const isSubtitleCatalog = (url) => url.pathname === "/api/subtitles";
export const isVideoMetadata = (url) => url.pathname === "/api/video/meta";
