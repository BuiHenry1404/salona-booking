"""Optional Redis cache for the service catalog, shop hours and status,
customer memory, and the AI-call counter. MongoDB supplies cache misses and
is always the source of truth.

Single-worker assumption: `_confirmed`/`_key_version` live in this process's
RAM. Two processes sharing one Redis never see each other's tokens, so each
normally just misses on the other's writes and reloads from Mongo — correct,
if slower. That is NOT the whole truth, stated honestly: a reader whose
`loader()` was already in flight when another process commits a newer value
can still finish afterwards and write its OLDER value through under its OWN
token — which DOES get confirmed (nothing else bumped this process's version
while it waited) and DOES land in Redis, overwriting the newer value. That
stale, self-confirmed value is then served for up to the key's TTL, not just
until the next read; no general cross-process fix exists for this race,
because the app runs one worker (see RUNBOOK.md, section 4) and a second
writer (a seed script, e.g. `scripts/seed_services.py`) is the deliberate,
accepted exception: it writes under its own process token, so the running
app's next read of that key is an ordinary miss, reloaded from Mongo.

A separate, already-settled case: `ServiceCatalogService.upsert_many` forces
an extra `refresh_cache()` call after a partial failure from another process
(the seed script). That refresh does not shorten the in-flight-read race
above — it replaces a value THIS app already trusts (confirmed under its own
token) with a fresh read, for the case where the other process's write left
Mongo ahead of what this app's cache still shows.
"""
import asyncio
import time
import uuid
from collections.abc import Awaitable
from typing import Any, Callable, Optional

import redis.asyncio as redis_asyncio
from redis.exceptions import ResponseError

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)

# Mọi `logger.warning` ở file này CHỈ ghi `error_type`, KHÔNG BAO GIỜ `str(exc)`:
# lỗi decode có thể lặp lại nguyên giá trị đã đọc được (vd. pydantic nhét input
# value vào message lỗi) — mà giá trị cache ở đây có thể là trí nhớ khách
# hay giá dịch vụ; lỗi kết nối cũng có thể lặp lại URL Redis (có thể kèm mật
# khẩu). Không chắc message có an toàn hay không thì chỉ ghi loại lỗi.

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
# `True` từ lúc `redis_paused` được log tới khi lệnh Redis ĐẦU TIÊN sau đó
# thành công — cho `_mark_success` biết có cần log `redis_resumed` hay không,
# đúng một lần, kể cả khi lượt nghỉ tự hết hạn (qua `_readable_client`)
# trước khi có lệnh nào thật sự chạy lại.
_pause_notified = False

# Id ngẫu nhiên của TIẾN TRÌNH này — phần đầu token gắn vào mỗi giá trị ghi
# Redis. Một GET chỉ được tin khi token đọc được khớp đúng `_confirmed[key]`:
# giải quyết ca lệnh SET bị cancel/timeout mà vẫn tới Redis TRỄ, sau khi một
# lệnh SET khác (mới hơn) đã ghi xong và được tiến trình này xác nhận — lệnh
# trễ đó có token CŨ, không khớp, nên bị coi là một lần cache miss bình
# thường, không phải dữ liệu hỏng.
_PROCESS_ID = uuid.uuid4().hex
_key_version: dict[str, int] = {}
_confirmed: dict[str, str] = {}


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
    try:
        _client = redis_asyncio.from_url(
            url,
            decode_responses=True,
            socket_connect_timeout=_SOCKET_CONNECT_TIMEOUT,
            socket_timeout=_SOCKET_TIMEOUT,
        )
    except Exception as exc:
        # `from_url` ném ngay (không phải lỗi mạng) khi REDIS_URL sai khuôn
        # dạng — message lỗi có thể lặp lại một phần URL, kể cả mật khẩu
        # chưa percent-encode. Chỉ ghi error_type, và Redis tắt tới lúc
        # restart (giống không cấu hình REDIS_URL) thay vì làm app không
        # khởi động được.
        logger.warning("redis_url_invalid", error_type=type(exc).__name__)
        _client = None
    return _client


