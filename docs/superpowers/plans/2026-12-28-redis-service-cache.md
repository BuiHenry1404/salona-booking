# Nhớ danh mục dịch vụ trong Redis — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Tên, giá, thời lượng dịch vụ được đọc từ Redis thay vì đọc MongoDB mỗi lần khách hỏi; ghi lịch vẫn đọc MongoDB.

**Architecture:** `ServiceCatalogService` nhớ **cả danh mục** (gồm dịch vụ đã ngừng) dưới một khoá Redis, dùng lại `cache_get_or_load` / `cache_set` đang phục vụ giờ mở cửa. Đường đọc để hiển thị và để agent tra cứu đi qua bản nhớ; đường kiểm tra trước khi ghi lịch giữ nguyên `repo`.

**Tech Stack:** FastAPI, motor, redis-py 5.2.1, pytest.

**Spec:** Không có file riêng. Chủ dự án duyệt thiết kế ngày 2026-12-28, chép ở mục Thiết kế.

**Thứ tự:** làm **sau** [gói vá bảo mật](2026-12-28-prod-security-hardening.md). `docker-compose.prod.yml` thuộc gói nginx, không làm ở đây.

## Thiết kế đã duyệt

1. Nhớ danh mục dịch vụ 10 phút.
2. Cập nhật dịch vụ hoặc giá thì bản nhớ được thay ngay.
3. Lúc ghi lịch thật vẫn đọc MongoDB.
4. Redis hỏng thì app tự đọc MongoDB.
5. Prod bật Redis sẵn, không mở ra ngoài.

Ví dụ: 10 khách hỏi giá trong 10 phút thì MongoDB được hỏi danh mục 1 lần, 9 lần sau lấy từ Redis.

**Approaches:** (a) nhớ cả danh mục một khoá — **chọn**: danh mục nhỏ, chỉ một thứ phải làm mới khi sửa giá. (b) mỗi dịch vụ một khoá — phải tự giữ các khoá và danh sách khớp nhau. (c) nhớ trong bộ nhớ tiến trình — `seed_services.py` chạy ở tiến trình khác nên không làm mới được.

Điểm 2 dùng **ghi đè** thay vì xoá: `app/services/shop.py` đã ghi rõ vì sao xoá có thể để một lần đọc dở dang đưa giá cũ trở lại.

## Global Constraints

- Khoá Redis: `services:all:<tên database>`, lấy tên từ `db.name`. Script chạy trên database khác (`evals/runner.py`, `scripts/test_live_10_turns.py`) nhờ vậy không ghi đè danh mục của app thật. TTL: `600` giây.
- Mongo là nguồn sự thật. Redis tắt, lỗi, hay chứa dữ liệu hỏng đều không được làm lỗi lượt chat.
- Không cổng Redis nào được publish ra host.
- `get_many`, `duration_for`, `price_range` và mọi chỗ gọi thẳng `catalog.repo` **không** đi qua bản nhớ.
- Commit message tiếng Anh, làm trên `henry/develop`, không gọi Azure khi kiểm.

## Review Focus

- Dịch vụ vừa ngừng nhưng bản nhớ còn ghi đang hoạt động: bước tạo đề xuất và ghi lịch phải từ chối (Task 1, 2).
- Bản nhớ thiếu một dịch vụ vừa thêm: tra theo id vẫn phải ra tên (Task 1).
- Bản nhớ hỏng hoặc theo cấu trúc cũ sau khi nâng cấp: đọc lại MongoDB, không lỗi (Task 1).
- Chạy `seed_services.py --overwrite` khi app đang chạy: khách hỏi ngay phải thấy giá mới (Task 1, 3).
- Danh mục rỗng: nhớ `[]` không được khiến dịch vụ vừa nạp bị ẩn (Task 1).

---

### Task 1: Bản nhớ trong `ServiceCatalogService`

**Files:**
- Modify: `app/services/service_catalog.py`
- Modify: `app/repositories/service.py`
- Create: `tests/fake_redis.py` (chuyển `FakeAsyncRedis` từ `tests/test_shop_cache.py`; sửa import ở file đó và ở `tests/evals/test_runner.py`)
- Modify: `tests/conftest.py` (fixture autouse đặt `settings.redis_url = None` và gọi `reset_redis_for_tests()`, để test không bao giờ chạm Redis thật trên máy dev)
- Test: `tests/test_service_catalog_cache.py`

