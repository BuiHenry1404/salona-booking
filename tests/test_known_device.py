"""Máy quen: máy từng đăng nhập có hạn mức riêng, người lạ spam không khoá được."""
import hashlib
from datetime import timedelta

import pytest

from app.core.clock import now_utc
from app.core.config import settings
from app.repositories.known_device import KnownDeviceRepository
from app.services.auth import AuthService
from app.services.rate_limit import RateLimitService

pytestmark = pytest.mark.asyncio

COOKIE = "known_device"
PHONE = "0912345678"
PASSWORD = "matkhau123"


def _hash(raw):
    return hashlib.sha256(raw.encode()).hexdigest()


async def login(client, phone, password):
    return await client.post("/api/v1/auth/login", json={"phone": phone, "password": password})


def device_cookie_header(resp):
    """Dòng Set-Cookie của máy quen, `None` nếu response không đặt."""
    for raw in resp.headers.get_list("set-cookie"):
        if raw.startswith(f"{COOKIE}="):
            return raw
    return None


def device_token(resp):
    return device_cookie_header(resp).split(";")[0].split("=", 1)[1]


def use_only_device_cookie(client, token):
    client.cookies.clear()
    client.cookies.set(COOKIE, token)


async def fill_stranger_limits(db):
    limiter = RateLimitService(db)
    for key in (f"login:phone:{PHONE}", "login:ip:127.0.0.1"):
        for _ in range(10):
            await limiter.hit(key, 900)


@pytest.fixture
async def lan(test_db, clean_db):
    return await AuthService(test_db).create_user(PHONE, PASSWORD, "Nguyễn Thị Lan")


async def test_spam_does_not_lock_a_known_device(async_client, test_db, lan):
    await login(async_client, PHONE, PASSWORD)
    await fill_stranger_limits(test_db)
    assert (await login(async_client, PHONE, PASSWORD)).status_code == 200
    async_client.cookies.clear()
    assert (await login(async_client, PHONE, PASSWORD)).status_code == 429


async def test_cookie_flags(async_client, lan):
    header = device_cookie_header(await login(async_client, PHONE, PASSWORD)).lower()
    attributes = [part.strip() for part in header.split(";")[1:]]
    assert "httponly" in attributes
    assert "samesite=strict" in attributes
    assert "path=/api/v1/auth" in attributes
    assert "max-age=31536000" in attributes
    assert "secure" not in attributes


async def test_cookie_is_secure_when_configured(async_client, lan, monkeypatch):
    monkeypatch.setattr(settings, "cookie_secure", True)
    header = device_cookie_header(await login(async_client, PHONE, PASSWORD)).lower()
    assert "secure" in [part.strip() for part in header.split(";")]


async def test_db_keeps_only_the_hash(async_client, test_db, lan):
    token = device_token(await login(async_client, PHONE, PASSWORD))
    docs = await test_db["known_devices"].find().to_list(None)
    assert [d["token_hash"] for d in docs] == [_hash(token)]
    assert docs[0]["user_id"] == str(lan.id)
    assert token not in repr(docs)


async def test_wrong_password_sets_no_device_cookie(async_client, test_db, lan):
    resp = await login(async_client, PHONE, "sai")
    assert resp.status_code == 401
    assert device_cookie_header(resp) is None
    assert await test_db["known_devices"].count_documents({}) == 0


async def test_logout_keeps_the_known_device(async_client, test_db, lan):
    token = device_token(await login(async_client, PHONE, PASSWORD))
    resp = await async_client.post("/api/v1/auth/logout")
    assert resp.status_code == 204
    assert device_cookie_header(resp) is None
    assert async_client.cookies[COOKIE] == token
    assert await test_db["known_devices"].count_documents({"token_hash": _hash(token)}) == 1