def _start_cooldown() -> None:
    global _cooldown_until, _consecutive_failures, _first_failure_time, _pause_notified
    _cooldown_until = _now() + _COOLDOWN_SECONDS
    _consecutive_failures = 0
    _first_failure_time = None
    logger.warning("redis_paused", seconds=_COOLDOWN_SECONDS)
    _pause_notified = True


def _is_paused() -> bool:
    return _cooldown_until is not None and _now() < _cooldown_until


def _mark_failure() -> None:
    """Một lệnh Redis vừa lỗi. Bỏ qua hoàn toàn khi ĐANG nghỉ — một lệnh gửi
    trước lúc nghỉ nhưng hoàn tất (lỗi) sau đó không được cộng dồn, nếu không
    vài lệnh "ké" như vậy có thể khiến vừa hết nghỉ đã nghỉ lại ngay. Ngoài ra
    chỉ tạm ngưng khi có ít nhất `_FAILURES_BEFORE_COOLDOWN` lỗi LIÊN TIẾP và
    lỗi đầu cách lỗi cuối ít nhất `_MIN_FAILURE_SPAN_SECONDS` — một đợt timeout
    dồn cùng lúc do app bận CPU không được coi là Redis hỏng."""
    global _consecutive_failures, _first_failure_time
    if _is_paused():
        return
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
    global _consecutive_failures, _first_failure_time, _cooldown_until, _pause_notified
    _consecutive_failures = 0
    _first_failure_time = None
    _cooldown_until = None
    if _pause_notified:
        logger.info("redis_resumed")
        _pause_notified = False


def _readable_client() -> Optional["redis_asyncio.Redis"]:
    """`None` khi đang nghỉ (cooldown chưa hết), ngược lại `get_redis()`. Hết
    giờ nghỉ thì đếm lỗi lại từ đầu ngay tại đây — một lần thắng công lúc này
    kết thúc nghỉ sớm là bình thường, không cần tự tạo thêm điều kiện khác."""
    global _cooldown_until, _consecutive_failures, _first_failure_time
    if _cooldown_until is not None:
        if _now() < _cooldown_until:
            return None
        _cooldown_until = None
        _consecutive_failures = 0
        _first_failure_time = None
    return get_redis()


def _next_version(key: str) -> int:
    version = _key_version.get(key, 0) + 1
    _key_version[key] = version
    return version


def _make_token(key: str, version: int) -> str:
    return f"{_PROCESS_ID}:{key}:{version}"


def _tag(token: str, payload: str) -> str:
    return f"{token}\n{payload}"


def _untag(raw: str) -> tuple[Optional[str], str]:
    """Trả `(token, payload)`. `token=None` khi `raw` không có dòng token hợp
    lệ — dữ liệu cũ (từ trước bản này) hoặc ghi bởi tiến trình/script khác mà
    token không trùng khuôn dạng; cả hai coi như cache miss bình thường."""
    token, sep, payload = raw.partition("\n")
    if not sep:
        return None, raw
    return token, payload


def _begin_write(key: str) -> tuple[int, str]:
    """Tăng số của khoá, tạo token mới VÀ bỏ xác nhận cũ NGAY, cả ba trước bất
    kỳ `await` nào — kể cả khi lệnh Redis theo sau bị CANCEL giữa chừng (lượt
    chat của khách bị huỷ), việc bỏ xác nhận đã kịp ghi vào bộ nhớ (không cần
    await) nên không bao giờ mất. Xác nhận lại chỉ xảy ra sau này, trong
    `_finish_write`, và chỉ khi ghi THÀNH CÔNG, số chưa đổi, VÀ phải tới
    `_finish_write` được — một lệnh bị cancel/lỗi/encode hỏng không bao giờ
    tới đó."""
    version = _next_version(key)
    token = _make_token(key, version)
    _confirmed.pop(key, None)
    return version, token


