"""`ping_redis()` lỗi lúc lifespan phải tạm ngưng gọi Redis 30 giây (KHÔNG tắt
hẳn cho cả tiến trình), và client phải có timeout socket ngắn (một lượt chat
có trần 60s — Redis treo không được kéo cả lượt theo).

Một lượt đặt lịch gọi Redis hơn 20 lần, Redis treo tốn tới 1s mỗi lệnh — vài
lỗi liên tiếp phải tạm ngưng gọi Redis (`_readable_client`) thay vì chờ hết
giờ ở từng lệnh, và không bao giờ được để một bản ghi cũ đè lên bản mới khi
các lệnh Redis chạy chồng nhau.

Một lệnh SET bị cancel/timeout vẫn có thể "tới nơi" Redis TRỄ, sau khi một
lệnh mới hơn đã ghi và được xác nhận — token theo tiến trình (`_confirmed`)
là thứ duy nhất quyết định một GET có đáng tin hay không, không phải nội dung
đọc được. Đường ghi (`cache_refresh`) đọc lại Mongo NGAY LÚC ghi Redis thay
vì dùng giá trị người gọi tự tính, để hai lệnh ghi Mongo không theo đúng thứ
tự không làm sống lại giá cũ."""
import asyncio

import pytest

from app.core.config import settings
from app.infrastructure import redis as redis_module
from tests.fake_redis import FakeAsyncRedis, put, stored_payload

pytestmark = pytest.mark.asyncio


class _FakeClock:
    """Đồng hồ giả cho `redis_module._now` — test tự đẩy thời gian, không phụ
    thuộc đồng hồ thật hay đồng hồ của asyncio."""

    def __init__(self, start: float = 0.0):
        self.t = start

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class _GatedSetRedis(FakeAsyncRedis):
    """Chặn ĐÚNG lệnh `set` đầu tiên tới khi `release_first_set()` được gọi —
    mô phỏng lệnh `set` của một lần đọc/ghi đang treo trong khi một lệnh khác
    chạy xong trước nó."""

    def __init__(self):
        super().__init__()
        self.first_set_started = asyncio.Event()
        self._gate = asyncio.Event()
        self._armed = True

    async def set(self, key, value, ex=None):
        if self._armed:
            self._armed = False
            self.first_set_started.set()
            await self._gate.wait()
        return await super().set(key, value, ex=ex)

    def release_first_set(self) -> None:
        self._gate.set()


class _HangingRedis(FakeAsyncRedis):
    """`get`/`set`/`delete` treo VÔ THỜI HẠN sau khi báo đã bắt đầu — chỉ
    thoát được bằng cách cancel task đang gọi, để test cancel đúng chỗ đang
    `await` lệnh Redis (không phải trước hay sau nó)."""

    def __init__(self):
        super().__init__()
        self.started = asyncio.Event()

    async def set(self, key, value, ex=None):
        self.started.set()
        await asyncio.Event().wait()

    async def delete(self, key):
        self.started.set()
        await asyncio.Event().wait()


class _ZombieWriteRedis(FakeAsyncRedis):
    """`set()` ghi nhận gói tin vào `_pending` rồi ném `outcome` ra NGAY (mô
    phỏng client bỏ cuộc — cancel hoặc timeout) — KHÔNG đụng vào `self.store`.
    `apply_pending(key)` mô phỏng gói tin đó "tới nơi" Redis thật TRỄ, sau khi
    client đã coi lệnh là thất bại từ lâu."""

    def __init__(self, outcome):
        super().__init__()
        self._outcome = outcome
        self._pending: dict[str, str] = {}

    async def set(self, key, value, ex=None):
        self._pending[key] = value
        raise self._outcome()

    def apply_pending(self, key: str) -> None:
        self.store[key] = self._pending.pop(key)


class _RecordingLogger:
    """Double thay `redis_module.logger` — ghi lại mọi lời gọi `warning` để
    test có thể soi chính xác những gì bị log, không phụ thuộc cách structlog
    tự chọn ghi ra stdout (vốn giữ tham chiếu `sys.stdout` cũ, khiến `capsys`
    không bắt được)."""

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.info_calls: list[tuple[str, dict]] = []

    def warning(self, event, **kwargs):
        self.calls.append((event, kwargs))

    def info(self, event, **kwargs):
        self.info_calls.append((event, kwargs))


@pytest.fixture(autouse=True)
def _reset_redis_module():
    redis_module.reset_redis_for_tests()
    yield
    redis_module.reset_redis_for_tests()


async def test_get_redis_client_has_short_socket_timeouts(monkeypatch):
    monkeypatch.setattr(settings, "redis_url", "redis://localhost:6399/0")

    client = redis_module.get_redis()

    assert client is not None
    kwargs = client.connection_pool.connection_kwargs
    assert kwargs.get("socket_connect_timeout") == redis_module._SOCKET_CONNECT_TIMEOUT
    assert kwargs.get("socket_timeout") == redis_module._SOCKET_TIMEOUT


