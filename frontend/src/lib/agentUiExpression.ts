import type { AgentUiValue } from "../agentUi";

const MAX_EXPR_LENGTH = 1_200;
const MAX_TOKENS = 256;
const MAX_DEPTH = 32;
const MAX_STEPS = 512;

const FORBIDDEN_KEYS = new Set([
  "__proto__",
  "prototype",
  "constructor",
  "__defineGetter__",
  "__defineSetter__",
  "__lookupGetter__",
  "__lookupSetter__",
  "eval",
  "Function",
  "window",
  "document",
  "globalThis",
  "self",
  "process",
]);

type TokenKind =
  | "number"
  | "string"
  | "ident"
  | "op"
  | "lparen"
  | "rparen"
  | "lbracket"
  | "rbracket"
  | "dot"
  | "comma"
  | "question"
  | "colon"
  | "eof";

interface Token {
  kind: TokenKind;
  value: string;
}

class EvalAbort extends Error {}

function tokenize(input: string): Token[] {
  const tokens: Token[] = [];
  let i = 0;
  const len = input.length;

  while (i < len) {
    if (tokens.length >= MAX_TOKENS) throw new EvalAbort("too many tokens");
    const ch = input[i];
    if (ch <= " ") {
      i += 1;
      continue;
    }

    // String literals (single or double quotes)
    if (ch === "'" || ch === '"') {
      const quote = ch;
      i += 1;
      let str = "";
      let closed = false;
      while (i < len) {
        const c = input[i];
        if (c === "\\") {
          i += 1;
          if (i >= len) throw new EvalAbort("unterminated escape");
          const esc = input[i];
          if (esc === "n") str += "\n";
          else if (esc === "t") str += "\t";
          else if (esc === "r") str += "\r";
          else str += esc;
          i += 1;
        } else if (c === quote) {
          i += 1;
          closed = true;
          break;
        } else {
          str += c;
          i += 1;
        }
      }
      if (!closed) throw new EvalAbort("unterminated string");
      tokens.push({ kind: "string", value: str });
      continue;
    }

    // Number literals
    if ((ch >= "0" && ch <= "9") || (ch === "." && i + 1 < len && input[i + 1] >= "0" && input[i + 1] <= "9")) {
      const start = i;
      let hasDot = ch === ".";
      i += 1;
      while (i < len) {
        const c = input[i];
        if (c >= "0" && c <= "9") {
          i += 1;
        } else if (c === "." && !hasDot) {
          hasDot = true;
          i += 1;
        } else {
          break;
        }
      }
      tokens.push({ kind: "number", value: input.slice(start, i) });
      continue;
    }

    // Identifiers
    if ((ch >= "a" && ch <= "z") || (ch >= "A" && ch <= "Z") || ch === "_" || ch === "$") {
      const start = i;
      i += 1;
      while (i < len) {
        const c = input[i];
        if ((c >= "a" && c <= "z") || (c >= "A" && c <= "Z") || (c >= "0" && c <= "9") || c === "_" || c === "$") {
          i += 1;
        } else {
          break;
        }
      }
      const ident = input.slice(start, i);
      if (FORBIDDEN_KEYS.has(ident)) throw new EvalAbort("forbidden identifier");
      tokens.push({ kind: "ident", value: ident });
      continue;
    }

    // Multi-character operators
    const three = input.slice(i, i + 3);
    if (three === "===" || three === "!==") {
      tokens.push({ kind: "op", value: three });
      i += 3;
      continue;
    }
    const two = input.slice(i, i + 2);
    if (two === "==" || two === "!=" || two === "<=" || two === ">=" || two === "&&" || two === "||" || two === "??") {
      tokens.push({ kind: "op", value: two });
      i += 2;
      continue;
    }

    // Single-character punctuation & operators
    if (ch === "(") { tokens.push({ kind: "lparen", value: ch }); i += 1; continue; }
    if (ch === ")") { tokens.push({ kind: "rparen", value: ch }); i += 1; continue; }
    if (ch === "[") { tokens.push({ kind: "lbracket", value: ch }); i += 1; continue; }
    if (ch === "]") { tokens.push({ kind: "rbracket", value: ch }); i += 1; continue; }
    if (ch === ".") { tokens.push({ kind: "dot", value: ch }); i += 1; continue; }
    if (ch === ",") { tokens.push({ kind: "comma", value: ch }); i += 1; continue; }
    if (ch === "?") { tokens.push({ kind: "question", value: ch }); i += 1; continue; }
    if (ch === ":") { tokens.push({ kind: "colon", value: ch }); i += 1; continue; }
    if (ch === "+" || ch === "-" || ch === "*" || ch === "/" || ch === "%" || ch === "<" || ch === ">" || ch === "!") {
      tokens.push({ kind: "op", value: ch });
      i += 1;
      continue;
    }

    throw new EvalAbort(`unexpected char: ${ch}`);
  }

  tokens.push({ kind: "eof", value: "" });
  return tokens;
}

