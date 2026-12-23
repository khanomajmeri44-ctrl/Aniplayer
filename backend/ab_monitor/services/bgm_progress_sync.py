from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from ..capabilities.bgm_progress import BgmProgressRuntime

LOG = logging.getLogger(__name__)

UA = "AniPlayer/server (https://aniplayer.example)"

# 观看进度达到该比例视为看完一集
WATCHED_RATIO = 0.85

# 站点收藏表单 interest 单选值(与 v0 type 同序): 1想看 2看过 3在看 4搁置 5抛弃
INTEREST_DO = "3"


def _page_formhash(page: str) -> str | None:
    """从 bgm.tv 页面取 formhash: 已收藏条目页有 name="formhash" 隐藏域,
    未收藏条目页没有(实测樱花庄 41488), 此时它在收藏表单 action 的 ?gh= 里。"""
    m = re.search(r'name="formhash"\s+value="([0-9a-fA-F]{8,32})"', page)
    if m is None:
        m = re.search(r'/interest/update\?gh=([0-9a-fA-F]{8,32})', page)
    return m.group(1) if m else None


class BgmProgressSync:
    """把用户观看进度同步到 bangumi 账户: 单集进度 ≥85% 视为看完, 标记该集看过。

    身份: 账号绑定的 bgm 网页会话(cookie)——用户在 WebView 用账号密码登录 bangumi 后自动具备。
    写入走 bgm.tv 站点端点(v0 API 不认网页 cookie, 实测恒 401/404):
      - 条目未收藏时, 复刻收藏表单 POST /subject/{sid}/interest/update 以「在看」建收藏;
      - 单集标记 GET /subject/ep/{ep_id}/status/watched?gh={formhash}, 站点自会累加「已看话数」。
    单集标记是站点幂等动作(重复标记无副作用), 不依赖计数跳过——watchedeps 是
    「已看话数」计数而非最大集号, 拿它比对集号会漏标乱序观看的集。
    进程内按 (用户, 条目, 集号) 去重; 重启后的重复触发无害。
    所有请求经 outbound 代理配置, 不阻塞观看进度保存响应。
    """

    def __init__(self, runtime: BgmProgressRuntime) -> None:
        self.capabilities = runtime.bgm_progress
        self._inflight: set[tuple[str, int, int]] = set()

    # ---- 对外入口 ----------------------------------------------------------

    def maybe_sync(self, user_id: str, bangumi_id: int, episode: float, position: float, duration: float) -> None:
        """在观看进度保存后调用: 超过 85% 且身份可用时后台触发一次同步。"""
        if duration <= 0 or position / duration < WATCHED_RATIO:
            return
        episode_key = int(episode) if float(episode).is_integer() else None
        if episode_key is None:
            return  # 特典/非整数集号不映射, 跳过
        asyncio.get_running_loop().create_task(self._sync_guarded(user_id, bangumi_id, episode, episode_key))

    async def _sync_guarded(self, user_id: str, bangumi_id: int, episode: float, episode_key: int) -> None:
        subject_id = self._subject_id(bangumi_id)
        if not subject_id:
            return
        key = (user_id, subject_id, episode_key)
        if key in self._inflight:
            return
        self._inflight.add(key)
        try:
            await asyncio.wait_for(self._sync(user_id, subject_id, episode_key), timeout=60.0)
        except Exception:
            LOG.warning("bgm progress sync failed user=%s subject=%s ep=%s", user_id, subject_id, episode_key, exc_info=True)
        finally:
            self._inflight.discard(key)

    # ---- 内部 --------------------------------------------------------------

    def _subject_id(self, bangumi_id: int) -> int | None:
        try:
            item = self.capabilities.catalog_item(bangumi_id) or {}
        except Exception:
            return None
        subject = ((item.get("bangumi_tv") or {}).get("subject") or {})
        subject_id = int(subject.get("id") or 0)
        return subject_id if subject_id > 0 else None

    def _identity(self, user_id: str) -> dict[str, str] | None:
        """请求头: 账号绑定的 bgm 网页会话(cookie)——WebView 登录后自动具备, 无需令牌。"""
        session = self.capabilities.preferences(user_id).get("bgm_session") or {}
        if isinstance(session, dict) and session.get("cookie"):
            return {
                "Cookie": str(session.get("cookie") or ""),
                "User-Agent": str(session.get("ua") or UA),
            }
        return None

    async def _episodes_public(self, subject_id: int) -> list[dict[str, Any]]:
        """v0 公开分集表(无需认证): 单集 id 只能从这里取。limit 上限 100,
        offset 翻页取全, 否则 >100 集的条目永远匹配不到后面的集号。"""
        episodes: list[dict[str, Any]] = []
        offset = 0
        while offset < 2000:  # 安全上限: 2000 集足够覆盖任何条目
            try:
                resp = await self.capabilities.network.request(
                    "GET", f"https://api.bgm.tv/v0/episodes?subject_id={subject_id}&limit=100&offset={offset}",
                    headers={"User-Agent": UA, "Accept": "application/json"}, timeout=15.0,
                )
                payload = resp.json()
            except Exception:
                return episodes if episodes else []
            if not isinstance(payload, dict):
                return episodes if episodes else []
            page = [ep for ep in (payload.get("data") or []) if isinstance(ep, dict)]
            episodes.extend(page)
            try:
                total = int(payload.get("total") or 0)
            except (TypeError, ValueError):
                total = 0
            if not page or len(episodes) >= total:
                return episodes
            offset += 100
        return episodes

    async def _site_request(
        self, method: str, path: str, identity: dict[str, str], *, data: dict[str, str] | None = None,
        referer: str | None = None,
    ) -> tuple[int, str]:
        headers = {**identity, "Referer": f"https://bgm.tv{referer}"} if referer else dict(identity)
        resp = await self.capabilities.network.request(
            method, f"https://bgm.tv{path}", headers=headers, data=data, timeout=20.0, follow_redirects=True)
        return resp.status_code, resp.text or ""

    async def _sync(self, user_id: str, subject_id: int, ep_number: int) -> None:
        identity = self._identity(user_id)
        if identity is None:
            return
        # 1) 单集 id: v0 公开分集表按集号匹配(正片 type=0)
        episodes = await self._episodes_public(subject_id)
        episode_id = 0
        for ep in episodes:
            ep_no = ep.get("ep")
            if ep.get("type") == 0 and isinstance(ep_no, (int, float)) and abs(float(ep_no) - ep_number) < 0.01:
                episode_id = int(ep.get("id") or 0)
                break
        if not episode_id:
            LOG.info("bgm episode not matched subject=%s ep=%s", subject_id, ep_number)
            return
        # 2) 条目页: formhash + 收藏状态(我的完成度表单的 watchedeps 即已看集数)
        status, page = await self._site_request("GET", f"/subject/{subject_id}", identity)
        if status != 200:
            LOG.warning("bgm subject page unavailable subject=%s status=%s", subject_id, status)
            return
        formhash = _page_formhash(page)
        if formhash is None:
            LOG.warning("bgm identity rejected (no formhash) user=%s subject=%s", user_id, subject_id)
            return
        # 「我的完成度」表单仅在已收藏时存在; watchedeps 是站点侧已看话数计数
        # (注意真实页面 value 属性在 name 之前, 不能假定顺序)。
        watched_input = re.search(r'<input\b[^>]*watchedeps[^>]*>', page)
        watchedeps = None
        if watched_input:
            value_m = re.search(r'value="(\d+)"', watched_input.group(0))
            watchedeps = int(value_m.group(1)) if value_m else 0
        # 3) 未收藏 -> 复刻收藏表单以「在看」创建(隐藏字段照抄, 防重放)
        if watchedeps is None:
            fields = self._interest_form_fields(page, formhash)
            code, body = await self._site_request(
                "POST", f"/subject/{subject_id}/interest/update?gh={formhash}", identity,
                data=fields, referer=f"/subject/{subject_id}",
            )
            if code != 200 or self._site_rejected(body):
                LOG.warning("bgm collection create failed subject=%s code=%s", subject_id, code)
                return
        # 4) 标记该集看过: 站点动作幂等(重复标记无副作用), 无需按计数跳过——
        #    watchedeps 是「已看话数」计数而非最大集号, 拿它比对集号会漏标乱序观看。
        code, body = await self._site_request(
            "GET", f"/subject/ep/{episode_id}/status/watched?gh={formhash}&ajax=1", identity,
            referer=f"/subject/{subject_id}",
        )
        if code >= 400 or self._site_rejected(body):
            LOG.warning("bgm ep watched failed subject=%s ep=%s code=%s", subject_id, ep_number, code)
            return
        LOG.info("bgm progress synced user=%s subject=%s ep=%s", user_id, subject_id, ep_number)

    def _interest_form_fields(self, page: str, formhash: str) -> dict[str, str]:
        """从条目页收藏表单(interest/update)收集隐藏字段, 并按「在看」填充提交。"""
        fields: dict[str, str] = {"referer": "subject", "interest": INTEREST_DO}
        marker = page.find("/interest/update")
        if marker > 0:
            form_start = page.rfind("<form", 0, marker)
            form_end = page.find("</form>", marker)
            form_html = page[form_start:form_end if form_end > form_start else len(page)]
            for tag in re.findall(r"<input\b[^>]*>", form_html):
                name_m = re.search(r'name="([^"]*)"', tag)
                if not name_m or name_m.group(1) in ("interest", "rating", "comment", "privacy", "update", "submit"):
                    continue
                type_m = re.search(r'type="([^"]*)"', tag)
                if type_m and type_m.group(1) != "hidden":
                    continue
                value_m = re.search(r'value="([^"]*)"', tag)
                fields[name_m.group(1)] = value_m.group(1) if value_m else ""
        fields.setdefault("formhash", formhash)
        fields["submit"] = "保存"
        return fields

    @staticmethod
    def _site_rejected(body: str) -> bool:
        return ("请先登录" in body) or ("登录后才能" in body) or ("非法请求" in body)