async def test_failed_ping_pauses_redis_for_30_seconds(monkeypatch):
    clock = _FakeClock()
    monkeypatch.setattr(redis_module, "_now", clock)
    # Cổng 1 không ai lắng nghe — connection refused gần như ngay lập tức,
    # không cần chờ hết timeout để test nhanh.
    monkeypatch.setattr(settings, "redis_url", "redis://localhost:1/0")

    ok = await redis_module.ping_redis()

    assert ok is False
    assert redis_module._readable_client() is None

    clock.advance(31)
    # Hết giờ nghỉ: Redis được dùng lại (không tắt vĩnh viễn tới khi restart).
    assert redis_module._readable_client() is not None


async def test_successful_ping_keeps_redis_enabled(monkeypatch):
    class FakeClient:
        async def ping(self):
            return True

    monkeypatch.setattr(redis_module, "get_redis", lambda: FakeClient())

    ok = await redis_module.ping_redis()

    assert ok is True
    assert redis_module._readable_client() is not None


async def test_unset_redis_url_returns_none_without_building_a_client(monkeypatch):
    monkeypatch.setattr(settings, "redis_url", None)

    assert redis_module.get_redis() is None


async def test_cache_refresh_returns_false_when_redis_off(monkeypatch):
    monkeypatch.setattr(redis_module, "get_redis", lambda: None)

    async def loader():
        return "v"

    ok = await redis_module.cache_refresh("k", 60, loader, encode=lambda v: v)

    assert ok is False


async def test_repeated_failures_pause_redis_for_30_seconds(fake_redis, monkeypatch):
    """Khoá có token xác nhận thật (seed qua `put`, dùng `cache_refresh` bên
    dưới) để `cache_get_or_load` thật sự thử `get()` mỗi lần: lỗi `get` KHÔNG
    kéo theo `set()` nữa, nên khoá vẫn xác nhận suốt và đường đọc thật dùng
    được để đo đúng số lần gọi Redis như brief gốc — 5 lần gọi, Redis bị gọi
    đúng 3 lần rồi nghỉ."""
    clock = _FakeClock()
    monkeypatch.setattr(redis_module, "_now", clock)
    await put("k", "seed", 60, encode=lambda v: v)
    fake_redis.fail = True

    loader_calls = {"n": 0}

    async def loader():
        loader_calls["n"] += 1
        return "mongo-value"

    for _ in range(5):
        value = await redis_module.cache_get_or_load(
            "k", 60, loader, encode=lambda v: v, decode=lambda v: v
        )
        assert value == "mongo-value"
        clock.advance(1)

    assert loader_calls["n"] == 5
    assert len(fake_redis.get_calls) == 3


async def test_burst_of_timeouts_does_not_pause(fake_redis, monkeypatch):
    clock = _FakeClock()
    monkeypatch.setattr(redis_module, "_now", clock)
    await put("k", "seed", 60, encode=lambda v: v)
    fake_redis.fail = True

    async def loader():
        return "mongo-value"

    for _ in range(50):
        await redis_module.cache_get_or_load(
            "k", 60, loader, encode=lambda v: v, decode=lambda v: v
        )

    fake_redis.fail = False
    before = len(fake_redis.get_calls)
    await redis_module.cache_get_or_load("k", 60, loader, encode=lambda v: v, decode=lambda v: v)

    assert len(fake_redis.get_calls) == before + 1


async def test_scattered_failures_do_not_pause_redis(fake_redis, monkeypatch):
    clock = _FakeClock()
    monkeypatch.setattr(redis_module, "_now", clock)
    await put("k", "seed", 60, encode=lambda v: v)

    async def loader():
        return "mongo-value"

    for fail in (True, True, False, True, True):
        fake_redis.fail = fail
        await redis_module.cache_get_or_load(
            "k", 60, loader, encode=lambda v: v, decode=lambda v: v
        )
        clock.advance(1)

    fake_redis.fail = False
    before = len(fake_redis.get_calls)
    await redis_module.cache_get_or_load("k", 60, loader, encode=lambda v: v, decode=lambda v: v)

    assert len(fake_redis.get_calls) == before + 1


async def test_redis_is_used_again_after_cooldown(fake_redis, monkeypatch):
    clock = _FakeClock()
    monkeypatch.setattr(redis_module, "_now", clock)
    await put("k", "seed", 60, encode=lambda v: v)
    fake_redis.fail = True

    async def loader():
        return "mongo-value"

    for _ in range(3):
        await redis_module.cache_get_or_load(
            "k", 60, loader, encode=lambda v: v, decode=lambda v: v
        )
        clock.advance(1)

    assert len(fake_redis.get_calls) == 3  # đã bắt đầu nghỉ

    clock.advance(31)
    fake_redis.fail = False
    await redis_module.cache_get_or_load("k", 60, loader, encode=lambda v: v, decode=lambda v: v)

    assert len(fake_redis.get_calls) == 4


