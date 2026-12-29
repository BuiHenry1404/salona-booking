"""Mã khôi phục 6 số: chủ tiệm tự đổi mật khẩu, người lạ không dò được mã và
không khoá được máy quen của chủ tiệm."""
import asyncio
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import timedelta

import pytest
from httpx import ASGITransport, AsyncClient
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.monitoring import CommandListener
from structlog.testing import capture_logs

from app.core.clock import now_utc
from app.core.errors import NotFoundError
from app.core.security import verify_password
from app.repositories.known_device import KnownDeviceRepository
from app.repositories.user import UserRepository
from app.services.auth import AuthService
from app.services.rate_limit import RateLimitService
from tests.conftest import TEST_DB_NAME, TEST_MONGO_URI

pytestmark = pytest.mark.asyncio

URL = "/api/v1/auth/admin/reset-password"
COOKIE = "known_device"
OWNER_PHONE = "0901234567"
OTHER_ADMIN_PHONE = "0907654321"
CUSTOMER_PHONE = "0912345678"
UNKNOWN_PHONE = "0999999999"
OLD_PASSWORD = "matkhau-cu-123"
NEW_PASSWORD = "matkhau-moi-456"
NOT_FOUND = {"detail": "Không tìm thấy tài khoản với số này"}
STRANGER_KEYS = ["adminreset:ip:127.0.0.1", f"adminreset:phone:{OWNER_PHONE}"]


@dataclass
class Owner:
    id: str
    code: str
    device_token: str

    @property
    def device_hash(self):
        return hashlib.sha256(self.device_token.encode()).hexdigest()

    def wrong_codes(self, count):
        candidates = (f"{n:06d}" for n in range(count + 1))
        return [c for c in candidates if c != self.code][:count]


async def login(client, phone, password):
    return await client.post("/api/v1/auth/login", json={"phone": phone, "password": password})


async def recover(client, code, phone=OWNER_PHONE, password=NEW_PASSWORD):
    return await client.post(
        URL, json={"phone": phone, "recovery_code": code, "new_password": password}
    )


def assert_not_found(resp):
    assert resp.status_code == 404
    assert resp.json() == NOT_FOUND


async def fill_reset_limits(db):
    limiter = RateLimitService(db)
    for key in STRANGER_KEYS:
        for _ in range(5):
            await limiter.hit(key, 3600)


async def add_device(db, user_id, token_hash):
    await KnownDeviceRepository(db).create_device(
        user_id, token_hash, now_utc() + timedelta(days=1)
    )


def swap_code_before(monkeypatch, repo_class, method_name, db, user_id):
    """Cấp mã mới (`--new-code`) ngay trước khi hàm trừ lượt chạy."""
    original = getattr(repo_class, method_name)

    async def swapped(self, *args):
        await AuthService(db).issue_recovery_code(user_id)
        return await original(self, *args)

    monkeypatch.setattr(repo_class, method_name, swapped)


@pytest.fixture
async def owner(async_client, test_db, clean_db):
    """Chủ tiệm đã đăng nhập trên `async_client` (máy quen) và đã có mã."""
    svc = AuthService(test_db)
    user = await svc.create_user(OWNER_PHONE, OLD_PASSWORD, "Chủ tiệm", role="admin")
    code = await svc.issue_recovery_code(str(user.id))
    assert (await login(async_client, OWNER_PHONE, OLD_PASSWORD)).status_code == 200
    return Owner(str(user.id), code, async_client.cookies[COOKIE])


@pytest.fixture
async def stranger(test_app):
    async with AsyncClient(
        transport=ASGITransport(app=test_app), base_url="http://test"
    ) as client:
        yield client


@pytest.fixture
def get_owner(test_db, owner):
    async def _get():
        return await test_db["users"].find_one({"phone": OWNER_PHONE})
    return _get


# --- Đường máy lạ ---------------------------------------------------------


