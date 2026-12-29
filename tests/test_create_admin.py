"""`scripts/create_admin.py` — tạo / đặt lại mật khẩu / cấp mã cho admin qua SSH.

Không bao giờ chạy `main()` nhắm vào DB dev thật: mọi test của `main` phải
monkeypatch `settings.mongo_db_name` (và `mongo_uri`) sang DB test trước.
"""
import io

import pytest
from pymongo import MongoClient
from pymongo.errors import AutoReconnect

from app.core.config import settings
from app.core.errors import AppError, NotFoundError, PhoneTakenError
from app.core.phone import InvalidPhoneError
from app.core.security import verify_password
from app.repositories.known_device import KnownDeviceRepository
from app.repositories.refresh_token import RefreshTokenRepository
from app.repositories.user import UserRepository
from app.services.auth import AuthService
from scripts import create_admin, seed_dev_users
from tests.conftest import TEST_DB_NAME, TEST_MONGO_URI

ADMIN_PHONE = "0901234567"
OTHER_PHONE = "0907654321"
CUSTOMER_PHONE = "0912345678"
PASSWORD = "matkhau-admin-123"
TOO_SHORT_PASSWORD = "a" * 11


async def _seed_customer(db, phone=CUSTOMER_PHONE):
    await AuthService(db).create_user(phone, "khach-matkhau-1", "Khách hàng")


# --- create_admin / reset_admin / new_code (service-level) ---


async def test_create_admin_logs_in_and_code_matches_hash(test_db):
    code = await create_admin.create_admin(test_db, ADMIN_PHONE, "Chủ tiệm", PASSWORD)

    assert len(code) == 6 and code.isdigit()
    svc = AuthService(test_db)
    user = await svc.authenticate(ADMIN_PHONE, PASSWORD, ip="127.0.0.1")
    assert user is not None and user.role == "admin"
    assert verify_password(code, user.recovery_code_hash)


async def test_create_admin_rejects_short_password(test_db):
    with pytest.raises(AppError):
        await create_admin.create_admin(test_db, ADMIN_PHONE, "Chủ tiệm", TOO_SHORT_PASSWORD)


async def test_create_admin_rejects_duplicate_phone(test_db):
    await create_admin.create_admin(test_db, ADMIN_PHONE, "Chủ tiệm", PASSWORD)
    with pytest.raises(PhoneTakenError):
        await create_admin.create_admin(test_db, ADMIN_PHONE, "Chủ tiệm 2", PASSWORD)


async def test_create_admin_rejects_invalid_phone(test_db):
    with pytest.raises(InvalidPhoneError):
        await create_admin.create_admin(test_db, "123", "Chủ tiệm", PASSWORD)


async def test_reset_admin_rejects_short_password(test_db):
    await create_admin.create_admin(test_db, ADMIN_PHONE, "Chủ tiệm", PASSWORD)
    with pytest.raises(AppError):
        await create_admin.reset_admin(test_db, ADMIN_PHONE, TOO_SHORT_PASSWORD)


async def test_reset_admin_rejects_customer_phone(test_db):
    await _seed_customer(test_db)
    with pytest.raises(NotFoundError):
        await create_admin.reset_admin(test_db, CUSTOMER_PHONE, PASSWORD)


async def test_new_code_rejects_customer_phone(test_db):
    await _seed_customer(test_db)
    with pytest.raises(NotFoundError):
        await create_admin.new_code(test_db, CUSTOMER_PHONE)


async def test_new_code_unlocks_without_touching_password_version_or_devices(test_db):
    await create_admin.create_admin(test_db, ADMIN_PHONE, "Chủ tiệm", PASSWORD)
    svc = AuthService(test_db)
    user = await svc.user_repo.get_by_phone(ADMIN_PHONE)

    device_repo = KnownDeviceRepository(test_db)
    device = await device_repo.create_device(str(user.id), "somehash", user.created_at)
    await test_db["known_devices"].update_one(
        {"_id": device.id}, {"$set": {"attempts": 4}}
    )
    await test_db["users"].update_one(
        {"_id": user.id}, {"$set": {"recovery_code_attempts": 3}}
    )

    before = await svc.user_repo.get_by_id(str(user.id))
    devices_before = await test_db["known_devices"].count_documents({"user_id": str(user.id)})
    device_before = await test_db["known_devices"].find_one({"_id": device.id})

    new = await create_admin.new_code(test_db, ADMIN_PHONE)

    after = await svc.user_repo.get_by_id(str(user.id))
    devices_after = await test_db["known_devices"].count_documents({"user_id": str(user.id)})
    device_after = await test_db["known_devices"].find_one({"_id": device.id})

    assert after.hashed_password == before.hashed_password
    assert after.token_version == before.token_version
    assert devices_after == devices_before
    assert device_after == device_before
    assert device_after["attempts"] == 4
    assert after.recovery_code_attempts == 0
    assert verify_password(new, after.recovery_code_hash)
    assert not verify_password(new, before.recovery_code_hash or "")


