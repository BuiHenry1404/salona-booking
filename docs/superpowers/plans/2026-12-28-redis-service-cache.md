# Dùng Redis để bớt gọi MongoDB — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Dịch vụ và giá (cả agent, REST, thẻ xác nhận và thông báo), giờ mở cửa, trạng thái tiệm, trí nhớ dài hạn của khách và bộ đếm lời gọi AI được phục vụ từ Redis; MongoDB vẫn là nguồn sự thật và ghi lịch vẫn đọc MongoDB.

**Architecture:** `ServiceCatalogService` nhớ **cả danh mục** (gồm dịch vụ đã ngừng) dưới một khoá Redis, dùng lại `cache_get_or_load` / `cache_set` đang phục vụ giờ mở cửa. Mọi đường đọc chỉ để hiển thị tên hoặc để agent tra cứu đi qua bản nhớ; đường kiểm tra trước khi tạo đề xuất và ghi lịch giữ nguyên `repo`. Trí nhớ khách dùng hai tầng: giữ theo lượt trong RAM qua `SnapshotHolder` (L0 — kể cả khi Redis tắt cũng chỉ đọc 1 lần/lượt thay vì mỗi vòng gọi model) và nhớ 30 phút trong Redis mỗi khách một khoá (L1). Bộ đếm lời gọi AI dùng lệnh cộng số của Redis, không có Redis thì đếm bằng MongoDB như cũ.

**Tech Stack:** FastAPI, motor, redis-py 5.2.1, pytest.

**Spec:** Không có file riêng. Chủ dự án duyệt phần dịch vụ ngày 2026-12-28, phần trí nhớ và bộ đếm ngày 2026-12-29, bổ sung đường hiển thị tên dịch vụ (REST/thẻ/thông báo) ngày 2026-12-29, chép ở mục Thiết kế. Checkpoint là [plan riêng](2026-12-29-checkpoint-save-on-exit.md).

**Thứ tự:** làm **sau** [plan checkpoint](2026-12-29-checkpoint-save-on-exit.md) (chủ dự án chọn ngày 2026-12-30). Gói vá bảo mật đã xong. `docker-compose.prod.yml` thuộc gói nginx, không làm ở đây.

## Thiết kế đã duyệt

1. Nhớ danh mục dịch vụ 10 phút.
2. Cập nhật dịch vụ hoặc giá thì bản nhớ được thay ngay.
3. Lúc ghi lịch thật vẫn đọc MongoDB.
4. Redis hỏng thì app tự đọc MongoDB.
5. Prod bật Redis sẵn, không mở ra ngoài.
6. Nhớ trí nhớ dài hạn của từng khách ở hai tầng: giữ trong RAM suốt một lượt qua `SnapshotHolder` (L0 — không đọc lại ở mỗi vòng gọi model, kể cả khi Redis tắt) và nhớ trong Redis 30 phút (L1); bot cập nhật trí nhớ thì bản nhớ Redis được thay ngay. Bản gốc vẫn ở MongoDB.
7. Đếm lời gọi AI mỗi giờ của từng khách bằng Redis. Redis mất thì bộ đếm có thể tính lại từ đầu, chấp nhận hạn mức lỏng hơn lúc đó.
8. Các đường chỉ để hiển thị tên dịch vụ ở danh sách lịch (REST `/appointments/mine`, `/appointments/day/{day}`, Socket.IO, Telegram), thẻ xác nhận đề xuất và phản hồi sau kiểm tra đề xuất cũng dùng bản nhớ danh mục; đường kiểm tra dịch vụ còn hoạt động và tính thời lượng ghi lịch vẫn đọc thẳng MongoDB.
9. Không đưa vào Redis: thống kê khách theo tháng (chỉ chủ tiệm mở trang quản lý mới đọc, không đáng thêm bước vào đường ghi lịch; chủ dự án quyết ngày 2026-12-29), danh sách lịch hẹn, giờ trống, đề xuất, tài khoản (`users` — tránh hở thu hồi `token_version` / `is_active`), checkpoint.

**Đo ngày 2026-12-29** (MongoDB thật, AI giả, Redis tắt, mỗi loại lượt chạy một lần):

| Lượt | Tổng lệnh | Dịch vụ + giờ + trạng thái | Trí nhớ | Đếm lời gọi AI |
|---|---|---|---|---|
| "em ơi" | 79 | 2 | 3 | 2 |
| Hỏi giá | 106 | 4 | 6 | 8 |
| Đặt lịch | 180 | 13 | 12 | 18 |

Cột "Tổng lệnh" đo trước plan checkpoint. Xong plan đó thì tổng còn khoảng 50 / 61 / 103; ba cột sau không đổi.

Ví dụ: 10 khách hỏi giá trong 10 phút thì MongoDB được hỏi danh mục 1 lần, 9 lần sau lấy từ Redis.

**Approaches:** (a) nhớ cả danh mục một khoá — **chọn**: danh mục nhỏ, chỉ một thứ phải làm mới khi sửa giá. (b) mỗi dịch vụ một khoá — phải tự giữ các khoá và danh sách khớp nhau. (c) nhớ trong bộ nhớ tiến trình — `seed_services.py` chạy ở tiến trình khác nên không làm mới được.