async def test_locked_stranger_lane_does_not_block_the_owner_device(
    async_client, stranger, owner, get_owner
):
    for wrong in owner.wrong_codes(3):
        assert_not_found(await recover(stranger, wrong))
    assert_not_found(await recover(stranger, owner.code))
    assert verify_password(OLD_PASSWORD, (await get_owner())["hashed_password"])

    assert (await recover(async_client, owner.code)).status_code == 204
    # Không mở lại lượt cho người lạ.
    assert (await get_owner())["recovery_code_attempts"] == 3


async def test_right_code_from_a_stranger_resets_everything(
    async_client, stranger, test_db, owner, get_owner
):
    before = await get_owner()
    assert_not_found(await recover(stranger, owner.wrong_codes(1)[0]))
    resp = await recover(stranger, owner.code)
    assert resp.status_code == 204
    assert resp.content == b""

    after = await get_owner()
    assert after["token_version"] == before.get("token_version", 0) + 1
    assert after["recovery_code_attempts"] == 0
    assert await test_db["known_devices"].count_documents({"user_id": owner.id}) == 0
    assert (await async_client.post("/api/v1/auth/refresh")).status_code == 401
    assert (await login(stranger, OWNER_PHONE, OLD_PASSWORD)).status_code == 401
    assert (await login(stranger, OWNER_PHONE, NEW_PASSWORD)).status_code == 200

    # Mã dùng lại được, không tự xoay.
    stranger.cookies.clear()
    assert (await recover(stranger, owner.code, password="matkhau-lan-ba")).status_code == 204
    assert verify_password("matkhau-lan-ba", (await get_owner())["hashed_password"])


async def test_parallel_wrong_codes_use_up_every_attempt(stranger, owner, get_owner):
    responses = await asyncio.gather(*(recover(stranger, c) for c in owner.wrong_codes(3)))
    for resp in responses:
        assert_not_found(resp)
    assert (await get_owner())["recovery_code_attempts"] == 3
    assert_not_found(await recover(stranger, owner.code))


async def test_stranger_is_limited_to_five_requests_an_hour(stranger, owner):
    for _ in range(5):
        assert_not_found(await recover(stranger, owner.wrong_codes(1)[0]))
    assert (await recover(stranger, owner.code)).status_code == 429


@pytest.mark.parametrize("full_key", STRANGER_KEYS)
async def test_each_limit_blocks_strangers_on_its_own(stranger, test_db, owner, full_key):
    for _ in range(5):
        await RateLimitService(test_db).hit(full_key, 3600)
    assert (await recover(stranger, owner.code)).status_code == 429


@pytest.mark.parametrize("case", ["customer", "unknown", "inactive", "no_code", "wrong_code"])
async def test_every_failure_looks_the_same(stranger, test_db, owner, case):
    phone, code = OWNER_PHONE, owner.code
    users = test_db["users"]
    if case == "customer":
        phone = CUSTOMER_PHONE
        customer = await AuthService(test_db).create_user(phone, OLD_PASSWORD, "Nguyễn Thị Lan")
        code = await AuthService(test_db).issue_recovery_code(str(customer.id))
    elif case == "unknown":
        phone = UNKNOWN_PHONE
    elif case == "inactive":
        await users.update_one({"phone": phone}, {"$set": {"is_active": False}})
    elif case == "no_code":
        await users.update_one({"phone": phone}, {"$unset": {
            "recovery_code_hash": "", "recovery_code_attempts": "",
        }})
    else:
        code = owner.wrong_codes(1)[0]
    before = await users.distinct("hashed_password")

    assert_not_found(await recover(stranger, code, phone=phone))
    assert await users.distinct("hashed_password") == before


# --- Đường máy quen -------------------------------------------------------