**Interfaces:**
- Consumes: `cache_get_or_load(key, ttl_s, loader, *, encode, decode)`, `cache_set(key, value, ttl_s, *, encode)` từ `app/infrastructure/redis.py`.
- Produces:
  - `services_cache_key(db_name: str) -> str` trả `f"services:all:{db_name}"`, `SERVICES_CACHE_TTL_SECONDS = 600`
  - `ServiceCatalogService.refresh_cache() -> None`: đọc lại Mongo rồi ghi đè bản nhớ. `upsert_many` gọi nó; API sửa dịch vụ sau này cũng phải gọi
  - `ServiceRepository.find_all() -> list[Service]`: gồm cả `active=False`, cùng thứ tự `[("category", 1), ("name", 1)]` như `find_active`
  - `ServiceCatalogService.lookup_by_ids(ids: Sequence[str]) -> dict[str, Service]`: đọc qua bản nhớ, chỉ dùng để hiển thị và tra cứu
  - `find_by_ids`, `get`, `get_by_name`, `get_many`, `duration_for`, `price_range`: giữ nguyên, đọc thẳng Mongo

- [ ] **Step 1: Viết test hỏng.** Fixture `fake_redis` và reset module như `tests/test_shop_cache.py`. Fixture `catalog` nạp ba dịch vụ bằng `upsert_many`: `Sơn gel` (nail, 150000–150000, 60 phút), `Cắt tóc` (toc, 100000–100000, 30 phút), `Đắp bột` (nail, `active=False`, 300000–300000, 90 phút). Fixture `ids` là dict tên → id mà `upsert_many` trả về. Helper `gel(price=150000)` trả `Service` của `Sơn gel`. Helper `count_find(monkeypatch, repo)` bọc `repo.find_all`, `repo.find_by_ids` và `repo.find_by_service_id`, trả về dict đếm số lần gọi. Fixture `catalog` đã làm ấm bản nhớ, nên test đếm phải `fake_redis.store.clear()` trước.

```python
async def test_ten_price_questions_read_mongo_once(test_db, catalog, fake_redis, monkeypatch):
    fake_redis.store.clear()
    calls = count_find(monkeypatch, catalog.repo)
    for _ in range(10):
        assert [s.name for s in await catalog.search("sơn gel")] == ["Sơn gel"]
    assert calls == {"find_all": 1, "find_by_ids": 0, "find_by_service_id": 0}
    assert fake_redis.set_calls[-1][0] == services_cache_key(test_db.name)
    assert fake_redis.set_calls[-1][2] == 600

async def test_list_from_cache_matches_mongo_and_hides_inactive(catalog, fake_redis):
    await catalog.list()
    assert await catalog.list() == await catalog.repo.find_active()
    assert [s.name for s in await catalog.list("nail")] == ["Sơn gel"]

async def test_overwrite_replaces_cached_price_immediately(catalog, fake_redis):
    [old] = await catalog.search("sơn gel")
    await catalog.upsert_many([gel(price=180000)], overwrite=True)
    [new] = await catalog.search("sơn gel")
    assert (new.id, new.price_min) == (old.id, 180000)

async def test_lookup_keeps_inactive_service_names(catalog, fake_redis, ids):
    assert (await catalog.lookup_by_ids([ids["Đắp bột"]]))[ids["Đắp bột"]].name == "Đắp bột"

async def test_lookup_falls_back_to_mongo_for_id_missing_from_cache(catalog, fake_redis):
    await catalog.list()
    added = await catalog.repo.create({"category": "nail", "name": "Vẽ móng",
        "price_min": 50000, "price_max": 50000, "duration_minutes": 15})
    assert (await catalog.lookup_by_ids([str(added.id)]))[str(added.id)].name == "Vẽ móng"

async def test_lookup_accepts_uppercase_id_and_ignores_invalid(catalog, fake_redis, ids):
    found = await catalog.lookup_by_ids([ids["Sơn gel"].upper(), "khong-phai-id"])
    assert list(found) == [ids["Sơn gel"]]

@pytest.mark.parametrize("raw", ["{hỏng", '[{"name": "thiếu trường"}]', "null"])
async def test_bad_cache_content_reads_mongo(test_db, catalog, fake_redis, raw):
    fake_redis.store[services_cache_key(test_db.name)] = raw
    assert len(await catalog.list()) == 2

async def test_redis_down_reads_mongo(catalog, fake_redis):
    fake_redis.fail = True
    assert len(await catalog.list()) == 2
    await catalog.upsert_many([gel(price=190000)], overwrite=True)
    assert (await catalog.search("sơn gel"))[0].price_min == 190000

async def test_empty_catalog_is_replaced_after_seed(test_db, fake_redis):
    svc = ServiceCatalogService(test_db)
    assert await svc.list() == []
    await svc.upsert_many([gel()])
    assert [s.name for s in await svc.list()] == ["Sơn gel"]

async def test_booking_reads_ignore_stale_cache(catalog, fake_redis, ids):
    await catalog.list()
    await catalog.repo.update(ids["Sơn gel"], {"active": False})
    with pytest.raises(UnknownServiceError):
        await catalog.duration_for([ids["Sơn gel"]])
```

