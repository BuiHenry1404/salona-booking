"""Optional Redis cache for shop hours and status. MongoDB supplies cache misses."""
import asyncio
import time
from collections.abc import Awaitable, Iterable
from typing import Any, Callable, Optional

import redis.asyncio as redis_asyncio

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)

# Mọi `logger.warning` ở file này CHỈ ghi `error_type`, KHÔNG BAO GIỜ `str(exc)`:
# lỗi decode có thể lặp lại nguyên giá trị đã đọc được (vd. pydantic nhét input
# value vào message lỗi) — mà giá trị cache ở đây có thể là trí nhớ khách
# (Task 4) hay giá dịch vụ; lỗi kết nối cũng có thể lặp lại URL Redis (có thể
# kèm mật khẩu). Không chắc message có an toàn hay không thì chỉ ghi loại lỗi.

_client: Optional["redis_asyncio.Redis"] = None
_attempted = False

# Một lượt chat có trần 60s (TURN_TIMEOUT_SECONDS); Redis chỉ đáng gọi nếu
# nhanh hơn thế NHIỀU — timeout ngắn để một Redis treo (không phải từ chối
# kết nối, mà treo im) không kéo cả lượt chat theo.
_SOCKET_CONNECT_TIMEOUT = 0.5
_SOCKET_TIMEOUT = 1.0

# Biến module để test thay đồng hồ mà không làm lệch đồng hồ của asyncio.
_now = time.monotonic

# App bận CPU có thể làm vài chục lệnh Redis hết giờ chờ CÙNG LÚC dù Redis vẫn
# sống (đo thực tế 2026-12-29: một đợt 88 lệnh lỗi cùng một lúc) — chỉ đếm số
# lỗi liên tiếp là chưa đủ, phải đòi chúng trải dài ít nhất `_MIN_FAILURE_SPAN_SECONDS`
# mới coi là Redis thật sự có vấn đề và tạm ngưng gọi.
_COOLDOWN_SECONDS = 30
_FAILURES_BEFORE_COOLDOWN = 3
_MIN_FAILURE_SPAN_SECONDS = 2.0

_consecutive_failures = 0
_first_failure_time: Optional[float] = None
_cooldown_until: Optional[float] = None

# Khoá ghi đè/xoá thất bại gần nhất — đọc các khoá này bỏ qua Redis (không tin
# dữ liệu có thể cũ), lấy thẳng Mongo rồi thử ghi đè lại.
_dirty_keys: set[str] = set()
# Mỗi cache_set/cache_delete (kể cả ghi-qua trong cache_get_or_load) tăng số
# của khoá mình TRƯỚC khi gọi Redis — đủ dùng để phát hiện một lệnh set/delete
# khác đã chạy xen giữa, vì app chạy một tiến trình duy nhất.
_key_version: dict[str, int] = {}


def get_redis() -> Optional["redis_asyncio.Redis"]:
    """Trả về client Redis (tạo lười lần gọi đầu), hoặc `None` nếu chưa cấu hình."""
    global _client, _attempted
    if _attempted:
        return _client
    _attempted = True
    url = (settings.redis_url or "").strip()
    if not url:
        _client = None
        return None
    _client = redis_asyncio.from_url(
        url,
        decode_responses=True,
        socket_connect_timeout=_SOCKET_CONNECT_TIMEOUT,
        socket_timeout=_SOCKET_TIMEOUT,
    )
    return _client


def _start_cooldown() -> None:
    global _cooldown_until, _consecutive_failures, _first_failure_time
    _cooldown_until = _now() + _COOLDOWN_SECONDS
    _consecutive_failures = 0
    _first_failure_time = None


def _mark_failure() -> None:
    """Một lệnh Redis vừa lỗi. Chỉ tạm ngưng khi có ít nhất
    `_FAILURES_BEFORE_COOLDOWN` lỗi LIÊN TIẾP và lỗi đầu cách lỗi cuối ít nhất
    `_MIN_FAILURE_SPAN_SECONDS` — một đợt timeout dồn cùng lúc do app bận CPU
    không được coi là Redis hỏng."""
    global _consecutive_failures, _first_failure_time
    now = _now()
    if _first_failure_time is None:
        _first_failure_time = now
    _consecutive_failures += 1
    if (
        _consecutive_failures >= _FAILURES_BEFORE_COOLDOWN
        and now - _first_failure_time >= _MIN_FAILURE_SPAN_SECONDS
    ):
        _start_cooldown()


def _mark_success() -> None:
    global _consecutive_failures, _first_failure_time, _cooldown_until
    _consecutive_failures = 0
    _first_failure_time = None
    _cooldown_until = None


def _readable_client() -> Optional["redis_asyncio.Redis"]:
    """`None` khi đang nghỉ (cooldown chưa hết), ngược lại `get_redis()`. Hết
    giờ nghỉ thì đếm lỗi lại từ đầu ở lần gọi sau."""
    global _cooldown_until
    if _cooldown_until is not None:
        if _now() < _cooldown_until:
            return None
        _cooldown_until = None
    return get_redis()


