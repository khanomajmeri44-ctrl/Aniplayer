"""Xiao Xun voiced email templates: verification codes + episode updates.

Multiple variants per type, seed-selected so the same flow gets the same
voice. Verification codes are security content -- the code stays prominent,
tone stays light but never obscures it. Episode reminders can lean harder
into the persona. Boundary matches agent persona: titles/episode numbers
must be exact.
"""

from __future__ import annotations

from typing import Any


def _pick(templates: list[str], seed: str) -> str:
    """Same seed -> same template; different seed rotates."""
    index = int(__import__("hashlib").sha256(seed.encode()).hexdigest(), 16) % len(templates)
    return templates[index]


# ---- 验证码邮件 ----
# {code} = 6 位数字, {minutes} = 有效分钟数。代码行必须保持"前后空行+独立一行"。

_VERIFICATION_TEMPLATES = [
    # 0 标准版(最正式的一封, 适合首次绑定)
    """绑定的验证码来了，收好——

    {code}

{minutes} 分钟内有效。不是你操作的话就无视这封，顺便改个密码。""",
    # 1 略傲娇
    """真拿你没办法，验证码帮你送到了——

    {code}

就 {minutes} 分钟有效期，别磨蹭。不是你本人操作的话……算了，你注意点。""",
    # 2 轻快
    """嗯呐，码来了——

    {code}

{minutes} 分钟内要用掉哦。不是你在操作？那小心点比较好。""",
    # 3 简洁
    """验证码：

    {code}

{minutes} 分钟内有效。急事长话短说。""",
    # 4 游戏梗
    """兑换码送达 --

    {code}

{minutes} 分钟后过期，掉率感人但这次是 100% 掉落。不是你按的话就当没看见。""",
]


def verification_code_email(code: str, minutes: int, seed: str = "") -> tuple[str, str]:
    """(主题, 纯文本正文). seed = 归一化邮箱(同邮箱同模板轮次)."""
    body = _pick(_VERIFICATION_TEMPLATES, seed).format(code=code, minutes=minutes)
    return "小寻的验证码", body


def verification_code_email_rich(code: str, minutes: int, seed: str = "") -> tuple[str, str, str]:
    """(主题, 纯文本兜底, HTML 正文)。安全内容: 验证码在两个分层中都保持
    独立一行、醒目无干扰; HTML 为现代卡片排版(验证码大字距展示 + 有效期
    徽章 + 安全提示页脚), 兼容嵌套 table + 全内联样式。"""
    body = _pick(_VERIFICATION_TEMPLATES, seed).format(code=code, minutes=minutes)
    opening = body.split("\n")[0].strip()
    safe_note = "若这不是你的操作，请忽略本邮件并留意账户安全。"
    html = f"""<!DOCTYPE html>
<html lang="zh-CN"><body style="margin:0;padding:0;background:#f4f5f7;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f4f5f7;padding:28px 12px;">
<tr><td align="center">
<table role="presentation" width="560" cellpadding="0" cellspacing="0" style="max-width:560px;width:100%;background:#ffffff;border-radius:16px;padding:30px 32px;box-shadow:0 1px 4px rgba(15,23,42,0.08);">
  <tr><td style="padding-bottom:18px;">
    <span style="display:inline-block;background:{_ACCENT};color:#ffffff;font-size:12px;font-weight:600;letter-spacing:2px;padding:4px 12px;border-radius:999px;">验证码</span>
  </td></tr>
  <tr><td style="font-size:16px;color:{_TEXT};line-height:1.7;padding-bottom:6px;">{_esc(opening)}</td></tr>
  <tr><td style="padding:6px 0 4px;">
    <div style="background:#f4f5fb;border:1px solid #e3e7f2;border-radius:14px;padding:20px 0;text-align:center;">
      <span style="font-size:34px;font-weight:700;letter-spacing:12px;color:{_TEXT};font-family:'SFMono-Regular',Consolas,'Courier New',monospace;padding-left:12px;">{_esc(code)}</span>
    </div>
  </td></tr>
  <tr><td style="font-size:14px;color:{_TEXT};padding:8px 0 2px;">{_esc(minutes)} 分钟内有效，请尽快完成操作。</td></tr>
  <tr><td style="font-size:13px;color:{_MUTED};line-height:1.7;padding-bottom:18px;">{_esc(safe_note)}</td></tr>
  <tr><td style="border-top:1px solid #eef0f3;padding-top:14px;">
    <div style="font-size:12px;color:{_MUTED};">小寻 · AniPlayer</div>
    <div style="font-size:12px;color:{_MUTED};padding-top:2px;">本邮件由系统自动发送，请勿直接回复。</div>
  </td></tr>
</table>
</td></tr></table>
</body></html>"""
    return "小寻的验证码", body, html