async def test_right_code_from_a_known_device_keeps_only_that_device(
    async_client, test_db, owner
):
    devices = test_db["known_devices"]
    await add_device(test_db, owner.id, "may-khac")
    await add_device(test_db, "nguoi-khac", "may-nguoi-khac")
    before = await devices.find_one({"token_hash": owner.device_hash})
    assert_not_found(await recover(async_client, owner.wrong_codes(1)[0]))

    assert (await recover(async_client, owner.code)).status_code == 204

    assert await devices.distinct("token_hash", {"user_id": owner.id}) == [owner.device_hash]
    assert await devices.count_documents({"user_id": "nguoi-khac"}) == 1
    after = await devices.find_one({"token_hash": owner.device_hash})
    assert after["attempts"] == 0
    assert after["expires_at"] == before["expires_at"]
    assert (await async_client.post("/api/v1/auth/refresh")).status_code == 401


async def test_owner_can_log_in_right_after_while_the_phone_is_spammed(
    async_client, test_db, owner
):
    for _ in range(10):
        await RateLimitService(test_db).hit(f"login:phone:{OWNER_PHONE}", 900)
    assert (await recover(async_client, owner.code)).status_code == 204
    assert (await login(async_client, OWNER_PHONE, NEW_PASSWORD)).status_code == 200


async def test_five_wrong_codes_forget_the_device(async_client, test_db, owner, get_owner):
    devices = test_db["known_devices"]
    *first_four, fifth = owner.wrong_codes(5)
    for wrong in first_four:
        assert_not_found(await recover(async_client, wrong))
    assert (await devices.find_one({"token_hash": owner.device_hash}))["attempts"] == 4

    assert_not_found(await recover(async_client, fifth))
    assert await devices.count_documents({"token_hash": owner.device_hash}) == 0
    assert (await get_owner())["recovery_code_attempts"] == 0
    assert await test_db["rate_limits"].count_documents({"key": {"$regex": "^adminreset:"}}) == 0

    # Lần thứ sáu là máy lạ.
    assert_not_found(await recover(async_client, owner.wrong_codes(1)[0]))
    assert await test_db["rate_limits"].distinct("key") == STRANGER_KEYS


async def test_full_limits_block_strangers_but_not_the_owner_device(
    async_client, stranger, test_db, owner
):
    await fill_reset_limits(test_db)
    assert (await recover(stranger, owner.code)).status_code == 429
    assert (await recover(async_client, owner.code)).status_code == 204


async def test_customer_cannot_dodge_the_limits_with_their_own_device(
    stranger, test_db, clean_db
):
    await AuthService(test_db).create_user(CUSTOMER_PHONE, OLD_PASSWORD, "Nguyễn Thị Lan")
    await login(stranger, CUSTOMER_PHONE, OLD_PASSWORD)
    assert stranger.cookies[COOKIE]

    assert_not_found(await recover(stranger, "123456", phone=CUSTOMER_PHONE))
    assert await test_db["rate_limits"].distinct("key") == [
        "adminreset:ip:127.0.0.1", f"adminreset:phone:{CUSTOMER_PHONE}",
    ]


@pytest.mark.parametrize("case", ["other_admin", "garbage", "expired"])
async def test_an_invalid_cookie_takes_the_stranger_lane(
    stranger, test_db, owner, get_owner, case
):
    if case == "other_admin":
        await AuthService(test_db).create_user(
            OTHER_ADMIN_PHONE, OLD_PASSWORD, "Chủ tiệm khác", role="admin"
        )
        await login(stranger, OTHER_ADMIN_PHONE, OLD_PASSWORD)
        assert stranger.cookies[COOKIE]
    elif case == "garbage":
        stranger.cookies.set(COOKIE, "khong-phai-token-that")
    else:
        await test_db["known_devices"].update_one(
            {"token_hash": owner.device_hash},
            {"$set": {"expires_at": now_utc() - timedelta(seconds=1)}},
        )
        stranger.cookies.set(COOKIE, owner.device_token)

    assert_not_found(await recover(stranger, owner.wrong_codes(1)[0]))
    assert await test_db["rate_limits"].distinct("key") == STRANGER_KEYS
    assert (await get_owner())["recovery_code_attempts"] == 1


# --- Cấp mã ---------------------------------------------------------------