Điểm 2 dùng **ghi đè** thay vì xoá: `app/services/shop.py` đã ghi rõ vì sao xoá có thể để một lần đọc dở dang đưa giá cũ trở lại.

## Global Constraints

- Khoá Redis: `services:all:<tên database>`, lấy tên từ `db.name`. Script chạy trên database khác (`evals/runner.py`) nhờ vậy không ghi đè danh mục của app thật. TTL: `600` giây.
- Mongo là nguồn sự thật. Redis tắt, lỗi, hay chứa dữ liệu hỏng đều không được làm lỗi lượt chat.
- Không cổng Redis nào được publish ra host.
- Khoá trí nhớ: `memory:<tên database>:<user_id>`, TTL `1800` giây. Khoá bộ đếm: `quota:llm:<tên database>:<user_id>`, cửa sổ `3600` giây. Tên database của trí nhớ lấy từ `settings.mongo_db_name`, vì `make_store()` dùng đúng giá trị đó.
- Mọi khoá đều có TTL. Redis không lưu gì xuống đĩa, vì trí nhớ là dữ liệu của khách. Task 7 chỉ làm việc này cho compose dev; gói nginx phải chép đúng các cờ đó và không mở cổng Redis khi viết `docker-compose.prod.yml`.
- `get_many`, `duration_for`, `price_range`, `ProposalValidator`, `booking/grounding.py::check_service_grounding` và mọi đường kiểm tra trước khi tạo đề xuất / ghi lịch **không** đi qua bản nhớ.
- Commit message tiếng Anh, làm trên nhánh `perf/redis-cache` tách từ `henry/develop`, không gọi Azure khi kiểm. Test chạy song song thì mỗi phần một `TEST_DB_NAME=chatbot_test_db_<tên>`.

## Review Focus

- Dịch vụ vừa ngừng nhưng bản nhớ còn ghi đang hoạt động: bước tạo đề xuất và ghi lịch phải từ chối (Task 1, 2).
- Bản nhớ thiếu một dịch vụ vừa thêm: tra theo id vẫn phải ra tên (Task 1).
- Bản nhớ hỏng hoặc theo cấu trúc cũ sau khi nâng cấp: đọc lại MongoDB, không lỗi (Task 1).
- Chạy `seed_services.py --overwrite` khi app đang chạy: khách hỏi ngay phải thấy giá mới (Task 1, 7).
- Danh mục rỗng: nhớ `[]` không được khiến dịch vụ vừa nạp bị ẩn (Task 1).
- Redis đứt mạng đúng lúc sửa giờ mở cửa hoặc bấm bận/rảnh rồi nối lại: không được trả bản cũ (Task 3).
- Đang đọc dở bản cũ thì có người sửa: lần đọc đó không được ghi bản cũ đè lên bản mới (Task 3).
- App bận CPU làm hàng chục lệnh Redis cùng hết giờ chờ: không được coi là Redis hỏng (Task 3).
- Redis treo giữa lượt: một lượt đọc Redis hàng chục lần, không được chờ hết giờ ở từng lần (Task 3).
- MongoDB lỗi lúc đọc trí nhớ: không được nhớ "khách chưa có gì" suốt 30 phút ở Redis lẫn suốt phần còn lại của lượt trong `SnapshotHolder` (Task 4).
- Hai khách khác nhau: không bao giờ thấy trí nhớ của nhau; mỗi lượt có `SnapshotHolder` riêng và `mark_stale()` không làm đọc lại trí nhớ giữa lượt (Task 4).
- Bộ đếm luôn có hạn: khách không bị khoá mãi (Task 5).
- Đổi tên dịch vụ rồi làm mới bản nhớ (`refresh_cache`): danh sách lịch REST, thông báo và thẻ xác nhận hiện ngay tên mới; lịch cũ có dịch vụ đã ngừng vẫn giữ được tên (Task 2).

---

### Task 1: Bản nhớ trong `ServiceCatalogService`

**Files:**
- Modify: `app/services/service_catalog.py`
- Modify: `app/repositories/service.py`
- Create: `tests/fake_redis.py` (chuyển `FakeAsyncRedis` từ `tests/test_shop_cache.py`; sửa import ở file đó và ở `tests/evals/test_runner.py`)
- `tests/fake_redis.py` có thêm `get_calls: list[str]`. Fixture `fake_redis` chuyển vào `tests/conftest.py` để mọi thư mục test dùng chung; xoá `fake_redis` và `_reset_redis_module` riêng trong `tests/test_shop_cache.py`.
- Modify: `tests/conftest.py` (fixture autouse đặt `settings.redis_url = None` và gọi `reset_redis_for_tests()`, để test không bao giờ chạm Redis thật trên máy dev). `tests/salon/turn/crash_worker.py` chạy ngoài conftest nên tự đặt `settings.redis_url = None`
- Test: `tests/test_service_catalog_cache.py`

