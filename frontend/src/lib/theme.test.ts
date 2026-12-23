import { describe, expect, it } from "vitest";
import {
  buildThemePrompt,
  derivePaletteSpec,
  logoKeyOf,
  nearestLogoKeyFor,
  parseHexColor,
  parseThemeFromChat,
  parseThemeReply,
  relativeLuminance,
  setThemeStorageForTests,
  stripThemeContractForDisplay,
  THEME_PALETTES,
  themeStore,
} from "./theme";

describe("theme palettes", () => {
  it("matches the Android ThemePalette enum exactly", () => {
    expect(THEME_PALETTES.map((entry) => entry.name)).toEqual(
      ["淡蓝", "樱粉", "薄荷", "暖橙", "紫罗兰", "绯红", "青碧", "琥珀", "靛蓝", "橄榄", "石墨", "青柠"],
    );
    expect(THEME_PALETTES[0]).toMatchObject({ key: "blue", primary: "#5ab8f0", primaryText: "#2e8fc7", onPrimary: "#ffffff" });
    expect(THEME_PALETTES.find((entry) => entry.name === "琥珀")?.onPrimary).toBe("#3d2e00");
    expect(THEME_PALETTES.find((entry) => entry.name === "橄榄")?.onPrimary).toBe("#2c3305");
  });

  it("derives shades and onPrimary from a single primary", () => {
    const spec = derivePaletteSpec("测试", "#5ab8f0");
    expect(spec.primaryStrong).toBe("#4fa2d3");
    expect(spec.primaryText).toBe("#3d7da3");
    expect(spec.primaryDeep).toBe("#2d5c78");
    expect(spec.info).toBe("#5ab8f0");
    expect(spec.onPrimary).toBe("#ffffff");
    // 亮色主色（琥珀）配深色字保证对比度。
    expect(derivePaletteSpec("亮", "#e5b13c").onPrimary).toBe("#14181c");
  });

  it("computes relative luminance like Compose", () => {
    expect(relativeLuminance("#000000")).toBe(0);
    expect(relativeLuminance("#ffffff")).toBeCloseTo(1, 5);
    expect(relativeLuminance("#e5b13c")).toBeGreaterThan(0.45);
    expect(relativeLuminance("#5ab8f0")).toBeLessThan(0.45);
  });

  it("normalizes hex input", () => {
    expect(parseHexColor("#5AB8F0")).toBe("#5ab8f0");
    expect(parseHexColor(" 5ab8f0 ")).toBe("#5ab8f0");
    expect(parseHexColor("nope")).toBeNull();
  });
});

describe("theme reply parsing", () => {
  it("parses the JSON contract with shade fallbacks", () => {
    const result = parseThemeReply('{"name":"星夜","primary":"#6e7be2","info":"#808ae8"}');
    expect(result.ok).toBe(true);
    if (result.ok) {
      expect(result.spec.name).toBe("星夜");
      expect(result.spec.primary).toBe("#6e7be2");
      expect(result.spec.info).toBe("#808ae8");
      expect(result.spec.primaryStrong).toBe("#616cc7");
      expect(result.spec.onPrimary).toBe("#ffffff");
    }
  });

  it("falls back to the first hex color in the reply", () => {
    const result = parseThemeReply("我觉得可以用 #ff8f43 这种暖色。");
    expect(result.ok).toBe(true);
    if (result.ok) expect(result.spec.primary).toBe("#ff8f43");
  });

  it("reports unparseable replies", () => {
    expect(parseThemeReply("今天天气不错").ok).toBe(false);
  });

  it("builds the agent prompt with the description and JSON contract", () => {
    const prompt = buildThemePrompt("星空的深夜感");
    expect(prompt).toContain("「星空的深夜感」");
    expect(prompt).toContain('"primary":"#RRGGBB"');
  });
});

