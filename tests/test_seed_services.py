"""`scripts/seed_services.py` phải cảnh báo ra `stderr` khi không làm mới được
bản nhớ Redis sau khi nạp xong, nhưng vẫn chạy xong bình thường (không
`sys.exit`) — giá đã nạp vào MongoDB rồi, chỉ cache là chưa chắc mới."""
import pytest

from app.core.config import settings
from scripts import seed_services

pytestmark = pytest.mark.asyncio

TEST_MONGO_URI = "mongodb://localhost:27017/?directConnection=true"


@pytest.fixture(autouse=True)
def _seed_against_test_db(monkeypatch, test_db):
    monkeypatch.setattr(settings, "mongo_uri", TEST_MONGO_URI)
    monkeypatch.setattr(settings, "mongo_db_name", test_db.name)


async def test_warns_on_stderr_when_cache_refresh_fails(fake_redis, capsys):
    fake_redis.fail = True

    await seed_services.main()

    captured = capsys.readouterr()
    assert "Đã nạp" in captured.out
    assert "CẢNH BÁO" in captured.err
    assert "Redis" in captured.err


async def test_no_warning_when_cache_refresh_succeeds(fake_redis, capsys):
    await seed_services.main()

    captured = capsys.readouterr()
    assert "Đã nạp" in captured.out
    assert captured.err == ""
