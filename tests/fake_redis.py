"""Fake Redis tối giản dùng chung cho mọi thư mục test — get/set(ex=,nx=)/incr/
expire(nx=)/delete, cộng một `ttls` THẬT theo khoá (không tự đếm ngược theo
đồng hồ, nhưng phản ánh đúng NX/EXPIRE/SET semantics) để test phát hiện được
một bộ đếm bị tạo ra mà thiếu hạn (Task 5 review round 1)."""
import asyncio

from redis.exceptions import ResponseError

from app.infrastructure import redis as redis_module


async def put(key: str, value, ttl_s: int = 60, encode=str) -> bool:
    """Ghi `value` vào cache với một token xác nhận THẬT, qua `cache_refresh`
    (đường ghi còn lại của module, không phải gọi thẳng `store` của Redis
    giả) — dùng để seed hoặc mô phỏng một lần ghi cạnh tranh trong test."""

    async def loader():
        return value

    return await redis_module.cache_refresh(key, ttl_s, loader, encode=encode)


def stored_payload(raw: str) -> str:
    """`app.infrastructure.redis` ghi mỗi giá trị dạng `"<token>\\n<payload>"`
    (Task 3 review fix, xác nhận bằng token theo tiến trình). Test đọc thẳng
    `fake_redis.store[key]` để so sánh NỘI DUNG (không quan tâm token) dùng
    hàm này thay vì so khớp cả chuỗi."""
    return raw.partition("\n")[2]


class FakeAsyncRedis:
    def __init__(self):
        self.store: dict[str, str] = {}
        # Khoá có trong `ttls` nghĩa là đang có hạn; vắng mặt = không có hạn
        # (giống PERSIST/không EX). Test có thể tự ghi đè `ttls[key]` để giả
        # lập hạn đã đếm ngược một lúc, rồi kiểm lần hit sau có gia hạn không.
        self.ttls: dict[str, int] = {}
        self.set_calls: list[tuple] = []
        self.get_calls: list[str] = []
        self.pipeline_transactions: list[bool] = []
        self.fail = False

    async def get(self, key):
        self.get_calls.append(key)
        if self.fail:
            raise ConnectionError("fake redis down")
        return self.store.get(key)

    async def set(self, key, value, ex=None, nx=None):
        if self.fail:
            raise ConnectionError("fake redis down")
        self.set_calls.append((key, value, ex, nx))
        return self._apply_set(key, value, ex=ex, nx=nx)

    async def incr(self, key):
        if self.fail:
            raise ConnectionError("fake redis down")
        return self._apply_incr(key)

    async def expire(self, key, seconds, nx=False):
        if self.fail:
            raise ConnectionError("fake redis down")
        return self._apply_expire(key, seconds, nx=nx)

    async def delete(self, key):
        if self.fail:
            raise ConnectionError("fake redis down")
        self.store.pop(key, None)
        self.ttls.pop(key, None)

    def pipeline(self, transaction=True):
        self.pipeline_transactions.append(transaction)
        return FakePipeline(self)

    def _apply_set(self, key, value, *, ex=None, nx=None):
        if nx and key in self.store:
            return None  # NX chặn: không đụng value lẫn TTL đang có
        self.store[key] = value
        if ex is not None:
            self.ttls[key] = ex
        else:
            self.ttls.pop(key, None)  # SET không EX thì bỏ hạn cũ, như Redis thật
        return True

    def _apply_incr(self, key):
        current = self.store.get(key)
        if current is None:
            new_value = 1  # INCR tạo khoá mới, KHÔNG có hạn — đúng hành vi Redis thật
        else:
            try:
                new_value = int(current) + 1
            except (TypeError, ValueError) as exc:
                raise ResponseError("value is not an integer or out of range") from exc
        self.store[key] = str(new_value)
        return new_value

    def _apply_expire(self, key, seconds, *, nx=False):
        if key not in self.store:
            return False
        if nx and key in self.ttls:
            return False  # EXPIRE NX: khoá đã có hạn thì không đụng vào
        self.ttls[key] = seconds
        return True


class FakePipeline:
    """Đủ cho `counter_hit` (Task 5): `set(nx=...)`/`incr`/`expire(nx=...)`
    xếp hàng không `await`, `execute()` mới thật sự áp dụng THEO ĐÚNG THỨ TỰ
    đã xếp — nên một lần lỡ đổi thứ tự INCR trước SET NX (tạo khoá thiếu hạn,
    lần SET NX sau đó bị chính khoá vừa tạo chặn) sẽ lộ ra ngay ở `ttls`, dù
    dùng transaction=True hay False. Có một `asyncio.sleep(0)` trước khi áp
    dụng từng lệnh để các pipeline chạy song song (test đếm song song) có cơ
    hội xen kẽ thật sự, không chạy trọn gói không bị ngắt."""

    def __init__(self, redis: "FakeAsyncRedis"):
        self._redis = redis
        self._ops: list[tuple] = []

    def set(self, key, value, ex=None, nx=None):
        self._ops.append(("set", key, value, ex, nx))
        return self

    def incr(self, key):
        self._ops.append(("incr", key))
        return self

    def expire(self, key, seconds, nx=False):
        self._ops.append(("expire", key, seconds, nx))
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def execute(self):
        results = []
        for op in self._ops:
            await asyncio.sleep(0)
            if self._redis.fail:
                raise ConnectionError("fake redis down")
            if op[0] == "set":
                _, key, value, ex, nx = op
                self._redis.set_calls.append((key, value, ex, nx))
                results.append(self._redis._apply_set(key, value, ex=ex, nx=nx))
            elif op[0] == "incr":
                _, key = op
                results.append(self._redis._apply_incr(key))
            elif op[0] == "expire":
                _, key, seconds, nx = op
                results.append(self._redis._apply_expire(key, seconds, nx=nx))
        return results