describe("chat theme recognition", () => {
  it("recognizes the JSON contract in chat replies", () => {
    const theme = parseThemeFromChat('为你定制：{"name":"星夜","primary":"#6e7be2"} 请看效果');
    expect(theme?.spec.name).toBe("星夜");
    expect(theme?.spec.primary).toBe("#6e7be2");
  });

  it("recognizes markdown color tables by role keywords", () => {
    const reply = [
      "配色如下：",
      "| 用途 | 色值 |",
      "| --- | --- |",
      "| 主色 | #9c82f2 |",
      "| 深阶/按压 | #7f64e4 |",
      "| 正文强调 | #6748c6 |",
      "| 辅助/信息 | #8f7bee |",
    ].join("\n");
    const theme = parseThemeFromChat(reply);
    expect(theme?.spec.primary).toBe("#9c82f2");
    expect(theme?.spec.primaryStrong).toBe("#7f64e4");
    expect(theme?.spec.primaryText).toBe("#6748c6");
    expect(theme?.spec.info).toBe("#8f7bee");
    expect(theme?.spec.primaryDeep).toBe("#4e4179");
  });

  it("parses dark-theme tables where labels lack the old keywords", () => {
    // 2026-09-29 棉花糖牛奶回复: 旧逻辑按整行子串匹配——「主强调色」不含「主色」
    // 子串, 「背景主色」的说明列含「深」被 exclude 误杀 → 概率性无应用按钮。
    // 新逻辑只看「用途」列, 色值取「色值」列。
    const reply = [
      "给你一套「棉花糖牛奶」配色：低饱和、低对比，深夜补番也不会晃眼。",
      "",
      "| 用途 | 色值 | 说明 |",
      "|---|---|---|",
      "| 背景主色 | `#2B2733` | 带紫调的深灰，比纯黑柔和 |",
      "| 卡片/侧栏 | `#373242` | 雾面奶紫，拉开层次不刺眼 |",
      "| 悬浮/高亮底 | `#453E54` | 比卡片亮半档，鼠标悬停刚好 |",
      "| 主强调色 | `#F2A9C4` | 柔樱粉，按钮/进度条/选中态 |",
      "| 副强调色 | `#A8D8D0` | 淡薄荷，链接/标签点缀 |",
      "| 警示色 | `#E8B87F` | 奶油琥珀，提示用不惊悚 |",
      "| 正文文字 | `#EDE7F2` | 暖白偏紫，长时间看不累 |",
      "| 次级文字 | `#A79FBA` | 灰紫，对比度刚好够可读 |",
      "| 分割线/描边 | `#4A4359` | 极轻的边界感 |",
      "",
      "启动图：pink",
    ].join("\n");
    const theme = parseThemeFromChat(reply);
    expect(theme?.spec.primary).toBe("#f2a9c4");
    expect(theme?.spec.primaryText).toBe("#ede7f2");
    expect(theme?.spec.info).toBe("#a8d8d0");
    expect(theme?.spec.onPrimary).toBe("#14181c");
  });

  it("returns null for ordinary replies so no button appears", () => {
    expect(parseThemeFromChat("这部作品的核心魅力在于日常演出。")).toBeNull();
  });
});