async def test_a_new_code_replaces_the_old_one_and_unlocks(
    stranger, test_db, owner, get_owner, monkeypatch
):
    for wrong in owner.wrong_codes(3):
        await recover(stranger, wrong)
    old_hash = (await get_owner())["recovery_code_hash"]
    await test_db["known_devices"].update_one({}, {"$set": {"attempts": 2}})

    # Mã mới chắc chắn khác mã cũ, và giữ đủ số 0 đứng đầu.
    number = 42 if owner.code != "000042" else 43
    monkeypatch.setattr("app.services.auth.secrets.randbelow", lambda n: number)
    new_code = await AuthService(test_db).issue_recovery_code(owner.id)

    assert new_code == f"0000{number}"
    assert (await get_owner())["recovery_code_attempts"] == 0
    assert (await test_db["known_devices"].find_one({}))["attempts"] == 2
    assert not await UserRepository(test_db).claim_recovery_attempt(owner.id, old_hash)
    assert_not_found(await recover(stranger, owner.code))
    # Bốn request trên đường máy lạ đã gửi, vẫn còn đúng một.
    assert (await recover(stranger, new_code)).status_code == 204


async def test_issued_code_is_six_digits(test_db, owner):
    assert re.fullmatch(r"[0-9]{6}", owner.code)


@pytest.mark.parametrize("lane", ["known_device", "stranger"])
async def test_code_replaced_midway_is_refused(
    async_client, stranger, test_db, owner, get_owner, monkeypatch, lane
):
    if lane == "known_device":
        client = async_client
        swap_code_before(monkeypatch, KnownDeviceRepository, "claim_attempt", test_db, owner.id)
    else:
        client = stranger
        swap_code_before(
            monkeypatch, UserRepository, "claim_recovery_attempt", test_db, owner.id
        )
    assert_not_found(await recover(client, owner.code))
    assert verify_password(OLD_PASSWORD, (await get_owner())["hashed_password"])


async def test_parallel_claims_stop_at_three(test_db, owner, get_owner):
    code_hash = (await get_owner())["recovery_code_hash"]
    repo = UserRepository(test_db)
    claimed = await asyncio.gather(
        *(repo.claim_recovery_attempt(owner.id, code_hash) for _ in range(7))
    )
    assert sorted(claimed) == [False] * 4 + [True] * 3
    assert (await get_owner())["recovery_code_attempts"] == 3


async def test_claim_device_attempt_returns_the_updated_record_and_stops_at_five(test_db):
    repo = KnownDeviceRepository(test_db)
    await add_device(test_db, "a", "a1")
    claimed = await asyncio.gather(*(repo.claim_attempt("a1") for _ in range(7)))
    assert sorted(d.attempts for d in claimed if d) == [1, 2, 3, 4, 5]
    assert claimed.count(None) == 2


@pytest.mark.parametrize("path", ["known_device", "stranger", "ssh_reset"])
async def test_password_changes_before_devices_are_deleted(
    async_client, stranger, test_db, owner, get_owner, monkeypatch, path
):
    """`remember_device` ghi máy rồi mới đọc lại `token_version`. Xoá máy trước
    khi đổi mật khẩu thì một lần đăng nhập bằng mật khẩu cũ chen vào giữa vẫn
    giữ được máy quen."""
    versions = []
    original = KnownDeviceRepository.delete_for_user

    async def spy(self, *args, **kwargs):
        versions.append((await get_owner()).get("token_version", 0))
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(KnownDeviceRepository, "delete_for_user", spy)
    if path == "ssh_reset":
        await AuthService(test_db).reset_admin_password(OWNER_PHONE, NEW_PASSWORD)
    else:
        client = async_client if path == "known_device" else stranger
        assert (await recover(client, owner.code)).status_code == 204
    assert versions == [1]


# --- Không lộ gì ----------------------------------------------------------


