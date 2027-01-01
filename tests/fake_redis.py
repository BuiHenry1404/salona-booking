"""Fake Redis tối giản dùng chung cho mọi thư mục test — chỉ get/set(ex=)/delete,
không TTL thật (TTL là tham số ghi nhận được, không tự hết hạn trong test)."""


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