async def test_write_during_cooldown_marks_key_dirty(fake_redis, monkeypatch):
    """Khoá có token xác nhận THẬT (qua một `cache_refresh` thành công), mở
    nghỉ NGAY bằng `_start_cooldown()` trực tiếp (không cần lặp lỗi) để CHỈ
    luật "bỏ xác nhận khi ghi lúc đang nghỉ" mới khiến test này qua: gỡ luật
    đó thì token cũ của "old-value" vẫn còn xác nhận, và lần đọc cuối sẽ trả
    thẳng nó thay vì gọi loader."""
    clock = _FakeClock()
    monkeypatch.setattr(redis_module, "_now", clock)

    ok_seed = await put("k", "old-value", 60, encode=lambda v: v)
    assert ok_seed is True
    redis_module._start_cooldown()

    async def loader():
        return "mongo-value"

    async def write_loader():
        return "written-during-cooldown"

    set_calls_before = len(fake_redis.set_calls)
    write_ok = await redis_module.cache_refresh("k", 60, write_loader, encode=lambda v: v)

    assert write_ok is False
    assert len(fake_redis.set_calls) == set_calls_before  # không gọi Redis lúc đang nghỉ

    clock.advance(31)
    value = await redis_module.cache_get_or_load(
        "k", 60, loader, encode=lambda v: v, decode=lambda v: v
    )

    assert value == "mongo-value"  # không phải "old-value" dù Redis còn giữ token cũ hợp lệ


async def test_failed_write_through_never_serves_old_value(fake_redis, monkeypatch):
    clock = _FakeClock()
    monkeypatch.setattr(redis_module, "_now", clock)

    await put("k", "old-value", 60, encode=lambda v: v)

    async def write_loader():
        return "new-value"

    fake_redis.fail = True
    for _ in range(3):
        await redis_module.cache_refresh("k", 60, write_loader, encode=lambda v: v)
        clock.advance(1)

    clock.advance(31)
    fake_redis.fail = False

    async def loader():
        return "new-value"

    value = await redis_module.cache_get_or_load(
        "k", 60, loader, encode=lambda v: v, decode=lambda v: v
    )

    assert value == "new-value"
    assert stored_payload(fake_redis.store["k"]) == "new-value"

    loader_calls = {"n": 0}

    async def loader2():
        loader_calls["n"] += 1
        return "should-not-be-used"

    value2 = await redis_module.cache_get_or_load(
        "k", 60, loader2, encode=lambda v: v, decode=lambda v: v
    )

    assert value2 == "new-value"
    assert loader_calls["n"] == 0  # đọc thẳng từ Redis, không cần loader nữa


async def test_bad_content_is_overwritten_without_cooldown(fake_redis):
    # Lỗi decode THẬT chỉ xảy ra khi token khớp `_confirmed` — ghi một giá trị
    # hợp lệ trước để có token, rồi làm hỏng riêng phần payload, giữ token.
    await put("k", "placeholder", 60, encode=str)
    token, _ = redis_module._untag(fake_redis.store["k"])
    fake_redis.store["k"] = redis_module._tag(token, "{hỏng")

    def encode(value):
        return str(value)

    def decode(raw):
        if raw == "mongo":
            return "mongo"
        raise ValueError("bad content")

    async def loader():
        return "mongo"

    value = await redis_module.cache_get_or_load("k", 60, loader, encode=encode, decode=decode)

    assert value == "mongo"
    assert stored_payload(fake_redis.store["k"]) == "mongo"

    loader_calls = {"n": 0}

    async def loader2():
        loader_calls["n"] += 1
        return "should-not-be-used"

    value2 = await redis_module.cache_get_or_load("k", 60, loader2, encode=encode, decode=decode)

    assert value2 == "mongo"
    assert loader_calls["n"] == 0  # dữ liệu hỏng không tính là Redis hỏng — không nghỉ


async def test_inflight_read_never_overwrites_a_newer_value(fake_redis):
    loader_started = asyncio.Event()
    release_loader = asyncio.Event()

    async def slow_loader():
        loader_started.set()
        await release_loader.wait()
        return "old-value"

    read_task = asyncio.create_task(
        redis_module.cache_get_or_load("k", 60, slow_loader, encode=lambda v: v, decode=lambda v: v)
    )
    await loader_started.wait()

    async def other_write():
        return "new-value"

    ok = await redis_module.cache_refresh("k", 60, other_write, encode=lambda v: v)
    assert ok is True

    release_loader.set()
    value = await read_task

    assert value == "old-value"  # giá trị trả về cho NGƯỜI GỌI lần đọc này
    assert stored_payload(fake_redis.store["k"]) == "new-value"  # Redis vẫn giữ giá mới hơn


