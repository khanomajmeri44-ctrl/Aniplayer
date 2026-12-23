/** Apply loading hints to already sanitized comment HTML. The sanitizer and
 * URL/proxy rules remain authoritative; this policy never replaces them. */
export function deferBgmCommentImages(safeHtml: string): string {
  if (typeof document === "undefined" || !/<img\b/i.test(safeHtml)) return safeHtml;
  // A template is inert: normalizing hints must not start any image request.
  const template = document.createElement("template");
  template.innerHTML = safeHtml;
  for (const image of template.content.querySelectorAll("img")) {
    image.setAttribute("loading", "lazy");
    image.setAttribute("decoding", "async");
    image.setAttribute("fetchpriority", "low");
  }
  return template.innerHTML;
}