def _next_version(key: str) -> int:
    version = _key_version.get(key, 0) + 1
    _key_version[key] = version
    return version


def _begin_write(key: str) -> int:
    """Tăng số của khoá VÀ đánh dấu dirty NGAY, cả hai trước bất kỳ `await`
    nào — kể cả khi lệnh Redis theo sau bị CANCEL giữa chừng (lượt chat của
    khách bị huỷ), dấu dirty đã kịp ghi vào bộ nhớ (không cần await) nên không
    bao giờ mất. Gỡ dấu chỉ xảy ra sau này, trong `_finish_write`, và chỉ khi
    ghi THÀNH CÔNG và được XÁC NHẬN (số chưa đổi) — một lệnh bị cancel/lỗi/
    encode hỏng không bao giờ tới được điểm gỡ dấu đó."""
    version = _next_version(key)
    _dirty_keys.add(key)
    return version


def _finish_write(key: str, version_at_start: int, *, succeeded: bool) -> None:
    """Gọi sau khi lệnh Redis của một `cache_set`/`cache_delete` (hay lần ghi
    qua bên trong `cache_get_or_load`) kết thúc — thành công, lỗi, HAY bị
    cancel (gọi từ nhánh `except asyncio.CancelledError` trước khi `raise`
    lại).

    Số chưa đổi từ lúc bắt đầu lệnh này (không ai ghi xen giữa) → gỡ khoá khỏi
    `_dirty_keys` nếu ghi thành công VÀ ĐƯỢC XÁC NHẬN, thêm vào (đã có sẵn từ
    `_begin_write`) nếu không. Số đã đổi (một lệnh khác đã ghi xen giữa, có
    thể TỚI Redis trước hoặc sau lệnh này) → luôn thêm khoá vào `_dirty_keys`
    và tăng số thêm một, bất kể lệnh này thành công/lỗi/bị cancel — dữ liệu
    Redis hiện tại không còn đáng tin, và một lệnh khác đang coi số MỚI này là
    "lúc tôi bắt đầu" cũng phải thấy lệch để tự dirty theo."""
    if _key_version.get(key, 0) == version_at_start:
        if succeeded:
            _dirty_keys.discard(key)
        else:
            _dirty_keys.add(key)
    else:
        _key_version[key] = _key_version.get(key, 0) + 1
        _dirty_keys.add(key)


def mark_keys_dirty(keys: Iterable[str]) -> None:
    """Gọi lúc khởi động (sau `ping_redis()`, dù ping được hay không) cho các
    khoá cache lâu dài (giờ mở cửa, trạng thái tiệm, danh mục dịch vụ).

    `_dirty_keys` chỉ ở RAM nên mất khi khởi động lại tiến trình — không gọi
    hàm này thì một bản Redis cũ từ trước khi tắt (giá/giờ cũ) có thể sống lại
    tới hết TTL của nó (tới 10 phút) dù Mongo đã đổi."""
    for key in keys:
        _dirty_keys.add(key)


async def ping_redis() -> bool:
    """Gọi lúc lifespan: thử nối Redis, lỗi thì warning và tạm ngưng gọi Redis
    30 giây (không tắt vĩnh viễn tới khi restart — Docker có thể để app lên
    trước Redis vài giây).

    KHÔNG fail-hard — khác hẳn Mongo. Trả `False` khi không cấu hình hoặc khi
    ping lỗi; không ném ngoại lệ ra ngoài trong cả hai trường hợp.
    """
    client = get_redis()
    if client is None:
        return False
    try:
        await client.ping()
    except Exception as exc:
        logger.warning("redis_ping_failed", error_type=type(exc).__name__)
        _start_cooldown()
        return False
    _mark_success()
    return True