**Interfaces:**
- Consumes: `cache_get_or_load(key, ttl_s, loader, *, encode, decode)`, `cache_set(key, value, ttl_s, *, encode)` từ `app/infrastructure/redis.py`.
- Produces:
  - `services_cache_key(db_name: str) -> str` trả `f"services:all:{db_name}"`, `SERVICES_CACHE_TTL_SECONDS = 600`
  - `ServiceCatalogService.refresh_cache() -> bool`: đọc lại Mongo rồi ghi đè bản nhớ; `False` khi Redis chưa cấu hình hoặc ghi lỗi. `cache_set` đổi sang trả `bool` theo cùng nghĩa. `upsert_many` gọi nó; API sửa dịch vụ sau này cũng phải gọi
  - `ServiceRepository.find_all() -> list[Service]`: gồm cả `active=False`, cùng thứ tự `[("category", 1), ("name", 1)]` như `find_active`
  - `ServiceCatalogService.lookup_by_ids(ids: Sequence[str]) -> dict[str, Service]`: đọc qua bản nhớ, chỉ dùng để hiển thị và tra cứu
  - `find_by_ids`, `get`, `get_by_name`, `get_many`, `duration_for`, `price_range`: giữ nguyên, đọc thẳng Mongo

- [ ] **Step 1: Viết test hỏng.** Dùng fixture `fake_redis` của `tests/conftest.py`. Fixture `catalog` nạp ba dịch vụ bằng `upsert_many`: `Sơn gel` (nail, 150000–150000, 60 phút), `Cắt tóc` (toc, 100000–100000, 30 phút), `Đắp bột` (nail, `active=False`, 300000–300000, 90 phút). Fixture `ids` là dict tên → id mà `upsert_many` trả về. Helper `gel(price=150000)` trả `Service` của `Sơn gel`. Helper `count_find(monkeypatch)` bọc ba hàm `find_all`, `find_by_ids`, `find_by_service_id` trên **class** `ServiceRepository`, trả về dict đếm số lần gọi. Phải bọc class vì tool tự tạo repository riêng. Fixture `catalog` đã làm ấm bản nhớ, nên test đếm phải `fake_redis.store.clear()` trước.

