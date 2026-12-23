import { describe, expect, it } from "vitest";
import { absoluteBgmUrl, bgmCommentPlainText, bgmDirectImageFallback, buildReplyQuote, parseBgmEpComments, proxiedBgmImageUrl, selectBgmEpisodeId } from "./bgmComments";

const fixture = `
<div id="entry">
  <div id="post_101" class="topic_post">
    <div class="avatar" style="background-image:url('//lain.bgm.tv/pic/user/l/000/01/02/102.jpg')"></div>
    <div class="text"><strong><a href="/user/102">月月</a></strong>
      <small class="grey"><a href="#post_101" class="floor-anchor">#1</a> - 2026-07-06 21:04</small>
    </div>
    <div class="message clearit"><p>这一集的<b>演出</b>太棒了 <img src="/img/smiles/01.gif" alt="(笑)"><span style="font-weight:bold">名场面</span></p>
      <div class="topic_sub_reply"><div id="post_999">子回复应被排除</div></div>
    </div>
  </div>
  <div id="post_102" class="topic_post">
    <div class="avatar" style="background-image:url('/pic/user/l/crt/00/00.jpg')"></div>
    <div class="text"><strong><a href="/user/999">路人</a></strong>
      <small class="grey"><a href="#post_102" class="floor-anchor">#2</a> - 2026-07-07 08:00</small>
    </div>
    <div class="message clearit"><p><a href="/subject/495291">主页链接</a><a href="javascript:evil()">坏链接</a><span onclick="evil()">点击</span></p></div>
  </div>
  <div id="post_103" class="topic_post"><div class="message clearit"></div></div>
</div>`;

describe("parseBgmEpComments", () => {
  it("extracts comments in order with meta and sanitized html", () => {
    const comments = parseBgmEpComments(fixture, [101]);
    expect(comments.map((comment) => comment.id)).toEqual([101, 102]);
    expect(comments[0].nickname).toBe("月月");
    expect(comments[0].avatarUrl).toBe("/api/v1/bgm/img?u=https%3A%2F%2Flain.bgm.tv%2Fpic%2Fuser%2Fl%2F000%2F01%2F02%2F102.jpg");
    expect(comments[0].date).toBe("2026-07-06 21:04");
    expect(comments[0].floor).toBe(1);
    expect(comments[0].erasable).toBe(true);
    expect(comments[0].html).toContain("演出");
    expect(comments[0].html).toContain("/api/v1/bgm/img?u=https%3A%2F%2Fbgm.tv%2Fimg%2Fsmiles%2F01.gif");
    expect(comments[0].html).not.toContain("topic_sub_reply");
    expect(comments[0].html).toContain("font-weight");
    expect(comments[1].erasable).toBe(false);
  });

  it("strips scripts, inline handlers and javascript links", () => {
    const comments = parseBgmEpComments(fixture, []);
    const html = comments[1].html;
    expect(html).toContain("主页链接");
    expect(html).toContain("https://bgm.tv/subject/495291");
    expect(html).not.toContain("javascript:");
    expect(html).not.toContain("onclick");
    expect(html).toContain("点击");
  });

  it("skips empty messages and blank pages", () => {
    expect(parseBgmEpComments(fixture, []).map((c) => c.id)).not.toContain(103);
    expect(parseBgmEpComments("", [])).toEqual([]);
  });
});

describe("selectBgmEpisodeId", () => {
  const rows = [
    { id: 11, type: 0, ep: 1, name: "さよならララ 第一話", name_cn: "第一次" },
    { id: 12, type: 0, ep: 2, name: "第二話", name_cn: "第二次" },
    { id: 13, type: 1, ep: 0, name: "SP", name_cn: "SP" },
  ];

  it("prefers the exact episode number and ignores non-tv rows", () => {
    expect(selectBgmEpisodeId(rows, 2, undefined, undefined)).toBe(12);
  });

  it("falls back to original/localized name matching for global numbering", () => {
    expect(selectBgmEpisodeId(rows, 73, "第二話", undefined)).toBe(12);
    expect(selectBgmEpisodeId(rows, 73, undefined, "第一次")).toBe(11);
    expect(selectBgmEpisodeId(rows, 99, undefined, undefined)).toBe(0);
  });
});

describe("buildReplyQuote and url helper", () => {
  it("builds a bbcode quote from plain text", () => {
    expect(buildReplyQuote("月月", "<p>  好看   的 </p>")).toBe("[quote]月月：好看 的[/quote]\n");
  });
  it("absolutizes protocol-relative and root-relative bgm urls", () => {
    expect(absoluteBgmUrl("//lain.bgm.tv/a.jpg")).toBe("https://lain.bgm.tv/a.jpg");
    expect(absoluteBgmUrl("/img/smiles/01.gif")).toBe("https://bgm.tv/img/smiles/01.gif");
    expect(absoluteBgmUrl("https://bgm.tv/x")).toBe("https://bgm.tv/x");
  });
});