function safeReadOwn(target: unknown, key: string): unknown {
  if (target === null || target === undefined) return undefined;
  if (FORBIDDEN_KEYS.has(key)) throw new EvalAbort("forbidden property");
  if (typeof target === "string") {
    if (key === "length") return target.length;
    const idx = Number(key);
    if (Number.isInteger(idx) && idx >= 0 && idx < target.length) return target[idx];
    return undefined;
  }
  if (Array.isArray(target)) {
    if (key === "length") return target.length;
    const idx = Number(key);
    if (Number.isInteger(idx) && idx >= 0 && idx < target.length) return target[idx];
    return undefined;
  }
  if (typeof target !== "object") return undefined;
  if (!Object.prototype.hasOwnProperty.call(target, key)) return undefined;
  const desc = Object.getOwnPropertyDescriptor(target, key);
  if (!desc || !("value" in desc)) return undefined;
  return desc.value;
}

function toNumber(value: unknown): number {
  if (typeof value === "number") return Number.isFinite(value) ? value : 0;
  if (typeof value === "boolean") return value ? 1 : 0;
  if (typeof value === "string" && value.trim() !== "") {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : 0;
  }
  return 0;
}

function extractNumbers(items: unknown, key?: unknown): number[] {
  if (!Array.isArray(items)) return [];
  const prop = typeof key === "string" && key.trim() ? key.trim() : undefined;
  const values: number[] = [];
  for (const item of items.slice(0, 240)) {
    const raw = prop ? safeReadOwn(item, prop) : item;
    if (typeof raw === "number" && Number.isFinite(raw)) values.push(raw);
    else if (typeof raw === "string" && raw.trim() !== "" && Number.isFinite(Number(raw))) values.push(Number(raw));
  }
  return values;
}

function toText(value: unknown): string {
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  return "";
}