async def test_read_set_landing_after_a_write_marks_key_dirty(monkeypatch):
    client = _GatedSetRedis()
    monkeypatch.setattr(redis_module, "get_redis", lambda: client)

    loader_calls = {"n": 0}

    async def loader():
        loader_calls["n"] += 1
        return "old-value"

    read_task = asyncio.create_task(
        redis_module.cache_get_or_load("k", 60, loader, encode=lambda v: v, decode=lambda v: v)
    )
    await client.first_set_started.wait()

    async def other_write():
        return "new-value"

    ok = await redis_module.cache_refresh("k", 60, other_write, encode=lambda v: v)
    assert ok is True
    assert stored_payload(client.store["k"]) == "new-value"

    client.release_first_set()
    value = await read_task

    assert value == "old-value"
    assert loader_calls["n"] == 1

    # Khoá đã hết được xác nhận — lần đọc kế bỏ qua Redis, lấy Mongo rồi ghi
    # đè đúng.
    async def loader2():
        loader_calls["n"] += 1
        return "fresh-value"

    value2 = await redis_module.cache_get_or_load(
        "k", 60, loader2, encode=lambda v: v, decode=lambda v: v
    )

    assert value2 == "fresh-value"
    assert stored_payload(client.store["k"]) == "fresh-value"
    assert loader_calls["n"] == 2

    # Lặp lại với hai `cache_refresh` chồng nhau trong lúc lệnh set của lần
    # đọc còn treo.
    client2 = _GatedSetRedis()
    monkeypatch.setattr(redis_module, "get_redis", lambda: client2)

    async def loader3():
        loader_calls["n"] += 1
        return "old-value-3"

    read_task2 = asyncio.create_task(
        redis_module.cache_get_or_load("k3", 60, loader3, encode=lambda v: v, decode=lambda v: v)
    )
    await client2.first_set_started.wait()

    async def mid_writer():
        return "mid-value"

    async def new_writer():
        return "new-value-3"

    ok_mid = await redis_module.cache_refresh("k3", 60, mid_writer, encode=lambda v: v)
    ok_new = await redis_module.cache_refresh("k3", 60, new_writer, encode=lambda v: v)
    assert ok_mid is True
    assert ok_new is True

    client2.release_first_set()
    value3 = await read_task2
    assert value3 == "old-value-3"

    async def loader4():
        loader_calls["n"] += 1
        return "fresh-value-3"

    value4 = await redis_module.cache_get_or_load(
        "k3", 60, loader4, encode=lambda v: v, decode=lambda v: v
    )

    assert value4 == "fresh-value-3"
    assert stored_payload(client2.store["k3"]) == "fresh-value-3"


async def test_decode_error_log_never_leaks_cached_content(monkeypatch):
    # Một lỗi decode thật (vd. pydantic validate) thường kèm luôn GIÁ TRỊ ĐẦU
    # VÀO trong message — mà giá trị cache ở đây có thể là trí nhớ khách. Log
    # không bao giờ được mang chuỗi này, dù dưới dạng `error=`.
    secret = "Nguyen Thi Lan 0909999999 di ung mui huong lavender"

    client = FakeAsyncRedis()
    monkeypatch.setattr(redis_module, "get_redis", lambda: client)

    # Để lỗi decode THẬT xảy ra (không chỉ "cache miss" vì token lệch), ghi
    # một giá trị hợp lệ trước để có token, rồi thay payload bằng chuỗi bí mật.
    await put("k", "placeholder", 60, encode=lambda v: v)
    token, _ = redis_module._untag(client.store["k"])
    client.store["k"] = redis_module._tag(token, secret)

    recorder = _RecordingLogger()
    monkeypatch.setattr(redis_module, "logger", recorder)

    def decode(raw):
        # Mô phỏng lỗi pydantic — chuỗi lỗi chứa luôn input value.
        raise ValueError(f"invalid literal for Memory(): {raw!r}")

    async def loader():
        return "mongo-value"

    value = await redis_module.cache_get_or_load(
        "k", 60, loader, encode=lambda v: v, decode=decode
    )

    assert value == "mongo-value"
    assert recorder.calls  # có log cảnh báo decode lỗi
    for event, kwargs in recorder.calls:
        assert secret not in event
        assert secret not in repr(kwargs)


async def test_restart_after_outage_does_not_revive_old_value(fake_redis):
    # Dữ liệu từ TIẾN TRÌNH TRƯỚC — không có token của tiến trình hiện tại.
    fake_redis.store["shop:hours:db"] = "old-hours"

    redis_module.reset_redis_for_tests()  # mô phỏng khởi động lại tiến trình

    async def loader():
        return "new-hours"

    value = await redis_module.cache_get_or_load(
        "shop:hours:db", 60, loader, encode=lambda v: v, decode=lambda v: v
    )

    assert value == "new-hours"
    assert stored_payload(fake_redis.store["shop:hours:db"]) == "new-hours"


async def test_distrust_unconfirms_a_key(fake_redis):
    await put("k", "confirmed-value", 60, encode=lambda v: v)

    redis_module.distrust("k")

    loader_calls = {"n": 0}

    async def loader():
        loader_calls["n"] += 1
        return "fresh-value"

    value = await redis_module.cache_get_or_load(
        "k", 60, loader, encode=lambda v: v, decode=lambda v: v
    )

    assert value == "fresh-value"
    assert loader_calls["n"] == 1


async def test_single_transient_write_failure_while_healthy_is_recovered(fake_redis):
    """Redis khoẻ mạnh (chưa nghỉ), MỘT lần ghi lỗi thoáng qua — không đủ 3
    lỗi liên tiếp nên không vào cooldown, nhưng khoá vẫn phải hết được xác
    nhận để lần đọc kế lấy đúng giá trị mới, không phải bản cũ còn nằm trong
    Redis."""
    await put("k", "old-value", 60, encode=lambda v: v)

    async def write_loader():
        return "new-value"

    fake_redis.fail = True
    ok = await redis_module.cache_refresh("k", 60, write_loader, encode=lambda v: v)
    fake_redis.fail = False

    assert ok is False
    assert redis_module._readable_client() is not None  # vẫn khoẻ, chưa nghỉ

    async def loader():
        return "new-value"

    value = await redis_module.cache_get_or_load(
        "k", 60, loader, encode=lambda v: v, decode=lambda v: v
    )

    assert value == "new-value"
    assert stored_payload(fake_redis.store["k"]) == "new-value"