describe("theme store", () => {
  // node 环境无 localStorage：注入内存存储。
  const memory = new Map<string, string>();
  const storage: Storage = {
    get length() { return memory.size; },
    clear: () => memory.clear(),
    getItem: (key) => memory.get(key) ?? null,
    key: (index) => [...memory.keys()][index] ?? null,
    removeItem: (key) => memory.delete(key),
    setItem: (key, value) => void memory.set(key, value),
  };
  setThemeStorageForTests(storage);

  it("selects presets, applies custom themes and persists per user", () => {
    storage.clear();
    themeStore.load("user-a");
    themeStore.selectPalette("pink");
    expect(themeStore.snapshot.spec.name).toBe("樱粉");
    expect(themeStore.snapshot.isCustom).toBe(false);
    expect(storage.getItem("ab-theme-palette:user-a")).toBe("pink");

    themeStore.load("user-b");
    expect(themeStore.snapshot.spec.name).toBe("淡蓝");

    themeStore.applyCustom(derivePaletteSpec("小寻定制", "#9c82f2"));
    expect(themeStore.snapshot.isCustom).toBe(true);
    expect(JSON.parse(storage.getItem("ab-theme-custom:user-b") || "{}").primary).toBe("#9c82f2");

    themeStore.load("user-a");
    expect(themeStore.snapshot.spec.name).toBe("樱粉");
  });

  it("toggles liquid glass independently of the palette", () => {
    storage.clear();
    themeStore.load("user-glass");
    themeStore.setLiquidGlass(true);
    expect(themeStore.snapshot.liquidGlass).toBe(true);
    themeStore.selectPalette("mint");
    expect(themeStore.snapshot.liquidGlass).toBe(true);
  });

  it("persists liquid glass under the same key loadLiquidGlass reads", () => {
    // 回归：setLiquidGlass 曾写按用户键(ab-theme-glass:<uid>)，而挂载期的
    // loadLiquidGlass 只读全局键(ab-theme-glass)，偏好刷新后永远丢失。
    storage.clear();
    themeStore.load("user-glass-persist");
    themeStore.setLiquidGlass(true);
    expect(storage.getItem("ab-theme-glass")).toBe("1");
    // 模拟刷新：重开进程时 loadLiquidGlass 在登录前运行，必须能读回。
    themeStore.setLiquidGlass(false);
    storage.setItem("ab-theme-glass", "1");
    expect(themeStore.loadLiquidGlass()).toBe(true);
    themeStore.setLiquidGlass(false);
  });

  it("restores the last session theme from the device snapshot before login", () => {
    // 回归：主题在认证解析后（useEffect）才恢复，启动屏首帧永远闪默认蓝。
    // 现在每次主题变化写设备级快照 ab-theme-last，main.tsx 渲染前同步恢复。
    storage.clear();
    themeStore.load("user-snap");
    themeStore.selectPalette("violet");
    expect(storage.getItem("ab-theme-last")).toBeTruthy();
    // 模拟进程重启：把运行态拨回模块默认（淡蓝）。load 到无主题账号会改写
    // 设备快照，因此手工放回等价于上一会话落盘的快照，再走首帧前恢复。
    themeStore.load("blank-boot");
    storage.setItem("ab-theme-last", JSON.stringify({
      spec: THEME_PALETTES.find((entry) => entry.key === "violet"),
      isCustom: false,
      liquidGlass: false,
      key: "violet",
    }));
    expect(themeStore.loadLastSnapshot()).toBe(true);
    expect(themeStore.snapshot.spec.name).toBe("紫罗兰");
    // 自定义主题（小寻生成）与液态玻璃同样入快照、同样可恢复。
    themeStore.applyCustom(derivePaletteSpec("小寻定制", "#f27ba4"));
    themeStore.setLiquidGlass(true);
    const customSnapshot = storage.getItem("ab-theme-last");
    expect(customSnapshot).toBeTruthy();
    themeStore.load("blank-boot-2");
    storage.setItem("ab-theme-last", customSnapshot as string);
    expect(themeStore.loadLastSnapshot()).toBe(true);
    expect(themeStore.snapshot.isCustom).toBe(true);
    expect(themeStore.snapshot.spec.primary).toBe("#f27ba4");
    expect(themeStore.snapshot.liquidGlass).toBe(true);
    // 损坏快照安全回落（返回 false 且不改状态）。
    storage.setItem("ab-theme-last", "{oops");
    const before = themeStore.snapshot.spec.name;
    expect(themeStore.loadLastSnapshot()).toBe(false);
    expect(themeStore.snapshot.spec.name).toBe(before);
    // 还原状态，避免泄漏进后续用例。
    storage.clear();
    themeStore.load("reset-after-snap");
    themeStore.setLiquidGlass(false);
  });

  it("resolves the logo key: presets own theirs, custom themes pick the nearest variant", () => {
    storage.clear();
    themeStore.load("user-logo");
    themeStore.selectPalette("mint");
    expect(logoKeyOf(themeStore.snapshot)).toBe("mint");

    // 小寻自定义主题没有专属 logo → 按主色取最近的内置变体（安卓启动图标同语义）。
    themeStore.applyCustom(derivePaletteSpec("小寻定制", "#f27ba4"));
    expect(themeStore.snapshot.isCustom).toBe(true);
    expect(logoKeyOf(themeStore.snapshot)).toBe("pink");
  });
});

describe("custom theme logo mapping", () => {
  it("maps exact preset primaries back to their own variant", () => {
    // 橄榄例外：其主色按算法最近落在青柠（安卓同表同算法，且安卓预设不走 nearest，
    // 网页端 logoKeyOf 对预设也直接返回自身 key，行为一致）。
    for (const entry of THEME_PALETTES) {
      if (entry.key === "olive") continue;
      expect(nearestLogoKeyFor(entry.primary)).toBe(entry.key);
    }
    expect(nearestLogoKeyFor(THEME_PALETTES.find((entry) => entry.key === "olive")?.primary || "")).toBe("lime");
  });

  it("sends near-gray primaries to slate and hues to their nearest family", () => {
    // 饱和度 < 0.12 直接归石墨。
    expect(nearestLogoKeyFor("#808890")).toBe("slate");
    // 低饱和预设自身也归石墨（赢过同色相的高饱和淡蓝）。
    expect(nearestLogoKeyFor("#8c9aab")).toBe("slate");
    expect(nearestLogoKeyFor("#e86aa6")).toBe("pink");
    expect(nearestLogoKeyFor("#5ab8f0")).toBe("blue");
    expect(nearestLogoKeyFor("#f79a4b")).toBe("orange");
    // 非法输入回落空串（调用方退回默认图标）。
    expect(nearestLogoKeyFor("nope")).toBe("");
  });
});