const BUILTIN_FUNCTIONS: Record<string, (...args: unknown[]) => unknown> = {
  round: (n, digits) => {
    const num = toNumber(n);
    const d = digits === undefined ? 0 : Math.max(0, Math.min(6, Math.trunc(toNumber(digits))));
    const factor = 10 ** d;
    return Math.round(num * factor) / factor;
  },
  floor: n => Math.floor(toNumber(n)),
  ceil: n => Math.ceil(toNumber(n)),
  abs: n => Math.abs(toNumber(n)),
  min: (...args) => (args.length ? Math.min(...args.map(toNumber)) : 0),
  max: (...args) => (args.length ? Math.max(...args.map(toNumber)) : 0),
  clamp: (n, lo, hi) => Math.max(toNumber(lo), Math.min(toNumber(hi), toNumber(n))),
  number: v => toNumber(v),
  fixed: (n, digits) => {
    const d = digits === undefined ? 1 : Math.max(0, Math.min(6, Math.trunc(toNumber(digits))));
    return toNumber(n).toFixed(d);
  },
  percent: (n, total) => {
    const num = toNumber(n);
    if (total === undefined) return `${Math.round(num * 100)}%`;
    const denom = toNumber(total);
    return denom === 0 ? "0%" : `${Math.round((num / denom) * 100)}%`;
  },
  string: v => toText(v),
  lower: s => (typeof s === "string" ? s.toLocaleLowerCase() : ""),
  upper: s => (typeof s === "string" ? s.toLocaleUpperCase() : ""),
  trim: s => (typeof s === "string" ? s.trim() : ""),
  includes: (haystack, needle) => {
    if (typeof haystack === "string") return haystack.toLocaleLowerCase().includes(toText(needle).toLocaleLowerCase());
    if (Array.isArray(haystack)) return haystack.includes(needle);
    return false;
  },
  startsWith: (s, prefix) => typeof s === "string" && s.startsWith(toText(prefix)),
  endsWith: (s, suffix) => typeof s === "string" && s.endsWith(toText(suffix)),
  join: (arr, sep) => (Array.isArray(arr) ? arr.map(v => toText(v)).join(typeof sep === "string" ? sep : ", ") : ""),
  slice: (v, start, end) => {
    const s = Math.trunc(toNumber(start));
    const e = end === undefined ? undefined : Math.trunc(toNumber(end));
    if (typeof v === "string") return v.slice(s, e);
    if (Array.isArray(v)) return v.slice(s, e);
    return "";
  },
  len: v => (typeof v === "string" || Array.isArray(v) ? v.length : 0),
  count: v => (Array.isArray(v) ? v.length : 0),
  sum: (arr, key) => extractNumbers(arr, key).reduce((acc, v) => acc + v, 0),
  avg: (arr, key) => {
    const nums = extractNumbers(arr, key);
    return nums.length ? nums.reduce((acc, v) => acc + v, 0) / nums.length : 0;
  },
  filter: (arr, key, expected) => {
    if (!Array.isArray(arr)) return [];
    const prop = typeof key === "string" ? key.trim() : "";
    if (!prop || FORBIDDEN_KEYS.has(prop)) return arr;
    return arr.slice(0, 240).filter(item => {
      const val = safeReadOwn(item, prop);
      if (expected === undefined || expected === "" || expected === "all") return Boolean(val);
      if (typeof expected === "string" && typeof val === "string") {
        return val.toLocaleLowerCase().includes(expected.toLocaleLowerCase());
      }
      return val === expected;
    });
  },
  coalesce: (...args) => args.find(v => v !== null && v !== undefined && v !== ""),
  not: v => !v,
};

class Parser {
  private pos = 0;
  private depth = 0;
  private steps = 0;
  private readonly tokens: Token[];
  private readonly scope: Record<string, unknown>;

  constructor(tokens: Token[], scope: Record<string, unknown>) {
    this.tokens = tokens;
    this.scope = scope;
  }

  private tick(): void {
    this.steps += 1;
    if (this.steps > MAX_STEPS) throw new EvalAbort("step limit exceeded");
  }

  private peek(): Token {
    return this.tokens[this.pos] || { kind: "eof", value: "" };
  }

  private consume(): Token {
    this.tick();
    const token = this.peek();
    this.pos += 1;
    return token;
  }

  private matchOp(...ops: string[]): string | null {
    const t = this.peek();
    if (t.kind === "op" && ops.includes(t.value)) {
      this.consume();
      return t.value;
    }
    return null;
  }

  parse(): unknown {
    const result = this.parseTernary();
    if (this.peek().kind !== "eof") throw new EvalAbort("unexpected trailing token");
    return result;
  }

  private enter(): void {
    this.depth += 1;
    if (this.depth > MAX_DEPTH) throw new EvalAbort("depth limit exceeded");
  }

  private leave(): void {
    this.depth -= 1;
  }

  private parseTernary(): unknown {
    this.enter();
    try {
      const cond = this.parseNullish();
      if (this.peek().kind === "question") {
        this.consume();
        const consequent = this.parseTernary();
        if (this.peek().kind !== "colon") throw new EvalAbort("expected :");
        this.consume();
        const alternate = this.parseTernary();
        return cond ? consequent : alternate;
      }
      return cond;
    } finally {
      this.leave();
    }
  }

  private parseNullish(): unknown {
    let left = this.parseOr();
    while (this.matchOp("??")) {
      const right = this.parseOr();
      left = left !== null && left !== undefined ? left : right;
    }
    return left;
  }

  private parseOr(): unknown {
    let left = this.parseAnd();
    while (this.matchOp("||")) {
      const right = this.parseAnd();
      left = left || right;
    }
    return left;
  }

  private parseAnd(): unknown {
    let left = this.parseEquality();
    while (this.matchOp("&&")) {
      const right = this.parseEquality();
      left = left && right;
    }
    return left;
  }