@pytest.mark.parametrize("case, status, verifies", [
    ("unknown", 404, 1),
    ("customer", 404, 1),
    ("inactive", 404, 1),
    ("no_code", 404, 1),
    ("no_code_on_device", 404, 1),
    ("stranger_wrong", 404, 1),
    ("stranger_locked", 404, 1),
    ("stranger_right", 204, 1),
    ("device_wrong", 404, 1),
    ("device_last_wrong", 404, 1),
    ("device_used_up_midway", 404, 1),
    ("device_right", 204, 1),
    ("limited", 429, 0),
])
async def test_every_branch_verifies_once_and_sets_no_cookie(
    async_client, stranger, test_db, owner, monkeypatch, case, status, verifies
):
    users, devices = test_db["users"], test_db["known_devices"]
    client = async_client if "device" in case else stranger
    code = owner.wrong_codes(1)[0] if "wrong" in case else owner.code
    phone = OWNER_PHONE
    if case == "unknown":
        phone = UNKNOWN_PHONE
    elif case == "customer":
        phone = CUSTOMER_PHONE
        await AuthService(test_db).create_user(phone, OLD_PASSWORD, "Nguyễn Thị Lan")
    elif case == "inactive":
        await users.update_one({"phone": phone}, {"$set": {"is_active": False}})
    elif case.startswith("no_code"):
        await users.update_one({"phone": phone}, {"$unset": {"recovery_code_hash": ""}})
    elif case == "stranger_locked":
        await users.update_one({"phone": phone}, {"$set": {"recovery_code_attempts": 3}})
    elif case == "device_last_wrong":
        await devices.update_one({}, {"$set": {"attempts": 4}})
    elif case == "device_used_up_midway":
        original = KnownDeviceRepository.claim_attempt

        async def used_up(self, token_hash):
            await devices.update_one({"token_hash": token_hash}, {"$set": {"attempts": 5}})
            return await original(self, token_hash)

        monkeypatch.setattr(KnownDeviceRepository, "claim_attempt", used_up)
    elif case == "limited":
        await fill_reset_limits(test_db)

    calls = []

    def counting_verify(plain, hashed):
        calls.append(hashed)
        return verify_password(plain, hashed)

    monkeypatch.setattr("app.services.auth.verify_password", counting_verify)
    resp = await recover(client, code, phone=phone)

    assert resp.status_code == status
    assert len(calls) == verifies
    assert "set-cookie" not in resp.headers


class _CommandNames(CommandListener):
    def __init__(self):
        self.names = []

    def started(self, event):
        self.names.append((event.command_name, event.command.get(event.command_name)))

    def succeeded(self, event):
        pass

    def failed(self, event):
        pass


@pytest.mark.parametrize("device_token", [None, "khong-phai-token-that"])
async def test_strangers_cost_the_same_queries_for_every_phone(test_db, owner, device_token):
    """Số truy vấn khác nhau thì thời gian trả lời lộ ra số nào là chủ tiệm."""
    svc = AuthService(test_db)
    await svc.create_user(CUSTOMER_PHONE, OLD_PASSWORD, "Nguyễn Thị Lan")
    await svc.create_user(OTHER_ADMIN_PHONE, OLD_PASSWORD, "Chủ tiệm cũ", role="admin")
    await test_db["users"].update_one(
        {"phone": OTHER_ADMIN_PHONE}, {"$set": {"is_active": False}}
    )

    listener = _CommandNames()
    client = AsyncIOMotorClient(TEST_MONGO_URI, tz_aware=True, event_listeners=[listener])
    monitored = AuthService(client[TEST_DB_NAME])
    queries = {}
    try:
        for phone in (OWNER_PHONE, CUSTOMER_PHONE, OTHER_ADMIN_PHONE, UNKNOWN_PHONE):
            listener.names.clear()
            with pytest.raises(NotFoundError):
                await monitored.reset_admin_password_with_code(
                    phone, owner.wrong_codes(1)[0], NEW_PASSWORD, "1.2.3.4", device_token
                )
            queries[phone] = list(listener.names)
    finally:
        client.close()

    assert queries[OWNER_PHONE]
    for phone, names in queries.items():
        assert names == queries[OWNER_PHONE], phone