def _finish_write(key: str, version_at_start: int, token: str, *, succeeded: bool) -> bool:
    """Gọi sau khi lệnh Redis của một `cache_refresh` (hay lần ghi qua bên
    trong `cache_get_or_load`) kết thúc — thành công, lỗi, HAY bị cancel (gọi
    từ nhánh `except asyncio.CancelledError` trước khi `raise` lại). Trả
    `True` CHỈ KHI token này thật sự được xác nhận — nơi gọi phải dùng giá trị
    trả về này, không được tự suy ra "không lỗi thì chắc đã xác nhận": lệnh
    Redis có thể không lỗi gì nhưng vẫn bị ghi đè bởi một lệnh khác tới
    trước/sau, nên "xác nhận" và "lệnh không lỗi" là HAI điều khác nhau.

    Số chưa đổi từ lúc bắt đầu lệnh này (không ai ghi xen giữa) → xác nhận
    token này nếu ghi thành công, giữ "chưa xác nhận" (đã vậy từ `_begin_write`)
    nếu không. Số đã đổi (một lệnh khác đã ghi xen giữa, có thể TỚI Redis
    trước hoặc sau lệnh này) → luôn giữ "chưa xác nhận" và tăng số thêm một,
    bất kể lệnh này thành công/lỗi/bị cancel — lệnh khác đang coi số MỚI này
    là "lúc tôi bắt đầu" cũng phải thấy lệch để tự không xác nhận theo."""
    if _key_version.get(key, 0) == version_at_start:
        if succeeded:
            _confirmed[key] = token
            return True
        return False
    _key_version[key] = _key_version.get(key, 0) + 1
    _confirmed.pop(key, None)
    return False