  private parseEquality(): unknown {
    let left = this.parseComparison();
    while (true) {
      const op = this.matchOp("===", "!==", "==", "!=");
      if (!op) break;
      const right = this.parseComparison();
      if (op === "===") left = left === right;
      else if (op === "!==") left = left !== right;
      else if (op === "==") left = left == right;
      else left = left != right;
    }
    return left;
  }

  private parseComparison(): unknown {
    let left = this.parseAdditive();
    while (true) {
      const op = this.matchOp("<", "<=", ">", ">=");
      if (!op) break;
      const right = this.parseAdditive();
      if (typeof left === "string" && typeof right === "string") {
        if (op === "<") left = left < right;
        else if (op === "<=") left = left <= right;
        else if (op === ">") left = left > right;
        else left = left >= right;
      } else {
        const l = toNumber(left);
        const r = toNumber(right);
        if (op === "<") left = l < r;
        else if (op === "<=") left = l <= r;
        else if (op === ">") left = l > r;
        else left = l >= r;
      }
    }
    return left;
  }

  private parseAdditive(): unknown {
    let left = this.parseMultiplicative();
    while (true) {
      const op = this.matchOp("+", "-");
      if (!op) break;
      const right = this.parseMultiplicative();
      if (op === "+") {
        if (typeof left === "string" || typeof right === "string") {
          left = `${toText(left)}${toText(right)}`;
        } else {
          left = toNumber(left) + toNumber(right);
        }
      } else {
        left = toNumber(left) - toNumber(right);
      }
    }
    return left;
  }

  private parseMultiplicative(): unknown {
    let left = this.parseUnary();
    while (true) {
      const op = this.matchOp("*", "/", "%");
      if (!op) break;
      const right = this.parseUnary();
      const l = toNumber(left);
      const r = toNumber(right);
      if (op === "*") left = l * r;
      else if (op === "/") left = r === 0 ? 0 : l / r;
      else left = r === 0 ? 0 : l % r;
    }
    return left;
  }

  private parseUnary(): unknown {
    const op = this.matchOp("!", "-", "+");
    if (op === "!") return !this.parseUnary();
    if (op === "-") return -toNumber(this.parseUnary());
    if (op === "+") return toNumber(this.parseUnary());
    return this.parsePostfix();
  }

  private parsePostfix(): unknown {
    let value = this.parsePrimary();
    while (true) {
      if (this.peek().kind === "dot") {
        this.consume();
        const prop = this.peek();
        if (prop.kind !== "ident") throw new EvalAbort("expected property name");
        this.consume();
        value = safeReadOwn(value, prop.value);
      } else if (this.peek().kind === "lbracket") {
        this.consume();
        const index = this.parseTernary();
        if (this.peek().kind !== "rbracket") throw new EvalAbort("expected ]");
        this.consume();
        if (typeof index === "string" || typeof index === "number") {
          value = safeReadOwn(value, String(index));
        } else {
          value = undefined;
        }
      } else {
        break;
      }
    }
    return value;
  }

  private parsePrimary(): unknown {
    const token = this.peek();
    if (token.kind === "number") {
      this.consume();
      return Number(token.value);
    }
    if (token.kind === "string") {
      this.consume();
      return token.value;
    }
    if (token.kind === "lparen") {
      this.consume();
      const inner = this.parseTernary();
      if (this.peek().kind !== "rparen") throw new EvalAbort("expected )");
      this.consume();
      return inner;
    }
    if (token.kind === "lbracket") {
      this.consume();
      const items: unknown[] = [];
      if (this.peek().kind !== "rbracket") {
        while (true) {
          items.push(this.parseTernary());
          if (this.peek().kind === "comma") {
            this.consume();
            if (this.peek().kind === "rbracket") break;
          } else {
            break;
          }
        }
      }
      if (this.peek().kind !== "rbracket") throw new EvalAbort("expected ]");
      this.consume();
      return items;
    }
    if (token.kind === "ident") {
      this.consume();
      if (token.value === "true") return true;
      if (token.value === "false") return false;
      if (token.value === "null") return null;
      if (token.value === "undefined") return undefined;

      // Whitelisted function call ONLY (no arbitrary method calls)
      if (this.peek().kind === "lparen") {
        const fn = Object.prototype.hasOwnProperty.call(BUILTIN_FUNCTIONS, token.value)
          ? BUILTIN_FUNCTIONS[token.value]
          : undefined;
        if (!fn) throw new EvalAbort(`disallowed function: ${token.value}`);
        this.consume();
        const args: unknown[] = [];
        if (this.peek().kind !== "rparen") {
          while (true) {
            args.push(this.parseTernary());
            if (this.peek().kind === "comma") {
              this.consume();
            } else {
              break;
            }
          }
        }
        if (this.peek().kind !== "rparen") throw new EvalAbort("expected )");
        this.consume();
        return fn(...args);
      }

      return safeReadOwn(this.scope, token.value);
    }
    throw new EvalAbort(`unexpected token: ${token.kind}`);
  }
}