- [ ] **Step 2: Chạy, phải hỏng.** `pytest tests/test_service_catalog_cache.py -q` → lỗi import `services_cache_key`. Sau khi khai hằng và hàm đó, các test `ten_price_questions` và `lookup_*` phải còn đỏ. Các test còn lại xanh sẵn vì code cũ đọc thẳng Mongo; chúng canh để bản nhớ không làm hỏng hành vi cũ.

- [ ] **Step 3: Viết code.**
  - `_load_all() -> list[Service]` (riêng tư) gọi `cache_get_or_load`; `encode`/`decode` là JSON của `list[Service]` với `_id` dạng chuỗi. `decode` dựng luôn `Service`, và ném lỗi nếu nội dung không phải list, để `cache_get_or_load` tự quay về Mongo.
  - `list` và `search_with_match` lọc `active` (và `category`) từ `_load_all`.
  - `lookup_by_ids` chuẩn hoá id bằng `canonical_service_id`, lấy từ `_load_all`, id nào thiếu thì gọi `find_by_ids` cho riêng các id đó.
  - `upsert_many`: ghi Mongo xong thì gọi `refresh_cache`. Nếu `repo.upsert_many` ném lỗi giữa chừng vẫn phải làm mới, vì một phần dữ liệu có thể đã ghi; lỗi khi làm mới chỉ log cảnh báo, không được che lỗi gốc.

- [ ] **Step 4: Chạy lại, phải qua.** `pytest tests/test_service_catalog_cache.py tests/test_service_catalog.py tests/test_shop_cache.py -q`

- [ ] **Step 5: Commit** `feat(services): cache the service catalogue in Redis`

---

### Task 2: Chuyển các chỗ chỉ để đọc sang bản nhớ

**Files:**
- Modify: `app/agents/salon/shared/context.py` (dựng bối cảnh mỗi lượt)
- Modify: `app/agents/salon/orchestrator/graph.py` (tên trong thông báo hết hạn)
- Modify: `app/agents/salon/orchestrator/verify.py` (tên và giá để kiểm câu trả lời)
- Modify: `app/agents/salon/subagents/service/tools.py` (`get_service`)
- Test: `tests/test_service_catalog_cache.py`

**Interfaces:**
- Consumes: `ServiceCatalogService.lookup_by_ids` từ Task 1.

Giữ nguyên, **không** chuyển: `booking/grounding.py` (kiểm trước khi tạo đề xuất), `proposal_validator.py`, `appointment.py`, `proposal.py`.

- [ ] **Step 1: Viết test hỏng.**
  - `test_service_tools_read_catalog_once`: dựng `make_service_tools(ctx)`, gọi lần lượt `search_services`, `get_service`, `list_services`; trước đó `fake_redis.store.clear()`; `calls == {"find_all": 1, "find_by_ids": 0, "find_by_service_id": 0}`.
  - `test_get_service_hides_inactive`: dựng tool xong mới tắt `Sơn gel` bằng `upsert_many(overwrite=True)`, rồi gọi `get_service` với id đó; trả `{"error": "service_not_found"}`. Không dùng id đã ngừng từ trước, vì args schema chỉ nhận id đang hoạt động.
  - `test_proposal_refuses_service_disabled_after_cache_fill`: nạp bản nhớ, tắt `Sơn gel` bằng `repo.update`, rồi gọi `submit_proposal`; kết quả từ chối có lý do `unknown_service`. Đặt cạnh ca dịch vụ ngừng sẵn có trong `tests/salon/booking/test_submit_proposal.py` và dựng dữ liệu giống ca đó. Test này xanh sẵn, để canh.

- [ ] **Step 2: Chạy, phải hỏng** ở test đầu (`find_by_service_id` còn bị gọi).

