"""Modular, progressive-disclosure Skills for AniPlayer's autonomous agent.

Skills package domain-specific operating procedures (such as full-season anime
torrent hunting/trial/fallback or custom theme design) as read-only knowledge
that the agent loads on demand via ``load_skill`` — preserving full agent
autonomy without hard-coding fixed pipelines or bloating the base system prompt.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from .contracts import AgentToolContext, AgentToolSpec

CleanText = Callable[[Any, int], str]


@dataclass(frozen=True, slots=True)
class AgentSkill:
    """One self-contained, agent-callable domain skill."""

    name: str
    title: str
    summary: str
    when_to_use: str
    instructions: str


BUILTIN_SKILLS: tuple[AgentSkill, ...] = (
    AgentSkill(
        name="anime_download_and_trial",
        title="番剧找种、多源试种与全季核验",
        summary="整季/单集番剧搜索、优先 qB 多候选试种、跨源换别名重试与最后夸克兜底策略。",
        when_to_use="用户要求下载某部/某季番剧、追老番、换源、或首次 download_best_release 试种失败/未命中合集时",
        instructions=(
            "【番剧找种、多源试种与兜底指南（自主执行，可按实况灵活调整）】\n"
            "1. **先明确目标范围（全季合集 vs 单集）**：\n"
            "   - 先用 search_bangumi 和 get_bangumi_subject 核对目标季度、原名、总集数。下载传 query=作品名、season=季号、subject_id=本轮核实的条目 ID。单集传 episode，保留小数。\n"
            "   - 剧场版优先用 lookup_work 返回的 verified_movie 条目的 bangumi_subject_id 作为 subject_id，download_query 作为 query。校验失败须修正参数，不能请求用户重复授权。网页失败换独立来源，不能连续重读同一地址。剧场版传系列名、剧场版标记、已核实片号和副标题。片号不是 season 或 episode。用户纠正片号后丢弃旧作候选。未明确版本的最新剧场版先核实日期并请用户选择。无标题磁力需另找带标题的可靠来源。\n"
            "   - 整季只选全季合集。scope=batch 仅表示打包，BDRip 仅描述片源。核对 episode_span 与 eps，不能确认覆盖时说明缺口，不得把部分合集说成全季。\n"
            "   - 标题缺少全集标志时，传已核实 subject_id 与 .torrent 做文件清单预检；纯磁力无清单时优先找同发布的种子文件。可复用同会话近期已核实的原始链接，不得编造条目或修改链接。\n"
            "   - 资源标题中的字幕只代表发布者声明。不得保证内封、简体或可播放。网盘取回自动触发入库，文件数以完成回执为准。\n"
            "   - pending=true 表示已有待核实任务，立即停止试种并核对下载队列。试种成功代表开始传输，不能声称已下完或已入库。\n"
            "   - **严禁把单集种子（如 `- 12`、`EP12`、`第12话`，`scope=\"episode\"`）误当作全季合集提交或发给用户**；标题末尾的 `- 12` 表示第 12 集单话，不是 12 集全季！\n"
            "2. **先试种，且主动多源/多候选尝试（不要试一次失败就推给夸克）**：\n"
            "   - 第一步：先用 `download_best_release` 自动选源并试种，或先调 `search_resources` 查看带 `scope`、`has_zh_sub`、`resolution` 标注的候选列表，优先挑**简繁中字的全季合集**通过 `download_best_release(candidate_url=...)` 真机试种。\n"
            "   - 第二步：如果首个候选试种超时/无做种，或首轮搜索结果不理想（只有单集或无中字），**必须主动扩大搜索并继续试种其他种子**：\n"
            "     a) 用 `get_bangumi_subject` 拿该作品的**日文原名、英文名、常用简称/别名**，搭配 `合集` / `Batch` / `Complete` / `BDRip` 再搜 `search_resources`；\n"
            "     b) 用 `search_mikan` 查订阅条目 ID，具体发布和字幕以 `search_resources` 返回为准；\n"
            "     c) 用 `search_web` + `read_web_page` 查找公开资源页中的全季磁力/种子；\n"
            "     d) 逐个对不同字幕组/来源的全季合集（含 720p 简中、繁中、BDRip）调用 `download_best_release(candidate_url=...)` 试种，直到找到 qB 能真正拉动的种子。\n"
            "   - 第三步：如果所有中字全季合集都死种或搜不到，但存在**全季生肉合集（RAW）**，先对其试种确认 qB 能否拉动（不要连试都不试就直接让用户去夸克）：\n"
            "     - 若生肉全季合集能拉动，如实告知用户这是无字幕生肉全季，下载后可配合 AI 字幕翻译补齐中文字幕；\n"
            "     - 若生肉全季也拉不动，再继续排查其他来源。\n"
            "3. **最后兜底才提示夸克离线转存**：\n"
            "   - 只有多源多候选试种均失败（确实本地连不上做种者）时，才把**已核实为全季合集**的磁力放入独立代码块（或通过 `render_ui` 附带 `button(action:{type:\"copy\", text:\"magnet:...\"})` 快捷复制卡片），指引用户一键复制后用夸克网盘「离线下载」转存并发回 `pan.quark.cn` 分享链接，再用 `quark_fetch_download` 取回入库。\n"
            "   - 发给用户转存的磁力必须**如实标明覆盖范围（全季 01-12 / 单集第 X 话）、分辨率与有无中文字幕**；如果全网确实只找到单集而找不到全季合集，必须明确告知用户这是单集而非全季，绝不把单集说成全季。\n"
        ),
    ),
    AgentSkill(
        name="custom_theme_design",
        title="全端细粒度自定义主题与 UI 元素设计（WebUI / Android 手机 / Android TV）",
        summary="按用户审美与多端使用场景设计可一键应用的细粒度主题方案（明暗模式、色板、背景光晕、卡片/按钮/导航/聊天气泡、圆角描边阴影、液态玻璃、Android TV 焦点框与横幅遮罩、字体与字号）。",
        when_to_use="用户要求设计、定制、修改或微调应用主题风格与界面元素（如 Claude 风、暗夜影院、赛博、马卡龙、极简、TV 遥控器高亮优化、调整圆角/边框/底栏/气泡/光晕/字体等）时",
        instructions=(
            "【全端细粒度自定义主题设计指南（WebUI + Android 手机 + Android TV，可自由创意组合）】\n"
            "客户端支持在对话里一键应用完整主题。你只需在回答中提供**一行独立、合法的 JSON 对象**（不要拆成多行或嵌在其他花括号里），"
            "并在下方另起两行写兼容契约 `启动图：<key>` 与 `字体：<id>`。未填写的可选字段会由客户端按主色自动派生并做对比度兜底。\n\n"
            "### 1. 可精细控制的全部设计令牌（按需选用，鼓励按风格完整搭配）\n"
            "- **核心色板与明暗**：\n"
            "  - `name`：≤6 字主题名；`mode`：`\"light\"` | `\"dark\"` | `\"auto\"`（暗色主题务必显式设 `\"dark\"`）；\n"
            "  - `primary`（必填，主强调色）、`strong`（悬停/按压深阶）、`text`（强调文字色）、`deep`（高对比深阶）、`info`（信息/链接/徽章辅色）。\n"
            "- **页面背景、光晕与表面层次**：\n"
            "  - `bg`：页面主背景色（如暖纸 `#FAF9F5`、暗夜影院 `#0E1117`）；\n"
            "  - `bgGradient`：顶部/侧边氛围光晕色；`glowStrength`：光晕强度 `0`–`1`（`0` 为纯粹扁平无光晕，暗色建议 `0.1`–`0.28`）；\n"
            "  - `surface`：卡片/面板主底色；`surfaceAlt`：次级表面色（输入框、代码块、分段条底色）；\n"
            "  - `ink`：正文主文字色（与 `bg`/`surface` 对比度 ≥4.5:1）；`muted`：次要说明文字色（对比度 ≥3:1）；\n"
            "  - `border`：卡片/控件边框与分割线色。\n"
            "- **导航栏、主按钮与小寻对话元素**：\n"
            "  - `navBg`：Web 顶栏 / 手机底栏 / 侧边栏背景色；`navActive`：导航选中态胶囊/指示条颜色；\n"
            "  - `buttonBg`：主操作按钮背景色；`buttonText`：主按钮文字色（客户端自动做可读性兜底）；\n"
            "  - `chatUserBg`：小寻对话页用户消息气泡背景色；`chatAssistantBg`：小寻助手消息卡片/主面板底色。\n"
            "- **几何圆角、描边与材质质感**：\n"
            "  - `cardRadius`：卡片/弹窗/气泡圆角 `4`–`32`（硬朗科技 `8`–`12`，纸感克制 `14`–`18`，圆润软萌 `24`–`28`）；\n"
            "  - `buttonRadius`：按钮与导航胶囊圆角 `4`–`999`（胶囊全圆用 `999`，方形利落用 `8`–`10`）；\n"
            "  - `borderWidth`：卡片描边粗细 `0`–`2.5`（`0` 为无框极简，`1` 为常规，`1.5`–`2` 为漫画/像素硬边）；\n"
            "  - `shadowStrength`：`\"none\"` | `\"soft\"` | `\"medium\"` | `\"strong\"`；\n"
            "  - `glass`：`true` | `false`（联动开启/关闭液态玻璃材质；极简纸感或硬核暗色可设为 `false`，通透轻盈风可设为 `true`）。\n"
            "- **Android TV 与大屏专属（可写嵌套 `\"tv\":{...}` 或平铺 `tv*` 字段）**：\n"
            "  - `tvFocusColor` / `tv.focusColor`：遥控器方向键选中焦点框颜色（10-foot 远距务必与底色强对比，如亮金/霓虹青/纯白）；\n"
            "  - `tvFocusGlow` / `tv.focusGlow`：焦点外发光阴影色；\n"
            "  - `tvFocusWidth` / `tv.focusWidth`：焦点框宽度 `2`–`5`（TV 推荐 `3`–`4`）；\n"
            "  - `tvFocusScale` / `tv.focusScale`：聚焦放大倍率 `1.01`–`1.08`（TV 推荐 `1.04`–`1.06`）；\n"
            "  - `tvHeroScrim` / `tv.heroScrim`：TV/Pad 首屏精选横幅的深色渐变遮罩基色（确保白色标题可读）；\n"
            "  - `tvSidebarBg` / `tv.sidebarBg`：TV 左侧展开导航栏专属背景色。\n"
            "- **字体、字号与启动图**：\n"
            "  - `font`：`default`/`dengxian`/`rounded`/`yahei`/`fangsong`/`childfun`/`xiaolai`/`yozai`；\n"
            "  - `fontScale`：字号缩放 `0.85`–`1.3`（TV 远距或长辈护眼可设 `1.05`–`1.15`）；\n"
            "  - `splash`：`blue`/`pink`/`mint`/`orange`/`violet`/`rose`/`cyan`/`amber`/`indigo`/`olive`/`slate`/`lime`。\n\n"
            "### 2. 风格参考范式（仅作灵感，按用户要求自由发挥）\n"
            "- **暖纸书卷风（如 Claude 风）**：`mode:\"light\"`, `bg:\"#FAF9F5\"`, `surface:\"#F0EEE6\"`, `primary:\"#D97757\"`, `ink:\"#29261B\"`, `cardRadius:14`, `buttonRadius:10`, `glowStrength:0.08`, `shadowStrength:\"soft\"`, `glass:false`, `font:\"dengxian\"`。\n"
            "- **暗夜影院 / Android TV 护眼风**：`mode:\"dark\"`, `bg:\"#0E1117\"`, `surface:\"#171C26\"`, `primary:\"#E5A83C\"`, `tvFocusColor:\"#FBBF24\"`, `tvFocusWidth:3.5`, `tvFocusScale:1.05`, `tvHeroScrim:\"#090C12\"`, `tvSidebarBg:\"#0C1018\"`, `glowStrength:0.15`, `shadowStrength:\"strong\"`。\n"
            "- **软萌马卡龙玻璃风**：`mode:\"light\"`, `cardRadius:26`, `buttonRadius:999`, `glass:true`, `glowStrength:0.35`, `font:\"rounded\"`。\n\n"
            "### 3. 增量微调与交付格式\n"
            "- 用户要求局部调整（如「把圆角改方一点」「TV 焦点框换成亮青色」「底栏再深一档」「去掉光晕」）时，保留其余元素配置，只修改目标字段并输出**更新后的完整一行 JSON**，方便用户直接一键覆盖应用。\n"
            "- 正文用简短要点说明配色灵感以及 WebUI / 手机 / TV 各端的设计亮点；不要输出多个冲突 JSON 或仅输出 CSS 代码块。\n"
            "- JSON 下方保留两行兼容声明：\n"
            "  启动图：<key>\n"
            "  字体：<id>\n"
        ),
    ),
)

_SKILLS_BY_NAME: dict[str, AgentSkill] = {skill.name: skill for skill in BUILTIN_SKILLS}


def get_skill(name: str) -> AgentSkill | None:
    return _SKILLS_BY_NAME.get(str(name or "").strip().lower())


def list_skills() -> list[dict[str, str]]:
    return [
        {
            "name": skill.name,
            "title": skill.title,
            "summary": skill.summary,
            "when_to_use": skill.when_to_use,
        }
        for skill in BUILTIN_SKILLS
    ]


def build_skills_catalog_prompt() -> str:
    """Compact skill catalog injected into the autonomous system prompt."""
    lines = [
        "\n【可用专项技能（按需自主调用 load_skill 获取，不限制你的自主规划）】",
    ]
    for skill in BUILTIN_SKILLS:
        lines.append(f"- `{skill.name}`（{skill.title}）：{skill.when_to_use}")
    return "\n".join(lines) + "\n"


@dataclass(slots=True)
class LoadSkillTool:
    """Read-only tool allowing the autonomous agent to load domain skill instructions on demand."""

    clean_text: CleanText
    spec = AgentToolSpec(
        name="load_skill",
        description=(
            "按需加载一项专项技能的完整执行指南（如番剧找种与多源试种策略 `anime_download_and_trial`、"
            "自定义主题配色设计 `custom_theme_design`）。不传 name 时列出全部可用技能目录。"
            "加载后仍由你自主规划并自由组合工具执行。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "技能名（如 anime_download_and_trial、custom_theme_design）；留空返回可用技能列表",
                },
            },
        },
        risk="low",
        effect="read",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        del context
        name = self.clean_text(arguments.get("name"), 80).lower()
        if not name:
            return {"ok": True, "skills": list_skills()}
        skill = get_skill(name)
        if skill is None:
            return {
                "ok": False,
                "error": f"未找到技能 {name}，可用技能：" + "、".join(_SKILLS_BY_NAME),
                "skills": list_skills(),
                "correction_hint": True,
            }
        return {
            "ok": True,
            "name": skill.name,
            "title": skill.title,
            "summary": skill.summary,
            "instructions": skill.instructions,
        }
