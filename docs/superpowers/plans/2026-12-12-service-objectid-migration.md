# Service `ObjectId` Migration (`BaseDocument`) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Migrate the `Service` catalog primary key from manual string slugs to MongoDB `ObjectId` (`BaseDocument`) with an optional partial-unique `slug`, a fail-hard startup guard, a crash-safe idempotent live DB migration script, and fully updated backend/eval/test callers.

**Architecture:** `Service` inherits `BaseDocument` (`_id: PyObjectId`, `created_at`, `updated_at`) with `slug: Optional[str] = None` indexed by partial unique index `uniq_service_slug` (`{"slug": {"$type": "string"}}`) and exports pure-Python `canonical_service_id(sid)` (0 regexes). `ServiceRepository` overrides `create`/`update` to enforce Pydantic validation and prevent raw `"id"` poisoning, operates natively on `_id: ObjectId` with insert-only `upsert_many(..., overwrite=False) -> dict[str, str]`, and `scripts/migrate_service_ids.py` performs crash-safe maintenance-window cutover tracked in `db.migrations`.

**Tech Stack:** Python 3.12, FastAPI, Motor / PyMongo, Pydantic v2 (`PyObjectId`), LangGraph / LangChain, pytest, ruff, Vitest (Node `v24.23.0`).

**Spec:** `docs/superpowers/specs/2026-12-12-service-objectid-migration-design.md`

## Global Constraints

- **Spec authority:** `docs/superpowers/specs/2026-12-12-service-objectid-migration-design.md`.
- **Single canonical ID:** NO dual-read (`ObjectId` OR `slug`) fallback in `ServiceRepository`. All `service_ids` across `Appointment`, `Proposal`, `ServiceRef`, and agent artifacts are canonical lowercase 24-char hex `ObjectId` strings via `canonical_service_id`.
- **0-regex budget:** `app/agents/salon/**/*.py` MUST contain 0 regexes (`tests/test_regex_budget.py`).
- **Write Fence:** `app/agents/**` MUST NOT call `.create()`, `.cancel()`, `.reschedule()`, `.approve()`, `.create_from_intent()`, or `.append_next_request()` (`tests/test_write_fence.py`).
- **No silent production index drop:** `ensure_indexes()` MUST NOT drop `id_1`; dropping `id_1` happens ONLY via `drop_legacy_service_id_index()` inside `scripts/migrate_service_ids.py`, `tests/conftest.py:clean_db`, `evals/runner.py:reset_db`, and `scripts/test_live_10_turns.py:clear_database`.
- **Lint hygiene:** Newly created files (`scripts/migrate_service_ids.py`, `tests/test_migrate_service_ids.py`) and all `tests/salon/` files MUST exit 0 under `ruff check`. Pre-existing untouched violations in older files (`main.py`, `app/services/appointment.py`, etc.) are out of scope — ZERO new `ruff` errors may be introduced on modified lines.
- **No scope creep:** Do NOT add Admin Service REST CRUD routes, multi-tenant `shop_id`, Bug 1 prompt/search changes, or delete `TurnLedger.service_facts`.
- **Sequential pytest:** Backend suites share `chatbot_test_db` — always run pytest commands sequentially.
- **Frontend Node version:** Run frontend Vitest with `PATH="/home/henryb1/.nvm/versions/node/v24.23.0/bin:$PATH"`.
- **Workspace hygiene:** NEVER stage unrelated pre-existing uncommitted files (`CONTEXT.md`, `README.md`, `docs/superpowers/2026-12-12-service-objectid-bug1-review-for-gemini.md`, etc.).

## Review Focus