describe("chat theme font pairing", () => {
  it("carries the font field from the JSON contract", () => {
    const theme = parseThemeFromChat('{"name":"星夜","primary":"#6e7be2","font":"yozai"}');
    expect(theme?.font).toBe("yozai");
    expect(parseThemeFromChat('{"name":"星夜","primary":"#6e7be2"}')?.font).toBeUndefined();
    // 非法 id 不透传（防注入到 @font-face）。
    expect(parseThemeFromChat('{"name":"x","primary":"#6e7be2","font":"bad id!!"}')?.font).toBeUndefined();
  });

  it("recognizes the trailing font line in markdown replies", () => {
    const reply = [
      "| 用途 | 色值 |",
      "| --- | --- |",
      "| 主色 | #9c82f2 |",
      "",
      "启动图：indigo",
      "字体：xiaolai",
    ].join("\n");
    expect(parseThemeFromChat(reply)?.font).toBe("xiaolai");
  });
});

// ── CSS 变量兜底回归（2026-11-07 小寻一键主题修复）──────────────────────
describe("parseThemeFromChat CSS 变量兜底", () => {
  const cssReply = (body: string, extra = "") => ["好的，这是 Claude 风格主题：", "", "```css", ":root {", body, "}", "```", extra].join("\n");

  it("解析 --accent 为主强调色并生成按钮主题", () => {
    const result = parseThemeFromChat(cssReply("  --bg: #1a1a1f;\n  --accent: #d97757;\n  --accent-text: #f5f0ea;"));
    expect(result).not.toBeNull();
    expect(result?.spec.primary.toLowerCase()).toBe("#d97757");
    expect(result?.spec.primaryText?.toLowerCase()).toBe("#f5f0ea");
  });

  it("--primary/--brand/--main 均可作主强调色别名", () => {
    for (const name of ["primary", "brand", "main"]) {
      const result = parseThemeFromChat(cssReply(`  --${name}: #5b8def;`));
      expect(result?.spec.primary.toLowerCase()).toBe("#5b8def");
    }
  });

  it("--accent-hover 映射为按压深阶", () => {
    const result = parseThemeFromChat(cssReply("  --accent: #d97757;\n  --accent-hover: #b45309;"));
    expect(result?.spec.primaryStrong?.toLowerCase()).toBe("#b45309");
  });

  it("缺少主强调色时返回 null（背景色保护，不出按钮）", () => {
    expect(parseThemeFromChat(cssReply("  --bg: #ffffff;\n  --text: #222222;"))).toBeNull();
  });

  it("识别字体契约行", () => {
    const result = parseThemeFromChat(cssReply("  --accent: #d97757;", "\n\n字体: xiaolai"));
    expect(result?.font).toBe("xiaolai");
  });

  it("parseThemeReply 也接受 CSS 变量回复", () => {
    const result = parseThemeReply(cssReply("  --accent: #7c6ff0;"));
    expect(result.ok).toBe(true);
  });

  it("JSON 契约仍是首选形态（回归）", () => {
    const result = parseThemeFromChat('{"name":"测试","primary":"#0088ff"}');
    expect(result?.spec.primary.toLowerCase()).toBe("#0088ff");
  });
});