# ---- 追番更新提醒 ----
# {title} = 作品名, {episodes} = "第 2、3 集", {minutes}/{code} 不使用。

_OPENING_LINES = [
    "帮你盯着的新集到了——",
    "追的番有动静——",
    "更新提醒送达——",
    "盯到了，这几集上新——",
]

_UPDATE_TEMPLATES = [
    # 0 标准
    """你追的《{title}》更了——{episodes}。

片库里直接点开看，小寻已经帮你盯着了。""",
    # 1 略傲娇
    """《{title}》更了哦，{episodes}。

好麻烦——但既然是你追的番，还是告诉你一声。片库随时能看。""",
    # 2 轻快
    """呜哇，《{title}》{episodes}来了！

帮你盯着呢，去片库看吧。""",
    # 3 游戏梗
    """《{title}》刷新了——{episodes}掉落！

副本已经开好了，片库直接进。""",
    # 4 简洁
    """《{title}》{episodes}已更新。

片库可看。""",
]


def episode_update_email(title: str, episodes: str, seed: str = "") -> tuple[str, str]:
    """(主题, 正文). seed = entry id(同条目重发同模板, 便于用户辨识)."""
    body = _pick(_UPDATE_TEMPLATES, seed).format(title=title, episodes=episodes)
    subject = f"小寻提醒：《{title}》更了"
    return subject, body


# ---- 追番更新提醒(图文版): 覆盖横幅 + 逐集列表 + 现代排版 ----
# 数据来自通知转发条目(runtime/factory enrich): cover(远端 https 封面)/
# episodes(集号)/episode_details[{episode,title}](bgm 分集详情)/
# installment_label(篇章)/created_at。邮件客户端兼容: 嵌套 table + 全内联
# 样式; 封面为远端 https 原图, 缺失/非 https 时降级占位块。

_ACCENT = "#6366f1"
_TEXT = "#1f2430"
_MUTED = "#8a93a3"
_PLACEHOLDER = "#eef1f6"


def _esc(value: object | None) -> str:
    import html as _h

    return _h.escape(str(value)) if value is not None else ""


def _episode_rows(entry: dict[str, Any]) -> list[tuple[str, str]]:
    """(集标签, 单集名称) 按集号排序; 名称缺失回落空(仅集标签)。"""
    details: dict[float, str] = {}
    for row in entry.get("episode_details") or []:
        if not isinstance(row, dict):
            continue
        try:
            details[float(row["episode"])] = str(row.get("title") or "")
        except (KeyError, TypeError, ValueError):
            continue
    rows: list[tuple[str, str]] = []
    for number in entry.get("episodes") or []:
        try:
            value = float(number)
        except (TypeError, ValueError):
            continue
        label = f"第 {value:g} 集"
        rows.append((label, details.get(value, "")))
    rows.sort(key=lambda row: float(row[0].replace("第 ", "").replace(" 集", "")))
    return rows


def episode_subject(entry: dict[str, Any]) -> str:
    title = str(entry.get("title") or "追番更新")
    numbers: list[str] = []
    for n in entry.get("episodes") or []:
        try:
            numbers.append(f"{float(n):g}")
        except (TypeError, ValueError):
            continue
    if numbers:
        return f"小寻提醒：《{title}》第 {'、'.join(numbers)} 集更新"
    return f"小寻提醒：《{title}》有更新"