@pytest.mark.parametrize("case", ["garbage", "other_user", "expired", "attempts_used_up"])
async def test_an_invalid_cookie_is_a_stranger_and_gets_replaced(async_client, test_db, lan, case):
    devices = test_db["known_devices"]
    if case == "garbage":
        token = "khong-phai-token-that"
    elif case == "other_user":
        await AuthService(test_db).create_user("0987654321", PASSWORD, "Trần Văn Nam")
        token = device_token(await login(async_client, "0987654321", PASSWORD))
    else:
        token = device_token(await login(async_client, PHONE, PASSWORD))
        broken = (
            {"expires_at": now_utc() - timedelta(seconds=1)} if case == "expired"
            else {"attempts": 5}
        )
        await devices.update_one({"token_hash": _hash(token)}, {"$set": broken})
    use_only_device_cookie(async_client, token)

    await fill_stranger_limits(test_db)
    assert (await login(async_client, PHONE, PASSWORD)).status_code == 429

    await test_db["rate_limits"].delete_many({})
    resp = await login(async_client, PHONE, PASSWORD)
    assert resp.status_code == 200
    new_token = device_token(resp)
    assert new_token != token
    record = await devices.find_one({"token_hash": _hash(new_token)})
    assert record["user_id"] == str(lan.id)


async def test_inactive_user_has_no_known_device(async_client, test_db, lan):
    token = device_token(await login(async_client, PHONE, PASSWORD))
    svc = AuthService(test_db)
    assert await svc.find_known_device(lan, token) is not None

    await test_db["users"].update_one({"phone": PHONE}, {"$set": {"is_active": False}})
    assert await svc.find_known_device(await svc.get_user_by_id(str(lan.id)), token) is None
    assert await svc.find_known_device(None, token) is None


async def test_a_garbage_cookie_costs_one_lookup_for_every_phone(
    async_client, test_db, lan, monkeypatch
):
    """Tra máy chỉ khi có tài khoản thì thời gian trả lời lộ ra số nào có tài khoản."""
    inactive_phone, unknown_phone = "0987654321", "0999999999"
    await AuthService(test_db).create_user(inactive_phone, PASSWORD, "Trần Văn Nam")
    await test_db["users"].update_one({"phone": inactive_phone}, {"$set": {"is_active": False}})
    lookups = []
    original = KnownDeviceRepository.find_valid

    async def counting(self, user_id, token_hash):
        lookups.append(user_id)
        return await original(self, user_id, token_hash)

    monkeypatch.setattr(KnownDeviceRepository, "find_valid", counting)
    counts = {}
    for phone in (PHONE, inactive_phone, unknown_phone):
        lookups.clear()
        use_only_device_cookie(async_client, "khong-phai-token-that")
        assert (await login(async_client, phone, "sai")).status_code == 401
        counts[phone] = len(lookups)
    assert counts == {PHONE: 1, inactive_phone: 1, unknown_phone: 1}


async def test_wrong_password_on_a_known_device_marks_only_the_device(async_client, test_db, lan):
    token = device_token(await login(async_client, PHONE, PASSWORD))
    assert (await login(async_client, PHONE, "sai")).status_code == 401
    assert await test_db["rate_limits"].distinct("key") == [f"login:device:{_hash(token)}"]


async def test_wrong_password_on_a_stranger_marks_no_device(async_client, test_db, lan):
    use_only_device_cookie(async_client, "khong-phai-token-that")
    assert (await login(async_client, PHONE, "sai")).status_code == 401
    assert await test_db["rate_limits"].distinct("key") == [
        "login:ip:127.0.0.1", f"login:phone:{PHONE}",
    ]


async def test_known_device_is_limited_but_not_forgotten(async_client, test_db, lan):
    token = device_token(await login(async_client, PHONE, PASSWORD))
    before = await test_db["known_devices"].find_one({"token_hash": _hash(token)})
    for _ in range(10):
        assert (await login(async_client, PHONE, "sai")).status_code == 401

    assert (await login(async_client, PHONE, PASSWORD)).status_code == 429
    assert await test_db["known_devices"].find_one({"token_hash": _hash(token)}) == before
    assert await test_db["rate_limits"].distinct("key") == [f"login:device:{_hash(token)}"]