- [ ] **Step 3: Đổi** `catalog.find_by_ids` → `catalog.lookup_by_ids` ở ba file đầu; `get_service` lấy từ `lookup_by_ids([service_id])`, vẫn trả `service_not_found` khi không có hoặc `active=False`.

- [ ] **Step 4: Chạy** `pytest tests/test_service_catalog_cache.py -q` và toàn bộ test agent. Phải qua hết.

- [ ] **Step 5: Commit** `perf(agent): read service names and prices through the cache`

---

### Task 3: Bật Redis và sửa tài liệu

**Files:**
- Modify: `.env.docker`, `.env.example`, `docker-compose.yml`, `main.py`, `app/core/config.py`, `CONTEXT.md`, `RUNBOOK.md`

- [ ] **Step 1: Bật trong container.** `.env.docker` thêm `REDIS_URL=redis://redis:6379/0`. Service `app` trong `docker-compose.yml` thêm `redis: {condition: service_started}` vào `depends_on`. Không dùng `service_healthy`: Redis hỏng thì app vẫn phải lên. Không thêm `ports:` cho `redis`.
- [ ] **Step 2: Sửa lời ghi đã cũ.** Comment ở `docker-compose.yml` và `main.py` còn nói Redis dùng để chống tin trùng; đổi thành nhớ tạm dịch vụ, giờ mở cửa, bận/rảnh. Sửa cả cảnh báo `falling back to Mongo dedupe` trong `main.py`, comment cạnh `redis_url` trong `app/core/config.py` và comment `REDIS_URL` trong `.env.example`. Log lúc khởi động bỏ `url=settings.redis_url`, vì URL có thể chứa mật khẩu.
- [ ] **Step 3: Tài liệu.** `CONTEXT.md` dòng Redis: đang bật trong Docker, nhớ gì, bao lâu, hỏng thì sao. `CONTEXT.md` đang có sửa đổi chưa commit của chủ dự án: chỉ stage đúng phần của task này, hỏi nếu chồng nhau. `RUNBOOK.md`: nạp dịch vụ bằng `docker compose exec app env PYTHONPATH=. python scripts/seed_services.py --overwrite`. Chạy từ máy host không tới được Redis, nên giá cũ có thể còn tối đa 10 phút. Sửa thẳng trong MongoDB cũng vậy.
- [ ] **Step 4: Kiểm bằng tay, không gọi Azure.**
  1. `docker compose up -d`, log app có `Redis connected`.
  2. Nạp dịch vụ bằng lệnh trên; `docker compose exec redis redis-cli --scan --pattern 'services:all:*'` ra đúng một khoá, `TTL` của khoá đó từ 1 đến 600.
  3. `docker compose ps redis` không có mũi tên `->` ở cột PORTS, tức là không mở ra host.
  4. `docker compose stop redis`, rồi chạy đoạn dưới; vẫn in ra số dịch vụ đang hoạt động. Xong thì `docker compose start redis`.

```bash
docker compose exec -T app python - <<'PY'
import asyncio
from app.core.config import settings
from app.infrastructure.database import create_mongodb_connection
from app.services.service_catalog import ServiceCatalogService

async def main():
    conn = await create_mongodb_connection(str(settings.mongo_uri), settings.mongo_db_name)
    print(len(await ServiceCatalogService(conn.get_database()).list()))
    await conn.disconnect()

asyncio.run(main())
PY
```
- [ ] **Step 5: Chạy toàn bộ test backend.** Phải qua hết.
- [ ] **Step 6: Commit** `chore(redis): enable the cache in Docker and refresh docs`

## Giới hạn chấp nhận

- Redis không trả lời đúng lúc app khởi động thì app bỏ qua Redis tới lần khởi động lại sau (`ping_redis` hiện hoạt động như vậy). Khách không bị ảnh hưởng.
- Một lần đọc bắt đầu trước khi sửa giá nhưng xong sau đó có thể đưa giá cũ trở lại tối đa 10 phút. Hiếm, giống giờ mở cửa hiện nay. Lịch không bị ghi sai vì bước ghi đọc MongoDB.
- Redis chết giữa chừng thì mỗi lần đọc danh mục chờ thêm tối đa khoảng 0,5 giây rồi mới sang MongoDB. Bản nhớ bị hỏng nội dung thì app đọc MongoDB tới khi hết 10 phút.
- Sửa tên hoặc giá thẳng trong MongoDB: tối đa 10 phút, thẻ đề xuất và câu trả lời của AI có thể hiện tên khác nhau. Vì vậy luôn sửa qua lệnh nạp dịch vụ.