async def test_cancelled_cache_refresh_write_leaves_key_dirty(monkeypatch):
    """Khoá sạch, Redis đang giữ giá trị CŨ. `cache_refresh` ghi giá trị MỚI
    bị cancel giữa chừng (đúng lúc đang `await client.set(...)`) — lệnh không
    bao giờ hoàn tất, nhưng khoá phải hết được xác nhận ngay LẬP TỨC (bỏ xác
    nhận cùng lúc tăng số, TRƯỚC await đầu tiên) để không ai tin bản cũ còn
    trong Redis tới hết TTL của nó."""
    client = _HangingRedis()
    client.store["k"] = "old-value"
    monkeypatch.setattr(redis_module, "get_redis", lambda: client)

    async def write_loader():
        return "new-value"

    task = asyncio.create_task(
        redis_module.cache_refresh("k", 60, write_loader, encode=lambda v: v)
    )
    await client.started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert client.store["k"] == "old-value"  # lệnh set không bao giờ hoàn tất

    # Redis "sống lại" bình thường (client khác, không còn treo) — chỉ việc
    # khoá hết được xác nhận mới quyết định có tin bản cũ hay không.
    healthy_client = FakeAsyncRedis()
    healthy_client.store["k"] = "old-value"
    monkeypatch.setattr(redis_module, "get_redis", lambda: healthy_client)

    async def loader():
        return "mongo-new-value"

    value = await redis_module.cache_get_or_load(
        "k", 60, loader, encode=lambda v: v, decode=lambda v: v
    )

    assert value == "mongo-new-value"
    assert stored_payload(healthy_client.store["k"]) == "mongo-new-value"


async def test_reader_set_cancelled_while_a_write_lands_marks_dirty(monkeypatch):
    """Lệnh `set` của MỘT LẦN ĐỌC (write-through trong `cache_get_or_load`) bị
    cancel giữa chừng trong khi một `cache_refresh` khác chạy xong — lần đọc kế
    phải ra giá trị MỚI của `cache_refresh`, không bị hồi sinh bởi lệnh đã bị
    cancel."""
    client = _HangingRedis()
    monkeypatch.setattr(redis_module, "get_redis", lambda: client)

    async def loader():
        return "old-value"

    read_task = asyncio.create_task(
        redis_module.cache_get_or_load("k", 60, loader, encode=lambda v: v, decode=lambda v: v)
    )
    await client.started.wait()

    # Một cache_refresh khác chạy xong trong lúc lệnh set của lần đọc còn treo
    # — dùng client KHÁC (không treo) để nó thực sự hoàn tất.
    writer_client = FakeAsyncRedis()
    writer_client.store.update(client.store)
    monkeypatch.setattr(redis_module, "get_redis", lambda: writer_client)

    async def write_loader():
        return "new-value"

    ok = await redis_module.cache_refresh("k", 60, write_loader, encode=lambda v: v)
    assert ok is True

    read_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await read_task

    async def loader2():
        return "new-value"

    value = await redis_module.cache_get_or_load(
        "k", 60, loader2, encode=lambda v: v, decode=lambda v: v
    )

    assert value == "new-value"
    assert stored_payload(writer_client.store["k"]) == "new-value"


async def test_cancellation_does_not_start_cooldown(monkeypatch):
    clock = _FakeClock()
    monkeypatch.setattr(redis_module, "_now", clock)
    client = _HangingRedis()
    monkeypatch.setattr(redis_module, "get_redis", lambda: client)

    async def loader():
        return "v"

    for _ in range(5):
        task = asyncio.create_task(
            redis_module.cache_refresh("k", 60, loader, encode=lambda v: v)
        )
        await client.started.wait()
        client.started = asyncio.Event()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        clock.advance(1)

    # 5 lần cancel liên tiếp, đáng lẽ đủ "lỗi" để nghỉ nếu bị tính nhầm — vẫn
    # phải dùng được Redis ngay (không nghỉ).
    assert redis_module._readable_client() is not None


# --- Lỗi "ké" trong lúc nghỉ không được cộng dồn ----------------------------


async def test_in_flight_failures_during_pause_are_ignored_and_counters_reset_after(
    fake_redis, monkeypatch
):
    """Hai lệnh gửi TRƯỚC lúc nghỉ nhưng hoàn tất (lỗi) SAU khi nghỉ đã mở
    không được tính — nếu không, chỉ một lỗi THẬT ngay sau khi hết nghỉ cũng
    đủ khiến nghỉ lại ngay (3 lỗi "ảo" + lỗi thật)."""
    clock = _FakeClock()
    monkeypatch.setattr(redis_module, "_now", clock)
    await put("k", "seed", 60, encode=lambda v: v)

    fake_redis.fail = True

    async def loader():
        return "mongo-value"

    for _ in range(3):
        await redis_module.cache_get_or_load(
            "k", 60, loader, encode=lambda v: v, decode=lambda v: v
        )
        clock.advance(1)

    assert redis_module._readable_client() is None  # đã nghỉ

    # Hai lệnh "ké" hoàn tất (lỗi) trong lúc đang nghỉ.
    redis_module._mark_failure()
    redis_module._mark_failure()
    assert redis_module._consecutive_failures == 0  # bị bỏ qua, không cộng dồn

    clock.advance(31)  # hết nghỉ

    # Một lỗi MỚI, thật, ngay sau khi hết nghỉ — một mình nó không đủ để nghỉ
    # lại (cần 3 lỗi liên tiếp mới).
    await redis_module.cache_get_or_load(
        "k", 60, loader, encode=lambda v: v, decode=lambda v: v
    )

    assert redis_module._readable_client() is not None  # vẫn chưa nghỉ lại