describe("自定义主题全链路回归（JSON 字体/背景/多花括号/列表/DOM 令牌）", () => {
  it("JSON 主题后另起一行「字体：<id>」与「启动图：<key>」完整生效", () => {
    const reply = [
      '{"name":"暖陶","primary":"#D97757","strong":"#B85C3E","text":"#8C4530","deep":"#6E331F","info":"#6A7BA2"}',
      "",
      "启动图：amber",
      "字体：xiaolai",
    ].join("\n");
    const result = parseThemeFromChat(reply);
    expect(result?.spec.name).toBe("暖陶");
    expect(result?.font).toBe("xiaolai");
    expect(result?.splashKey).toBe("amber");
    expect(result?.spec.splashKey).toBe("amber");
    expect(logoKeyOf({ key: "", isCustom: true, spec: result!.spec })).toBe("amber");
  });

  it("生产 Claude 风格回复（JSON + 正文底色 + 自然语言字体推荐）提取完整色板、底色与字体", () => {
    const reply = [
      "真拿你没办法，Claude 风格不就是那套暖陶土色嘛：",
      "- **主强调色 `#D97757`**：Claude 标志性的陶土橙",
      "- **正文文字 `#29261B`**：接近黑的暖褐",
      "- 背景由客户端渲染，Claude 的底色是 `#FAF9F5` 米白",
      "",
      '{"name":"陶泥","primary":"#D97757","strong":"#B85C3E","text":"#29261B","deep":"#8C4530","info":"#6A7BA2"}',
      "",
      "启动图：amber",
      "",
      "字体方面 Claude 用的是衬线感很温和的字体，搭 **dengxian** 最接近那种温暖书卷气。",
    ].join("\n");
    const result = parseThemeFromChat(reply);
    expect(result?.spec.name).toBe("陶泥");
    expect(result?.spec.primary).toBe("#d97757");
    expect(result?.spec.bg).toBe("#faf9f5");
    expect(result?.spec.ink).toBe("#29261b");
    expect(result?.font).toBe("dengxian");
    expect(result?.splashKey).toBe("amber");
  });

  it("回复含多个花括号对象时仍能精准提取主题 JSON", () => {
    const reply = [
      "提示：旧配置 {ignored: true} 不需要改。",
      '{"name":"霜蓝","primary":"#4F8EF7","bg":"#F4F7FC","surface":"#FFFFFF","ink":"#1D2733","muted":"#627084","font":"rounded","splash":"blue"}',
      "备用浅色版：{\"note\":\"only comment\"}",
    ].join("\n");
    const result = parseThemeFromChat(reply);
    expect(result?.spec.name).toBe("霜蓝");
    expect(result?.spec.bg).toBe("#f4f7fc");
    expect(result?.spec.surface).toBe("#ffffff");
    expect(result?.spec.ink).toBe("#1d2733");
    expect(result?.spec.muted).toBe("#627084");
    expect(result?.font).toBe("rounded");
    expect(result?.splashKey).toBe("blue");
  });

  it("无 JSON/表格时支持角色标签列表，且无主强调色标签不误触发", () => {
    const listReply = [
      "- **主强调色 `#D97757`**：按钮强调",
      "- **按压深阶 `#B85C3E`**：按压态",
      "- **正文文字 `#29261B`**：正文",
      "- **信息链接 `#6A7BA2`**：链接",
      "- 背景底色 `#FAF9F5`",
    ].join("\n");
    const parsed = parseThemeFromChat(listReply);
    expect(parsed?.spec.primary).toBe("#d97757");
    expect(parsed?.spec.bg).toBe("#faf9f5");
    expect(parseThemeFromChat("- 普通笔记 #ffffff\n- 另一条 #000000")).toBeNull();
  });

  it("applyCustom 写入 --page-bg/--surface/--ink/--accent-on-primary 并切回预设时干净复位", () => {
    const props = new Map<string, string>();
    const classes = new Set<string>();
    const fakeDoc = {
      documentElement: {
        style: {
          setProperty: (k: string, v: string) => props.set(k, v),
          removeProperty: (k: string) => props.delete(k),
        },
        classList: { toggle: (name: string, force?: boolean) => (force ? classes.add(name) : classes.delete(name)) },
      },
      querySelector: () => null,
    };
    const prevDoc = (globalThis as { document?: unknown }).document;
    (globalThis as { document?: unknown }).document = fakeDoc;
    try {
      themeStore.load("user-dom-test");
      const claude = parseThemeFromChat(
        '{"name":"陶泥","primary":"#D97757","bg":"#FAF9F5","surface":"#F0EEE6","ink":"#29261B","muted":"#6B6558"}',
      )!;
      themeStore.applyCustom(claude.spec);
      expect(props.get("--page-bg")).toBe("#faf9f5");
      expect(props.get("--surface")).toBe("#f0eee6");
      expect(props.get("--ink")).toBe("#29261b");
      expect(props.get("--accent-on-primary")).toBe(props.get("--theme-on-primary"));
      expect(classes.has("theme-custom-surface")).toBe(true);
      expect(classes.has("theme-fine-tuned")).toBe(true);

      themeStore.selectPalette("blue");
      expect(classes.has("theme-custom-surface")).toBe(false);
      expect(classes.has("theme-fine-tuned")).toBe(false);
      expect(props.has("--liquid-surface")).toBe(false);
      expect(props.get("--ink")).toBe("#18191c");
    } finally {
      (globalThis as { document?: unknown }).document = prevDoc;
    }
  });

  it("解析细粒度 v2 元素令牌（暗色/圆角/边框/阴影/光晕/玻璃/TV/字号）并执行边界钳制", () => {
    const reply = [
      "为你定制「暗夜影院」：",
      "```json",
      JSON.stringify({
        name: "暗夜影院",
        mode: "dark",
        primary: "#E5A83C",
        bg: "#0E1117",
        bgGradient: "#F59E0B",
        surface: "#171C26",
        surfaceAlt: "#202736",
        ink: "#F3F4F6",
        muted: "#9CA3AF",
        border: "#2D3748",
        navBg: "#111620",
        navActive: "#3B2F18",
        buttonBg: "#E5A83C",
        buttonText: "#14181C",
        chatUserBg: "#2A2418",
        chatAssistantBg: "#151A23",
        cardRadius: 99,
        buttonRadius: 10,
        borderWidth: -2,
        shadowStrength: "strong",
        glowStrength: 0,
        glass: true,
        font: "rounded",
        fontScale: 1.8,
        splash: "amber",
        tv: {
          focusColor: "#FBBF24",
          focusGlow: "#F59E0B",
          focusWidth: 9,
          focusScale: 1.5,
          heroScrim: "#090C12",
          sidebarBg: "#0D1118",
        },
      }),
      "```",
    ].join("\n");
    const parsed = parseThemeFromChat(reply);
    expect(parsed).not.toBeNull();
    expect(parsed?.spec.mode).toBe("dark");
    expect(parsed?.spec.cardRadius).toBe(32); // 钳制上限
    expect(parsed?.spec.buttonRadius).toBe(10);
    expect(parsed?.spec.borderWidth).toBe(0); // 钳制下限
    expect(parsed?.spec.shadowStrength).toBe("strong");
    expect(parsed?.spec.glowStrength).toBe(0);
    expect(parsed?.spec.glass).toBe(true);
    expect(parsed?.spec.tvFocusColor).toBe("#fbbf24");
    expect(parsed?.spec.tvFocusGlow).toBe("#f59e0b");
    expect(parsed?.spec.tvFocusWidth).toBe(5); // 钳制上限
    expect(parsed?.spec.tvFocusScale).toBe(1.08); // 钳制上限
    expect(parsed?.spec.tvHeroScrim).toBe("#090c12");
    expect(parsed?.spec.tvSidebarBg).toBe("#0d1118");
    expect(parsed?.font).toBe("rounded");
    expect(parsed?.fontScale).toBe(1.3); // 钳制上限
    expect(parsed?.splashKey).toBe("amber");
  });

  it("暗色细粒度主题应用后输出全部 CSS 变量并启用暗色与玻璃态，切回预设自动还原", () => {
    const props = new Map<string, string>();
    const classes = new Set<string>();
    const fakeDoc = {
      documentElement: {
        style: {
          setProperty: (k: string, v: string) => props.set(k, v),
          removeProperty: (k: string) => props.delete(k),
        },
        classList: { toggle: (name: string, force?: boolean) => (force ? classes.add(name) : classes.delete(name)) },
      },
      querySelector: () => null,
    };
    const prevDoc = (globalThis as { document?: unknown }).document;
    (globalThis as { document?: unknown }).document = fakeDoc;
    try {
      themeStore.load("user-dom-v2");
      const dark = parseThemeFromChat(JSON.stringify({
        name: "极夜金",
        mode: "dark",
        primary: "#E5A83C",
        navBg: "#111620",
        navActive: "#3B2F18",
        buttonBg: "#E5A83C",
        buttonText: "#E5A83C", // 与按钮同色 -> 自动对比度兜底为深色字
        chatUserBg: "#2A2418",
        cardRadius: 12,
        buttonRadius: 8,
        borderWidth: 1.5,
        shadowStrength: "none",
        glowStrength: 0,
        glass: true,
        tvFocusColor: "#FBBF24",
      }))!;
      themeStore.applyCustom(dark.spec);
      expect(classes.has("theme-dark-surface")).toBe(true);
      expect(classes.has("theme-glass")).toBe(true);
      expect(props.get("--card-radius")).toBe("12px");
      expect(props.get("--button-radius")).toBe("8px");
      expect(props.get("--card-border-width")).toBe("1.5px");
      expect(props.get("--shadow")).toBe("none");
      expect(props.get("--glow-alpha")).toBe("0");
      expect(props.get("--nav-bg")).toBe("#111620");
      expect(props.get("--nav-active")).toBe("#3b2f18");
      expect(props.get("--chat-user-bg")).toBe("#2a2418");
      expect(props.get("--tv-focus-color")).toBe("#fbbf24");
      expect(props.get("--button-text")).toBe("#14181c");

      themeStore.selectPalette("blue");
      expect(classes.has("theme-dark-surface")).toBe(false);
      expect(props.get("--card-radius")).toBe("22px");
      themeStore.setLiquidGlass(false);
    } finally {
      (globalThis as { document?: unknown }).document = prevDoc;
    }
  });

  it("strips raw theme JSON and trailing contract lines for display while keeping prose intact", () => {
    const reply = [
      "谷歌风格给你配好了：",
      "",
      "- **主色 `#1A73E8`**",
      "",
      '{"name":"谷歌蓝","mode":"light","primary":"#1A73E8","bg":"#FFFFFF","navActive":"#1A73E8","glass":false}',
      "",
      "启动图：blue",
      "字体：default",
    ].join("\n");
    const stripped = stripThemeContractForDisplay(reply);
    expect(stripped).toContain("谷歌风格给你配好了");
    expect(stripped).toContain("#1A73E8");
    expect(stripped).not.toContain('"navActive"');
    expect(stripped).not.toContain("启动图：blue");
    expect(stripped).not.toContain("字体：default");

    // Fenced JSON-only reply falls back cleanly to a friendly caption.
    const jsonOnly = '```json\n{"name":"谷歌蓝","primary":"#1A73E8"}\n```\n启动图：blue\n字体：default';
    const strippedOnly = stripThemeContractForDisplay(jsonOnly);
    expect(strippedOnly).toContain("谷歌蓝");
    expect(strippedOnly).not.toContain("{");

    // Non-theme prose containing JSON is never stripped.
    const normal = '普通回复 {"foo":"bar"}';
    expect(stripThemeContractForDisplay(normal)).toBe(normal);
  });

  it("enforces high-contrast --nav-active-text and solid surfaces for flat fine-tuned themes", () => {
    const props = new Map<string, string>();
    const classes = new Set<string>();
    const fakeDoc = {
      documentElement: {
        style: {
          setProperty: (k: string, v: string) => props.set(k, v),
          removeProperty: (k: string) => props.delete(k),
        },
        classList: { toggle: (name: string, force?: boolean) => (force ? classes.add(name) : classes.delete(name)) },
      },
      querySelector: () => null,
    };
    const prevDoc = (globalThis as { document?: unknown }).document;
    (globalThis as { document?: unknown }).document = fakeDoc;
    try {
      themeStore.load("user-google-flat");
      const google = parseThemeFromChat(JSON.stringify({
        name: "谷歌蓝",
        mode: "light",
        primary: "#1A73E8",
        text: "#1A73E8",
        bg: "#FFFFFF",
        surface: "#FFFFFF",
        surfaceAlt: "#F8F9FA",
        ink: "#202124",
        navBg: "#FFFFFF",
        navActive: "#1A73E8",
        chatUserBg: "#E8F0FE",
        glowStrength: 0,
        glass: false,
      }))!;
      themeStore.applyCustom(google.spec);
      // 饱和蓝底选中态自动兜底为纯白字，绝不出现蓝底蓝字。
      expect(props.get("--nav-active")).toBe("#1a73e8");
      expect(props.get("--nav-active-text")).toBe("#ffffff");
      expect(props.get("--nav-text")).toBe("#202124");
      expect(props.get("--chat-user-text")).toBe("#202124");
      // 实体材质模式（glass: false）关闭半透明渐变洗底。
      expect(classes.has("theme-glass")).toBe(false);
      expect(props.get("--glass")).toBe("#ffffff");
      expect(props.get("--liquid-surface")).toBe("#ffffff");
      themeStore.selectPalette("blue");
    } finally {
      (globalThis as { document?: unknown }).document = prevDoc;
    }
  });
});