# --- main() ---


@pytest.fixture
def on_test_db(monkeypatch):
    monkeypatch.setattr(settings, "mongo_uri", TEST_MONGO_URI)
    monkeypatch.setattr(settings, "mongo_db_name", TEST_DB_NAME)


def test_main_creates_admin_and_prints_recovery_code(on_test_db, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO(PASSWORD + "\n"))

    rc = create_admin.main(
        ["--phone", ADMIN_PHONE, "--name", "Chủ tiệm", "--password-stdin"]
    )

    out = capsys.readouterr().out
    assert rc == 0
    assert out.strip().startswith("Mã khôi phục: ")
    assert out.strip().endswith("Ghi lại và cất kỹ.")
    code = out.strip().split("Mã khôi phục: ")[1].split(".")[0]
    assert len(code) == 6 and code.isdigit()


def test_main_prints_vietnamese_business_error_and_returns_1(on_test_db, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO(PASSWORD + "\n"))
    create_admin.main(["--phone", ADMIN_PHONE, "--name", "Chủ tiệm", "--password-stdin"])
    capsys.readouterr()

    monkeypatch.setattr("sys.stdin", io.StringIO(PASSWORD + "\n"))
    rc = create_admin.main(
        ["--phone", ADMIN_PHONE, "--name", "Chủ tiệm 2", "--password-stdin"]
    )

    captured = capsys.readouterr()
    assert rc == 1
    assert captured.err.strip() == PhoneTakenError().message
    assert captured.out == ""


@pytest.mark.parametrize("mode", [["--name", "Chủ tiệm"], ["--reset"]])
@pytest.mark.parametrize("password, message", [
    ("a" * 129, "Dạ mật khẩu dài tối đa 128 ký tự thôi ạ"),
    ("a" * 5000, "Dạ mật khẩu dài tối đa 128 ký tự thôi ạ"),
    ("matkhau\x00admin-123", "Dạ mật khẩu có ký tự không dùng được, anh chị chọn mật khẩu khác giúp em ạ"),
])
def test_main_refuses_an_unusable_password(
    on_test_db, monkeypatch, capsys, mode, password, message
):
    monkeypatch.setattr("sys.stdin", io.StringIO(password + "\n"))

    rc = create_admin.main(["--phone", ADMIN_PHONE, "--password-stdin", *mode])

    captured = capsys.readouterr()
    assert rc == 1
    assert captured.err.strip() == message
    assert captured.out == ""


NEW_PASSWORD = "matkhau-moi-4567"


@pytest.fixture
def run(on_test_db, monkeypatch):
    def _run(*args, password=NEW_PASSWORD):
        monkeypatch.setattr("sys.stdin", io.StringIO(password + "\n"))
        return create_admin.main([*args, "--password-stdin"])
    return _run


@pytest.fixture
def seeded_admin(run, capsys):
    assert run("--phone", ADMIN_PHONE, "--name", "Chủ tiệm", password=PASSWORD) == 0
    capsys.readouterr()


@pytest.mark.parametrize("command", ["--reset", "--new-code"])
@pytest.mark.parametrize("phone, rc, err", [
    ("090 123 4567", 0, ""),
    ("+84 901 234 567", 0, ""),
    ("123", 1, "Không tìm thấy tài khoản với số này"),
])
def test_reset_and_new_code_accept_every_phone_format(
    run, seeded_admin, capsys, command, phone, rc, err
):
    assert run("--phone", phone, command) == rc
    captured = capsys.readouterr()
    assert captured.err.strip() == err
    assert captured.out.startswith("Mã khôi phục: ") is (rc == 0)


