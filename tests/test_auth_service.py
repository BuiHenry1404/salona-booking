import asyncio

import pytest

from app.core.errors import AppError, RateLimitedError
from app.core.security import verify_password
from app.services.auth import AuthService

pytestmark = pytest.mark.asyncio


async def _seed(db, phone="0912345678", password="matkhau123"):
    svc = AuthService(db)
    await svc.create_user(phone=phone, password=password, full_name="Cô Lan")
    return svc


async def test_login_with_correct_password(test_db):
    svc = await _seed(test_db)
    user = await svc.authenticate("0912345678", "matkhau123", ip="1.2.3.4")
    assert user is not None and user.full_name == "Cô Lan"


async def test_login_accepts_any_phone_format(test_db):
    svc = await _seed(test_db)
    assert await svc.authenticate("+84 912 345 678", "matkhau123", ip="1.2.3.4") is not None


async def test_login_with_wrong_password_returns_none(test_db):
    svc = await _seed(test_db)
    assert await svc.authenticate("0912345678", "sai", ip="1.2.3.4") is None


async def test_login_with_unknown_phone_returns_none(test_db):
    svc = await _seed(test_db)
    assert await svc.authenticate("0900000000", "matkhau123", ip="1.2.3.4") is None


async def test_inactive_user_cannot_log_in(test_db):
    svc = await _seed(test_db)
    await test_db["users"].update_one({"phone": "0912345678"}, {"$set": {"is_active": False}})
    assert await svc.authenticate("0912345678", "matkhau123", ip="1.2.3.4") is None


async def test_duplicate_phone_is_rejected(test_db):
    svc = await _seed(test_db)
    with pytest.raises(AppError):
        await svc.create_user(phone="0912345678", password="x", full_name="Người khác")


async def test_reset_customer_password_changes_the_password(test_db):
    svc = await _seed(test_db)
    user = await svc.user_repo.get_by_phone("0912345678")
    new_password = await svc.reset_customer_password(str(user.id), actor_id="test")
    assert await svc.authenticate("0912345678", new_password, ip="1.2.3.4") is not None
    assert await svc.authenticate("0912345678", "matkhau123", ip="1.2.3.4") is None


async def test_login_is_blocked_after_too_many_wrong_passwords(test_db):
    svc = await _seed(test_db)
    for _ in range(10):
        assert await svc.authenticate("0912345678", "sai", ip="1.2.3.4") is None

    with pytest.raises(RateLimitedError):
        await svc.authenticate("0912345678", "sai", ip="1.2.3.4")


async def test_the_correct_password_is_refused_too_once_locked(test_db):
    """Khoá rồi thì mật khẩu đúng cũng không vào được.

    Nếu vẫn cho qua thì giới hạn vô nghĩa: kẻ dò cứ thử mãi, mỗi lần nhận 429,
    và lần đoán trúng vẫn lấy được token.
    """
    svc = await _seed(test_db)
    for _ in range(10):
        await svc.authenticate("0912345678", "sai", ip="1.2.3.4")

    with pytest.raises(RateLimitedError):
        await svc.authenticate("0912345678", "matkhau123", ip="1.2.3.4")


async def test_successful_logins_do_not_consume_the_quota(test_db):
    svc = await _seed(test_db)
    for _ in range(30):
        assert await svc.authenticate("0912345678", "matkhau123", ip="1.2.3.4") is not None

    assert await svc.authenticate("0912345678", "sai", ip="1.2.3.4") is None


async def test_wrong_password_quota_is_shared_across_phone_formats(test_db):
    """IP đổi mỗi lần để chắc chắn thứ chạm ngưỡng là bucket SĐT, không phải bucket IP."""
    svc = await _seed(test_db)
    n = 0
    for phone in ("0912345678", "+84 912 345 678"):
        for _ in range(5):
            await svc.authenticate(phone, "sai", ip=f"1.2.3.{n}")
            n += 1

    with pytest.raises(RateLimitedError):
        await svc.authenticate("84912345678", "sai", ip="1.2.3.200")


async def test_login_is_rate_limited_per_ip_across_different_phones(test_db):
    svc = AuthService(test_db)
    for i in range(10):
        await svc.create_user(phone=f"09123456{i:02d}", password="matkhau123", full_name=None)
        await svc.authenticate(f"09123456{i:02d}", "sai", ip="7.7.7.7")

    await svc.create_user(phone="0999999999", password="matkhau123", full_name=None)
    with pytest.raises(RateLimitedError):
        await svc.authenticate("0999999999", "sai", ip="7.7.7.7")