# --- Regression trực tiếp cho lỗi SET trễ sau cancel/timeout ----------------


async def test_late_application_after_cancel_is_never_trusted(monkeypatch):
    """Lệnh SET bị cancel nhưng BYTES vẫn "tới nơi" Redis TRỄ, sau khi một
    lệnh SET khác (mới hơn) đã ghi xong và được xác nhận — bản trễ đó phải bị
    coi là cache miss bình thường ở lần đọc kế, không phải dữ liệu đáng tin."""
    zombie = _ZombieWriteRedis(asyncio.CancelledError)
    monkeypatch.setattr(redis_module, "get_redis", lambda: zombie)

    async def write_loader():
        return "stale-from-cancelled-write"

    with pytest.raises(asyncio.CancelledError):
        await redis_module.cache_refresh("k", 60, write_loader, encode=lambda v: v)

    assert "k" not in zombie.store  # chưa áp dụng, còn "treo" ở phía client

    # Redis "sống lại" (client khác) — một ghi MỚI hơn chạy và được xác nhận.
    healthy = FakeAsyncRedis()
    monkeypatch.setattr(redis_module, "get_redis", lambda: healthy)

    async def fresh_loader():
        return "fresh-value"

    ok = await redis_module.cache_refresh("k", 60, fresh_loader, encode=lambda v: v)
    assert ok is True

    # Bây giờ gói tin bị cancel mới thực sự "tới nơi" — đè lên giá trị hiện
    # tại bằng CHÍNH gói tin (token cũ) mà lệnh bị cancel đã gửi đi.
    zombie.apply_pending("k")
    healthy.store["k"] = zombie.store["k"]

    async def loader():
        return "fresh-value"

    value = await redis_module.cache_get_or_load(
        "k", 60, loader, encode=lambda v: v, decode=lambda v: v
    )

    assert value == "fresh-value"  # không phải "stale-from-cancelled-write"


async def test_late_application_after_timeout_is_never_trusted(monkeypatch):
    """Như trên nhưng lệnh kết thúc bằng timeout (lỗi thường, tính vào bộ đếm
    nghỉ) thay vì cancel — bytes vẫn có thể đã bay ra dây trước khi client bỏ
    cuộc."""
    zombie = _ZombieWriteRedis(TimeoutError)
    monkeypatch.setattr(redis_module, "get_redis", lambda: zombie)

    async def write_loader():
        return "stale-from-timed-out-write"

    ok = await redis_module.cache_refresh("k", 60, write_loader, encode=lambda v: v)
    assert ok is False
    assert "k" not in zombie.store

    healthy = FakeAsyncRedis()
    monkeypatch.setattr(redis_module, "get_redis", lambda: healthy)

    async def fresh_loader():
        return "fresh-value"

    ok2 = await redis_module.cache_refresh("k", 60, fresh_loader, encode=lambda v: v)
    assert ok2 is True

    zombie.apply_pending("k")
    healthy.store["k"] = zombie.store["k"]

    async def loader():
        return "fresh-value"

    value = await redis_module.cache_get_or_load(
        "k", 60, loader, encode=lambda v: v, decode=lambda v: v
    )

    assert value == "fresh-value"  # không phải "stale-from-timed-out-write"


async def test_cache_refresh_reordered_writers_never_serve_the_earlier_value(monkeypatch):
    """W1 bắt đầu trước (đọc Mongo xong, đang treo ở lệnh `set`),
    W2 bắt đầu sau nhưng xong trước (đọc Mongo mới hơn, ghi + xác nhận xong).
    Lệnh `set` treo của W1 cuối cùng cũng chạy (ghi đè store bằng giá trị CŨ
    hơn) nhưng không được để lại coi là đáng tin."""
    client = _GatedSetRedis()
    monkeypatch.setattr(redis_module, "get_redis", lambda: client)

    async def loader_w1():
        return "value-from-w1"

    w1_task = asyncio.create_task(
        redis_module.cache_refresh("k", 60, loader_w1, encode=lambda v: v)
    )
    await client.first_set_started.wait()

    async def loader_w2():
        return "value-from-w2"

    ok_w2 = await redis_module.cache_refresh("k", 60, loader_w2, encode=lambda v: v)
    assert ok_w2 is True
    assert stored_payload(client.store["k"]) == "value-from-w2"

    client.release_first_set()
    ok_w1 = await w1_task
    assert ok_w1 is False  # lệnh Redis của W1 tự nó không lỗi, nhưng tới sau
    # nên không được XÁC NHẬN dù đã đè lên store bên dưới.
    assert stored_payload(client.store["k"]) == "value-from-w1"  # ...nhưng đè lên store

    # ... nên lần đọc kế PHẢI gọi lại loader (Mongo), không được tin
    # "value-from-w1" còn nằm trong Redis.
    async def loader_after():
        return "value-from-w2"

    value = await redis_module.cache_get_or_load(
        "k", 60, loader_after, encode=lambda v: v, decode=lambda v: v
    )

    assert value == "value-from-w2"
    assert stored_payload(client.store["k"]) == "value-from-w2"