async def cache_get_or_load(
    key: str,
    ttl_s: int,
    loader: Callable[[], Awaitable[Any]],
    *,
    encode: Callable[[Any], str],
    decode: Callable[[str], Any],
) -> Any:
    """Đọc `key` qua Redis trước, gọi `loader()` (Mongo) khi trống/lỗi/tắt.

    `encode`/`decode` do nơi gọi truyền vào (Task 11, shop status/hours) để
    hàm này ở lại JSON-thuần trong Redis mà vẫn giữ kiểu Pydantic/datetime an
    toàn phía gọi — không đoán cấu trúc dữ liệu ở đây.

    Redis `None` (nghỉ/tắt/chưa cấu hình) hay `key` đang nằm trong
    `_dirty_keys` (lần ghi/xoá gần nhất thất bại) → bỏ qua lệnh `get`, gọi
    thẳng `loader()`. Lỗi `get` → tính là Redis hỏng (`_mark_failure`). Lỗi
    `decode` là dữ liệu hỏng, KHÔNG tính là Redis hỏng — vẫn ghi đè bằng bản
    vừa đọc từ Mongo, không tạm ngưng.
    """
    client = _readable_client()
    skip_get = client is None or key in _dirty_keys

    if not skip_get:
        try:
            cached = await client.get(key)
        except Exception as exc:
            logger.warning(
                "shop_cache_get_failed", key=key, error_type=type(exc).__name__
            )
            _mark_failure()
            client = None
        else:
            _mark_success()
            if cached is not None:
                try:
                    return decode(cached)
                except Exception as exc:
                    logger.warning(
                        "shop_cache_decode_failed",
                        key=key,
                        error_type=type(exc).__name__,
                    )

    version_before = _key_version.get(key, 0)
    value = await loader()

    if client is None:
        return value

    if _key_version.get(key, 0) != version_before:
        # Một cache_set/cache_delete khác đã chạy trong lúc loader() đang
        # chờ — giá trị này có thể đã cũ hơn, trả về cho người gọi nhưng
        # KHÔNG ghi đè Redis, và không gỡ dấu dirty của khoá.
        return value

    version = _begin_write(key)
    try:
        await client.set(key, encode(value), ex=ttl_s)
    except asyncio.CancelledError:
        _finish_write(key, version, succeeded=False)
        raise
    except Exception as exc:
        logger.warning(
            "shop_cache_set_failed", key=key, error_type=type(exc).__name__
        )
        _mark_failure()
        _finish_write(key, version, succeeded=False)
        return value

    _mark_success()
    _finish_write(key, version, succeeded=True)
    return value


async def cache_set(key: str, value: Any, ttl_s: int, *, encode: Callable[[Any], str]) -> bool:
    """Ghi thẳng (write-through) `value` vào cache sau khi nơi gọi vừa ghi
    Mongo — dùng thay cho `cache_delete` ở chỗ cần tránh race "xoá rồi một bản
    đọc cũ hồi sinh cache" (Task 11 review fix, xem `ShopService.set_busy`).

    Đang nghỉ (`_readable_client()` trả `None`) → chỉ thêm khoá vào
    `_dirty_keys`, không gọi Redis, trả `False`. Lỗi → thêm khoá và `False`.
    Thành công VÀ ĐƯỢC XÁC NHẬN → gỡ khoá (nếu có) và `True`. Bị cancel giữa
    chừng (lượt chat bị huỷ) → vẫn để lại dirty (xem `_begin_write`), ném lại
    `CancelledError`, KHÔNG tính là Redis hỏng (không gọi `_mark_failure`).
    Mongo vẫn luôn là nguồn đúng."""
    version = _begin_write(key)
    client = _readable_client()
    if client is None:
        _finish_write(key, version, succeeded=False)
        return False
    try:
        await client.set(key, encode(value), ex=ttl_s)
    except asyncio.CancelledError:
        _finish_write(key, version, succeeded=False)
        raise
    except Exception as exc:
        logger.warning(
            "shop_cache_set_through_failed", key=key, error_type=type(exc).__name__
        )
        _mark_failure()
        _finish_write(key, version, succeeded=False)
        return False

    _mark_success()
    _finish_write(key, version, succeeded=True)
    return True


async def cache_delete(key: str) -> None:
    """Xoá `key` khỏi cache khi dữ liệu gốc vừa đổi (admin sửa trạng thái/giờ).

    Đang nghỉ/lỗi → thêm khoá vào `_dirty_keys` thay vì no-op im lặng, để lần
    đọc kế bỏ qua Redis và lấy lại đúng dữ liệu từ Mongo. Mongo vẫn là nguồn
    đúng ngay cả khi lệnh xoá này không chạm được Redis. Bị cancel giữa chừng
    cũng để lại dirty, không tính là Redis hỏng, và ném lại `CancelledError`."""
    version = _begin_write(key)
    client = _readable_client()
    if client is None:
        _finish_write(key, version, succeeded=False)
        return
    try:
        await client.delete(key)
    except asyncio.CancelledError:
        _finish_write(key, version, succeeded=False)
        raise
    except Exception as exc:
        logger.warning(
            "shop_cache_delete_failed", key=key, error_type=type(exc).__name__
        )
        _mark_failure()
        _finish_write(key, version, succeeded=False)
        return

    _mark_success()
    _finish_write(key, version, succeeded=True)


def reset_redis_for_tests() -> None:
    """Xoá cache lười, trạng thái nghỉ, `_dirty_keys` và `_key_version` để
    test đổi `settings.redis_url` rồi gọi lại `get_redis()`/`ping_redis()` từ
    đầu."""
    global _client, _attempted, _consecutive_failures, _first_failure_time, _cooldown_until
    _client = None
    _attempted = False
    _consecutive_failures = 0
    _first_failure_time = None
    _cooldown_until = None
    _dirty_keys.clear()
    _key_version.clear()