async def test_an_unknown_phone_still_counts_toward_the_ip_quota(test_db):
    """Không thì kẻ dò chỉ cần đổi SĐT mỗi lần là thoát giới hạn."""
    svc = await _seed(test_db)
    for i in range(10):
        assert await svc.authenticate(f"0988888{i:03d}", "sai", ip="7.7.7.7") is None

    with pytest.raises(RateLimitedError):
        await svc.authenticate("0912345678", "matkhau123", ip="7.7.7.7")


@pytest.fixture
def password_checks(monkeypatch):
    """Ghi lại kết quả mỗi lần `authenticate` chạy bcrypt; vẫn chạy bcrypt thật."""
    results = []

    def counting_verify(plain_password, hashed_password):
        results.append(verify_password(plain_password, hashed_password))
        return results[-1]

    monkeypatch.setattr("app.services.auth.verify_password", counting_verify)
    return results


async def test_parallel_guesses_cannot_exceed_the_limit(test_db, password_checks):
    """Đợt đầu còn dưới trần nên lượt nào cũng phải được so mật khẩu. Không có
    nó thì cả loạt sau có thể cùng thấy hạn mức đầy và cùng bị chặn, và test
    xanh dù chẳng lượt nào chạm tới bcrypt."""
    svc = await _seed(test_db)

    async def burst(start, count):
        return await asyncio.gather(
            *[svc.authenticate("0912345678", "sai", ip=f"1.2.3.{start + n}") for n in range(count)],
            return_exceptions=True,
        )

    assert await burst(0, 8) == [None] * 8
    results = await burst(8, 30)

    assert all(r is None or isinstance(r, RateLimitedError) for r in results)
    assert 8 <= len(password_checks) <= 10
    # Lượt bị chặn trả lại dấu của nó; lượt đã so mật khẩu sai thì giữ cả hai.
    marks = test_db["rate_limits"]
    assert await marks.count_documents({"key": "login:phone:0912345678"}) == len(password_checks)
    assert await marks.count_documents({"key": {"$regex": "^login:ip:"}}) == len(password_checks)


async def test_successful_login_leaves_no_mark(test_db):
    svc = await _seed(test_db)
    assert await svc.authenticate("0912345678", "matkhau123", ip="1.2.3.4") is not None
    assert await test_db["rate_limits"].count_documents({}) == 0


async def test_blocked_phone_does_not_keep_an_ip_mark(test_db, password_checks):
    svc = await _seed(test_db)
    for n in range(10):
        await svc.authenticate("0912345678", "sai", ip=f"1.2.3.{n}")
    password_checks.clear()

    with pytest.raises(RateLimitedError):
        await svc.authenticate("0912345678", "matkhau123", ip="9.9.9.9")

    marks = test_db["rate_limits"]
    assert await marks.count_documents({"key": "login:ip:9.9.9.9"}) == 0
    assert await marks.count_documents({"key": "login:phone:0912345678"}) == 10
    assert password_checks == []


async def test_an_error_while_checking_the_password_keeps_the_marks(test_db, monkeypatch):
    svc = await _seed(test_db)

    def broken_verify(plain_password, hashed_password):
        raise RuntimeError("bcrypt hỏng")

    monkeypatch.setattr("app.services.auth.verify_password", broken_verify)
    with pytest.raises(RuntimeError):
        await svc.authenticate("0912345678", "matkhau123", ip="1.2.3.4")

    assert await test_db["rate_limits"].distinct("key") == [
        "login:ip:1.2.3.4", "login:phone:0912345678",
    ]


@pytest.mark.parametrize("phone", ["0999999999", "abc"])
async def test_unknown_phone_still_runs_one_bcrypt(test_db, password_checks, phone):
    svc = await _seed(test_db)
    assert await svc.authenticate(phone, "matkhau123", ip="1.2.3.4") is None
    assert password_checks == [False]


async def test_inactive_user_runs_one_bcrypt_that_cannot_match(test_db, password_checks):
    svc = await _seed(test_db)
    await test_db["users"].update_one({"phone": "0912345678"}, {"$set": {"is_active": False}})
    assert await svc.authenticate("0912345678", "matkhau123", ip="1.2.3.4") is None
    assert password_checks == [False]