async def test_raw_code_is_not_stored(test_db, owner, get_owner):
    doc = await get_owner()
    assert owner.code not in repr(doc)
    assert verify_password(owner.code, doc["recovery_code_hash"])


async def test_recovery_fields_are_not_exposed(async_client, owner):
    token = (await login(async_client, OWNER_PHONE, OLD_PASSWORD)).json()["access_token"]
    resp = await async_client.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 200
    assert "recovery" not in resp.text

    schema = await async_client.get("/openapi.json")
    assert schema.status_code == 200
    assert "/api/v1/auth/login" in schema.json()["paths"]
    assert URL not in schema.json()["paths"]


async def test_code_and_password_are_never_logged(
    async_client, stranger, test_db, owner, monkeypatch
):
    events = []

    class FakeLogger:
        def __getattr__(self, level):
            return lambda event, *args, **kwargs: events.append((event, args, kwargs))

    monkeypatch.setattr("app.services.auth.logger", FakeLogger())
    wrong = owner.wrong_codes(1)[0]
    await recover(stranger, wrong)
    assert (await recover(async_client, owner.code)).status_code == 204
    new_code = await AuthService(test_db).reset_admin_password(OWNER_PHONE, OLD_PASSWORD)

    resets = [kwargs for event, _, kwargs in events if event == "admin_password_reset"]
    assert [kwargs["phone"] for kwargs in resets] == [OWNER_PHONE, OWNER_PHONE]
    logged = repr(events)
    for secret in (wrong, owner.code, new_code, NEW_PASSWORD, OLD_PASSWORD, owner.device_token):
        assert secret not in logged


# --- Định dạng ------------------------------------------------------------


async def test_phone_is_normalised(stranger, test_db, owner, get_owner):
    resp = await recover(stranger, owner.code, phone="+84 901 234 567")
    assert resp.status_code == 204
    assert verify_password(NEW_PASSWORD, (await get_owner())["hashed_password"])
    assert await test_db["rate_limits"].distinct("key") == STRANGER_KEYS


async def test_malformed_phone_is_400(stranger, owner):
    assert (await recover(stranger, owner.code, phone="12345")).status_code == 400


@pytest.mark.parametrize("code, password", [
    ("12345", NEW_PASSWORD),
    ("1234567", NEW_PASSWORD),
    ("123456\n", NEW_PASSWORD),
    ("１２３４５６", NEW_PASSWORD),
    (123456, NEW_PASSWORD),
    ("123456", "a" * 11),
    ("123456", "a" * 129),
    ("123456", "matkhau-moi\x00456"),
])
async def test_malformed_body_is_422(stranger, test_db, owner, get_owner, code, password):
    assert (await recover(stranger, code, password=password)).status_code == 422
    assert await test_db["rate_limits"].count_documents({}) == 0
    assert (await get_owner())["recovery_code_attempts"] == 0


async def test_longest_allowed_password_works(stranger, owner):
    password = "a" * 128
    assert (await recover(stranger, owner.code, password=password)).status_code == 204
    assert (await login(stranger, OWNER_PHONE, password)).status_code == 200


@pytest.mark.parametrize("password", ["matkhau\x00123", "a" * 5000])
async def test_login_with_an_unusable_password_is_a_plain_401(stranger, owner, password):
    known = await login(stranger, OWNER_PHONE, password)
    unknown = await login(stranger, UNKNOWN_PHONE, password)
    wrong = await login(stranger, OWNER_PHONE, "sai-mat-khau")
    assert [r.status_code for r in (known, unknown, wrong)] == [401, 401, 401]
    assert known.json() == unknown.json() == wrong.json()