1. **Uppercase 24-hex ObjectId input (`"65F1..."`)** passed to `ServiceRepository.find_by_ids`, `ServiceCatalogService.get_many`, `describe_appointments`, `AppointmentService.create`/`reschedule`, `ProposalValidator`, `shared/context.py`, `verify.py`, `graph.py`, or `submit_proposal`: must normalize via `canonical_service_id` to lowercase `str(ObjectId(x))` and resolve cleanly (pinned in Tasks 1, 2, and 5).
2. **`ServiceRepository.create` / `update` raw-dict poisoning & `upsert_many(..., overwrite=False)`:** `repo.create({"slug": "  ", ...})` and `repo.update(sid, {"slug": ""})` MUST normalize blank slugs to `None` before Mongo write (no `E11000` on blank strings), `repo.create(svc.model_dump())` MUST NOT write stray `"id"` into MongoDB (which would break startup guard), invalid ranges MUST fail BEFORE insert, and `upsert_many(..., overwrite=False)` MUST preserve `_id` and Admin edits/`active=False` (pinned in Task 1).
3. **Mid-migration crash recovery (`db.migrations` marker stuck in `"in_progress"`):** re-running `migrate(..., apply=True)` must resolve slugs from already-migrated `services`, expire remaining `pending` proposals, clear `checkpoints`/`checkpoint_writes`, ensure `uniq_service_slug`, and flip marker to `"completed"`; a subsequent dry-run or `--apply` must report `0` expirations/deletions and leave newly created post-cutover `pending` proposals & `checkpoints` untouched (pinned in Task 3).
4. **Missing/orphan `service_id` on an existing appointment vs booking an inactive service:** `describe_appointments` MUST fail-soft (omit missing `ServiceRef`, emit canonical lowercase `ServiceRef.id`, never raise `UnknownServiceError`), whereas `AppointmentService.create()` / `duration_for()` given an inactive (`active=False`) service MUST raise `UnknownServiceError` (pinned in Tasks 1 & 2).
5. **Legacy `id_1` index or `"id"` field present on boot vs test/eval/live-script reset:** `verify_service_schema_migrated` MUST raise `RuntimeError` during `main.py` lifespan and `scripts/seed_services.py` (NOTE: `tests/test_startup.py` and `tests/test_checkpoint.py:125` boot `main.py` against `.env`'s `salon_booking` DB and intentionally fail until dev DB cutover in Task 5 Step 5b!), whereas `clean_db`, `evals/runner.py:reset_db`, and `scripts/test_live_10_turns.py:clear_database` MUST drop `id_1` before `ensure_indexes` (pinned in Tasks 1, 2, and 5).

---

## File Structure

| Task | Files Modified / Created | Responsibility |
|---|---|---|
| **Task 1** | `app/models/service.py`, `app/infrastructure/database.py`, `main.py`, `app/repositories/service.py`, `app/services/service_catalog.py`, `data/mock/services.json`, `tests/conftest.py`, `tests/test_service_catalog.py` | Core `Service(BaseDocument)` + `canonical_service_id`, partial unique `slug` index, startup guard, validated `ServiceRepository.create`/`update` + `_id`-native queries + `upsert_many(..., overwrite=False) -> dict[str, str]`, `ServiceCatalogService`, mock seed JSON, `clean_db` `id_1` drop, and full catalog TDD suite. |
| **Task 2** | `app/services/appointment.py`, `app/services/proposal_validator.py`, `app/agents/salon/subagents/service/tools.py`, `app/agents/salon/subagents/appointment/tools.py`, `app/agents/salon/shared/context.py`, `app/agents/salon/orchestrator/verify.py`, `app/agents/salon/orchestrator/graph.py`, `app/agents/salon/booking/lifecycle.py`, `evals/runner.py`, `scripts/seed_services.py`, `scripts/test_live_10_turns.py`, `scripts/smoke_native_booking.py`, `frontend/src/components/AppointmentCard.test.tsx`, `tests/evals/test_runner.py`, `tests/test_service_catalog.py` | Update all backend `str(service.id)` & `canonical_service_id` boundaries, fail-soft `describe_appointments`, eval runner, seed/smoke/live scripts (`drop_legacy_service_id_index` + `verify_service_schema_migrated`), frontend card test, and integration tests. |
| **Task 3** | `scripts/migrate_service_ids.py` (create), `tests/test_migrate_service_ids.py` (create) | Crash-safe, idempotent maintenance-window migration script with `db.migrations` marker, pre-flight guards (`approving` proposals, incomplete reserved `salon_turns` covering missing OR `None` `complete`, nullable `recovery`, orphan 24-hex IDs), dry-run post-cutover parity, and full unit tests including simulated mid-run crash recovery. |
| **Task 4** | `tests/salon/subagents/__init__.py`, `tests/test_service_durations.py`, `tests/test_proposal_validator.py`, `tests/test_api_flow.py`, `tests/test_socket_notifier.py`, `tests/test_telegram_notify.py` | Update shared subagent seed helpers (`seed_services` / `seed_mock_catalogue` returning `dict[str, str]`) and all 5 root backend test suites to real `ObjectId` IDs. |
| **Task 5** | 17 test files under `tests/salon/**` (`booking/`, `guard/`, `orchestrator/`, `shared/`, `subagents/`, `turn/`) | Migrate all remaining salon agent tests (including cross-file `request()` / `gel_at_10()` helpers and dynamic callables in `test_native_booking_flows.py`) + two-stage full verification gate (pre-cutover offline suite + post-cutover full suite after `salon_booking` backup & `--apply`). |

---

### Task 1: Core `Service(BaseDocument)` Schema, Indexes, Startup Guard, Repository & Catalog Service

**Files:**
- Modify: `app/models/service.py`
- Modify: `app/infrastructure/database.py`
- Modify: `main.py`
- Modify: `app/repositories/service.py`
- Modify: `app/services/service_catalog.py`
- Modify: `data/mock/services.json`
- Modify: `tests/conftest.py`
- Test: `tests/test_service_catalog.py`

**Interfaces:**
- Produces:
  - `canonical_service_id(sid: str) -> str` (`app/models/service.py`): returns `str(ObjectId(sid))` when `isinstance(sid, str) and ObjectId.is_valid(sid)` else `sid`.
  - `Service(BaseDocument)` (`app/models/service.py`): `id: Optional[PyObjectId]` (alias `"_id"`), `slug: Optional[str] = None` (blank/whitespace normalized to `None`), `category`, `name`, `aliases`, `price_min`, `price_max`, `duration_minutes`, `active`, `created_at`, `updated_at`.
  - `drop_legacy_service_id_index(db: AsyncIOMotorDatabase) -> bool` and `verify_service_schema_migrated(db: AsyncIOMotorDatabase) -> None` (`app/infrastructure/database.py`).
  - `ServiceRepository` (`app/repositories/service.py`): validated `create(data, *, session=None) -> Service` and `update(doc_id, update_data) -> Optional[Service]`, `find_by_service_id(service_id: str) -> Optional[Service]`, `find_by_ids(ids: Sequence[str]) -> Dict[str, Service]` (lowercase canonical keys), `find_by_slug(slug: str) -> Optional[Service]`, `find_active(category: Optional[ServiceCategory] = None) -> List[Service]` (sorted `(category, name)`), `upsert_many(services: Sequence[Service], *, overwrite: bool = False) -> Dict[str, str]`.
  - `ServiceCatalogService` (`app/services/service_catalog.py`): adds `get_by_slug(slug: str) -> Optional[Service]`, `get_many(ids: Sequence[str], *, active_only: bool = False) -> List[Service]`, `duration_for(ids: Sequence[str], *, active_only: bool = True) -> int`, `upsert_many(services: Sequence[Service], *, overwrite: bool = False) -> Dict[str, str]`.

- [ ] **Step 1: Write failing tests in `tests/test_service_catalog.py`**

Update `tests/test_service_catalog.py` keeping all 13 existing `test_search_table` cases and adding:
1. `test_service_inherits_base_document_and_normalizes_blank_slug`: `Service(slug="  ", category="nail", name="Test", price_min=10000, price_max=10000, duration_minutes=30)` has `slug is None`, `isinstance(svc.id, ObjectId)`, and `canonical_service_id(str(svc.id).upper()) == str(svc.id)`.
2. `test_admin_crud_via_repository_validates_normalizes_and_allows_null_slugs`:
   - `repo.create({"slug": "  ", "category": "nail", "name": "A", "price_min": 50000, "price_max": 50000, "duration_minutes": 30})` and a second `repo.create({"slug": "", ...})` both succeed (no `E11000`), stored Mongo docs have `"slug": None` and NO `"id"` field!
   - `repo.create(Service(slug="s1", ...).model_dump())` (even without `by_alias=True`) does NOT store stray `"id"` in MongoDB.
   - `repo.create({"category": "nail", "name": "Bad", "price_min": 50000, "price_max": 50000, "duration_minutes": 40})` raises `ValidationError` and inserts 0 docs.
   - `repo.update(str(s1.id), {"slug": "  ", "price_min": 60000, "price_max": 60000})` writes `"slug": None` to MongoDB; `repo.delete(str(s1.id))` returns `True`.
   - Creating a duplicate non-null `"slug"` raises `DuplicateKeyError`.
3. `test_upsert_many_preserves_oid_and_respects_overwrite_flag`:
   - First `ids1 = await catalog.upsert_many(services)` returns `dict[str, str]` (len 11, all valid ObjectId strings).
   - Admin updates `"nail-son-gel"` to `price_min=200000, active=False`.
   - Second `ids2 = await catalog.upsert_many(services)` (`overwrite=False`) returns `ids2 == ids1` and preserves `price_min == 200000, active is False`.
   - Third `ids3 = await catalog.upsert_many(services, overwrite=True)` keeps `ids3 == ids1` (same `_id`!) while restoring `price_min == 120000, active is True`.
4. `test_lookup_rejects_legacy_slugs_normalizes_uppercase_oid_and_sorts_active`:
   - `await catalog.get("nail-son-gel")` is `None`; `await catalog.get_many(["nail-son-gel"])` raises `UnknownServiceError`.
   - `await catalog.get_many([gel_id.upper()])` returns `[gel_service]`.
   - `await catalog.list()` is sorted by `(s.category, s.name)`.
5. `test_duration_for_rejects_inactive_service_by_default`:
   - Deactivate one service; `await catalog.duration_for([sid])` raises `UnknownServiceError`, while `await catalog.get(sid)` and `await catalog.get_many([sid])` still return it.
6. `test_verify_service_schema_migrated_and_drop_legacy_index`:
   - Empty DB passes `verify_service_schema_migrated(test_db)` and `drop_legacy_service_id_index(test_db)` returns `False`.
   - Creating index `("id", 1)` unique OR inserting raw doc `{"id": "legacy"}` causes `verify_service_schema_migrated(test_db)` to raise `RuntimeError`.
   - `drop_legacy_service_id_index(test_db)` drops `id_1` and returns `True` once, then `False`.

- [ ] **Step 2: Run `tests/test_service_catalog.py` to verify RED failures**

Run: `.venv/bin/pytest tests/test_service_catalog.py -v`
Expected: FAIL on new imports/fields.

- [ ] **Step 3: Implement core schema, indexes, startup guard, repository, catalog service, seed JSON, and `clean_db`**

1. **`app/models/service.py`**:
   - Add `canonical_service_id(sid: str) -> str`: `return str(ObjectId(sid)) if isinstance(sid, str) and ObjectId.is_valid(sid) else sid`.
   - Subclass `BaseDocument`; replace `id: str` with `slug: Optional[str] = None`; add `@field_validator("slug", mode="before")` stripping whitespace (`"" -> None`); keep `_validate_ranges`.
2. **`app/infrastructure/database.py`**:
   - In `ensure_indexes(db)`: replace `create_index("id", unique=True)` with `create_index("slug", unique=True, name="uniq_service_slug", partialFilterExpression={"slug": {"$type": "string"}})` and keep `create_index("active")`.
   - Add `async def drop_legacy_service_id_index(db: AsyncIOMotorDatabase) -> bool`: check `if "services" not in await db.list_collection_names(): return False`, inspect `await db["services"].index_information()`, drop any index where `list(info.get("key", [])) == [("id", 1)]`, return `True` if dropped else `False`.
   - Add `async def verify_service_schema_migrated(db: AsyncIOMotorDatabase) -> None`: if `"services"` in `await db.list_collection_names()`, check `index_information()` for `key == [("id", 1)]` and `await db["services"].find_one({"id": {"$exists": True}}, {"_id": 1})`; raise `RuntimeError(...)` referencing `scripts/migrate_service_ids.py` if either exists.
3. **`main.py`**: Inside `lifespan` immediately before `await ensure_indexes(app.state.db)` (`line 40-41`), import and call `await verify_service_schema_migrated(app.state.db)`. *(Note: `tests/test_startup.py` and `tests/test_checkpoint.py:125` boot `main.py` against `.env`'s `salon_booking` DB and intentionally fail until dev DB cutover in Task 5 Step 5b.)*
4. **`app/repositories/service.py`**:
   - Override `create(self, data: Dict, *, session=None) -> Service`: copy `data`, if `"id"` in copy and `"_id"` not in copy pop `"id"` into `"_id"` (avoiding stray `"id"` field if caller passed `model_dump()` without `by_alias=True`), validate `svc = Service(**cleaned)`, build `doc = svc.model_dump(by_alias=True)` with `created_at`/`updated_at = now_utc()`, `insert_one(doc, session=session)`, return `Service(**doc)`.
   - Override `update(self, doc_id: str, update_data: Dict) -> Optional[Service]`: return `None` if not `ObjectId.is_valid(doc_id)`; copy `update_data`, strip `"id"` / `"_id"`, normalize `"slug"` (strip whitespace, `"" -> None`) if present; if any of `duration_minutes`, `price_min`, `price_max` are in `cleaned`, load existing doc and validate merged fields via `Service(**merged)` before writing; delegate to `super().update(doc_id, cleaned)`.
   - `find_by_service_id(self, service_id: str) -> Optional[Service]`: `return await self.get_by_id(service_id)`.
   - `find_by_ids(self, ids: Sequence[str]) -> Dict[str, Service]`: convert valid ObjectId strings (`ObjectId(i)`), return `{str(doc["_id"]): Service(**doc) for doc in docs}`.
   - `find_by_slug(self, slug: str) -> Optional[Service]`: `find_one({"slug": slug})`.
   - `find_active(self, category: Optional[ServiceCategory] = None) -> List[Service]`: `.sort([("category", 1), ("name", 1)])`.
   - `upsert_many(self, services: Sequence[Service], *, overwrite: bool = False) -> Dict[str, str]`: implement exact `$setOnInsert` / `$set` split from Spec §4.3 (`"slug"` ONLY in `$setOnInsert` when filtering by `{"slug": service.slug}` for MongoDB SERVER-37124 compliance), using `find_one_and_update(..., upsert=True, return_document=ReturnDocument.AFTER)`, returning `{(doc.get("slug") or str(doc["_id"])): str(doc["_id"])}`.
5. **`app/services/service_catalog.py`**:
   - Add `get_by_slug(self, slug: str) -> Optional[Service]`.
   - Update `get_many(self, ids: Sequence[str], *, active_only: bool = False) -> List[Service]` using `canonical_service_id(service_id)`, raising `UnknownServiceError` if missing or (`active_only and not service.active`).
   - Update `duration_for(self, ids: Sequence[str], *, active_only: bool = True) -> int` calling `await self.get_many(ids, active_only=active_only)`.
   - Update `upsert_many(self, services: Sequence[Service], *, overwrite: bool = False) -> Dict[str, str]`.
6. **`data/mock/services.json`**: Rename `"id"` -> `"slug"` on all 11 entries.
7. **`tests/conftest.py`**: In `clean_db(test_db)` right before `await ensure_indexes(test_db)`, call `await drop_legacy_service_id_index(test_db)`.

- [ ] **Step 4: Run `tests/test_service_catalog.py` and verify 0 new lint errors**

Run:
```bash
.venv/bin/pytest tests/test_service_catalog.py tests/test_regex_budget.py tests/test_write_fence.py -v
.venv/bin/ruff check app/models/service.py app/infrastructure/database.py app/repositories/service.py app/services/service_catalog.py tests/test_service_catalog.py
```
Expected: All tests PASS; 0 new `ruff` errors on modified lines (clean any errors in modified files where trivial, without churning unrelated lines in `main.py`).

- [ ] **Step 5: Commit Task 1**

```bash
git add app/models/service.py app/infrastructure/database.py main.py app/repositories/service.py app/services/service_catalog.py data/mock/services.json tests/conftest.py tests/test_service_catalog.py
git commit -m "refactor(service): migrate Service model and repository to BaseDocument ObjectId with partial unique slug"
```

---

### Task 2: Backend Callers, `describe_appointments` Fail-Soft, Evals, Scripts & Frontend Test

**Files:**
- Modify: `app/services/appointment.py`
- Modify: `app/services/proposal_validator.py`
- Modify: `app/agents/salon/subagents/service/tools.py`
- Modify: `app/agents/salon/subagents/appointment/tools.py`
- Modify: `app/agents/salon/shared/context.py`
- Modify: `app/agents/salon/orchestrator/verify.py`
- Modify: `app/agents/salon/orchestrator/graph.py`
- Modify: `app/agents/salon/booking/lifecycle.py`
- Modify: `evals/runner.py`
- Modify: `scripts/seed_services.py`
- Modify: `scripts/test_live_10_turns.py`
- Modify: `scripts/smoke_native_booking.py`
- Modify: `frontend/src/components/AppointmentCard.test.tsx`
- Test: `tests/evals/test_runner.py`, `tests/test_service_catalog.py`, `tests/test_live_script.py`

**Interfaces:**
- Consumes: Task 1's `canonical_service_id`, `Service(BaseDocument)`, `ServiceRepository.find_by_ids`, `ServiceCatalogService.upsert_many(..., overwrite=...) -> dict[str, str]`, `drop_legacy_service_id_index`, `verify_service_schema_migrated`.
- Produces: Canonical `str(service.id)` serialization and `canonical_service_id` normalization across all backend/agent/eval callers, fail-soft `describe_appointments` emitting canonical lowercase `ServiceRef.id`, `--overwrite` + startup guard on `scripts/seed_services.py`, and `drop_legacy_service_id_index` on `evals/runner.py` & `scripts/test_live_10_turns.py`.

- [ ] **Step 1: Write failing tests for fail-soft `describe_appointments`, inactive booking rejection, and `evals/runner.py` `_id` resolution**

1. In `tests/evals/test_runner.py`: update lines `44` and `123` (`service["id"]` -> `str(service["_id"])`), and add a test confirming `reset_db(test_db)` drops a pre-existing legacy `id_1` index and seeds all 11 services cleanly (Review Focus #5).
2. In `tests/test_service_catalog.py` (append 2 focused integration tests):
   - `test_describe_appointments_is_fail_soft_and_canonicalizes_uppercase_oid`: seed `"nail-son-gel"`, construct an appointment with `service_ids=[gel_id.upper(), str(ObjectId())]`, call `describe_appointments(catalog, [appt])`, assert `details[0].services == [ServiceRef(id=gel_id, name="Sơn gel")]` (canonical lowercase `id`, orphan omitted, no `UnknownServiceError`) (Review Focus #1 & #4).
   - `test_appointment_create_rejects_inactive_service_and_normalizes_uppercase_oid`: create with `[gel_id.upper()]` persists lowercase `appt.service_ids == [gel_id]`; deactivate `"nail-son-gel"` -> `AppointmentService(test_db).create(..., service_ids=[gel_id])` raises `UnknownServiceError` (Review Focus #1 & #4).

- [ ] **Step 2: Run the focused tests to verify RED failures**

Run:
```bash
.venv/bin/pytest tests/evals/test_runner.py tests/test_service_catalog.py -k "describe_appointments or rejects_inactive or runner" -v
```
Expected: FAIL (`describe_appointments` raises `UnknownServiceError` via `get_many`; `evals/runner.py` reads `doc["id"]`).

- [ ] **Step 3: Update all backend callers, eval runner, scripts, and frontend test**

1. **`app/services/appointment.py:69-80, 134-146, 265-276`**:
   - In `describe_appointments`: `by_id = await catalog.repo.find_by_ids(all_ids)` (fail-soft); for each `sid` in `appt.service_ids`, `canonical = canonical_service_id(sid)` and look up `by_id.get(canonical)` -> emit `ServiceRef(id=canonical, name=service.name)`.
   - In `AppointmentService.create` & `reschedule`: when `service_ids is not None`, normalize `[canonical_service_id(s) for s in service_ids]` before `duration_for` and `_create_booked`.
2. **`app/services/proposal_validator.py:85-91, 126, 133`**:
   - Normalize `selected` and `ids` via `canonical_service_id` before `find_by_ids` and `catalog[sid]` lookups.
3. **`app/agents/salon/subagents/service/tools.py:22, 33`**:
   - `_view(service)`: `"id": str(service.id)`.
   - `make_service_tools`: `active_ids = [str(service.id) for service in await catalog.list()]`.
4. **`app/agents/salon/subagents/appointment/tools.py:207-218`**:
   - Canonicalize `selected_service_id` via `canonical_service_id`; set `service_matches = [{"id": str(s.id), "name": s.name} for s in found]` and `found_ids = {str(s.id) for s in found}`.
5. **`app/agents/salon/shared/context.py:144-160, 174`**:
   - Simplify `_service_names` to `found = await catalog.repo.find_by_ids(ids); return {sid: svc.name for sid, svc in found.items()}`.
   - In `_appointment_view` (`line 174`): look up `names_by_id[canonical_service_id(sid)]` when `canonical_service_id(sid) in names_by_id`.
6. **`app/agents/salon/orchestrator/verify.py:194-197, 279, 286`** & **`app/agents/salon/orchestrator/graph.py:134-135, 233-234`**:
   - Canonicalize service IDs via `canonical_service_id` before dict lookup into `find_by_ids` results.
7. **`app/agents/salon/booking/lifecycle.py:218-233, 287-288, 307, 713`**:
   - At `submit_proposal` (`line 713`): normalize `sids = [canonical_service_id(s) for s in (service_ids or [])]` (before `intent_id` hashing!).
   - Canonicalize lookups in `_services_grounded` (`lines 218-233`), `_service_names` (`lines 287-288`), and `format_expired_drop_notice` (`line 307`).
8. **`evals/runner.py:91-143`**:
   - In `reset_db(db)`: call `await drop_legacy_service_id_index(db)` before `await ensure_indexes(db)`.
   - In `prepare`: `ids = {doc["name"]: str(doc["_id"]) async for doc in db["services"].find({}, {"name": 1})}`.
   - In `_service_names`: `{str(doc["_id"]): doc["name"] async for doc in db["services"].find({}, {"name": 1})}`.
9. **`scripts/seed_services.py`**:
   - Add `argparse` `--overwrite` flag (`action="store_true"`).
   - Call `await verify_service_schema_migrated(db)` BEFORE `await ensure_indexes(db)`.
   - Capture `seeded = await ServiceCatalogService(db).upsert_many(services, overwrite=args.overwrite)` and print `f"Đã nạp {len(seeded)} dịch vụ"`.
10. **`scripts/test_live_10_turns.py:102, 119-120`**:
    - Call `await drop_legacy_service_id_index(db)` before `await ensure_indexes(db)` in `clear_database`.
    - Capture `seeded = await ServiceCatalogService(db).upsert_many(services, overwrite=True)` and print `f"  - đã nạp {len(seeded)} dịch vụ"`.
11. **`scripts/smoke_native_booking.py:95-108`**:
    - Construct `Service(slug="nail-son-gel", ...)`, capture `ids = await ServiceCatalogService(db).upsert_many([...], overwrite=True)`, assert `proposal["service_ids"] == [ids["nail-son-gel"]]`.
12. **`frontend/src/components/AppointmentCard.test.tsx:20`**:
    - Change `{ id: "toc-nhuom", name: "Nhuộm" }` -> `{ id: "65f1a2b3c4d5e6f708192a3b", name: "Nhuộm" }`.

- [ ] **Step 4: Run focused backend + frontend tests and verify 0 new lint errors**

Run sequentially:
```bash
.venv/bin/pytest tests/evals/ tests/test_service_catalog.py tests/test_live_script.py tests/test_regex_budget.py tests/test_write_fence.py -v
PATH="/home/henryb1/.nvm/versions/node/v24.23.0/bin:$PATH" npm --prefix frontend test -- --run src/components/AppointmentCard.test.tsx
```
Expected: All backend & frontend tests PASS; 0 new `ruff` errors on modified lines (`app/agents/salon/` files 100% ruff-clean).

- [ ] **Step 5: Commit Task 2**

```bash
git add app/services/appointment.py app/services/proposal_validator.py app/agents/salon/subagents/service/tools.py app/agents/salon/subagents/appointment/tools.py app/agents/salon/shared/context.py app/agents/salon/orchestrator/verify.py app/agents/salon/orchestrator/graph.py app/agents/salon/booking/lifecycle.py evals/runner.py scripts/seed_services.py scripts/test_live_10_turns.py scripts/smoke_native_booking.py frontend/src/components/AppointmentCard.test.tsx tests/evals/test_runner.py tests/test_service_catalog.py
git commit -m "refactor(callers): serialize and canonicalize Service ObjectIds across backend, evals, and scripts"
```

---

### Task 3: Crash-Safe Idempotent Migration Script (`scripts/migrate_service_ids.py`)

**Files:**
- Create: `scripts/migrate_service_ids.py`
- Create: `tests/test_migrate_service_ids.py`

**Interfaces:**
- Consumes: `drop_legacy_service_id_index`, `ensure_indexes`, `verify_service_schema_migrated` from `app/infrastructure/database.py`; `now_utc` from `app/core/clock.py`; `settings` from `app/core/config.py`.
- Produces:
  - `MIGRATION_ID = "2026-12-12-service-objectid"` (`scripts/migrate_service_ids.py`).
  - `async def migrate(db: AsyncIOMotorDatabase, *, apply: bool = False, allow_unresolved: bool = False) -> dict`.
  - CLI: `PYTHONPATH=. .venv/bin/python scripts/migrate_service_ids.py --db <db_name> [--apply] [--allow-unresolved]`.

- [ ] **Step 1: Write failing unit tests in `tests/test_migrate_service_ids.py`**

Create `tests/test_migrate_service_ids.py` (accounting for `clean_db` pre-creating `uniq_service_slug` and proposal unique indexes — use distinct `assembly_key`/`commit_turn_id` values on seeded proposals):
1. `test_dry_run_makes_zero_mutations`: drop `uniq_service_slug`, create legacy `id_1` unique index, insert 2 legacy `services` docs (`"id": "nail-son-gel"`, `"toc-nhuom"`), 1 `appointment` (`service_ids: ["nail-son-gel"]`), 1 `pending` proposal (`recovery: None` to pin nullable recovery!) + 1 `approved` proposal with `service_ids`, `recovery.request.service_ids`, and `recovery.request.next_requests[0].service_ids`, plus 1 doc each in `checkpoints` & `checkpoint_writes`. Run `await migrate(test_db, apply=False)`. Assert planned counts (`services=2, appointments=1, proposals=2, expired_pending=1, checkpoints_deleted=1, checkpoint_writes_deleted=1`) AND zero mutations to any collection or index.
2. `test_apply_migrates_all_collections_drops_legacy_index_and_is_strictly_idempotent`:
   - Run `res1 = await migrate(test_db, apply=True)`.
   - Assert `id_1` dropped, `uniq_service_slug` exists, `await verify_service_schema_migrated(test_db)` passes, `services` docs have `slug` + `created_at` + `updated_at` and NO `"id"`, `appointments.service_ids` rewritten to `str(_id)`, `proposals` top-level + `recovery.request` + `next_requests` rewritten, `pending` proposal marked `"expired"`, `approved` proposal keeps unchanged `assembly_key`, `checkpoints` & `checkpoint_writes` empty, `db.migrations` marker has `status == "completed"`.
   - Insert 2 new post-cutover `slug=None` services (proving no `E11000`), 1 new `pending` proposal, and 1 new `checkpoints` doc.
   - Run dry-run `res_dry = await migrate(test_db, apply=False)` AND `res2 = await migrate(test_db, apply=True)`: assert BOTH report `services=0, appointments=0, proposals=0, expired_pending=0, checkpoints_deleted=0, checkpoint_writes_deleted=0`, and the post-cutover `pending` proposal & `checkpoints` doc remain untouched!
3. `test_preflight_guards_block_approving_incomplete_turns_conflicts_and_unresolved_ids`:
   - `status == "approving"` proposal -> raises `ValueError` before any writes.
   - Incomplete reserved `salon_turns` with missing `"complete"` AND with explicit `"complete": None` (`{"turn_id": "t1", "request": {"action": "message"}, "complete": None}`) -> both raise `ValueError` before any writes.
   - Unresolved slug (`"deleted-svc"`) AND orphan 24-hex ObjectId (`str(ObjectId())` not in `db.services`) -> raise `ValueError` when `allow_unresolved=False`; succeed when `allow_unresolved=True` leaving unresolved IDs untouched.
   - Conflicting `"id"` vs `"slug"` on one service doc OR duplicate slug across two service docs -> raises `ValueError`.
4. `test_crash_recovery_resumes_when_marker_is_in_progress`:
   - Simulate mid-migration crash: `services` already has `"slug"` (no `"id"`), `appointments` still has a legacy slug, `uniq_service_slug` dropped, `db.migrations` has `{"_id": MIGRATION_ID, "status": "in_progress"}`, stale `checkpoints` doc and `pending` proposal remain (Review Focus #3).
   - Run `res = await migrate(test_db, apply=True)`: assert `res["resumed"] is True`, `appointments` slug rewritten via `slug_to_oid` built from `doc["slug"]`, `pending` expired, `checkpoints` cleared, `uniq_service_slug` restored, and `db.migrations` marker flipped to `"completed"`.

- [ ] **Step 2: Run `tests/test_migrate_service_ids.py` to verify RED failure**

Run: `.venv/bin/pytest tests/test_migrate_service_ids.py -v`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement `scripts/migrate_service_ids.py`**

Implement `MIGRATION_ID`, `_rewrite_ids(sids, slug_to_oid, existing_oids)`, `migrate(db, *, apply=False, allow_unresolved=False) -> dict`, and `argparse` CLI (`--db`, `--apply`, `--allow-unresolved`) following Spec §4.6:
1. Pre-flight guards:
   - `db.proposals.count_documents({"status": "approving"}) > 0` -> `ValueError`
   - `db.salon_turns.count_documents({"request": {"$ne": None}, "$or": [{"complete": {"$exists": False}}, {"complete": None}]}) > 0` -> `ValueError`
   - Scan `db.services`: populate `slug_to_oid` using `doc.get("id") if "id" in doc else doc.get("slug")` after conflict/duplicate checks; build `existing_oids = {str(doc["_id"])}`.
   - Scan `db.appointments` & `db.proposals` (safely handling nullable `recovery`: `(doc.get("recovery") or {})`, `(recovery.get("request") or {})`, `(req.get("next_requests") or [])`).
   - Fail fast on non-empty `unresolved` unless `allow_unresolved=True`.
2. Work detection & dry-run parity:
   - `resuming = bool(marker and marker.get("status") == "in_progress")`
   - `has_legacy_work = bool(service_updates or appointment_updates or proposal_updates or legacy_index)`
   - `will_cutover = has_legacy_work or resuming`
   - Only count `expired_pending` / `checkpoints_deleted` / `checkpoint_writes_deleted` when `will_cutover` is `True` (0 otherwise, in both dry-run and apply!).
3. Crash-safe apply order (when `apply=True and will_cutover`):
   - Mark `db.migrations` `status="in_progress"`
   - Expire `pending` proposals & clear `checkpoints` / `checkpoint_writes` FIRST
   - Drop legacy `id_1` index via `drop_legacy_service_id_index(db)`
   - Apply `services`, `appointments`, `proposals` rewrites
   - Call `await ensure_indexes(db)`
   - Mark `db.migrations` `status="completed"`
4. When `apply=True and not will_cutover`: call `await ensure_indexes(db)` only, 0 mutations.

- [ ] **Step 4: Run `tests/test_migrate_service_ids.py` and `ruff check`**

Run:
```bash
.venv/bin/pytest tests/test_migrate_service_ids.py -v
.venv/bin/ruff check scripts/migrate_service_ids.py tests/test_migrate_service_ids.py
```
Expected: All tests PASS, `ruff check` exits 0 (0 errors).

- [ ] **Step 5: Commit Task 3**

```bash
git add scripts/migrate_service_ids.py tests/test_migrate_service_ids.py
git commit -m "feat(migration): add crash-safe idempotent scripts/migrate_service_ids.py with tests"
```

---

### Task 4: Migrate Subagent Seed Helpers & Root Backend Test Suites

**Files:**
- Modify: `tests/salon/subagents/__init__.py`
- Modify: `tests/test_service_durations.py`
- Modify: `tests/test_proposal_validator.py`
- Modify: `tests/test_api_flow.py`
- Modify: `tests/test_socket_notifier.py`
- Modify: `tests/test_telegram_notify.py`

**Interfaces:**
- Consumes: Task 1 `Service(slug=...)`, `ServiceCatalogService.upsert_many(..., overwrite=True) -> dict[str, str]`.
- Produces: `seed_services(db) -> dict[str, str]` and `seed_mock_catalogue(db) -> dict[str, str]` in `tests/salon/subagents/__init__.py` (and `seed_services(db) -> dict[str, str]` in `tests/test_service_durations.py`, imported by `tests/test_proposal_validator.py:11`).

- [ ] **Step 1: Update `tests/salon/subagents/__init__.py` seed helpers**

- `seed_services(db) -> dict[str, str]`: replace `id=...` with `slug=...` and `return await ServiceCatalogService(db).upsert_many([...], overwrite=True)`.
- `seed_mock_catalogue(db) -> dict[str, str]`: `return await ServiceCatalogService(db).upsert_many([Service(**row) for row in rows], overwrite=True)`.

- [ ] **Step 2: Update the 5 root backend test suites to real `ObjectId` IDs**

- `tests/test_service_durations.py`: update `seed_services(db)` (`lines 33-43`) to use `slug=...` and `return await catalog.upsert_many(..., overwrite=True)`; capture `ids = await seed_services(test_db)` in every test and replace hardcoded slugs with `ids["toc-nhuom"]`, `ids["nail-son-gel"]`, `ids["toc-goi-say"]`; update `test_db.services.update_one({"id": "toc-nhuom"}, ...)` -> `{"slug": "toc-nhuom"}`.
- `tests/test_proposal_validator.py`: capture `ids = await seed_services(test_db)` (imported from `tests/test_service_durations.py:11`) and replace hardcoded slugs + `update_one({"id": ...})` -> `{"slug": ...}` and nonexistent IDs with `str(ObjectId())`.
- `tests/test_api_flow.py`: replace `Service(id="nail-son-gel", ...)` with `Service(slug="nail-son-gel", ...)` and capture `ids = await catalog.upsert_many([...], overwrite=True)`.
- `tests/test_socket_notifier.py` & `tests/test_telegram_notify.py`: replace `Service(id=...)` with `Service(slug=...)` and use returned `str(_id)` (clean pre-existing `C408` at `tests/test_socket_notifier.py:30` if touched so `ruff check` exits 0).

- [ ] **Step 3: Run all root backend test suites sequentially + `ruff check`**

Run:
```bash
.venv/bin/pytest tests/test_service_durations.py tests/test_proposal_validator.py tests/test_api_flow.py tests/test_socket_notifier.py tests/test_telegram_notify.py -v
.venv/bin/ruff check tests/salon/subagents/__init__.py tests/test_service_durations.py tests/test_proposal_validator.py tests/test_api_flow.py tests/test_socket_notifier.py tests/test_telegram_notify.py
```
Expected: All tests PASS, `ruff check` exits 0.

- [ ] **Step 4: Commit Task 4**

```bash
git add tests/salon/subagents/__init__.py tests/test_service_durations.py tests/test_proposal_validator.py tests/test_api_flow.py tests/test_socket_notifier.py tests/test_telegram_notify.py
git commit -m "test(catalog): update subagent seed helpers and root backend test suites to Service ObjectIds"
```

---

### Task 5: Migrate Salon Agent Tests (`tests/salon/**`) & Two-Stage Full Verification Gate

**Files:**
- Modify (17 test files):
  - `tests/salon/booking/test_contracts.py`
  - `tests/salon/booking/test_lifecycle.py`
  - `tests/salon/booking/test_submit_proposal.py`
  - `tests/salon/booking/test_validator_and_repo.py`
  - `tests/salon/guard/test_templates.py`
  - `tests/salon/orchestrator/test_decide.py`
  - `tests/salon/orchestrator/test_graph.py`
  - `tests/salon/orchestrator/test_middleware.py`
  - `tests/salon/orchestrator/test_tool_rules.py`
  - `tests/salon/orchestrator/test_verify.py`
  - `tests/salon/shared/test_artifacts.py`
  - `tests/salon/shared/test_context.py`
  - `tests/salon/subagents/test_appointment.py`
  - `tests/salon/subagents/test_dispatch.py`
  - `tests/salon/subagents/test_service.py`
  - `tests/salon/turn/test_native_booking_flows.py`
  - `tests/salon/turn/test_run.py`

**Interfaces:**
- Consumes: Task 4's `seed_services(db) -> dict[str, str]` and `seed_mock_catalogue(db) -> dict[str, str]`.
- Produces: Zero remaining legacy slug `Service(id=...)` / hardcoded slug `service_ids` across `tests/salon/**`; full green pre-cutover verification gate and dry-run report on `salon_booking`.

- [ ] **Step 1: Update pure unit tests (no DB) to realistic 24-hex ObjectId strings**

Update `tests/salon/booking/test_contracts.py`, `tests/salon/guard/test_templates.py`, `tests/salon/orchestrator/test_tool_rules.py` (keep invariant schema check verifying an active service's ObjectId does not leak into orchestrator tool schemas), and `tests/salon/shared/test_artifacts.py`.

- [ ] **Step 2: Update DB-backed salon tests (13 files) and shared cross-file helpers**

Pay explicit attention to these cross-file helpers and lines:
1. `tests/salon/booking/test_lifecycle.py` & `tests/salon/orchestrator/test_graph.py`:
   - `test_lifecycle.py:38-46` defines `request(name, hour, ...)` (imported by `test_graph.py:349, 356, 582, 589`!). Add `service_ids: list[str] | None = None` param (defaulting to `[]` or passed `ids["blk-45"]`) and pass `ids["blk-45"]` in both `test_lifecycle.py` and `test_graph.py` (`lines 349, 356, 379, 387, 454, 462, 466, 582, 589`).
2. `tests/salon/booking/test_submit_proposal.py`:
   - Replace `Service(id="nail-off", ...)` (`line 277`) with `Service(slug="nail-off", ...)`, `update_one({"id": "nail-son-gel"}, ...)` (`line 674`) with `{"slug": "nail-son-gel"}`, capture `ids = await seed_mock_catalogue(test_db)` / `await seed_services(test_db)`.
   - Add an uppercase 24-hex `submit_proposal(..., service_ids=[ids["nail-son-gel"].upper()])` assertion verifying canonical lowercase grounding & persistence (Review Focus #1).
3. `tests/salon/booking/test_validator_and_repo.py`, `tests/salon/orchestrator/test_decide.py`, `tests/salon/orchestrator/test_middleware.py`, `tests/salon/orchestrator/test_verify.py`: capture `ids` from seed helpers and replace hardcoded slugs.
4. `tests/salon/shared/test_context.py`: replace `Service(id=...)` (`lines 37, 39`) with `Service(slug=...)`, AND update `[HAIR.id]` (`lines 191-192, 294-295`) -> `[str(HAIR.id)]`.
5. `tests/salon/subagents/test_service.py`: replace `Service(id="toc-cu", ...)` (`line 28`) with `Service(slug="toc-cu", ...)`, update `{service.id ...}` (`line 33`) -> `{str(service.id) ...}`, and `payload["service"]["id"] == "toc-nhuom"` (`line 40`) -> `ids["toc-nhuom"]`.
6. `tests/salon/subagents/test_appointment.py` & `tests/salon/subagents/test_dispatch.py`: capture `ids` from seed helpers.
7. `tests/salon/turn/test_run.py` & `tests/salon/turn/test_native_booking_flows.py`:
   - `test_run.py:809-812` defines `gel_at_10(db, user)` (imported by `test_native_booking_flows.py:184, 215`!): resolve `svc = await ServiceCatalogService(db).get_by_slug("nail-son-gel")` and pass `service_ids=[str(svc.id)]`.
   - `test_native_booking_flows.py:210`: assert against `str(svc.id)` (not `"nail-son-gel"`).
   - `test_native_booking_flows.py:243, 296, 343` (where `run_scenario` / `smoke_flow` wipes and re-seeds `"services"` with fresh ObjectIds!): replace static `tool_call("propose_book", ...)` replies with a callable reply (per `ScriptedChatModel` in `tests/fakes.py:10-11, 98-99, 107-108`) that reads the dynamic `id` from `service_task`'s `ToolMessage.artifact["results"][0]["result"]["services"][0]["id"]`.

- [ ] **Step 3: Run `tests/salon/` and `ruff check tests/salon/`**

Run:
```bash
.venv/bin/pytest tests/salon/ -q
.venv/bin/ruff check tests/salon/
```
Expected: All `tests/salon/` tests PASS, `ruff check tests/salon/` exits 0.

- [ ] **Step 4: Commit Task 5**

```bash
git add tests/salon/booking/test_contracts.py tests/salon/booking/test_lifecycle.py tests/salon/booking/test_submit_proposal.py tests/salon/booking/test_validator_and_repo.py tests/salon/guard/test_templates.py tests/salon/orchestrator/test_decide.py tests/salon/orchestrator/test_graph.py tests/salon/orchestrator/test_middleware.py tests/salon/orchestrator/test_tool_rules.py tests/salon/orchestrator/test_verify.py tests/salon/shared/test_artifacts.py tests/salon/shared/test_context.py tests/salon/subagents/test_appointment.py tests/salon/subagents/test_dispatch.py tests/salon/subagents/test_service.py tests/salon/turn/test_native_booking_flows.py tests/salon/turn/test_run.py
git commit -m "test(salon): migrate all salon agent test suites to canonical Service ObjectIds"
```

- [ ] **Step 5a: Pre-Cutover Full Offline Verification Gate & Dev DB Dry-Run**

Run sequentially (excluding only `tests/test_startup.py` and `tests/test_checkpoint.py::test_lifespan_installs_a_checkpointer_in_the_app_db_and_forgets_it_on_shutdown` which intentionally test `main.py` lifespan against `.env`'s not-yet-migrated `salon_booking` DB):
```bash
.venv/bin/pytest --ignore=tests/test_startup.py -k "not test_lifespan_installs_a_checkpointer_in_the_app_db_and_forgets_it_on_shutdown" -q
.venv/bin/python scripts/eval_langfuse.py validate
PATH="/home/henryb1/.nvm/versions/node/v24.23.0/bin:$PATH" npm --prefix frontend test -- --run src/components/AppointmentCard.test.tsx
PYTHONPATH=. .venv/bin/python scripts/migrate_service_ids.py --db salon_booking
```
Expected:
- Entire pre-cutover backend suite (including `test_live_script.py`, `test_appointment_service.py`, `test_proposal_service.py`, `test_booking_migration.py`, `test_drop_legacy_agent_data.py`, `tests/evals/`, `tests/salon/`, `tests/test_socketio_chat.py`) PASSES with 0 failures.
- `eval_langfuse.py validate` reports all 20 scenarios valid.
- Frontend `AppointmentCard.test.tsx` PASSES.
- `migrate_service_ids.py --db salon_booking` dry-run prints clean migration counts with `unresolved=0`.

- [ ] **Step 5b: Post-Cutover Full Suite Verification (After User Approves `mongodump` + `--apply` on `salon_booking`)**

Once user confirms cutover on local dev DB `salon_booking` (following Spec §4.6 runbook: stop writers -> `mongodump` -> `scripts/migrate_service_ids.py --db salon_booking --apply`), run the complete unfiltered suite:
```bash
.venv/bin/pytest tests/test_startup.py tests/test_checkpoint.py -v
```
Expected: All startup & checkpointer lifespan tests PASS on the migrated `salon_booking` DB (`verify_service_schema_migrated` passes cleanly).
