"""Bangumi session, episode, image, rating and discussion routes."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from collections.abc import Callable
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from ..capabilities.web import WebRuntime
from ..domain.schemas import BgmCommentPost, BgmSessionUpload, BgmSubjectRate
from ..i18n import t as ui_t
from ..images import BGM_IMAGE_CACHE_CONTROL, BGM_IMAGE_USER_AGENT, ImageFetchError, ImageParamError
from ..services.bgm_page_cache import BgmPageCache

LOG = logging.getLogger("uvicorn.error.bangumi")


def _session(record: dict[str, Any]) -> dict[str, Any]:
    value = record.get("bgm_session")
    return value if isinstance(value, dict) else {}


def _same_binding(previous: dict[str, Any], current: dict[str, Any]) -> bool:
    # Metadata refreshes are independent of explicit sign-in decisions.
    # Old bindings predate the revision field, so compare their original identity too.
    return all(previous.get(k) == current.get(k) for k in ("revision", "bound_at", "cookie", "ua"))


def _valid_session_cookie(raw: str) -> bool:
    if any(ord(c) < 32 or ord(c) > 126 for c in raw):
        return False
    fields = (part.strip().partition("=") for part in raw.split(";"))
    auth = [(name, value) for name, _, value in fields if name.strip() == "chii_auth"]
    return len(auth) == 1 and auth[0][0] == "chii_auth" and bool(auth[0][1].strip('" '))


def build_bangumi_router(
    runtime: Callable[..., WebRuntime], current_user: Callable[..., Any],
) -> APIRouter:
    router = APIRouter()

    # ---- bgm.tv 代理: 国内网络无法直连 bangumi, 由服务器代取/代发 ----
    # 缓存归 BgmPageCache。会话凭证按当前用户读取, 发表成功后使该集缓存失效。

    _BGM_UA = BGM_IMAGE_USER_AGENT

    def bgm_user(request: Request, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
        # A tab or login sheet can stay open when another tab changes the active account.
        expected = request.headers.getlist("X-Expected-User-Id")
        if expected and expected != [str(user.get("id") or "")]:
            raise HTTPException(status_code=409, detail=ui_t("preferences.account_mismatch"))
        return user

    def _bgm_cache(request: Request) -> BgmPageCache:
        # 过期清扫与容量上限归 BgmPageCache: 内联 dict 曾无上界增长
        # (过期条目只有被再次访问才会清除)。
        cache: BgmPageCache = request.app.state.bgm_cache
        return cache

    def _bgm_proxy_image_url(rt: WebRuntime, url: str | None) -> str | None:
        """bgm 图床 URL 投影规则归图片域; 这里只做运行时接线。"""
        return rt.images.bgm_proxied_url(url)

    async def _bgm_fetch_identity(rt: WebRuntime, cookie: str, ua: str) -> tuple[str | None, str | None]:
        """用 bgm 会话抓取昵称/头像。

        api.bgm.tv v0 不认网页会话 cookie(实测恒 401/404), 因此直接解析 bgm.tv 首页:
        登录后首页问候区 `<h1>Hi! <a href="/user/…">昵称</a></h1>` 给出显示名,
        徽章区第一个 avatarNeue span 的 background-image 给出头像素材。
        """
        headers = {"User-Agent": ua or _BGM_UA, "Cookie": cookie}
        try:
            async with rt.web_network.client( "bangumi", timeout=15.0, follow_redirects=True) as client:
                resp = await client.get("https://bgm.tv/", headers=headers)
            if resp.status_code == 200:
                nick = re.search(r'<h1>Hi!\s*<a href="/user/[^"]+"[^>]*>([^<]{1,60})</a>', resp.text)
                pic = re.search(
                    r'class="avatarNeue[^"]*"[^>]*style="background-image:url\(\'(//lain\.bgm\.tv/pic/user/[^\'"]+)\'\)"',
                    resp.text,
                )
                if nick or pic:
                    return (
                        nick.group(1).strip() if nick else None,
                        f"https:{pic.group(1)}" if pic else None,
                    )
        except Exception:
            pass
        return None, None

    def _bgm_session_credentials(rt: WebRuntime, user_id: str) -> tuple[str, str]:
        session = _session(rt.repository.get_preferences(user_id))
        return str(session.get("cookie") or ""), str(session.get("ua") or "")

    def session_view(rt: WebRuntime, session: dict[str, Any]) -> dict[str, Any]:
        if not session.get("cookie"):
            return {"ok": True, "bound": False, "nickname": None, "avatar": None}
        return {
            "ok": True, "bound": True, "nickname": session.get("nickname"),
            "avatar": _bgm_proxy_image_url(rt, session.get("avatar")),
        }

    @router.get("/api/v1/bgm/episodes")
    async def bgm_episodes_proxy(
        subject_id: int,
        request: Request,
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(bgm_user),
    ) -> Any:
        del user
        if subject_id <= 0:
            raise HTTPException(status_code=400, detail="subject_id 无效")
        key = f"episodes:{subject_id}"
        cache = _bgm_cache(request)
        cached = cache.get(key)
        if cached is not None:
            return json.loads(cached)
        # 走 metadata 域统一链路(新鲜缓存 -> 陈旧+后台刷新 -> 实时 -> 失败回退
        # 持久陈旧缓存)。原内联直连无持久兜底: bgm.tv 经代理间歇超时(生产实证,
        # mikan 同代理正常)时本端点 502, 而前端此前不渲染该错误, 用户只看到
        # 误导性的「暂未匹配到 Bangumi 分集」。网页/安卓都只消费 data 数组。
        try:
            rows = await asyncio.to_thread(rt.web_playback.episodes, subject_id)
        except InterruptedError:
            raise
        except Exception as err:
            raise HTTPException(status_code=502, detail="bgm.tv 连接失败，请稍后重试") from err
        aggregated = {"total": len(rows), "limit": len(rows) or 100, "offset": 0, "data": rows}
        cache.put(key, json.dumps(aggregated, ensure_ascii=False))
        return aggregated

    @router.get("/api/v1/bgm/session")
    async def bgm_session_get(
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(bgm_user),
    ) -> dict[str, Any]:
        user_id = str(user.get("id") or "")
        session = _session(rt.repository.get_preferences(user_id))
        if not session.get("cookie") or (session.get("nickname") and session.get("avatar")):
            return session_view(rt, session)
        try:
            failed_at = float(session.get("identity_fail_at") or 0)
        except (TypeError, ValueError, OverflowError):
            failed_at = 0.0
        if 0 <= time.time() - failed_at < 600:
            return session_view(rt, session)
        # Never hold a database transaction while waiting for the provider.
        try:
            nickname, avatar = await asyncio.wait_for(
                _bgm_fetch_identity(rt, str(session["cookie"]), str(session.get("ua") or "")),
                timeout=25.0,
            )
        except TimeoutError:
            nickname = avatar = None
        refreshed = {
            **session, "nickname": nickname or session.get("nickname"), "avatar": avatar or session.get("avatar"),
        }
        if refreshed["nickname"] and refreshed["avatar"]:
            refreshed.pop("identity_fail_at", None)
        else:
            refreshed["identity_fail_at"] = time.time()
        # A late page fetch must not resurrect a deleted binding, replace a
        # newer login, or erase a concurrent successful identity refresh.
        _, current = rt.repository.conditional_patch_preferences(
            user_id, {"bgm_session": refreshed}, matches=lambda row: _session(row) == session,
        )
        return session_view(rt, _session(current))

    @router.post("/api/v1/bgm/session")
    async def bgm_session_post(
        body: BgmSessionUpload,
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(bgm_user),
    ) -> dict[str, Any]:
        user_id = str(user.get("id") or "")
        cookie = body.cookie.strip()
        ua = body.ua.strip() or _BGM_UA
        if not _valid_session_cookie(body.cookie) or any(ord(c) < 32 or ord(c) > 126 for c in ua):
            raise HTTPException(status_code=400, detail="Bangumi 登录信息格式无效")
        previous = _session(rt.repository.get_preferences(user_id))
        LOG.debug("bgm session upload user=%s ua_len=%d cookie_len=%d", user_id, len(ua), len(cookie))
        nickname: str | None = None
        avatar: str | None = None
        # 服务器代取 bgm 校验会话, 顺带抓取昵称/头像(客户端网络可能无法直连 bgm)
        try:
            nickname, avatar = await asyncio.wait_for(_bgm_fetch_identity(rt, cookie, ua), timeout=28.0)
        except Exception:
            nickname = avatar = None  # 校验网络失败时仍保存, 之后使用时再报过期
        now = time.time()
        binding = {
            "cookie": cookie, "ua": ua, "nickname": nickname, "avatar": avatar,
            "bound_at": now, "revision": uuid4().hex,
        }
        if not nickname or not avatar:
            binding["identity_fail_at"] = now
        saved, current = rt.repository.conditional_patch_preferences(
            user_id, {"bgm_session": binding}, matches=lambda row: _same_binding(previous, _session(row)),
        )
        if not saved:
            raise HTTPException(status_code=409, detail=ui_t("preferences.account_mismatch"))
        return {**session_view(rt, _session(current)), "verified": bool(nickname or avatar)}

    @router.delete("/api/v1/bgm/session")
    async def bgm_session_delete(
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(bgm_user),
    ) -> dict[str, Any]:
        user_id = str(user.get("id") or "")
        # Keep a fresh revision even when empty. A still-pending first login
        # must observe this newer decision and must not be able to undo it.
        rt.repository.patch_preferences(user_id, {"bgm_session": {"revision": uuid4().hex}})
        return {"ok": True, "bound": False}

    @router.get("/api/v1/bgm/ep/{ep_id}/comments")
    async def bgm_ep_comments_proxy(
        ep_id: int,
        request: Request,
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(bgm_user),
    ) -> dict[str, Any]:
        user_id = str(user.get("id") or "")
        if ep_id <= 0:
            raise HTTPException(status_code=400, detail="ep_id 无效")
        key = f"ep:{ep_id}"
        cache = _bgm_cache(request)
        cached = cache.get(key)
        try:
            if cached is not None:
                html = cached
            else:
                async with rt.web_network.client("bangumi", timeout=15.0, follow_redirects=True) as client:
                    resp = await client.get(f"https://bgm.tv/ep/{ep_id}", headers={"User-Agent": _BGM_UA})
                if resp.status_code != 200:
                    raise HTTPException(status_code=502, detail=f"bgm.tv 返回 HTTP {resp.status_code}")
                html = resp.text
                cache.put(key, html)
        except HTTPException:
            raise
        except Exception as err:
            raise HTTPException(status_code=502, detail="bgm.tv 连接失败，请稍后重试") from err
        # 可删除集合: 用账号绑定的 bgm 会话抓登录视角页, 站点只给自己的吐槽
        # 渲染 erase_post 链接. 按会话指纹缓存, 与共享的匿名缓存分开.
        erasable: list[int] = []
        bgm_cookie, bgm_ua = _bgm_session_credentials(rt, user_id)
        if bgm_cookie:
            fingerprint = hashlib.sha256(bgm_cookie.encode()).hexdigest()[:16]
            mine_key = f"ep-mine:{ep_id}:{fingerprint}"
            mine_html = cache.get(mine_key)
            if mine_html is None:
                headers = {"User-Agent": bgm_ua or _BGM_UA, "Cookie": bgm_cookie}
                try:
                    async with rt.web_network.client("bangumi", timeout=15.0, follow_redirects=True) as client:
                        resp = await client.get(f"https://bgm.tv/ep/{ep_id}", headers=headers)
                except Exception as err:
                    raise HTTPException(status_code=502, detail="bgm.tv 连接失败，请稍后重试") from err
                mine_html = resp.text if resp.status_code == 200 else ""
                if mine_html:
                    cache.put(mine_key, mine_html)
            for anchor in re.findall(r"<a\b[^>]*>", mine_html):
                if "erase_post" not in anchor:
                    continue
                id_match = re.search(r'id="erase_(\d+)"', anchor)
                if id_match:
                    erasable.append(int(id_match.group(1)))
            LOG.debug("bgm mine ep=%d erasable=%d", ep_id, len(erasable))
        return {"ok": True, "html": html, "erasable": erasable}

    # 评论正文里的 bgm 站内图片(表情 /img/smiles/**, 头像, 贴图)经后端代理:
    # 页面 HTML 是服务端抓取的(必要时走 outbound_proxy), 浏览器直连 bgm.tv
    # 不一定可达, 表情图会整片破图。主机白名单/防 SSRF 规则归图片域。

    @router.get("/api/v1/bgm/img")
    async def bgm_image_proxy(
        u: str,
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(bgm_user),
    ) -> Response:
        del user
        # HTTP 层只保留认证/参数接收/错误与 Response 映射; 白名单、长度、
        # UA/Referer、类型/大小与超时/重定向策略归 images 服务所有。
        try:
            image = await rt.images.bgm_proxy_image(u, client_factory=rt.web_network.client)
        except ImageParamError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
        except ImageFetchError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
        return Response(
            content=image.content,
            media_type=image.content_type,
            headers={"Cache-Control": BGM_IMAGE_CACHE_CONTROL},
        )

    @router.post("/api/v1/bgm/subject/{subject_id}/rate")
    async def bgm_subject_rate_post(
        subject_id: int,
        body: BgmSubjectRate,
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(bgm_user),
    ) -> dict[str, Any]:
        """以用户 bgm 会话对番剧评分(1-10)并可附短评: 复刻站点收藏表单提交。

        站点真实表单为 POST /subject/{id}/interest/update?gh=(创建与修改收藏同体,
        interest 单选 1想看/2看过/3在看/4搁置/5抛弃 + rating 1-10 + comment);
        实测 POST /subject/{id}/rate 的字段名不匹配时站点返回空 200 静默拒绝,
        因此提交后必须回读条目页核实勾选态, 而不是按响应文本乐观判定。
        """
        user_id = str(user.get("id") or "")
        if subject_id <= 0:
            raise HTTPException(status_code=400, detail="subject_id 无效")
        cookie, ua = _bgm_session_credentials(rt, user_id)
        if not cookie:
            raise HTTPException(status_code=400, detail="未绑定 bgm.tv 账号，请到「我的」页登录网页会话")
        headers = {
            "User-Agent": ua,
            "Cookie": cookie,
            "Referer": f"https://bgm.tv/subject/{subject_id}",
        }
        subject_path = f"/subject/{subject_id}"
        try:
            async with rt.web_network.client( "bangumi", timeout=20.0, follow_redirects=True) as client:
                page = await client.get(f"https://bgm.tv{subject_path}", headers=headers)
        except Exception as err:
            raise HTTPException(status_code=502, detail="bgm.tv 连接失败，请稍后重试") from err
        # 未收藏条目页没有 name=formhash 隐藏域(实测), formhash 在收藏表单 action 的 ?gh= 里
        formhash_match = re.search(r'name="formhash"\s+value="([0-9a-fA-F]{8,32})"', page.text)
        if formhash_match is None:
            formhash_match = re.search(r'/interest/update\?gh=([0-9a-fA-F]{8,32})', page.text)
        if formhash_match is None:
            # 不能返回 401/403 —— 客户端把 401 视为 aniplayer 会话失效并清空登录
            raise HTTPException(status_code=400, detail="bgm.tv 登录已过期，请到「我的」页重新登录网页会话")
        # 站点真实表单是 POST /subject/{sid}/interest/update?gh= (创建与修改收藏同体):
        # interest 单选值 1想看 2看过 3在看 4搁置 5抛弃, rating 单选 1-10,
        # 外加 referer 隐藏域 / tags / comment / update=保存 提交键。
        # 实测旧端点 POST /subject/{sid}/rate 字段名不匹配时站点返回空 200 静默拒绝。
        site_interest = {"wish": "1", "collect": "2", "do": "3", "on_hold": "4", "dropped": "5"}[body.interest]
        fields: dict[str, str] = {
            "referer": "subject",
            "interest": site_interest,
            "rating": str(body.rating),
            "update": "保存",
        }
        if body.comment.strip():
            fields["comment"] = body.comment.strip()
        try:
            async with rt.web_network.client( "bangumi", timeout=20.0, follow_redirects=True) as client:
                await client.post(
                    f"https://bgm.tv{subject_path}/interest/update?gh={formhash_match.group(1)}",
                    data=fields,
                    headers=headers,
                )
                # 回读条目页核实: 站点对无效提交会静默 200, 不能按响应文本判定成败
                after = await client.get(f"https://bgm.tv{subject_path}", headers=headers)
        except Exception as err:
            raise HTTPException(status_code=502, detail="bgm.tv 连接失败，请稍后重试") from err
        page_after = after.text or ""
        if "请先登录" in page_after or "登录后才能" in page_after:
            raise HTTPException(status_code=400, detail="bgm.tv 登录已过期，请到「我的」页重新登录网页会话")
        # 勾选态判定与属性顺序无关: 取含 id={interest} 的那个 input 看 checked
        interest_tag = next((tag for tag in re.findall(r'<input\b[^>]*>', page_after) if f'id="{body.interest}"' in tag), "")
        interest_checked = "checked" in interest_tag
        rating_checked = None
        for tag in re.findall(r'<input\b[^>]*name="rating"[^>]*>', page_after):
            if "checked" in tag:
                mval = re.search(r'value="(\d+)"', tag)
                rating_checked = int(mval.group(1)) if mval else None
                break
        if not interest_checked or rating_checked != int(body.rating):
            raise HTTPException(status_code=400, detail="站点没有接受本次评分，请稍后重试或到 bgm.tv 检查收藏状态")
        return {"ok": True, "rating": body.rating}

    @router.post("/api/v1/bgm/ep/{ep_id}/comments")
    async def bgm_ep_comment_post(
        ep_id: int,
        body: BgmCommentPost,
        request: Request,
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(bgm_user),
    ) -> dict[str, Any]:
        user_id = str(user.get("id") or "")
        if ep_id <= 0:
            raise HTTPException(status_code=400, detail="ep_id 无效")
        content = body.content.strip()
        if not content:
            raise HTTPException(status_code=400, detail="内容不能为空")
        cookie, ua = _bgm_session_credentials(rt, user_id)
        if not cookie:
            raise HTTPException(status_code=400, detail="未绑定 bgm.tv 账号，请到「我的」页登录网页会话")
        headers = {
            "User-Agent": ua,
            "Cookie": cookie,
            "Referer": f"https://bgm.tv/ep/{ep_id}",
        }
        # 会话与 User-Agent 绑定: GET/POST 必须携带同一客户端 WebView UA.
        try:
            async with rt.web_network.client("bangumi", timeout=20.0, follow_redirects=True) as client:
                page = await client.get(f"https://bgm.tv/ep/{ep_id}", headers=headers)
                formhash_match = re.search(r'name="formhash"\s+value="([0-9a-fA-F]{8})"', page.text)
                LOG.debug(
                    "bgm preflight ep=%d status=%d formhash=%s ua_len=%d cookie_len=%d",
                    ep_id, page.status_code, "yes" if formhash_match else "no", len(ua), len(cookie),
                )
                if formhash_match is None:
                    # 注意: 不能返回 401/403 —— 客户端把 401 视为 aniplayer 会话失效并清空登录
                    raise HTTPException(status_code=400, detail="bgm.tv 登录已过期，请到「我的」页重新登录网页会话")
                # 复刻站点表单: 收集回复表单里的全部隐藏字段(formhash/lastcode/lastview 等
                # 防重放令牌), 再并入正文提交 —— 只回传 formhash 会被站点静默拒绝(空 200).
                fh_pos = page.text.find('name="formhash"')
                form_start = page.text.rfind("<form", 0, fh_pos)
                form_end = page.text.find("</form>", fh_pos)
                form_html = page.text[form_start:form_end if form_end > form_start else len(page.text)]
                action_match = re.search(r'action="([^"]+)"', form_html)
                action = action_match.group(1) if action_match else f"/ep/{ep_id}/post"
                if not action.startswith("/"):
                    # 站点表单恒为相对路径; 非相对路径意味着页面异常/被篡改,
                    # 绝不携带用户 bgm cookie 请求任意外部主机 (VULN-027)。
                    raise HTTPException(status_code=400, detail="bgm.tv 回应表单异常，请稍后重试")
                fields: dict[str, str] = {}
                for tag in re.findall(r"<input\b[^>]*>", form_html):
                    name_m = re.search(r'name="([^"]*)"', tag)
                    if not name_m:
                        continue
                    type_m = re.search(r'type="([^"]*)"', tag)
                    if type_m and type_m.group(1) not in ("hidden", "submit"):
                        continue
                    value_m = re.search(r'value="([^"]*)"', tag)
                    fields[name_m.group(1)] = value_m.group(1) if value_m else ""
                fields.pop("post_main", None)
                textarea_names = re.findall(r'<textarea\b[^>]*name="([^"]*)"', form_html)
                LOG.debug(
                    "bgm form ep=%d fields=%d textareas=%d",
                    ep_id, len(fields), len(textarea_names),
                )
                content_field = textarea_names[0] if textarea_names else "post_main"
                fields[content_field] = content
                resp = await client.post(
                    f"https://bgm.tv{action}",
                    data={**fields, "submit": fields.get("submit", "回应")},
                    headers=headers,
                )
        except HTTPException:
            raise
        except Exception as err:
            raise HTTPException(status_code=502, detail="bgm.tv 连接失败，请稍后重试") from err
        # 新版 bgm 站点对网页表单 POST 返回 200 空 body; 只有被拒绝时才返回
        # 带错误提示的页面. 因此空 body 视为成功, 有内容才做错误提示匹配.
        body_text = resp.text
        LOG.debug("bgm post ep=%d status=%d len=%d", ep_id, resp.status_code, len(body_text))
        if body_text:
            hint = None
            if "请先登录" in body_text or "登录后才能" in body_text:
                hint = "bgm.tv 登录已过期，请到「我的」页重新登录网页会话"
            elif "内容不能为空" in body_text or "请输入内容" in body_text:
                hint = "内容不能为空"
            elif "错误" in body_text:
                hint = "站点拒绝了本次发表"
            if hint:
                raise HTTPException(status_code=400, detail=hint)
        # 发表成功立即失效该集评论缓存, 客户端刷新可见新吐槽.
        _bgm_cache(request).drop_episode(ep_id)
        return {"ok": True}

    @router.post("/api/v1/bgm/ep/{ep_id}/comments/{comment_id}/delete")
    async def bgm_ep_comment_delete(
        ep_id: int,
        comment_id: int,
        request: Request,
        rt: WebRuntime = Depends(runtime),
        user: dict[str, Any] = Depends(bgm_user),
    ) -> dict[str, Any]:
        """代删自己的章节吐槽: 站点只给本人渲染 erase_post 链接, 服务端
        先在登录视角找到该链接, 再按站点同款 GET+ajax=1 语义删除。"""
        user_id = str(user.get("id") or "")
        if ep_id <= 0 or comment_id <= 0:
            raise HTTPException(status_code=400, detail="参数无效")
        cookie, ua = _bgm_session_credentials(rt, user_id)
        if not cookie:
            raise HTTPException(status_code=400, detail="未绑定 bgm.tv 账号，请到「我的」页登录网页会话")
        headers = {"User-Agent": ua, "Cookie": cookie}
        try:
            async with rt.web_network.client("bangumi", timeout=20.0, follow_redirects=True) as client:
                page = await client.get(f"https://bgm.tv/ep/{ep_id}", headers=headers)
                anchor = re.search(
                    rf'<a[^>]*id="erase_{comment_id}"[^>]*href="([^"]+)"', page.text,
                ) or re.search(
                    rf'<a[^>]*href="([^"]+)"[^>]*id="erase_{comment_id}"', page.text,
                )
                if anchor is None:
                    raise HTTPException(status_code=400, detail="找不到这条吐槽的删除入口")
                erase_url = anchor.group(1)
                if not erase_url.startswith("/"):
                    # 同上: 删除链接必须同源相对路径, 否则拒绝携带 bgm cookie 出站 (VULN-027)。
                    raise HTTPException(status_code=400, detail="bgm.tv 删除入口异常，请稍后重试")
                separator = "&" if "?" in erase_url else "?"
                resp = await client.get(
                    f"https://bgm.tv{erase_url}{separator}ajax=1",
                    headers=headers,
                )
        except HTTPException:
            raise
        except Exception as err:
            raise HTTPException(status_code=502, detail="bgm.tv 连接失败，请稍后重试") from err
        _bgm_cache(request).drop_episode(ep_id)
        return {"ok": True, "status": resp.status_code}

    return router