def distrust(key: str) -> None:
    """Đánh dấu khoá KHÔNG còn đáng tin — gọi khi thao tác ghi gốc (Mongo) ở
    nơi gọi thất bại hoặc bị cancel, để không ai tưởng bản Redis hiện tại (nếu
    có) vẫn đúng. Tăng số của khoá để một `cache_refresh` khác đang chạy dở
    cũng tự thấy lệch và không xác nhận kết quả của nó — Mongo ở trạng thái
    không chắc nên mọi thứ đang tính dựa trên nó đều đáng ngờ."""
    _next_version(key)
    _confirmed.pop(key, None)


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

    `encode`/`decode` do nơi gọi truyền vào để hàm này ở lại JSON-thuần trong
    Redis mà vẫn giữ kiểu Pydantic/datetime an toàn phía gọi — không đoán cấu
    trúc dữ liệu ở đây.

    Khoá chưa có token được xác nhận (`_confirmed`) → bỏ qua lệnh `get`, gọi
    thẳng `loader()`. Đọc được giá trị nhưng token không khớp (hoặc không có
    token — dữ liệu cũ/của script khác) → cache miss BÌNH THƯỜNG, không log,
    không tính lỗi. Lỗi `get` → tính là Redis hỏng (`_mark_failure`), VÀ bỏ
    qua luôn bước ghi-qua bên dưới: nếu không, một khoá ĐANG xác nhận đúng chỉ
    vì một lần `get` trục trặc thoáng qua cũng mất xác nhận oan, và lệnh `set`
    theo sau tốn thêm ~1s chờ timeout nữa trên CHÍNH Redis có thể đang treo
    (gấp đôi thay vì một). Lỗi `decode` (chỉ khi token ĐÃ khớp) là dữ liệu
    hỏng, KHÔNG tính là Redis hỏng — vẫn ghi đè bằng bản vừa đọc từ Mongo,
    không tạm ngưng.
    """
    confirmed_token = _confirmed.get(key)
    client = _readable_client() if confirmed_token is not None else None
    get_failed = False

    if client is not None:
        try:
            cached = await client.get(key)
        except Exception as exc:
            logger.warning(
                "redis_cache_get_failed", key=key, error_type=type(exc).__name__
            )
            _mark_failure()
            get_failed = True
        else:
            _mark_success()
            if cached is not None:
                token, payload = _untag(cached)
                if token == confirmed_token:
                    try:
                        return decode(payload)
                    except Exception as exc:
                        logger.warning(
                            "redis_cache_decode_failed",
                            key=key,
                            error_type=type(exc).__name__,
                        )
                # token lệch/thiếu: coi như cache miss, im lặng rơi xuống loader.

    version_before = _key_version.get(key, 0)
    value = await loader()

    if get_failed:
        return value

    # Kiểm tra lại SAU loader(): một lượt nghỉ có thể vừa bắt đầu trong lúc
    # loader() đang chờ Mongo — không được gửi SET lúc đang nghỉ.
    client = _readable_client()
    if client is None:
        return value

    if _key_version.get(key, 0) != version_before:
        # Một cache_refresh khác đã chạy trong lúc loader() đang chờ — giá
        # trị này có thể đã cũ hơn, trả về cho người gọi nhưng KHÔNG ghi đè
        # Redis, và không tự xác nhận khoá.
        return value

    version, token = _begin_write(key)
    try:
        encoded = encode(value)
    except Exception as exc:
        logger.warning("redis_cache_encode_failed", key=key, error_type=type(exc).__name__)
        _finish_write(key, version, token, succeeded=False)
        return value

    try:
        await client.set(key, _tag(token, encoded), ex=ttl_s)
    except asyncio.CancelledError:
        _finish_write(key, version, token, succeeded=False)
        raise
    except Exception as exc:
        logger.warning(
            "redis_cache_set_failed", key=key, error_type=type(exc).__name__
        )
        _mark_failure()
        _finish_write(key, version, token, succeeded=False)
        return value

    _mark_success()
    _finish_write(key, version, token, succeeded=True)
    return value


async def cache_refresh(
    key: str,
    ttl_s: int,
    loader: Callable[[], Awaitable[Any]],
    *,
    encode: Callable[[Any], str],
) -> bool:
    """Đọc LẠI Mongo (không dùng giá trị người gọi đã tính sẵn) rồi ghi đè bản
    nhớ — dùng ở các đường ghi (`ShopService.set_hours`/`set_busy`/`set_free`,
    `ServiceCatalogService.refresh_cache`) NGAY SAU KHI Mongo đã ghi xong.

    Tự tính giá trị ở nơi gọi rồi ghi thẳng nó có một lỗ hổng thứ tự: W1 ghi
    Mongo trước W2 nhưng W2 ghi Redis trước W1 (hai lệnh Mongo không theo
    đúng thứ tự bắt đầu/kết thúc) sẽ để giá trị CŨ của W1 thắng dù Redis tự nó
    không lỗi gì. Đọc lại Mongo ở ĐÚNG lúc ghi Redis thì ai ghi Redis SAU CÙNG
    luôn đọc được Mongo mới hơn (hoặc bằng) của chính thời điểm đó, nên luôn
    đúng hoặc tự được một `cache_refresh` sau nữa sửa lại — không cần quan tâm
    ai gọi hàm này trước.

    Không gọi `loader()` lúc đang nghỉ. Lỗi `loader()`/`encode()` chỉ log
    (`key`, `error_type`) rồi trả `False` — Mongo ĐÃ ghi xong, không rollback
    được, chỉ còn cách để khoá chưa xác nhận. Trả `True` CHỈ KHI ghi Redis
    được xác nhận.

    Phần còn chấp nhận: một lệnh ghi Mongo bị cancel/lỗi nhưng VẪN tới nơi và
    commit SAU KHI một lần đọc khác đã tự nạp lại cache — lần đọc đó không
    thấy được, cache giữ bản cũ tới hết TTL.
    """
    version, token = _begin_write(key)
    client = _readable_client()
    if client is None:
        _finish_write(key, version, token, succeeded=False)
        return False

    try:
        value = await loader()
    except asyncio.CancelledError:
        _finish_write(key, version, token, succeeded=False)
        raise
    except Exception as exc:
        logger.warning("redis_cache_refresh_load_failed", key=key, error_type=type(exc).__name__)
        _finish_write(key, version, token, succeeded=False)
        return False

    # Kiểm tra lại SAU loader(): một lượt nghỉ có thể vừa bắt đầu trong lúc
    # loader() đang chờ Mongo.
    client = _readable_client()
    if client is None:
        _finish_write(key, version, token, succeeded=False)
        return False

    if _key_version.get(key, 0) != version:
        # Một cache_refresh khác đã ghi xen giữa — không ghi đè, nhánh
        # mismatch của _finish_write bên dưới tự lo phần dirty.
        _finish_write(key, version, token, succeeded=False)
        return False

    try:
        encoded = encode(value)
    except Exception as exc:
        logger.warning("redis_cache_encode_failed", key=key, error_type=type(exc).__name__)
        _finish_write(key, version, token, succeeded=False)
        return False

    try:
        await client.set(key, _tag(token, encoded), ex=ttl_s)
    except asyncio.CancelledError:
        _finish_write(key, version, token, succeeded=False)
        raise
    except Exception as exc:
        logger.warning("redis_cache_refresh_set_failed", key=key, error_type=type(exc).__name__)
        _mark_failure()
        _finish_write(key, version, token, succeeded=False)
        return False

    _mark_success()
    return _finish_write(key, version, token, succeeded=True)


async def counter_hit(key: str, window_s: int) -> Optional[int]:
    """Cộng 1 vào bộ đếm lời gọi AI trong giờ, trả số mới. MỘT
    `pipeline(transaction=True)`: `SET key 0 EX window NX`, `INCR key`, rồi
    `EXPIRE key window NX` — lệnh `EXPIRE NX` thứ ba chỉ để VÁ một khoá lỡ
    không có hạn (khoá đã có hạn thì NX không đụng vào), không đổi số trả về
    (`results[1]`, kết quả của INCR). Đang nghỉ hay lỗi kết nối → `None`, nơi
    gọi tự quay về đếm bằng MongoDB; `CancelledError` ném lại, không trả
    `None`. Redis từ chối lệnh (`ResponseError`: giá trị hỏng, hết bộ nhớ, chỉ
    đọc) hay `UnicodeDecodeError` cũng trả `None` nhưng KHÔNG tính là Redis
    hỏng. `EXPIRE NX` cần Redis 7 trở lên; bản cũ hơn từ chối cả giao dịch nên
    mọi lời gọi sẽ đếm bằng MongoDB."""
    client = _readable_client()
    if client is None:
        return None
    try:
        async with client.pipeline(transaction=True) as pipe:
            pipe.set(key, 0, ex=window_s, nx=True)
            pipe.incr(key)
            pipe.expire(key, window_s, nx=True)
            results = await pipe.execute()
    except asyncio.CancelledError:
        raise
    except (ResponseError, UnicodeDecodeError) as exc:
        logger.warning("counter_hit_rejected", key=key, error_type=type(exc).__name__)
        return None
    except Exception as exc:
        logger.warning("counter_hit_failed", key=key, error_type=type(exc).__name__)
        _mark_failure()
        return None
    _mark_success()
    new_value = results[1]
    return new_value if isinstance(new_value, int) else None


async def counter_get(key: str) -> Optional[int]:
    """Đọc bộ đếm hiện tại mà không cộng — `has_llm_budget` chỉ cần
    biết còn hạn mức hay không, không được tự tạo khoá. `0` khi chưa có khoá,
    `None` khi Redis không dùng được hoặc giá trị không phải số nguyên."""
    client = _readable_client()
    if client is None:
        return None
    try:
        value = await client.get(key)
    except asyncio.CancelledError:
        raise
    except (ResponseError, UnicodeDecodeError) as exc:
        logger.warning("counter_get_rejected", key=key, error_type=type(exc).__name__)
        return None
    except Exception as exc:
        logger.warning("counter_get_failed", key=key, error_type=type(exc).__name__)
        _mark_failure()
        return None
    _mark_success()
    if value is None:
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def reset_redis_for_tests() -> None:
    """Xoá cache lười, trạng thái nghỉ, `_confirmed` và `_key_version` để test
    đổi `settings.redis_url` rồi gọi lại `get_redis()`/`ping_redis()` từ đầu."""
    global _client, _attempted, _consecutive_failures, _first_failure_time, _cooldown_until, _pause_notified
    _client = None
    _attempted = False
    _consecutive_failures = 0
    _first_failure_time = None
    _cooldown_until = None
    _pause_notified = False
    _confirmed.clear()
    _key_version.clear()