def episode_update_email_rich(entry: dict[str, Any], seed: str = "") -> tuple[str, str, str]:
    """(主题, 纯文本正文, HTML 正文)。信息一致, 渲染分层。"""
    title = str(entry.get("title") or "追番更新")
    label = str(entry.get("installment_label") or "").strip()
    rows = _episode_rows(entry)
    opening = _pick(_OPENING_LINES, seed or title)
    cover = str(entry.get("cover") or "").strip()
    created = str(entry.get("created_at") or "").replace("T", " ")[:16]
    numbers_text = "、".join(label[2:-1].strip() for label, _ in rows)
    episodes_text = f"第 {numbers_text} 集" if rows else "新内容"

    plain_lines = [opening, ""]
    for label_text, name_text in rows:
        plain_lines.append(f"  {label_text}" + (f" · {name_text}" if name_text else ""))
    plain_lines += ["", f"《{title}》{episodes_text}已更新，片库随时能看。"]
    plain = "\n".join(plain_lines)

    if cover.startswith("https://"):
        cover_cell = (
            f'<td style="width:132px;padding:0 18px 0 0;vertical-align:top;">'
            f'<img src="{_esc(cover)}" alt="" style="display:block;width:132px;height:176px;'
            f'object-fit:cover;border-radius:10px;background:{_PLACEHOLDER};"></td>'
        )
    else:
        cover_cell = (
            f'<td style="width:132px;padding:0 18px 0 0;vertical-align:top;">'
            f'<div style="width:132px;height:176px;border-radius:10px;background:{_PLACEHOLDER};'
            f'text-align:center;line-height:176px;font-size:34px;">📺</div></td>'
        )
    episode_rows_html = "".join(
        f'<tr>'
        f'<td style="width:34px;padding:7px 0;"><div style="width:26px;height:26px;border-radius:8px;'
        f'background:{_ACCENT};color:#ffffff;font-size:12px;font-weight:600;text-align:center;'
        f'line-height:26px;">{index + 1}</div></td>'
        f'<td style="padding:7px 0 7px 10px;font-size:14px;color:{_TEXT};">'
        f'{_esc(label_text)}{_esc(" · " + name_text if name_text else "")}</td>'
        f"</tr>"
        for index, (label_text, name_text) in enumerate(rows)
    )
    html = f"""<!DOCTYPE html>
<html lang="zh-CN"><body style="margin:0;padding:0;background:#f4f5f7;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f4f5f7;padding:28px 12px;">
<tr><td align="center">
<table role="presentation" width="560" cellpadding="0" cellspacing="0" style="max-width:560px;width:100%;background:#ffffff;border-radius:16px;padding:30px 32px;box-shadow:0 1px 4px rgba(15,23,42,0.08);">
  <tr><td style="padding-bottom:20px;">
    <span style="display:inline-block;background:{_ACCENT};color:#ffffff;font-size:12px;font-weight:600;letter-spacing:2px;padding:4px 12px;border-radius:999px;">新集更新</span>
  </td></tr>
  <tr><td>
    <table role="presentation" cellpadding="0" cellspacing="0"><tr>
      {cover_cell}
      <td style="vertical-align:top;">
        <div style="font-size:20px;font-weight:700;color:{_TEXT};line-height:1.35;padding-bottom:6px;">{_esc(title)}</div>
        <div style="font-size:13px;color:{_MUTED};padding-bottom:4px;">{_esc(label) if label else "追番更新"}</div>
        <div style="font-size:13px;color:{_MUTED};">共更新 {len(rows)} 集{(" · " + _esc(created)) if created else ""}</div>
      </td>
    </tr></table>
  </td></tr>
  <tr><td style="padding:18px 0 6px;font-size:14px;color:{_TEXT};">{_esc(opening)}</td></tr>
  <tr><td>
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f8f9fb;border-radius:12px;padding:6px 16px;">
      {episode_rows_html}
    </table>
  </td></tr>
  <tr><td style="padding:16px 0 22px;font-size:14px;color:{_TEXT};line-height:1.7;">
    片库随时能看，小寻继续帮你盯着后续更新。
  </td></tr>
  <tr><td style="border-top:1px solid #eef0f3;padding-top:14px;">
    <div style="font-size:12px;color:{_MUTED};">小寻 · AniPlayer 追番助手</div>
    <div style="font-size:12px;color:{_MUTED};padding-top:2px;">不想收这类邮件？在 AniPlayer「设置 → 账户」关闭邮件提醒即可。</div>
  </td></tr>
</table>
</td></tr></table>
</body></html>"""
    return episode_subject(entry), plain, html