# --- cache_refresh: hợp đồng cơ bản ------------------------------------------


async def test_cache_refresh_confirms_the_freshly_loaded_value(fake_redis):
    async def loader():
        return "from-mongo"

    ok = await redis_module.cache_refresh("k", 60, loader, encode=lambda v: v)

    assert ok is True
    assert stored_payload(fake_redis.store["k"]) == "from-mongo"

    loader_calls = {"n": 0}

    async def loader2():
        loader_calls["n"] += 1
        return "should-not-be-used"

    value = await redis_module.cache_get_or_load(
        "k", 60, loader2, encode=lambda v: v, decode=lambda v: v
    )
    assert value == "from-mongo"
    assert loader_calls["n"] == 0


async def test_cache_refresh_returns_false_and_leaves_unconfirmed_when_loader_fails(fake_redis):
    async def failing_loader():
        raise RuntimeError("mongo read failed")

    ok = await redis_module.cache_refresh("k", 60, failing_loader, encode=lambda v: v)

    assert ok is False
    assert "k" not in fake_redis.store

    loader_calls = {"n": 0}

    async def loader2():
        loader_calls["n"] += 1
        return "fresh-value"

    value = await redis_module.cache_get_or_load(
        "k", 60, loader2, encode=lambda v: v, decode=lambda v: v
    )
    assert value == "fresh-value"
    assert loader_calls["n"] == 1


async def test_cache_refresh_does_not_call_loader_while_paused(fake_redis, monkeypatch):
    clock = _FakeClock()
    monkeypatch.setattr(redis_module, "_now", clock)
    await put("k", "seed", 60, encode=lambda v: v)

    fake_redis.fail = True

    async def seed_loader():
        return "x"

    for _ in range(3):
        await redis_module.cache_get_or_load(
            "k", 60, seed_loader, encode=lambda v: v, decode=lambda v: v
        )
        clock.advance(1)
    assert redis_module._readable_client() is None

    loader_calls = {"n": 0}

    async def loader():
        loader_calls["n"] += 1
        return "should-not-be-loaded"

    ok = await redis_module.cache_refresh("k", 60, loader, encode=lambda v: v)

    assert ok is False
    assert loader_calls["n"] == 0


async def test_cache_refresh_version_must_be_taken_before_the_loader(monkeypatch):
    """Số của khoá phải được "chụp" TRƯỚC khi gọi `loader()`, không
    phải sau. W1 gọi `loader()`, ĐỌC XONG giá trị CŨ rồi treo (đã có kết quả,
    chỉ chưa trả về); trong lúc đó W2 refresh xong xuôi, xác nhận giá trị MỚI.
    W1 tỉnh dậy, hoàn tất — vì số của nó đã được chụp TRƯỚC khi W2 kịp chạy,
    `cache_refresh` phải thấy số đã đổi và KHÔNG xác nhận giá trị cũ của W1.

    Nếu bị dời xuống chụp số SAU `loader()` (ngay trước khi so sánh), so sánh
    đó luôn tự khớp (không ai xen vào được giữa "chụp số" và "so số" vì không
    có `await` ở giữa) — khoá mất khả năng phát hiện W2 đã refresh xong trong
    lúc W1 đang chờ Mongo, và giá trị CŨ của W1 sẽ thắng."""
    client = FakeAsyncRedis()
    monkeypatch.setattr(redis_module, "get_redis", lambda: client)

    loader_read = asyncio.Event()
    release_w1 = asyncio.Event()

    async def loader_w1():
        loader_read.set()
        await release_w1.wait()
        return "old-value"

    w1_task = asyncio.create_task(
        redis_module.cache_refresh("k", 60, loader_w1, encode=lambda v: v)
    )
    await loader_read.wait()

    async def loader_w2():
        return "new-value"

    ok_w2 = await redis_module.cache_refresh("k", 60, loader_w2, encode=lambda v: v)
    assert ok_w2 is True

    release_w1.set()
    ok_w1 = await w1_task
    assert ok_w1 is False  # bị phát hiện ghi đè, không được xác nhận

    async def loader_after():
        return "new-value"

    value = await redis_module.cache_get_or_load(
        "k", 60, loader_after, encode=lambda v: v, decode=lambda v: v
    )

    assert value == "new-value"


async def test_cache_get_or_load_skips_set_when_pause_starts_during_loader(
    fake_redis, monkeypatch
):
    """Re-check `_readable_client()` sau `loader()`: một lượt nghỉ mở ra
    TRONG LÚC `loader()` đang chờ Mongo phải chặn được lệnh `set` theo sau,
    không chỉ lượt nghỉ đã có sẵn từ trước khi gọi."""
    await put("k", "seed", 60, encode=lambda v: v)
    fake_redis.store.pop("k", None)  # vẫn xác nhận, nhưng store trống — ép miss

    async def loader():
        redis_module._start_cooldown()
        return "mongo-value"

    set_calls_before = len(fake_redis.set_calls)
    value = await redis_module.cache_get_or_load(
        "k", 60, loader, encode=lambda v: v, decode=lambda v: v
    )

    assert value == "mongo-value"
    assert len(fake_redis.set_calls) == set_calls_before