```python
async def test_ten_price_questions_read_mongo_once(test_db, catalog, fake_redis, monkeypatch):
    fake_redis.store.clear()
    calls = count_find(monkeypatch)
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

- `test_one_bad_row_does_not_hide_the_others`: chèn thẳng vào Mongo một dịch vụ `active=False` có `duration_minutes=7`, xoá bản nhớ → `list()` và `lookup_by_ids` vẫn ra các dịch vụ còn lại.
- `test_lookup_survives_a_failing_catalogue_load`: `find_all` ném lỗi → `lookup_by_ids` vẫn ra tên nhờ `find_by_ids`.

- [ ] **Step 2: Chạy, phải hỏng.** `pytest tests/test_service_catalog_cache.py -q` → lỗi import `services_cache_key`. Sau khi khai hằng và hàm đó, các test `ten_price_questions` và `lookup_*` phải còn đỏ. Các test còn lại xanh sẵn vì code cũ đọc thẳng Mongo; chúng canh để bản nhớ không làm hỏng hành vi cũ.

- [ ] **Step 3: Viết code.**
  - `_load_all() -> list[Service]` (riêng tư) gọi `cache_get_or_load`; `encode`/`decode` là JSON của `list[Service]` với `_id` dạng chuỗi. `decode` dựng luôn `Service`, và ném lỗi nếu nội dung không phải list, để `cache_get_or_load` tự quay về Mongo.
  - `list` và `search_with_match` lọc `active` (và `category`) từ `_load_all`.
  - Một dòng hỏng không được làm mất tên của mọi dịch vụ, vì thông báo cho chủ tiệm cũng đi qua đây: `find_all` bỏ qua và log dòng không dựng được `Service`, không ném. `lookup_by_ids` bắt mọi lỗi của `_load_all` rồi gọi `find_by_ids(ids)`.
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
- Modify: `app/agents/salon/booking/grounding.py` (chỉ hàm hiển thị `service_names`)
- Modify: `app/services/appointment.py` (chỉ hàm hiển thị `describe_appointments`)
- Modify: `app/services/proposal.py` (chỉ hàm hiển thị `resolve_service_names`)
- Test: `tests/test_service_catalog_cache.py`

**Interfaces:**
- Consumes: `ServiceCatalogService.lookup_by_ids` từ Task 1.

Giữ nguyên, **không** chuyển: `booking/grounding.py::check_service_grounding` (kiểm dịch vụ còn hoạt động trước khi tạo đề xuất), `proposal_validator.py`, `AppointmentService.create` / `reschedule` (`duration_for`).

- [ ] **Step 1: Viết test hỏng.**
  - `test_service_tools_read_catalog_once`: dựng `make_service_tools(ctx)`, gọi lần lượt `search_services`, `get_service`, `list_services`; trước đó `fake_redis.store.clear()`; `calls == {"find_all": 1, "find_by_ids": 0, "find_by_service_id": 0}`.
  - `test_get_service_hides_inactive`: dựng tool xong mới tắt `Sơn gel` bằng `upsert_many(overwrite=True)`, rồi gọi `get_service` với id đó; trả `{"error": "service_not_found"}`. Không dùng id đã ngừng từ trước, vì args schema chỉ nhận id đang hoạt động.
  - `test_describe_appointments_reads_catalog_cache_and_keeps_inactive_name`: làm ấm bản nhớ (chứa cả `Sơn gel` và `Đắp bột` `active=False`), gắn `count_find`, gọi `describe_appointments(catalog, [appt_active, appt_inactive])` hai lần → trả đủ tên `"Sơn gel"` và `"Đắp bột"`, `calls == {"find_all": 0, "find_by_ids": 0, "find_by_service_id": 0}`; sửa tên bằng `catalog.repo.update(ids["Sơn gel"], {"name": "Sơn gel cao cấp"})` rồi gọi `await catalog.refresh_cache()`, gọi lại `describe_appointments` thấy ngay `"Sơn gel cao cấp"` mà không thêm lệnh đọc Mongo sau `refresh_cache`.
  - `test_resolve_service_names_uses_catalog_cache`: làm ấm bản nhớ, gọi `ProposalService(test_db).resolve_service_names(proposal)` với `service_ids=[ids["Sơn gel"]]` → trả `["Sơn gel"]`, `calls["find_by_ids"] == 0`.
  - `test_grounding_display_uses_cache_while_validation_reads_mongo`: làm ấm bản nhớ, tắt `Sơn gel` thẳng trong Mongo bằng `catalog.repo.update(ids["Sơn gel"], {"active": False})`:
    - `grounding.service_names(appts, [ids["Sơn gel"]])` vẫn đọc từ bản nhớ (`calls["find_by_ids"] == 0`)
    - `check_service_grounding` / `submit_proposal` vẫn đọc MongoDB và từ chối với lý do `unknown_service` (đặt ca `test_proposal_refuses_service_disabled_after_cache_fill` cạnh ca dịch vụ ngừng sẵn có trong `tests/salon/booking/test_submit_proposal.py` và dựng dữ liệu giống ca đó).

- [ ] **Step 2: Chạy, phải hỏng** ở `test_service_tools_read_catalog_once`, `test_describe_appointments_reads_catalog_cache_and_keeps_inactive_name`, `test_resolve_service_names_uses_catalog_cache` và nhánh hiển thị của `test_grounding_display_uses_cache_while_validation_reads_mongo` (vì còn gọi `find_by_service_id` / `find_by_ids`).

- [ ] **Step 3: Đổi sang `lookup_by_ids` ở các đường chỉ hiển thị:**
  - `context.py`, `graph.py`, `verify.py`: `catalog.find_by_ids` → `catalog.lookup_by_ids`.
  - `subagents/service/tools.py`: `get_service` lấy từ `lookup_by_ids([service_id])`, vẫn trả `service_not_found` khi không có hoặc `active=False`.
  - `app/services/appointment.py::describe_appointments`: `catalog.repo.find_by_ids(all_ids)` → `catalog.lookup_by_ids(all_ids)`.
  - `app/services/proposal.py::ProposalService.resolve_service_names`: `self.appointments.catalog.find_by_ids(sids)` → `self.appointments.catalog.lookup_by_ids(sids)`.
  - `app/agents/salon/booking/grounding.py::service_names`: `appts.catalog.find_by_ids(ids)` → `appts.catalog.lookup_by_ids(ids)` (giữ nguyên `check_service_grounding` gọi `find_by_ids`).

- [ ] **Step 4: Chạy** `pytest tests/test_service_catalog_cache.py tests/test_service_catalog.py tests/test_appointment_service.py tests/test_proposal_service.py tests/test_socket_notifier.py tests/test_telegram_notifier.py tests/salon -q`. Phải qua hết.

- [ ] **Step 5: Commit** `perf(services): read service names and prices through the cache`

---

### Task 3: Redis hỏng giữa chừng không làm chậm, không để lại dữ liệu cũ

> Đã sửa lúc triển khai: `_dirty_keys` và `mark_keys_dirty` mô tả dưới đây được
> thay bằng token theo tiến trình + số phiên bản của khoá (`cache_refresh` và
> `distrust`, xem `app/infrastructure/redis.py`); `cache_set` và `cache_delete`
> đã bị bỏ. Code mẫu trong mục này giữ nguyên để thấy ý tưởng ban đầu.

Mỗi lần gọi một Redis bị treo tốn tới 1 giây (`_SOCKET_TIMEOUT`). Sau plan này một lượt đặt lịch gọi Redis hơn 20 lần, trong khi cả lượt có trần 60 giây.

**Files:**
- Modify: `app/infrastructure/redis.py`, `app/services/shop.py`, `main.py`
- Test: `tests/test_redis_infrastructure.py`, `tests/test_shop_cache.py`, `tests/evals/test_runner.py`

**Interfaces:**
- Produces: `_COOLDOWN_SECONDS = 30`, `_FAILURES_BEFORE_COOLDOWN = 3`, `_MIN_FAILURE_SPAN_SECONDS = 2.0`; `_readable_client()` trả `None` khi đang nghỉ, ngược lại trả `get_redis()`; `_mark_failure()` bắt đầu nghỉ khi có ít nhất 3 lỗi liên tiếp **và** lỗi đầu cách lỗi cuối ít nhất 2 giây; `_mark_success()` xoá cả hai. Hết giờ nghỉ thì đếm lại từ đầu. Đo 100 lượt cùng lúc ngày 2026-12-29: app bận CPU làm vài lệnh Redis hết giờ chờ dù Redis vẫn sống, có đợt 88 lệnh lỗi cùng một lúc, nên chỉ đếm số lỗi là chưa đủ. Đồng hồ là biến module `_now = time.monotonic`, test thay biến này để không làm lệch đồng hồ của asyncio.
- `_dirty_keys: set[str]`: các khoá ghi đè hoặc xoá thất bại. Đọc khoá này thì bỏ qua Redis, lấy MongoDB rồi ghi đè; ghi được mới bỏ khỏi danh sách. Đang nghỉ thì không ghi đè, chỉ trả bản MongoDB.
- `_key_version: dict[str, int]`: mỗi `cache_set` / `cache_delete` tăng số của khoá **trước** khi gọi Redis, dù sau đó thành công hay không. `cache_get_or_load` nhớ số này trước khi gọi loader; số đã đổi thì trả giá trị nhưng không ghi Redis và không gỡ dấu trong `_dirty_keys`. Đủ dùng vì app chạy một tiến trình.
- So số **cả sau** lệnh Redis, vì hai lệnh `set` có thể tới Redis ngược thứ tự: lệnh `set` của lần đọc trả về **hoặc lỗi** mà số đã đổi thì tăng số thêm một và thêm khoá vào `_dirty_keys`. `cache_set` / `cache_delete` nhớ số mình vừa đặt; xong lệnh Redis, số chưa đổi mới được gỡ khoá khỏi `_dirty_keys`, đã đổi thì tăng số và thêm khoá. Chạy mô phỏng ngẫu nhiên: luật cũ để lại bản cũ 72 lần trong 1.500, luật này 0 trong 3.000.
- `mark_keys_dirty(keys: Iterable[str]) -> None`: `main.py` gọi lúc khởi động, sau `ping_redis()` và dù ping được hay không, với `shop_status_key`, `shop_hours_key`, `services_cache_key` của database đang dùng. `_dirty_keys` nằm trong RAM nên mất khi khởi động lại; không có bước này thì giá hoặc giờ cũ có thể sống lại tới 10 phút.
- `ping_redis()` lỗi thì bắt đầu nghỉ 30 giây ngay thay vì tắt tới khi khởi động lại; bỏ `_disabled`. Trong Docker, app có thể lên trước Redis vài giây.
- `shop_status_key(db_name)` = `shop:status:<tên database>`, `shop_hours_key(db_name)` = `shop:hours:<tên database>`, thay hai hằng `STATUS_CACHE_KEY`, `HOURS_CACHE_KEY`. Script chạy trên database khác không còn đổi trạng thái tiệm thật.
- `reset_redis_for_tests()` xoá trạng thái nghỉ, `_dirty_keys` và `_key_version`.

- [ ] **Step 1: Viết test hỏng**, dùng `fake_redis` có đếm số lần gọi `get`:
  - `test_repeated_failures_pause_redis_for_30_seconds`: `fail = True`, gọi `cache_get_or_load` 5 lần, mỗi lần đẩy `_now` thêm 1 giây → loader chạy 5 lần, Redis bị gọi đúng 3 lần.
  - `test_burst_of_timeouts_does_not_pause`: 50 lỗi ở cùng một `_now` → lần kế vẫn gọi Redis.
  - `test_inflight_read_never_overwrites_a_newer_value`: loader đang chờ thì `cache_set` ghi giá mới; loader trả giá cũ → Redis vẫn giữ giá mới. Lặp lại với `cache_set` bị lỗi: khoá vẫn nằm trong `_dirty_keys`, lần đọc kế ra giá mới.
  - `test_read_set_landing_after_a_write_marks_key_dirty`: lệnh `set` của lần đọc đứng chờ một event, `cache_set` ghi giá mới xong, rồi thả event → lần đọc kế gọi loader và ra giá mới. Lặp lại với hai `cache_set` chồng nhau.
  - `test_restart_after_outage_does_not_revive_old_value`: Redis giữ giờ cũ; `reset_redis_for_tests()` rồi `mark_keys_dirty([...])` như lúc khởi động → lần đọc đầu lấy MongoDB và ghi đè.
  - `test_scattered_failures_do_not_pause_redis`: lỗi, lỗi, thành công, lỗi, lỗi → Redis vẫn được gọi ở lần kế.
  - `test_redis_is_used_again_after_cooldown`: đẩy `_now` thêm 31 giây, `fail = False` → Redis được gọi lại.
  - `test_write_during_cooldown_marks_key_dirty`: đang nghỉ thì `cache_set` trả `False` và không gọi Redis; hết giờ nghỉ, lần đọc kế ra giá trị mới từ MongoDB.
  - `test_failed_write_through_never_serves_old_value`: Redis đang giữ giá cũ, `cache_set` giá mới bị lỗi, Redis sống lại và hết giờ nghỉ → lần đọc kế gọi loader, ra giá mới, Redis được ghi đè; lần sau nữa đọc từ Redis.
  - `test_bad_content_is_overwritten_without_cooldown`: khoá chứa `"{hỏng"` → ra dữ liệu MongoDB, khoá được ghi đè, lần sau vẫn đọc Redis.
  - Sửa `test_failed_ping_disables_redis_for_the_rest_of_the_process` thành `test_failed_ping_pauses_redis_for_30_seconds`.
  - `test_shop_cache_is_scoped_by_database`: đặt bận trên database A, database B vẫn rảnh. Cập nhật khoá ở các test cũ của `test_shop_cache.py` và `test_runner.py`.
- [ ] **Step 2: Chạy, phải hỏng.** `pytest tests/test_redis_infrastructure.py -q`
- [ ] **Step 3: Viết code.** `cache_get_or_load` dùng `_readable_client()`; lỗi `get`/`set` thì gọi `_mark_failure()`, thành công thì `_mark_success()`. Lỗi `decode` là dữ liệu hỏng, **không** tính là Redis hỏng: ghi đè bằng bản vừa đọc từ MongoDB. `cache_set` và `cache_delete`: đang nghỉ thì chỉ thêm khoá vào `_dirty_keys`; lỗi thì thêm khoá và gọi `_mark_failure()`; thành công thì gỡ khoá.
- [ ] **Step 4: Chạy** `pytest tests/test_redis_infrastructure.py tests/test_shop_cache.py tests/test_service_catalog_cache.py tests/evals/test_runner.py -q`. Phải qua.
- [ ] **Step 5: Commit** `feat(redis): survive outages without delays or stale values`

---

### Task 4: Nhớ trí nhớ dài hạn của khách (L0 trong lượt + L1 Redis)

**Files:**
- Modify: `app/agents/salon/shared/context.py` (`SnapshotHolder.memory_once`, **không** import gì từ `memory/` để giữ hàng rào kiến trúc `tests/salon/test_architecture_fence.py`)
- Modify: `app/agents/salon/memory/long_term.py`, `app/agents/salon/orchestrator/middleware/context.py`
- Test: `tests/salon/memory/test_memory_cache.py`, `tests/salon/orchestrator/test_middleware.py`

**Interfaces:**
- Consumes: `cache_get_or_load`, `cache_set`, `cache_delete`.
- Produces:
  - `SnapshotHolder.memory_once(loader: Callable[[], Awaitable[str | None]]) -> str | None`: gọi `loader()` tối đa một lần cho mỗi lượt (kể cả sau `mark_stale()`, vì `salon_memories` không bao giờ thay đổi giữa lượt); nếu `loader()` ném ngoại lệ thì **không** đánh dấu đã nạp để vòng sau thử lại được
  - `memory_cache_key(user_id: str) -> str`, `MEMORY_CACHE_TTL_SECONDS = 1800`
  - `_load_memory(store, user_id) -> CustomerMemory`: đọc ba mục, **ném** khi lỗi
  - `read_memory(store, user_id)`: giữ hành vi hiện tại (lỗi thì log và trả rỗng), đọc thẳng MongoDB; bước gom trí nhớ dùng hàm này
  - `read_memory_cached(store, user_id) -> CustomerMemory`: đọc qua Redis, cùng cách xử lý lỗi (fail-soft trả rỗng); và tham số `raise_on_error: bool = False` để `ContextMiddleware` bọc qua `holder.memory_once` mà không giữ lại kết quả rỗng khi store vừa lỗi

- [ ] **Step 1: Viết test hỏng.** Store là `InMemoryStore`, bọc `aget` để đếm.
  - `test_nine_model_calls_read_the_store_once`: gọi `read_memory_cached` 9 lần → `aget` chạy 3 lần (ba mục, một lượt đọc); khoá có `ex == 1800`.
  - `test_context_middleware_reads_memory_once_per_turn_even_without_redis`: Redis tắt (`settings.redis_url = None`), gọi `ContextMiddleware.awrap_model_call` 4 lần với cùng một `SnapshotHolder` (có xen `holder.mark_stale()` giữa chừng) → `store.aget` chỉ chạy đúng **3 lần** (1 lần đọc cho cả lượt, thay vì 12 lần); khi bật `fake_redis`, `fake_redis.get_calls.count(memory_cache_key(uid)) == 1`.
  - `test_context_middleware_does_not_cache_failed_memory_read_in_turn`: Redis tắt, lần gọi `awrap_model_call` đầu `store.aget` ném lỗi → lượt vẫn chạy tiếp không có khối `Customer memory`; lần gọi thứ hai trong cùng lượt store sống lại → khối bối cảnh có đủ dữ liệu trí nhớ thật.
  - `test_customers_never_share_memory`: khách A và B có `preferences` khác nhau, đọc xen kẽ hai vòng, mỗi người luôn ra đúng của mình.
  - `test_store_failure_is_not_cached`: `aget` ném lỗi → trả `CustomerMemory()` và Redis không có khoá; lần sau store sống lại thì ra dữ liệu thật.
  - `test_consolidation_replaces_the_cached_memory`: làm ấm bản nhớ, chạy `consolidate_memory` với model giả trả `preferences` mới và `last_visit=None` → lần đọc kế có `preferences` mới, **vẫn còn** `last_visit` cũ.
  - `test_partial_consolidation_drops_old_cache`: lần `aput` thứ hai ném lỗi → hàm trả `False`, lần đọc kế khớp đúng những gì store đang có.
  - `test_timeout_during_write_still_caches_the_final_memory`: `aput` đứng chờ một event, huỷ `consolidate_memory`, rồi thả event → bản nhớ khớp với store.
  - `test_reading_memory_does_not_write_mongo`: dùng `MongoDBStore` trên `test_db[...].delegate` như `test_native_booking_flows.py`; `updated_at` của document không đổi sau khi đọc.
  - `test_bad_cached_memory_reads_the_store`: khoá chứa `"{hỏng"` → ra dữ liệu thật.
- [ ] **Step 2: Chạy, phải hỏng.** `pytest tests/salon/memory/test_memory_cache.py tests/salon/orchestrator/test_middleware.py -q` → lỗi import `read_memory_cached` và thiếu `SnapshotHolder.memory_once`.
- [ ] **Step 3: Viết code.**
  - `app/agents/salon/shared/context.py`: thêm `_memory_loaded: bool = False`, `_memory_text: str | None = None` và `async def memory_once(self, loader: Callable[[], Awaitable[str | None]]) -> str | None` trên `SnapshotHolder`; `mark_stale()` giữ nguyên không xoá `_memory_loaded`.
  - `_load_memory` gọi `store.aget(..., refresh_ttl=False)`. Mặc định của `MongoDBStore` là ghi lại `updated_at` ở mỗi lần đọc.
  - Mã hoá bằng `model_dump_json` / `model_validate_json`.
  - `ContextMiddleware.awrap_model_call`: bọc bước đọc trí nhớ qua `active_holder.memory_once(...)`; nếu `read_memory_cached` ném lỗi đọc store (`raise_on_error=True`), `ContextMiddleware` bắt lỗi, log `memory_read_failed` và dùng `memory_text = None` cho vòng gọi đó (không đánh dấu `_memory_loaded`).
  - `consolidate_memory`: tách một coroutine con `_write_and_refresh`, bên trong là ba `aput` và `finally` đọc lại bằng `_load_memory` rồi `cache_set` (đọc lại lỗi thì `cache_delete`). Chạy nó thành task, giữ tham chiếu trong một set như `_INFLIGHT` ở `turn/run.py`, rồi `await asyncio.shield(task)`. `finally` phải nằm trong coroutine con: hết giờ chờ không dừng được luồng đang ghi, nên đặt ở ngoài thì sẽ nhớ lại bản cũ. Lỗi làm mới bản nhớ chỉ log; lỗi `aput` vẫn khiến hàm trả `False`.
- [ ] **Step 4: Chạy** `pytest tests/salon/memory tests/salon/orchestrator/test_middleware.py tests/salon/shared/test_context.py tests/salon/test_architecture_fence.py -q`. Phải qua.
- [ ] **Step 5: Commit** `perf(memory): cache customer memory per turn and in Redis`

---

### Task 5: Đếm lời gọi AI bằng Redis

Chỉ chuyển khoá `llm:user:*`. Hạn mức tin nhắn, đặt lịch và đổi mật khẩu giữ ở MongoDB: chúng gắn với transaction hoặc bảo mật.

**Files:**
- Modify: `app/infrastructure/redis.py`, `app/agents/salon/orchestrator/middleware/budget.py`
- Test: `tests/salon/orchestrator/test_budget_counter.py`; thêm `pipeline` (`set nx`, `incr`, `execute`) vào `tests/fake_redis.py`

**Interfaces:**
- Consumes: `_readable_client`, `_mark_failure`, `_mark_success` từ Task 3.
- Produces:
  - `counter_hit(key: str, window_s: int) -> int | None`: cộng 1, trả số mới; `None` khi Redis không dùng được
  - `counter_get(key: str) -> int | None`: `0` khi chưa có khoá, `None` khi Redis không dùng được
  - `consume_llm_budget` và `has_llm_budget` giữ nguyên chữ ký

- [ ] **Step 1: Viết test hỏng.** Trần đặt là 2.
  - `test_limit_is_enforced_in_redis`: hai lần đầu qua, lần ba ném `LlmBudgetExceeded`; `db.rate_limits` không có document `llm:user:*`.
  - `test_has_budget_matches_consume`: sau 1 lần là `True`, sau 2 lần là `False`.
  - `test_parallel_calls_never_pass_the_limit`: `asyncio.gather` 10 lời gọi → đúng 2 lời gọi qua.
  - `test_counter_always_expires`: khoá được tạo với `ex=3600, nx=True`; lần gọi sau không gia hạn.
  - `test_redis_down_counts_in_mongo`: `fail = True` → vẫn chặn ở lần ba, đếm bằng MongoDB.
  - `test_customers_have_separate_counters`.
- [ ] **Step 2: Chạy, phải hỏng.**
- [ ] **Step 3: Viết code.** `counter_hit` dùng một `pipeline(transaction=True)`: `SET key 0 EX window NX` rồi `INCR key`, nên khoá không bao giờ tồn tại mà thiếu hạn. Được phép khi số trả về `<=` trần. Trả `None` thì chạy đúng code MongoDB hiện tại.
- [ ] **Step 4: Chạy** `pytest tests/salon/orchestrator tests/salon/subagents/test_dispatch.py -q`. Phải qua, kể cả các test ngân sách cũ (chúng chạy khi Redis tắt).
- [ ] **Step 5: Commit** `perf(agent): count AI calls in Redis`

---

### Task 6: Canh số lần gọi MongoDB bằng test

**Files:**
- Create: `tests/salon/turn/test_mongo_calls.py`

- [ ] **Step 1: Viết test.** Tạo riêng `AsyncIOMotorClient` và `MongoClient` có `pymongo.monitoring.CommandListener` ghi `(tên lệnh, collection)`, trỏ vào `TEST_MONGO_URI` / `TEST_DB_NAME`; `MongoDBStore` dùng client đồng bộ đó. `fake_redis` bật. Kịch bản hỏi giá lấy từ `test_price_question_is_answered_from_the_catalogue`. Chạy một lượt cho ấm, xoá danh sách, rồi chạy lượt hỏi giá:

```python
assert calls_to("services") == calls_to("shop_hours") == calls_to("shop_status") == 0
assert calls_to("salon_memories") == 0
assert calls_to("rate_limits") == 3   # chỉ còn hạn mức tin nhắn: update, aggregate, insert
```

- [ ] **Step 2: Chạy test, phải qua.** Rồi tắt `fake_redis` và chạy lại: test phải hỏng, để chắc là nó đo thật. Bật lại.
- [ ] **Step 3: Commit** `test(agent): guard MongoDB calls per chat turn`

---

### Task 7: Bật Redis và sửa tài liệu

**Files:**
- Modify: `scripts/seed_services.py`, `.env.docker`, `.env.example`, `docker-compose.yml`, `main.py`, `app/core/config.py`, `CONTEXT.md`, `RUNBOOK.md`

- [ ] **Step 1: Bật trong container.** `.env.docker` thêm `REDIS_URL=redis://redis:6379/0`. Service `app` trong `docker-compose.yml` thêm `redis: {condition: service_started}` vào `depends_on`. Không dùng `service_healthy`: Redis hỏng thì app vẫn phải lên. Không thêm `ports:` cho `redis`. Service `redis` thêm `command: redis-server --save "" --appendonly no --maxmemory 128mb --maxmemory-policy volatile-lru`: không ghi dữ liệu khách xuống đĩa, đầy thì tự bỏ khoá ít dùng.
- [ ] **Step 2: Sửa lời ghi đã cũ.** Comment ở `docker-compose.yml` và `main.py` còn nói Redis dùng để chống tin trùng; đổi thành nhớ tạm dịch vụ, giờ mở cửa, bận/rảnh, trí nhớ khách và đếm lời gọi AI. Docstring của `RateLimitService` cũng sửa: không còn đúng là stack không có Redis. Docstring của `budget.py` ghi thêm là đếm bằng Redis, mất Redis thì đếm bằng MongoDB. Sửa cả cảnh báo `falling back to Mongo dedupe` trong `main.py`, comment cạnh `redis_url` trong `app/core/config.py` và comment `REDIS_URL` trong `.env.example`. Log lúc khởi động bỏ `url=settings.redis_url`, vì URL có thể chứa mật khẩu.
- [ ] **Step 3: Tài liệu.** `CONTEXT.md` dòng Redis: đang bật trong Docker, nhớ gì, bao lâu, hỏng thì sao. `RUNBOOK.md`: nạp dịch vụ bằng `docker compose exec app env PYTHONPATH=. python scripts/seed_services.py --overwrite`. Chạy từ máy host không tới được Redis, nên giá cũ có thể còn tối đa 10 phút; `seed_services.py` gọi `refresh_cache()` và in cảnh báo khi nhận `False`. Sửa thẳng trong MongoDB cũng vậy.
- [ ] **Step 3b: Test cảnh báo** trong `tests/test_service_catalog_cache.py`: `refresh_cache()` trả `False` khi `settings.redis_url = None` và khi `fake_redis.fail = True`, trả `True` khi Redis chạy.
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

