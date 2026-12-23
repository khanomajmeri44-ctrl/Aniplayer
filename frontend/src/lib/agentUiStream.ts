import {
  MAX_AGENT_UI_STREAM_CHARS,
  normalizeAgentUiDocument,
  type AgentUiDocument,
  type AgentUiStream,
} from "../agentUi";

type Container = "{" | "[";

function scanPrefix(source: string): {
  text: string;
  stack: Container[];
  inString: boolean;
} {
  const stack: Container[] = [];
  let inString = false;
  let escaped = false;
  let i = 0;

  for (; i < source.length; i += 1) {
    const ch = source[i];
    if (inString) {
      if (escaped) {
        escaped = false;
      } else if (ch === "\\") {
        escaped = true;
      } else if (ch === '"') {
        inString = false;
      }
      continue;
    }
    if (ch === '"') {
      inString = true;
    } else if (ch === "{" || ch === "[") {
      stack.push(ch);
    } else if (ch === "}" || ch === "]") {
      const expected = ch === "}" ? "{" : "[";
      if (stack.length > 0 && stack[stack.length - 1] === expected) {
        stack.pop();
      }
    }
  }

  let text = source;
  if (inString) {
    // Drop dangling trailing backslash or incomplete \uXXXX escape before closing quote
    if (escaped) {
      text = text.slice(0, -1);
    } else {
      const unicodeTail = text.match(/\\u[0-9a-fA-F]{0,3}$/);
      if (unicodeTail) {
        text = text.slice(0, -unicodeTail[0].length);
      }
    }
    text += '"';
  }
  return { text, stack, inString };
}

function stripIncompleteTail(raw: string, stack: Container[]): string {
  let text = raw.trimEnd();
  // Repeatedly strip incomplete trailing tokens (commas, colons, partial keywords/numbers, dangling object keys)
  for (let pass = 0; pass < 6; pass += 1) {
    const before = text;
    text = text.trimEnd();
    if (!text) return "";

    // Trailing comma
    if (text.endsWith(",")) {
      text = text.slice(0, -1).trimEnd();
      continue;
    }

    // Incomplete keyword literal: t/tr/tru, f/fa/fal/fals, n/nu/nul
    const kwMatch = text.match(/(?:^|[\s,[:])(t|tr|tru|f|fa|fal|fals|n|nu|nul)$/);
    if (kwMatch) {
      text = text.slice(0, text.length - kwMatch[1].length).trimEnd();
      continue;
    }

    // Incomplete number: trailing '-', '.', 'e', 'E', 'e+', 'e-'
    const numMatch = text.match(/(?:^|[\s,[:])(-|\d+\.|\d+(?:\.\d+)?[eE][+-]?)$/);
    if (numMatch) {
      text = text.slice(0, text.length - numMatch[1].length).trimEnd();
      continue;
    }

    // Trailing colon with no value: remove `"key":`
    if (text.endsWith(":")) {
      const keyColon = text.match(/,?\s*"(?:\\.|[^"\\])*"\s*:$/);
      if (keyColon) {
        text = text.slice(0, text.length - keyColon[0].length).trimEnd();
        continue;
      }
    }

    // Inside an object, a dangling `"key"` right after `{` or `,` with no `:`
    if (stack.length > 0 && stack[stack.length - 1] === "{") {
      const danglingKey = text.match(/([,{])\s*"(?:\\.|[^"\\])*"$/);
      if (danglingKey) {
        const keep = danglingKey[1] === "{" ? "{" : "";
        text = text.slice(0, text.length - danglingKey[0].length) + keep;
        continue;
      }
    }

    if (text === before) break;
  }
  return text;
}

function closeContainers(raw: string): string {
  const scanned = scanPrefix(raw);
  const cleaned = stripIncompleteTail(scanned.text, scanned.stack);
  if (!cleaned) return "";
  // Re-scan cleaned text to get exact open container stack
  const finalScan = scanPrefix(cleaned);
  let closed = finalScan.text;
  for (let i = finalScan.stack.length - 1; i >= 0; i -= 1) {
    closed += finalScan.stack[i] === "{" ? "}" : "]";
  }
  return closed;
}

export function repairJsonPrefix(raw: string): unknown {
  if (typeof raw !== "string") return undefined;
  const trimmed = raw.slice(0, MAX_AGENT_UI_STREAM_CHARS).trim();
  if (!trimmed || (trimmed[0] !== "{" && trimmed[0] !== "[")) return undefined;

  try {
    return JSON.parse(trimmed);
  } catch {
    // Continue to prefix repair
  }

  let candidate = trimmed;
  for (let attempt = 0; attempt < 8; attempt += 1) {
    const closed = closeContainers(candidate);
    if (closed) {
      try {
        return JSON.parse(closed);
      } catch {
        // Back off to previous safe delimiter outside or before last token
      }
    }
    const cut = Math.max(
      candidate.lastIndexOf(","),
      candidate.lastIndexOf("{"),
      candidate.lastIndexOf("["),
    );
    if (cut <= 0) break;
    candidate = candidate.slice(0, cut);
  }
  return undefined;
}

export function parseStreamingAgentUi(stream?: AgentUiStream | null): AgentUiDocument | undefined {
  if (!stream || stream.tool !== "render_ui" || typeof stream.arguments !== "string") return undefined;
  const parsed = repairJsonPrefix(stream.arguments);
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return undefined;
  const record = parsed as Record<string, unknown>;
  const candidate = record.document !== undefined ? record.document : record;
  return normalizeAgentUiDocument(candidate);
}