describe("bgm image proxy routing", () => {
  it("routes bgm-host images through the backend proxy and leaves other hosts direct", () => {
    expect(proxiedBgmImageUrl("/img/smiles/tv/15.gif")).toBe("/api/v1/bgm/img?u=https%3A%2F%2Fbgm.tv%2Fimg%2Fsmiles%2Ftv%2F15.gif");
    expect(proxiedBgmImageUrl("//lain.bgm.tv/pic/user/a.jpg")).toBe("/api/v1/bgm/img?u=https%3A%2F%2Flain.bgm.tv%2Fpic%2Fuser%2Fa.jpg");
    expect(proxiedBgmImageUrl("https://s2.loli.net/2025/a.jpg")).toBe("https://s2.loli.net/2025/a.jpg");
    expect(proxiedBgmImageUrl("https://evil.example.com/a.png")).toBe("https://evil.example.com/a.png");
  });

  function messageHtml(message: string): string {
    const comments = parseBgmEpComments(
      `<div id="post_301"><div class="message clearit">${message}</div></div>`,
      [],
    );
    return comments[0]?.html ?? "";
  }

  it("upgrades http images to https instead of emptying them, proxying only bgm hosts", () => {
    const html = messageHtml(`<img src="http://ww4.sinaimg.cn/large/a.jpg">图<img src="http://bgm.tv/img/smiles/tv/15.gif">`);
    expect(html).toContain('src="https://ww4.sinaimg.cn/large/a.jpg"');
    expect(html).toContain("/api/v1/bgm/img?u=https%3A%2F%2Fbgm.tv%2Fimg%2Fsmiles%2Ftv%2F15.gif");
    expect(html).not.toContain('src=""');
    expect(html).not.toContain("http:");
  });

  it("upgrades http links for navigation without image-proxying them", () => {
    const html = messageHtml(`<a href="http://bgm.tv/subject/1">链接</a>`);
    expect(html).toContain('href="https://bgm.tv/subject/1"');
    expect(html).not.toContain("/api/v1/bgm/img");
  });

  it("keeps https src on external hosts untouched and still empties unknown schemes", () => {
    const html = messageHtml(`<img src="https://s2.loli.net/a.png" alt="外站"><img src="data:image/png;base64,xxx">`);
    expect(html).toContain('src="https://s2.loli.net/a.png"');
    expect(html).toContain('src=""');
  });

  it("extracts plain text for optimistic-pin dedup", () => {
    expect(bgmCommentPlainText("<p>这一集的<b>演出</b>太棒了 &amp; 手法</p>")).toBe("这一集的演出太棒了 & 手法");
  });

  it("falls back from proxied url to direct https on load failure", () => {
    const proxied = proxiedBgmImageUrl("//lain.bgm.tv/pic/user/l/a.jpg");
    expect(bgmDirectImageFallback(proxied)).toBe("https://lain.bgm.tv/pic/user/l/a.jpg");
    // 非代理地址（外站直连/相对路径/空值）没有回退。
    expect(bgmDirectImageFallback("https://s2.loli.net/a.png")).toBeNull();
    expect(bgmDirectImageFallback("/img/smiles/tv/15.gif")).toBeNull();
    expect(bgmDirectImageFallback("")).toBeNull();
  });
});

describe("sanitizeMessageHtml bypass regression (VULN-027)", () => {
  function messageHtml(message: string): string {
    const comments = parseBgmEpComments(
      `<div id="post_201"><div class="message clearit">${message}</div></div>`,
      [],
    );
    return comments[0]?.html ?? "";
  }

  it("strips event handlers separated by slash", () => {
    const html = messageHtml(`<img src="/img/smiles/01.gif"/onerror=alert(1)>表情`);
    expect(html).not.toContain("onerror");
    expect(html).toContain("表情");
  });

  it("drops entity-encoded javascript links instead of passing them through", () => {
    const html = messageHtml(`<a href="jav&#x09;ascript:alert(1)">坏链接</a>正文`);
    expect(html).not.toContain("ascript:");
    expect(html).toContain("正文");
    expect(html).toContain('href=""');
  });

  it("keeps https, mailto, hash and same-origin relative links", () => {
    const html = messageHtml(
      `<a href="https://bgm.tv/subject/1">外站</a><a href="mailto:a@b.c">邮</a><a href="#post_1">楼</a><a href="/subject/2">站内</a>`,
    );
    expect(html).toContain('href="https://bgm.tv/subject/1"');
    expect(html).toContain('href="mailto:a@b.c"');
    expect(html).toContain('href="#post_1"');
    expect(html).toContain('href="https://bgm.tv/subject/2"');
  });
});

it("resolves provider sort, kind and ambiguity before allowing a comment target", () => {
  const entries = [
    { id: 6, type: 0, ep: 1, name: "First" },
    { id: 7, type: 1, ep: 0, sort: 1, name: "First" },
    { id: 8, type: 1, ep: 0, sort: 2.5, name: "Extra" },
    { id: 9, type: 2, ep: 1, name: "First" },
  ];
  expect(selectBgmEpisodeId(entries, 1)).toBe(6);
  expect(selectBgmEpisodeId(entries, 1, undefined, undefined, "sp")).toBe(7);
  expect(selectBgmEpisodeId(entries, 2.5, undefined, undefined, "sp")).toBe(8);
  expect(selectBgmEpisodeId(entries.slice(0, 1), 1, "First", undefined, "sp")).toBe(0);
  const ambiguous = [...entries, { id: 10, type: 1, sort: 1, name: "Extra" }];
  expect(selectBgmEpisodeId(ambiguous, 1, undefined, undefined, "sp")).toBe(0);
  expect(selectBgmEpisodeId(ambiguous, 1, "First", undefined, "sp")).toBe(7);
  expect(selectBgmEpisodeId(ambiguous, 3, "Extra", undefined, "sp")).toBe(0);
});
