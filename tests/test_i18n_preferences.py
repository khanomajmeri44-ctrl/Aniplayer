"""偏好 PATCH 的 ui_language 与 expected_user_id 防线(B1 全栈 i18n 集成断言)。

- ui_language 账号级持久化(GET 回读一致);
- expected_user_id 与已认证账号不匹配 → 409 + code=preferences.account_mismatch,
  且不产生任何偏好写入(跨标签页换号防线);
- X-UI-Locale / ui_locale 查询参数 / Accept-Language 三通道经中间件写入
  请求语言(错误 detail 按请求语言渲染);
- 无头请求回退 zh-Hans(既有测试零改动的契约面)。
"""

from __future__ import annotations

from pathlib import Path

from ab_monitor.main import create_app
from fastapi.testclient import TestClient
from test_modern_architecture import ROOT, config_for  # noqa: F401 - 复用同仓配方


def _client(tmp_path: Path) -> TestClient:
    config = config_for(tmp_path)
    return TestClient(create_app(config), base_url="http://testserver")


def _setup_owner(client: TestClient) -> None:
    response = client.post(
        "/api/auth/setup",
        headers={"Origin": "http://testserver"},
        json={"username": "owner", "password": "correct-password"},
    )
    assert response.status_code == 200, response.text


def test_ui_language_persists_and_reads_back(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        _setup_owner(client)
        patched = client.patch("/api/v1/preferences", json={"ui_language": "ja"})
        assert patched.status_code == 200, patched.text
        assert patched.json()["preferences"]["ui_language"] == "ja"
        assert client.get("/api/v1/preferences").json()["preferences"]["ui_language"] == "ja"
        # 非法值被 schema 拒绝(422),既有偏好不受影响。
        bad = client.patch("/api/v1/preferences", json={"ui_language": "klingon"})
        assert bad.status_code == 422


def test_expected_user_id_mismatch_rejected_without_write(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        _setup_owner(client)
        # 先落一个合法值,随后模拟「跨标签页换号」:请求声明 expected_user_id
        # 为另一账号 → 409 + code,不写入任何偏好。
        client.patch("/api/v1/preferences", json={"ui_language": "ja"})
        mismatch = client.patch(
            "/api/v1/preferences",
            json={"ui_language": "en", "expected_user_id": "someone-else"},
        )
        assert mismatch.status_code == 409, mismatch.text
        body = mismatch.json()
        assert body["code"] == "preferences.account_mismatch"
        assert body["params"] == {}
        # 写入被拒绝:偏好保持 ja。
        assert client.get("/api/v1/preferences").json()["preferences"]["ui_language"] == "ja"
        # 匹配的 expected_user_id 正常写入。
        owner_id = None
        state = client.get("/api/v1/auth/state").json()
        owner_id = str((state.get("user") or {}).get("id") or "")
        matched = client.patch(
            "/api/v1/preferences",
            json={"ui_language": "en", "expected_user_id": owner_id},
        )
        assert matched.status_code == 200
        assert matched.json()["preferences"]["ui_language"] == "en"


def test_locale_transport_channels_render_detail(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        _setup_owner(client)
        mismatch_body = {"ui_language": "en", "expected_user_id": "someone-else"}

        # 1) X-UI-Locale 头(前端中央封装通道)。
        header_channel = client.patch(
            "/api/v1/preferences",
            json=mismatch_body,
            headers={"X-UI-Locale": "ja"},
        )
        assert header_channel.status_code == 409
        assert header_channel.json()["message"] == "ログイン状態が変化したため、今回の変更は保存されませんでした"

        # 2) ui_locale 查询参数(SSE/EventSource 通道)。
        query_channel = client.patch(
            "/api/v1/preferences?ui_locale=en",
            json=mismatch_body,
        )
        assert query_channel.status_code == 409
        assert query_channel.json()["message"] == "Your sign-in changed, so this change was not saved"

        # 3) Accept-Language 地区变体归并(zh-TW → zh-Hant;q 值优先)。
        accept_channel = client.patch(
            "/api/v1/preferences",
            json=mismatch_body,
            headers={"Accept-Language": "zh-TW,zh;q=0.8,en;q=0.9"},
        )
        assert accept_channel.status_code == 409
        assert accept_channel.json()["message"] == "登入狀態已變化，本次修改未儲存"

        # 4) 无头请求回退 zh-Hans(既有断言零改动的契约面)。
        headless = client.patch("/api/v1/preferences", json=mismatch_body)
        assert headless.status_code == 409
        assert headless.json()["message"] == "登录状态已变化，本次修改未保存"


def test_identity_error_carries_code_via_valueerror_handler(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        _setup_owner(client)
        state = client.get("/api/v1/auth/state").json()
        owner_id = str((state.get("user") or {}).get("id") or "")
        deleted = client.delete(f"/api/v1/users/{owner_id}", headers={"Origin": "http://testserver"})
        # 不能删除当前登录账户 → 409,detail 为 zh 规范文本(结构化 code 经
        # ValueError handler 通道透出;HTTPException 分支保持 detail 文本)。
        assert deleted.status_code == 409
        assert deleted.json()["detail"] == "不能删除当前登录账户"