export function evaluateExpression(expr: string, scope: Record<string, unknown>): unknown {
  const trimmed = expr.trim();
  if (!trimmed || trimmed.length > MAX_EXPR_LENGTH) return undefined;
  try {
    const tokens = tokenize(trimmed);
    return new Parser(tokens, scope).parse();
  } catch {
    return undefined;
  }
}

function formatInterpolated(value: unknown): string {
  if (value === null || value === undefined) return "";
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  return "";
}

export function evaluateTemplate(value: unknown, scope: Record<string, unknown>, depth = 0): unknown {
  if (depth > 8) return value;
  if (typeof value === "string") {
    if (!value.includes("{{")) return value;
    const trimmed = value.trim();
    if (
      trimmed.startsWith("{{")
      && trimmed.endsWith("}}")
      && !trimmed.slice(2, -2).includes("{{")
      && !trimmed.slice(2, -2).includes("}}")
    ) {
      return evaluateExpression(trimmed.slice(2, -2), scope);
    }
    let result = "";
    let cursor = 0;
    while (cursor < value.length) {
      const open = value.indexOf("{{", cursor);
      if (open === -1) {
        result += value.slice(cursor);
        break;
      }
      result += value.slice(cursor, open);
      const close = value.indexOf("}}", open + 2);
      if (close === -1) {
        return value;
      }
      const evaluated = evaluateExpression(value.slice(open + 2, close), scope);
      result += formatInterpolated(evaluated);
      cursor = close + 2;
    }
    return result;
  }
  if (Array.isArray(value)) {
    return value.map(item => evaluateTemplate(item, scope, depth + 1));
  }
  if (value !== null && typeof value === "object") {
    const out: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(value)) {
      if (FORBIDDEN_KEYS.has(k)) continue;
      out[k] = evaluateTemplate(v, scope, depth + 1);
    }
    return out;
  }
  return value;
}

function normalizeStateSegments(path: string): string[] | null {
  const raw = path.startsWith("state.") ? path.slice("state.".length) : path;
  if (!raw) return null;
  const parts = raw.split(".");
  if (parts.some(part => !part || FORBIDDEN_KEYS.has(part))) return null;
  return parts;
}

export function readStatePath(state: Record<string, AgentUiValue>, path: string): AgentUiValue | undefined {
  const parts = normalizeStateSegments(path);
  if (!parts) return undefined;
  let current: unknown = state;
  for (const part of parts) {
    current = safeReadOwn(current, part);
    if (current === undefined) return undefined;
  }
  return current as AgentUiValue;
}

export function writeStatePath(
  state: Record<string, AgentUiValue>,
  path: string,
  value: AgentUiValue,
): Record<string, AgentUiValue> {
  const parts = normalizeStateSegments(path);
  if (!parts) return state;

  function setNested(obj: Record<string, AgentUiValue>, index: number): Record<string, AgentUiValue> {
    const key = parts![index];
    if (index === parts!.length - 1) {
      return { ...obj, [key]: value };
    }
    const existing = obj[key];
    const nextObj = existing && typeof existing === "object" && !Array.isArray(existing)
      ? (existing as Record<string, AgentUiValue>)
      : {};
    return { ...obj, [key]: setNested(nextObj, index + 1) };
  }

  return setNested(state, 0);
}

export function buildAgentUiScope(
  state: Record<string, AgentUiValue>,
  locals: Record<string, unknown> = {},
): Record<string, unknown> {
  const scope: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(state)) {
    if (!FORBIDDEN_KEYS.has(k)) scope[k] = v;
  }
  scope.state = state;
  for (const [k, v] of Object.entries(locals)) {
    if (!FORBIDDEN_KEYS.has(k)) scope[k] = v;
  }
  return scope;
}