@pytest.mark.parametrize("password", ["a" * 129, "matkhau\x00123"])
async def test_new_account_refuses_an_unusable_password(async_client, test_db, owner, password):
    token = (await login(async_client, OWNER_PHONE, OLD_PASSWORD)).json()["access_token"]
    resp = await async_client.post(
        "/api/v1/auth/users",
        json={"phone": CUSTOMER_PHONE, "password": password},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 422
    assert await test_db["users"].count_documents({"phone": CUSTOMER_PHONE}) == 0


RECOVER_BODY = {"phone": OWNER_PHONE, "recovery_code": "483920", "new_password": NEW_PASSWORD}
LOGIN_URL = "/api/v1/auth/login"


@pytest.mark.parametrize("url, body, where, secrets", [
    (URL, {**RECOVER_BODY, "new_password": "ngan-qua"}, "new_password", ["ngan-qua", "483920"]),
    (URL, {k: v for k, v in RECOVER_BODY.items() if k != "phone"}, "phone", [NEW_PASSWORD, "483920"]),
    (URL, {**RECOVER_BODY, "recovery_code": "48392x"}, "recovery_code", [NEW_PASSWORD, "48392x"]),
    (LOGIN_URL, {"password": OLD_PASSWORD}, "phone", [OLD_PASSWORD]),
    (LOGIN_URL, {"phone": OWNER_PHONE, "password": [OLD_PASSWORD]}, "password", [OLD_PASSWORD]),
])
async def test_422_names_the_field_without_echoing_the_input(stranger, url, body, where, secrets):
    resp = await stranger.post(url, json=body)

    assert resp.status_code == 422
    [error] = resp.json()["detail"]
    assert set(error) == {"type", "loc", "msg"}
    assert error["loc"] == ["body", where]
    assert error["msg"]
    for secret in secrets:
        assert secret not in resp.text


@pytest.mark.parametrize("url, field", [(URL, "new_password"), (LOGIN_URL, "password")])
async def test_surrogate_password_is_422_and_never_logged(stranger, caplog, capfd, url, field):
    """JSON cho phép escape một nửa cặp surrogate; chuỗi đó không mã hoá UTF-8
    được, nên trả nó về trong `input` là handler sập và traceback mang mật khẩu."""
    body = json.dumps({**RECOVER_BODY, field: NEW_PASSWORD + "\ud800"})

    with capture_logs() as events:
        resp = await stranger.post(
            url, content=body, headers={"Content-Type": "application/json"}
        )

    assert resp.status_code == 422
    assert [error["loc"] for error in resp.json()["detail"]] == [["body", field]]
    captured = capfd.readouterr()
    assert events
    for text in (resp.text, repr(events), caplog.text, captured.out, captured.err):
        assert NEW_PASSWORD not in text


# --- `reset_admin_password` (create_admin.py --reset) ---------------------


async def test_reset_admin_password_revokes_everything(
    async_client, test_db, owner, get_owner
):
    await add_device(test_db, owner.id, "may-khac")
    before = await get_owner()

    new_code = await AuthService(test_db).reset_admin_password(OWNER_PHONE, NEW_PASSWORD)

    fresh = await get_owner()
    assert fresh["token_version"] == before.get("token_version", 0) + 1
    # Hash mã cũ bị thay = mã cũ chết.
    assert fresh["recovery_code_hash"] != before["recovery_code_hash"]
    assert verify_password(new_code, fresh["recovery_code_hash"])
    assert verify_password(NEW_PASSWORD, fresh["hashed_password"])
    assert await test_db["known_devices"].count_documents({"user_id": owner.id}) == 0
    assert (await async_client.post("/api/v1/auth/refresh")).status_code == 401


@pytest.mark.parametrize("case", ["customer", "unknown", "inactive"])
async def test_reset_admin_password_refuses_non_admins(test_db, owner, case):
    phone = {"customer": CUSTOMER_PHONE, "unknown": UNKNOWN_PHONE, "inactive": OWNER_PHONE}[case]
    svc = AuthService(test_db)
    await svc.create_user(CUSTOMER_PHONE, OLD_PASSWORD, "Nguyễn Thị Lan")
    if case == "inactive":
        await test_db["users"].update_one({"phone": phone}, {"$set": {"is_active": False}})
    before = await test_db["users"].find().to_list(None)

    with pytest.raises(NotFoundError):
        await svc.reset_admin_password(phone, NEW_PASSWORD)
    assert await test_db["users"].find().to_list(None) == before
