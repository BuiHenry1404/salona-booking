"""Fake Redis tối giản dùng chung cho mọi thư mục test — chỉ get/set(ex=)/delete,
không TTL thật (TTL là tham số ghi nhận được, không tự hết hạn trong test)."""
import asyncio


def stored_payload(raw: str) -> str:
    """`app.infrastructure.redis` ghi mỗi giá trị dạng `"<token>\\n<payload>"`
    (Task 3 review fix, xác nhận bằng token theo tiến trình). Test đọc thẳng
    `fake_redis.store[key]` để so sánh NỘI DUNG (không quan tâm token) dùng
    hàm này thay vì so khớp cả chuỗi."""
    return raw.partition("\n")[2]


class FakeAsyncRedis:
    def __init__(self):
        self.store: dict[str, str] = {}
        self.set_calls: list[tuple[str, str, int]] = []
        self.get_calls: list[str] = []
        self.fail = False

    async def get(self, key):
        self.get_calls.append(key)
        if self.fail:
            raise ConnectionError("fake redis down")
        return self.store.get(key)

    async def set(self, key, value, ex=None):
        if self.fail:
            raise ConnectionError("fake redis down")
        self.store[key] = value
        self.set_calls.append((key, value, ex))
        return True

    async def delete(self, key):
        if self.fail:
            raise ConnectionError("fake redis down")
        self.store.pop(key, None)

    def pipeline(self, transaction=True):
        return FakePipeline(self)


class FakePipeline:
    """Đủ cho `counter_hit` (Task 5): `set(nx=...)` + `incr` xếp hàng không
    `await`, `execute()` mới thật sự áp dụng — có một `asyncio.sleep(0)` trước
    khi áp dụng từng lệnh để các pipeline chạy song song (test đếm song song)
    có cơ hội xen kẽ thật sự, không chạy trọn gói không bị ngắt."""

    def __init__(self, redis: "FakeAsyncRedis"):
        self._redis = redis
        self._ops: list[tuple] = []

    def set(self, key, value, ex=None, nx=None):
        self._ops.append(("set", key, value, ex, nx))
        return self

    def incr(self, key):
        self._ops.append(("incr", key))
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
                if nx and key in self._redis.store:
                    results.append(None)
                else:
                    self._redis.store[key] = value
                    results.append(True)
            elif op[0] == "incr":
                _, key = op
                current = self._redis.store.get(key)
                new_value = (int(current) if current is not None else 0) + 1
                self._redis.store[key] = str(new_value)
                results.append(new_value)
        return results