- Giá và dịch vụ được sửa bằng script ở tiến trình khác, nên `distrust`/`_key_version` của app không thấy việc đó. Redis đứt mạng, hoặc app đang đọc dở đúng lúc nạp dịch vụ, thì giá cũ còn tối đa 10 phút; chạy lại lệnh nạp là hết. Lịch không bị ghi sai vì bước ghi đọc MongoDB.
- Redis chết giữa chừng: vài lần gọi đầu chờ tối đa khoảng 1 giây mỗi lần (tổng khoảng 2–3 giây), sau đó app bỏ qua Redis 30 giây rồi thử lại.
- Bộ đếm AI dùng cửa sổ cố định 1 giờ thay cho cửa sổ trượt: sát lúc chuyển giờ, khách có thể gọi tới gấp đôi trần. Redis khởi động lại, hoặc app đang nghỉ 30 giây và đếm tạm bằng MongoDB, thì cũng đếm lại từ đầu. Mỗi lần lệnh đếm hết giờ chờ, lời gọi đó được đếm tạm bằng MongoDB, nên khách đã chạm trần vẫn có thể lọt vài lời gọi. Trần này để chặn chi phí, không phải bảo mật.
- Sửa trí nhớ khách thẳng trong MongoDB: tối đa 30 phút sau bot mới thấy (TTL của khoá). Cần ngay, ví dụ khi khách yêu cầu xoá dữ liệu, thì xoá cả khoá `memory:<tên database>:<user_id>`. App khởi động lại không gặp giới hạn này: tiến trình mới không tin bất kỳ giá trị nào Redis còn giữ (token theo tiến trình), nên luôn nạp lại MongoDB ở lần đọc đầu.
- Sửa tên hoặc giá thẳng trong MongoDB (không qua lệnh nạp dịch vụ): tối đa 10 phút sau mọi đường hiển thị (AI, thẻ đề xuất, danh sách lịch, thông báo) mới thấy bản mới; bước ghi lịch thật vẫn kiểm MongoDB nên không đặt nhầm dịch vụ đã ngừng. Vì vậy luôn sửa qua lệnh nạp dịch vụ.
