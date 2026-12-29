import re
from dataclasses import dataclass

import pytest

from app.core.errors import InvalidRefreshTokenError
from app.services.auth import AuthService

pytestmark = pytest.mark.asyncio


@dataclass
class _Logged:
    id: str
    headers: dict


async def _login(client, phone, password):
    resp = await client.post("/api/v1/auth/login", json={"phone": phone, "password": password})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


@pytest.fixture
async def admin(async_client, test_db, clean_db):
    user = await AuthService(test_db).create_user(
        "0901234567", "chutiem123", "Chủ tiệm", role="admin"
    )
    headers = await _login(async_client, "0901234567", "chutiem123")
    return _Logged(id=str(user.id), headers=headers)


@pytest.fixture
async def lan(async_client, test_db, clean_db):
    user = await AuthService(test_db).create_user("0912345678", "matkhau123", "Nguyễn Thị Lan")
    return _Logged(id=str(user.id), headers={})


async def test_owner_issues_a_new_password(async_client, test_db, admin, lan):
    resp = await async_client.post(
        f"/api/v1/admin/users/{lan.id}/reset-password", headers=admin.headers
    )
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-store"
    password = resp.json()["password"]
    assert re.fullmatch(r"[0-9]{8}", password)

    svc = AuthService(test_db)
    assert await svc.authenticate("0912345678", password, ip="1.1.1.1")
    assert await svc.authenticate("0912345678", "matkhau123", ip="1.1.1.1") is None


async def test_reset_kills_old_sessions(test_db, lan):
    svc = AuthService(test_db)
    before = (await svc.get_user_by_id(lan.id)).token_version
    raw = await svc.issue_refresh_token(lan.id, before)
    await svc.reset_customer_password(lan.id, actor_id="admin-1")

    user = await svc.get_user_by_id(lan.id)
    assert user.token_version == before + 1

    with pytest.raises(InvalidRefreshTokenError):
        await svc.consume_refresh_token(raw)


@pytest.mark.parametrize("target", ["000000000000000000000000", "khong-phai-id"])
async def test_unknown_or_badly_formed_target_is_404_and_changes_nothing(
    async_client, test_db, admin, target
):
    resp = await async_client.post(
        f"/api/v1/admin/users/{target}/reset-password", headers=admin.headers
    )
    assert resp.status_code == 404
    assert resp.json()["detail"] == "Không tìm thấy khách"


async def test_targeting_an_admin_is_404_and_changes_nothing(async_client, test_db, admin):
    before = (await AuthService(test_db).get_user_by_id(admin.id)).token_version
    resp = await async_client.post(
        f"/api/v1/admin/users/{admin.id}/reset-password", headers=admin.headers
    )
    assert resp.status_code == 404
    assert resp.json()["detail"] == "Không tìm thấy khách"

    user = await AuthService(test_db).get_user_by_id(admin.id)
    assert user.token_version == before


async def test_customer_cannot_call_it(async_client, lan, admin):
    login_headers = await _login(async_client, "0912345678", "matkhau123")
    resp = await async_client.post(
        f"/api/v1/admin/users/{admin.id}/reset-password", headers=login_headers
    )
    assert resp.status_code == 403


async def test_anonymous_cannot_call_it(async_client, lan):
    # Shared HTTPBearer() trả 403 "Not authenticated" khi thiếu hẳn header
    # (quy ước toàn app, xem tests/test_admin_stats_api.py).
    resp = await async_client.post(f"/api/v1/admin/users/{lan.id}/reset-password")
    assert resp.status_code == 403


async def test_password_is_never_logged(monkeypatch, test_db, lan):
    events = []

    class _FakeLogger:
        def info(self, event, *args, **kwargs):
            events.append((event, args, kwargs))

        def warning(self, event, *args, **kwargs):
            events.append((event, args, kwargs))

    monkeypatch.setattr("app.services.auth.logger", _FakeLogger())

    svc = AuthService(test_db)
    password = await svc.reset_customer_password(lan.id, actor_id="admin-1")

    assert len(events) == 1
    event, args, kwargs = events[0]
    assert event == "customer_password_reset"
    assert password not in repr((event, args, kwargs))
    all_kwargs = {**kwargs, **kwargs.get("extra", {})}
    assert all_kwargs.get("user_id") == lan.id or kwargs.get("extra", {}).get("user_id") == lan.id
    assert kwargs.get("extra", {}).get("actor_id") == "admin-1"


async def test_public_reset_route_is_gone(async_client, lan):
    resp = await async_client.post(
        "/api/v1/auth/reset-password", json={"phone": "0912345678", "new_password": "x" * 12}
    )
    assert resp.status_code == 404