async def test_logging_in_again_renews_the_same_device(async_client, test_db, lan):
    devices = test_db["known_devices"]
    token = device_token(await login(async_client, PHONE, PASSWORD))
    old = now_utc() - timedelta(days=300)
    await devices.update_one({}, {"$set": {
        "attempts": 4, "last_used_at": old, "expires_at": old + timedelta(days=365),
    }})

    resp = await login(async_client, PHONE, PASSWORD)

    assert device_token(resp) == token
    assert "max-age=31536000" in device_cookie_header(resp).lower()
    docs = await devices.find().to_list(None)
    assert len(docs) == 1
    assert docs[0]["attempts"] == 0
    assert docs[0]["last_used_at"] > now_utc() - timedelta(minutes=1)
    assert docs[0]["expires_at"] > now_utc() + timedelta(days=364)


async def test_sixth_device_evicts_the_least_recently_used(async_client, test_db, lan):
    devices = test_db["known_devices"]
    tokens = []
    for _ in range(5):
        async_client.cookies.clear()
        tokens.append(device_token(await login(async_client, PHONE, PASSWORD)))
    # Máy thứ ba lâu không dùng nhất, dù máy đầu tiên mới là máy tạo sớm nhất.
    await devices.update_one(
        {"token_hash": _hash(tokens[2])},
        {"$set": {"last_used_at": now_utc() - timedelta(days=1)}},
    )

    async_client.cookies.clear()
    tokens.append(device_token(await login(async_client, PHONE, PASSWORD)))

    left = {d["token_hash"] for d in await devices.find().to_list(None)}
    assert left == {_hash(t) for i, t in enumerate(tokens) if i != 2}


async def test_password_changed_midway_remembers_nothing(test_db, lan):
    svc = AuthService(test_db)
    logged_in = await svc.authenticate(PHONE, PASSWORD, ip="1.2.3.4")
    await svc.reset_customer_password(str(lan.id), actor_id="admin-1")

    assert await svc.remember_device(logged_in, None) is None
    assert await test_db["known_devices"].count_documents({}) == 0


async def test_a_device_deleted_midway_is_replaced(test_db, lan, monkeypatch):
    """Bản ghi biến mất giữa lúc tra và lúc gia hạn thì cấp máy mới."""
    svc = AuthService(test_db)
    token = await svc.remember_device(lan, None)
    stale = await svc.find_known_device(lan, token)
    await test_db["known_devices"].delete_many({})

    async def find_stale(user, device_token):
        return stale

    monkeypatch.setattr(svc, "find_known_device", find_stale)
    new_token = await svc.remember_device(lan, token)

    assert new_token not in (None, token)
    assert await test_db["known_devices"].distinct("token_hash") == [_hash(new_token)]


async def test_new_password_works_on_a_known_device_while_the_phone_is_spammed(
    async_client, test_db, lan
):
    await login(async_client, PHONE, PASSWORD)
    await fill_stranger_limits(test_db)
    new_password = await AuthService(test_db).reset_customer_password(
        str(lan.id), actor_id="admin-1"
    )
    assert (await login(async_client, PHONE, new_password)).status_code == 200


async def test_customer_reset_keeps_the_known_device(test_db, lan):
    """Khác với đổi mật khẩu của chủ tiệm: máy quen của khách được giữ (spec 1c)."""
    svc = AuthService(test_db)
    token = await svc.remember_device(lan, None)
    new_password = await svc.reset_customer_password(str(lan.id), actor_id="admin-1")
    user = await svc.authenticate(PHONE, new_password, ip="1.2.3.4", device_token=token)

    assert await svc.remember_device(user, token) == token
    docs = await test_db["known_devices"].find().to_list(None)
    assert [d["token_hash"] for d in docs] == [_hash(token)]


async def test_delete_for_user_can_keep_one_device(test_db):
    repo = KnownDeviceRepository(test_db)
    expires_at = now_utc() + timedelta(days=1)
    for user_id, token_hash in (("a", "a1"), ("a", "a2"), ("b", "b1")):
        await repo.create_device(user_id, token_hash, expires_at)

    await repo.delete_for_user("a", keep_token_hash="a2")
    assert await test_db["known_devices"].distinct("token_hash") == ["a2", "b1"]

    await repo.delete_for_user("a")
    assert await test_db["known_devices"].distinct("token_hash") == ["b1"]


async def test_indexes(test_db):
    indexes = await test_db["known_devices"].index_information()
    assert indexes["token_hash_1"]["unique"] is True
    assert "user_id_1" in indexes
    assert indexes["expires_at_1"]["expireAfterSeconds"] == 0