def test_reset_that_fails_midway_tells_the_operator_to_run_it_again(
    run, seeded_admin, monkeypatch, capsys
):
    async def mongo_down(self, user_id):
        raise AutoReconnect(f"mất kết nối khi ghi {NEW_PASSWORD}")

    with monkeypatch.context() as broken:
        broken.setattr(RefreshTokenRepository, "delete_for_user", mongo_down)
        rc = run("--phone", ADMIN_PHONE, "--reset")

    captured = capsys.readouterr()
    assert rc == 1
    assert captured.out == ""
    assert captured.err == (
        "Dạ đặt lại mật khẩu bị lỗi giữa chừng (AutoReconnect). Mật khẩu có thể đã "
        "đổi rồi, anh chị chạy lại đúng lệnh vừa rồi giúp em ạ.\n"
    )
    with MongoClient(TEST_MONGO_URI) as client:
        admin = client[TEST_DB_NAME]["users"].find_one({"phone": ADMIN_PHONE})
    assert verify_password(NEW_PASSWORD, admin["hashed_password"])

    assert run("--phone", ADMIN_PHONE, "--reset") == 0
    assert capsys.readouterr().out.startswith("Mã khôi phục: ")


def test_unexpected_error_outside_reset_is_not_swallowed(run, seeded_admin, monkeypatch):
    async def mongo_down(self, user_id, code_hash):
        raise AutoReconnect("mất kết nối")

    monkeypatch.setattr(UserRepository, "set_recovery_code", mongo_down)
    with pytest.raises(AutoReconnect):
        run("--phone", ADMIN_PHONE, "--new-code")


def test_create_that_fails_issuing_first_code_tells_operator_to_use_new_code(
    run, monkeypatch, capsys
):
    async def mongo_down(self, user_id, code_hash):
        raise AutoReconnect("mất kết nối")

    monkeypatch.setattr(UserRepository, "set_recovery_code", mongo_down)
    rc = run("--phone", ADMIN_PHONE, "--name", "Chủ tiệm", password=PASSWORD)

    captured = capsys.readouterr()
    assert rc == 1
    assert captured.out == ""
    assert captured.err == (
        "Dạ tài khoản đã tạo xong nhưng cấp mã khôi phục bị lỗi (AutoReconnect). Anh "
        "chị chạy lại đúng lệnh vừa rồi, thêm --new-code, giúp em ạ.\n"
    )
    with MongoClient(TEST_MONGO_URI) as client:
        admin = client[TEST_DB_NAME]["users"].find_one({"phone": ADMIN_PHONE})
    assert admin is not None
    assert verify_password(PASSWORD, admin["hashed_password"])


def test_create_that_fails_before_user_exists_does_not_claim_account_created(
    run, monkeypatch, capsys
):
    async def mongo_down(self, **kwargs):
        raise AutoReconnect("mất kết nối")

    monkeypatch.setattr(UserRepository, "create_user", mongo_down)
    with pytest.raises(AutoReconnect):
        run("--phone", ADMIN_PHONE, "--name", "Chủ tiệm", password=PASSWORD)

    assert capsys.readouterr().err == ""
    with MongoClient(TEST_MONGO_URI) as client:
        admin = client[TEST_DB_NAME]["users"].find_one({"phone": ADMIN_PHONE})
    assert admin is None


def test_password_stdin_strips_trailing_crlf_only(on_test_db, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO(f"{PASSWORD} \r\n"))

    rc = create_admin.main(
        ["--phone", ADMIN_PHONE, "--name", "Chủ tiệm", "--password-stdin"]
    )

    assert rc == 0
    with MongoClient(TEST_MONGO_URI) as client:
        admin = client[TEST_DB_NAME]["users"].find_one({"phone": ADMIN_PHONE})
    assert verify_password(f"{PASSWORD} ", admin["hashed_password"])
    capsys.readouterr()


def test_main_rejects_reset_and_new_code_together(on_test_db):
    with pytest.raises(SystemExit):
        create_admin.main(["--phone", ADMIN_PHONE, "--reset", "--new-code"])


# --- scripts/seed_dev_users.py refuses prod ---


async def test_seed_dev_users_refuses_prod(monkeypatch):
    called = False

    async def fake_connect(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("should never connect to Mongo in prod")

    monkeypatch.setattr(seed_dev_users, "create_mongodb_connection", fake_connect)
    monkeypatch.setattr(settings, "env", "prod")

    with pytest.raises(SystemExit) as exc_info:
        await seed_dev_users.main()

    assert exc_info.value.code == 1
    assert called is False