async def test_cache_refresh_skips_set_when_pause_starts_during_loader(fake_redis):
    """Như trên nhưng cho `cache_refresh`."""

    async def loader():
        redis_module._start_cooldown()
        return "from-mongo"

    ok = await redis_module.cache_refresh("k", 60, loader, encode=lambda v: v)

    assert ok is False
    assert "k" not in fake_redis.store


async def test_malformed_url_with_embedded_secret_disables_redis(monkeypatch):
    secret = "abcSECRET"
    monkeypatch.setattr(settings, "redis_url", f"redis://:{secret}/xyz@host/0")
    recorder = _RecordingLogger()
    monkeypatch.setattr(redis_module, "logger", recorder)

    assert redis_module.get_redis() is None
    assert await redis_module.ping_redis() is False

    loader_calls = {"n": 0}

    async def loader():
        loader_calls["n"] += 1
        return "mongo-value"

    value = await redis_module.cache_get_or_load(
        "k", 60, loader, encode=lambda v: v, decode=lambda v: v
    )
    assert value == "mongo-value"
    assert loader_calls["n"] == 1

    for event, kwargs in recorder.calls:
        assert secret not in event
        assert secret not in repr(kwargs)


async def test_url_missing_scheme_disables_redis_without_crashing(monkeypatch):
    monkeypatch.setattr(settings, "redis_url", "localhost:6379")

    assert redis_module.get_redis() is None
    assert await redis_module.ping_redis() is False


async def test_token_includes_key_so_cross_key_collision_is_a_miss(fake_redis):
    """Hai khách A, B cùng được xác nhận ở version 1 — token của A không được
    khớp token đã xác nhận của B dù cả hai cùng số version và cùng tiến
    trình. Ghi THẬT cho B trước (để `_confirmed["memory:db:B"]` là token
    THẬT của B), rồi một giá trị của A (token đúng khuôn, nhưng của key
    khác) bị đặt nhầm vào Redis dưới khoá của B: phải là cache miss bình
    thường, không được trả về bí mật của A. Với token cũ (không gồm `key`)
    hai token này trùng hệt nhau vì cùng version — đây là regression test
    cho chính lỗi đó."""
    await put("memory:db:A", "bí mật của A", 60, encode=lambda v: v)
    raw_from_a = fake_redis.store["memory:db:A"]
    await put("memory:db:B", "giá trị thật của B", 60, encode=lambda v: v)
    fake_redis.store["memory:db:B"] = raw_from_a

    async def loader():
        return "mongo-value-for-b"

    value = await redis_module.cache_get_or_load(
        "memory:db:B", 60, loader, encode=lambda v: v, decode=lambda v: v
    )

    assert value == "mongo-value-for-b"


async def test_make_token_includes_the_key():
    token_a = redis_module._make_token("memory:db:A", 1)
    token_b = redis_module._make_token("memory:db:B", 1)
    assert token_a != token_b
    assert ":memory:db:A:" in f":{token_a}:"


async def test_logs_redis_paused_once_when_pause_starts(fake_redis, monkeypatch):
    clock = _FakeClock()
    monkeypatch.setattr(redis_module, "_now", clock)
    recorder = _RecordingLogger()
    monkeypatch.setattr(redis_module, "logger", recorder)
    await put("k", "seed", 60, encode=lambda v: v)
    fake_redis.fail = True

    async def loader():
        return "mongo-value"

    for _ in range(5):
        await redis_module.cache_get_or_load(
            "k", 60, loader, encode=lambda v: v, decode=lambda v: v
        )
        clock.advance(1)

    paused_events = [c for c in recorder.calls if c[0] == "redis_paused"]
    assert len(paused_events) == 1
    assert paused_events[0][1]["seconds"] == redis_module._COOLDOWN_SECONDS


async def test_logs_redis_resumed_once_after_first_success_following_pause(
    fake_redis, monkeypatch
):
    clock = _FakeClock()
    monkeypatch.setattr(redis_module, "_now", clock)
    recorder = _RecordingLogger()
    monkeypatch.setattr(redis_module, "logger", recorder)
    await put("k", "seed", 60, encode=lambda v: v)
    fake_redis.fail = True

    async def loader():
        return "mongo-value"

    for _ in range(3):
        await redis_module.cache_get_or_load(
            "k", 60, loader, encode=lambda v: v, decode=lambda v: v
        )
        clock.advance(1)
    assert any(c[0] == "redis_paused" for c in recorder.calls)

    clock.advance(31)
    fake_redis.fail = False
    for _ in range(3):
        await redis_module.cache_get_or_load(
            "k", 60, loader, encode=lambda v: v, decode=lambda v: v
        )

    resumed_events = [c for c in recorder.info_calls if c[0] == "redis_resumed"]
    assert len(resumed_events) == 1
