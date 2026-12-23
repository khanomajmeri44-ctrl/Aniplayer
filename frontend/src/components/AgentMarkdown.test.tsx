import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import AgentMarkdown from "./AgentMarkdown";

describe("agent markdown pipe table", () => {
  it("renders header row and inline bold inside cells", () => {
    const html = renderToStaticMarkup(
      <AgentMarkdown content={"|番剧|评分|\n|---|---|\n|**葬送的芙莉莲**|9.4|"} />,
    );
    expect(html).toContain("<table");
    expect(html).toContain(">番剧</th>");
    expect(html).toContain("<strong>葬送的芙莉莲</strong>");
    expect(html).not.toContain("**");
  });

  it("keeps separator-less tables as body rows", () => {
    const html = renderToStaticMarkup(<AgentMarkdown content={"|01|下载中|\n|02|卡死|"} />);
    expect(html).toContain("<table");
    expect(html).not.toContain("<th");
    expect(html).toContain(">下载中</td>");
  });

  it("still renders lists and bold outside tables", () => {
    const html = renderToStaticMarkup(<AgentMarkdown content={"- **要点**\n- 次要"} />);
    expect(html).toContain("<ul>");
    expect(html).toContain("<strong>要点</strong>");
  });

  it("renders standalone horizontal rules", () => {
    const html = renderToStaticMarkup(<AgentMarkdown content={"上\n\n---\n\n下"} />);
    expect(html).toContain("<hr");
    expect(html).toContain("上");
    expect(html).toContain("下");
  });

  it("renders blockquotes with attribution line", () => {
    const html = renderToStaticMarkup(<AgentMarkdown content={"> 资料来源：Bangumi\n> 评分 9.4"} />);
    expect(html).toContain("<blockquote");
    expect(html).toContain("资料来源：Bangumi");
    expect(html).not.toContain("&gt;");
  });

  it("renders strikethrough inline", () => {
    const html = renderToStaticMarkup(<AgentMarkdown content={"~~已过期~~ 现价 9.4"} />);
    expect(html).toContain("<del>已过期</del>");
  });
});

describe("agent markdown theme reply (web shows disabled apply button)", () => {
  const paletteReply = [
    "好嘞，给你一套「奶昔马卡龙」主题。整体思路是高明度低饱和。",
    "",
    "| 用途 | 色值 | 说明 |",
    "| --- | --- | --- |",
    "| 主色（按钮/进度条） | #FFB7C5 樱花粉 | 界面的主角音 |",
    "| 主色深阶（悬停/按下） | #FF9BB0 | 比主色深一档 |",
    "| 辅助色 | #A8E6CF 薄荷奶绿 | 标签、已看完标记 |",
    "| 正文文字 | #5B4B49 莓果棕 | 别用纯黑 |",
  ].join("\n");

  it("assistant theme reply renders no inline apply UI (AgentPage owns the functional row)", () => {
    const html = renderToStaticMarkup(<AgentMarkdown content={paletteReply} role="assistant" />);
    expect(html).not.toContain("一键应用");
    expect(html).not.toContain("手机应用");
    // 表格本身仍正常渲染。
    expect(html).toContain("#FFB7C5");
  });

  it("user role and ordinary replies render no apply button", () => {
    expect(renderToStaticMarkup(<AgentMarkdown content={paletteReply} role="user" />)).not.toContain("一键应用");
    expect(renderToStaticMarkup(<AgentMarkdown content="帮你整理出 4 个候选。" role="assistant" />)).not.toContain("一键应用");
  });

  it("renders copy buttons on fenced code blocks including magnets", () => {
    const html = renderToStaticMarkup(
      <AgentMarkdown content={"```\nmagnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567\n```"} role="assistant" />,
    );
    expect(html).toContain("agent-code-copy");
    expect(html).toContain("复制磁力");
  });

  it("renders nested inline code inside bold and mixed heading+list blocks without raw backticks", () => {
    const content = [
      "### 配色说明（Google Material 风）",
      "- **主色 `#1A73E8`（Google Blue）**：按钮、导航选中态都用它",
      "- **文字 `#202124` / 次要 `#5F6368`**：谷歌官方灰阶",
    ].join("\n");
    const html = renderToStaticMarkup(<AgentMarkdown content={content} role="assistant" />);
    expect(html).toContain("<ul>");
    expect(html).toContain("<strong>主色 <code>#1A73E8</code>（Google Blue）</strong>");
    expect(html).toContain("<code>#202124</code>");
    expect(html).toContain("<code>#5F6368</code>");
    expect(html).not.toContain("`");
    expect(html).not.toContain("- <strong>");
  });
});
