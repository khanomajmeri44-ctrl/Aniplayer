import { Check, Copy } from "lucide-react";
import { Fragment, useState, type ReactNode } from "react";
import { useT } from "../i18n";
import { safeAgentLink } from "../lib/agentChat";
import { copyText } from "../lib/clipboard";

function CodeBlock({ raw }: { raw: string }) {
  const t = useT();
  const [copied, setCopied] = useState(false);
  const code = raw.replace(/^```[^\n]*\n?/, "").replace(/```$/, "").replace(/\n$/, "");
  const isMagnet = /^magnet:\?xt=/i.test(code.trim());
  return (
    <div className="agent-code-block">
      <button
        type="button"
        className={`agent-code-copy${copied ? " copied" : ""}`}
        aria-label={isMagnet ? t("agent.markdown.copyMagnetAria") : t("agent.markdown.copyCodeAria")}
        onClick={async () => {
          const res = await copyText(code.trim());
          if (res.ok) {
            setCopied(true);
            window.setTimeout(() => setCopied(false), 1800);
          }
        }}
      >
        {copied ? <Check size={12} /> : <Copy size={12} />}
        <span>{copied ? t("agent.markdown.copied") : isMagnet ? t("agent.markdown.copyMagnet") : t("agent.markdown.copy")}</span>
      </button>
      <pre><code>{code}</code></pre>
    </div>
  );
}

// Render a deliberately small Markdown subset as React nodes. No raw HTML.
function inline(text: string, depth = 0): ReactNode[] {
  if (depth >= 3) return [<Fragment key={0}>{text}</Fragment>];
  return text.split(/(\*\*[^*]+\*\*|~~[^~]+~~|`[^`]+`|\[[^\]]+\]\(https?:\/\/[^\s)]+\))/g).map((part, index) => {
    if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
      return <strong key={index}>{inline(part.slice(2, -2), depth + 1)}</strong>;
    }
    if (part.startsWith("~~") && part.endsWith("~~") && part.length > 4) {
      return <del key={index}>{inline(part.slice(2, -2), depth + 1)}</del>;
    }
    if (part.startsWith("`") && part.endsWith("`") && part.length > 2) {
      return <code key={index}>{part.slice(1, -1)}</code>;
    }
    const link = part.match(/^\[([^\]]+)\]\(([^)]+)\)$/);
    const href = link && safeAgentLink(link[2]);
    if (link && href) return <a key={index} href={href} target="_blank" rel="noreferrer">{link[1]}</a>;
    return <Fragment key={index}>{part}</Fragment>;
  });
}

function renderMixedLines(lines: string[], keyPrefix: string): ReactNode[] {
  const nodes: ReactNode[] = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (/^\s*[-*] /.test(line)) {
      const items: string[] = [];
      while (i < lines.length && /^\s*[-*] /.test(lines[i])) {
        items.push(lines[i].replace(/^\s*[-*] /, ""));
        i += 1;
      }
      nodes.push(<ul key={`${keyPrefix}-ul-${i}`}>{items.map((item, idx) => <li key={idx}>{inline(item)}</li>)}</ul>);
      continue;
    }
    if (/^\s*\d+[.)] /.test(line)) {
      const items: string[] = [];
      while (i < lines.length && /^\s*\d+[.)] /.test(lines[i])) {
        items.push(lines[i].replace(/^\s*\d+[.)] /, ""));
        i += 1;
      }
      nodes.push(<ol key={`${keyPrefix}-ol-${i}`}>{items.map((item, idx) => <li key={idx}>{inline(item)}</li>)}</ol>);
      continue;
    }
    if (/^#{1,6} /.test(line)) {
      nodes.push(<p key={`${keyPrefix}-h-${i}`}><strong>{inline(line.replace(/^#{1,6} /, ""))}</strong></p>);
      i += 1;
      continue;
    }
    const textLines: string[] = [];
    while (
      i < lines.length
      && !/^\s*[-*] /.test(lines[i])
      && !/^\s*\d+[.)] /.test(lines[i])
      && !/^#{1,6} /.test(lines[i])
    ) {
      textLines.push(lines[i]);
      i += 1;
    }
    nodes.push(
      <p key={`${keyPrefix}-p-${i}`}>
        {textLines.map((textLine, idx) => <Fragment key={idx}>{idx > 0 && <br />}{inline(textLine)}</Fragment>)}
      </p>,
    );
  }
  return nodes;
}

export default function AgentMarkdown({ content }: { content: string; role?: string }) {
  // 主题回复的色板与「应用主题」按钮由 AgentPage 的 chat-theme-apply 行渲染（可点、含字体联动），
  // 这里不再渲染置灰的旧版主题块。
  return <div className="agent-markdown">{content.split(/(```[\s\S]*?```)/g).map((block, index) => {
    if (block.startsWith("```")) return <CodeBlock key={index} raw={block} />;
    return <Fragment key={index}>{block.split(/\n\s*\n/).filter(Boolean).map((paragraph, part) => {
      const lines = paragraph.split("\n").filter(l => l.trim());
      if (lines.length === 1 && /^-{3,}$|^\*{3,}$/.test(lines[0].trim())) {
        // 独立分隔线: 不与表格分隔行冲突(表格行以 | 开头)
        return <hr key={part} style={{ border: "none", borderTop: "1px solid rgba(127,127,127,0.35)", margin: "6px 0" }} />;
      }
      if (lines.length >= 1 && lines.every(line => /^\s*> ?/.test(line))) {
        // 引用块: 去掉一层 "> " 前缀后按普通段落渲染
        return (
          <blockquote key={part} style={{ margin: "2px 0", padding: "2px 10px", borderLeft: "3px solid rgba(127,127,127,0.45)", opacity: 0.9 }}>
            {lines.map((line, i) => {
              const quoted = line.replace(/^\s*> ?/, "");
              return <Fragment key={i}>{i > 0 && <br />}{inline(quoted)}</Fragment>;
            })}
          </blockquote>
        );
      }
      if (lines.length >= 2 && lines.every(line => /^\s*\|/.test(line))) {
        // 管道表格: 表头行 + 可选 |---| 分隔行 + 数据行
        const rows = lines.map(line => line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map(cell => cell.trim()));
        const hasSeparator = rows.length >= 2 && rows[1].every(cell => /^:?-{2,}:?$/.test(cell));
        const header = hasSeparator ? rows[0] : null;
        const body = hasSeparator ? rows.slice(2) : rows;
        const columnCount = Math.max(...rows.map(row => row.length));
        return (
          <div key={part} style={{ overflowX: "auto" }}>
            <table style={{ borderCollapse: "collapse", width: "100%", fontSize: "0.92em" }}>
              {header && (
                <thead>
                  <tr>
                    {Array.from({ length: columnCount }, (_, col) => (
                      <th key={col} style={{ textAlign: "left", padding: "4px 8px", borderBottom: "1px solid rgba(127,127,127,0.45)" }}>{inline(header[col] ?? "")}</th>
                    ))}
                  </tr>
                </thead>
              )}
              <tbody>
                {body.map((row, rowIndex) => (
                  <tr key={rowIndex}>
                    {Array.from({ length: columnCount }, (_, col) => (
                      <td key={col} style={{ padding: "4px 8px", borderBottom: "1px solid rgba(127,127,127,0.22)" }}>{inline(row[col] ?? "")}</td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        );
      }
      return <Fragment key={part}>{renderMixedLines(lines, `${index}-${part}`)}</Fragment>;
    })}</Fragment>;
  })}
  </div>;
}
