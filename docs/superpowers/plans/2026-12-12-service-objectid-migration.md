# Service `ObjectId` Migration (`BaseDocument`) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Migrate the `Service` catalog primary key from manual string slugs to MongoDB `ObjectId` (`BaseDocument`) with an optional partial-unique `slug`, a fail-hard startup guard, a crash-safe idempotent live DB migration script, and fully updated backend/eval/test callers.

**Architecture:** `Service` inherits `BaseDocument` (`_id: PyObjectId`, `created_at`, `updated_at`) and gains `slug: Optional[str] = None` indexed by partial unique index `uniq_service_slug` (`{"slug": {"$type": "string"}}`). `ServiceRepository` operates natively on `_id: ObjectId` with lowercase 24-hex normalization and insert-only `upsert_many(..., overwrite=False) -> dict[str, str]`, while `scripts/migrate_service_ids.py` performs crash-safe maintenance-window cutover tracked in `db.migrations`.

**Tech Stack:** Python 3.12, FastAPI, Motor / PyMongo, Pydantic v2 (`PyObjectId`), LangGraph / LangChain, pytest, ruff, Vitest (Node `v24.23.0`).

**Spec:** `docs/superpowers/specs/2026-12-12-service-objectid-migration-design.md`

## Global Constraints

- **Spec authority:** `docs/superpowers/specs/2026-12-12-service-objectid-migration-design.md`.
- **Single canonical ID:** NO dual-read (`ObjectId` OR `slug`) fallback in `ServiceRepository`. All `service_ids` across `Appointment`, `Proposal`, and agent artifacts are lowercase 24-char hex `ObjectId` strings.
- **0-regex budget:** `app/agents/salon/**/*.py` MUST contain 0 regexes (`tests/test_regex_budget.py`).
- **Write Fence:** `app/agents/**` MUST NOT call `.create()`, `.cancel()`, `.reschedule()`, `.approve()`, `.create_from_intent()`, or `.append_next_request()` (`tests/test_write_fence.py`).
- **No silent production index drop:** `ensure_indexes()` MUST NOT drop `id_1`; dropping `id_1` happens ONLY via `drop_legacy_service_id_index()` inside `scripts/migrate_service_ids.py`, `tests/conftest.py:clean_db`, and `evals/runner.py:reset_db`.
- **No scope creep:** Do NOT add Admin Service REST CRUD routes, multi-tenant `shop_id`, Bug 1 prompt/search changes, or delete `TurnLedger.service_facts`.
- **Sequential pytest:** Backend suites share `chatbot_test_db` — always run pytest commands sequentially.
- **Frontend Node version:** Run frontend Vitest with `PATH="/home/henryb1/.nvm/versions/node/v24.23.0/bin:$PATH"`.
- **Workspace hygiene:** NEVER stage unrelated pre-existing uncommitted files (`CONTEXT.md`, `README.md`, `docs/superpowers/2026-12-12-service-objectid-bug1-review-for-gemini.md`, etc.).

## Review Focus

1. **Uppercase 24-hex ObjectId input (`"65F1..."`)** passed to `ServiceRepository.find_by_ids`, `ServiceCatalogService.get_many`, `describe_appointments`, or `submit_proposal`: must normalize to canonical lowercase `str(ObjectId(x))` and resolve cleanly (pinned in Tasks 1 & 2).
2. **Re-running `upsert_many(..., overwrite=False)` after Admin price/name edit or `active=False`:** must preserve the existing `_id`, keep Admin edits & `active=False` intact, and return `{slug: str(persisted_oid)}` (pinned in Task 1).
3. **Mid-migration crash recovery (`db.migrations` marker stuck in `"in_progress"`):** re-running `migrate(..., apply=True)` must complete remaining steps cleanly and flip marker to `"completed"`, while a subsequent run must be a strict no-op that never expires newly created `pending` proposals or deletes post-cutover `checkpoints` (pinned in Task 3).
4. **Missing/orphan `service_id` on an existing appointment vs booking an inactive service:** `describe_appointments` MUST fail-soft (omit missing `ServiceRef`, never raise `UnknownServiceError`), whereas `AppointmentService.create()` / `duration_for()` given an inactive (`active=False`) service MUST raise `UnknownServiceError` (pinned in Tasks 1 & 2).
5. **Legacy `id_1` index or `"id"` field present on boot vs test/eval reset:** `verify_service_schema_migrated` MUST raise `RuntimeError` during `main.py` startup, whereas `tests/conftest.py:clean_db` and `evals/runner.py:reset_db` MUST drop `id_1` before `ensure_indexes` so inserting 2+ services without `"id"` never hits `E11000` (pinned in Tasks 1 & 2).

---

## File Structure

| Task | Files Modified / Created | Responsibility |
|---|---|---|
| **Task 1** | `app/models/service.py`, `app/infrastructure/database.py`, `main.py`, `app/repositories/service.py`, `app/services/service_catalog.py`, `data/mock/services.json`, `tests/conftest.py`, `tests/test_service_catalog.py` | Core `Service(BaseDocument)` schema, partial unique `slug` index, startup migration guard, `_id`-native `ServiceRepository` & `ServiceCatalogService` (`overwrite=False`, `active_only`, sorted `find_active`, lowercase 24-hex normalization), mock seed JSON, `clean_db` legacy index drop, and full catalog TDD suite. |
| **Task 2** | `app/services/appointment.py`, `app/agents/salon/subagents/service/tools.py`, `app/agents/salon/subagents/appointment/tools.py`, `app/agents/salon/shared/context.py`, `app/agents/salon/booking/lifecycle.py`, `evals/runner.py`, `scripts/seed_services.py`, `scripts/test_live_10_turns.py`, `scripts/smoke_native_booking.py`, `frontend/src/components/AppointmentCard.test.tsx`, `tests/evals/test_runner.py` | Update all backend `str(service.id)` boundaries, fail-soft `describe_appointments`, uppercase 24-hex normalization in `submit_proposal`, eval runner, seed/smoke scripts, and frontend card test. |
| **Task 3** | `scripts/migrate_service_ids.py` (create), `tests/test_migrate_service_ids.py` (create) | Crash-safe, idempotent maintenance-window migration script with `db.migrations` marker, pre-flight guards (`approving` proposals, incomplete reserved `salon_turns`, orphan 24-hex IDs), and full unit tests including simulated mid-run crash recovery. |
| **Task 4** | `tests/salon/subagents/__init__.py`, `tests/test_service_durations.py`, `tests/test_proposal_validator.py`, `tests/test_api_flow.py`, `tests/test_socket_notifier.py`, `tests/test_telegram_notify.py` | Update shared subagent seed helpers (`seed_services` / `seed_mock_catalogue` returning `dict[str, str]`) and all 5 root backend test suites to real `ObjectId` IDs. |
| **Task 5** | 17 test files under `tests/salon/**` (`booking/`, `guard/`, `orchestrator/`, `shared/`, `subagents/`, `turn/`) | Migrate all remaining salon agent tests to `ObjectId` IDs and run full offline backend, frontend, and `ruff` verification gate. |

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
  - `Service(BaseDocument)` (`app/models/service.py`): `id: Optional[PyObjectId]` (alias `"_id"`), `slug: Optional[str] = None` (empty/whitespace normalized to `None`), `category`, `name`, `aliases`, `price_min`, `price_max`, `duration_minutes`, `active`, `created_at`, `updated_at`.
  - `drop_legacy_service_id_index(db: AsyncIOMotorDatabase) -> bool` and `verify_service_schema_migrated(db: AsyncIOMotorDatabase) -> None` (`app/infrastructure/database.py`).
  - `ServiceRepository` (`app/repositories/service.py`): inherits `BaseRepository[Service]` (`create`, `get_by_id`, `update`, `delete`), plus `find_by_service_id(service_id: str) -> Optional[Service]`, `find_by_ids(ids: Sequence[str]) -> Dict[str, Service]` (lowercase canonical `str(_id)` keys, normalizes uppercase inputs), `find_by_slug(slug: str) -> Optional[Service]`, `find_active(category: Optional[ServiceCategory] = None) -> List[Service]` (sorted by `("category", 1), ("name", 1)`), `upsert_many(services: Sequence[Service], *, overwrite: bool = False) -> Dict[str, str]` (returns `{slug_or_oid: str(persisted_oid)}`).
  - `ServiceCatalogService` (`app/services/service_catalog.py`): adds `get_by_slug(slug: str) -> Optional[Service]`, `get_many(ids: Sequence[str], *, active_only: bool = False) -> List[Service]`, `duration_for(ids: Sequence[str], *, active_only: bool = True) -> int`, `upsert_many(services: Sequence[Service], *, overwrite: bool = False) -> Dict[str, str]`.

- [ ] **Step 1: Write failing tests in `tests/test_service_catalog.py`**

Update `tests/test_service_catalog.py` to test the new `BaseDocument` contract, keeping all 13 existing search cases and adding assertions for:
- `test_service_inherits_base_document_and_normalizes_blank_slug`: `Service(slug="  ", category="nail", name="Test", price_min=10000, price_max=10000, duration_minutes=30)` yields `slug is None` and `isinstance(svc.id, ObjectId)`.
- `test_admin_crud_via_base_repository_and_multiple_null_slugs`: creating 2 services with `slug=None` via `catalog.repo.create(...)` succeeds (no `E11000`), `get_by_id` / `update` / `delete` work on `str(svc.id)`, and inserting a duplicate non-null `slug` raises `DuplicateKeyError`.
- `test_upsert_many_preserves_oid_and_respects_overwrite_flag`:
  - First `ids1 = await catalog.upsert_many(services)` returns `dict[str, str]` with 11 entries, all `ObjectId.is_valid(v)`.
  - Simulate Admin editing `"nail-son-gel"` (`price_min=200000, active=False`).
  - Second `ids2 = await catalog.upsert_many(services)` (`overwrite=False`) returns `ids2 == ids1`, keeps `price_min == 200000` and `active is False`.
  - Third `ids3 = await catalog.upsert_many(services, overwrite=True)` keeps `ids3 == ids1` (same `_id`!) while restoring `price_min == 120000` and `active is True`.
- `test_lookup_rejects_legacy_slugs_and_normalizes_uppercase_objectid`:
  - `await catalog.get("nail-son-gel")` is `None`; `await catalog.get_many(["nail-son-gel"])` raises `UnknownServiceError`.
  - `await catalog.get_many([gel_id.upper()])` returns `[gel_service]` (Review Focus #1).
  - `await catalog.list()` returns services sorted by `(category, name)`.
- `test_duration_for_rejects_inactive_service_by_default`:
  - Deactivate a service (`active=False`); `await catalog.duration_for([sid])` raises `UnknownServiceError`, while `await catalog.get(sid)` and `await catalog.get_many([sid])` (default `active_only=False`) still return it (Review Focus #4).
- `test_verify_service_schema_migrated_fails_on_legacy_index_or_id_field`:
  - Creating index `("id", 1)` (unique) OR inserting a raw doc with `"id": "legacy-slug"` causes `await verify_service_schema_migrated(test_db)` to raise `RuntimeError` (Review Focus #5).
  - Calling `await drop_legacy_service_id_index(test_db)` returns `True` the first time and `False` the second time.

- [ ] **Step 2: Run `tests/test_service_catalog.py` to verify RED failures**

Run: `.venv/bin/pytest tests/test_service_catalog.py -v`
Expected: FAIL (missing `slug`, `verify_service_schema_migrated`, `drop_legacy_service_id_index`, etc.).

- [ ] **Step 3: Implement model, indexes, startup guard, repository, catalog service, seed JSON, and `clean_db`**

1. **`app/models/service.py`**: Subclass `BaseDocument` (from `app.models.base`); replace `id: str` with `slug: Optional[str] = None`; add `@field_validator("slug", mode="before")` stripping whitespace and turning `""` into `None`; preserve `_validate_ranges`.
2. **`app/infrastructure/database.py`**:
   - In `ensure_indexes(db)`: replace `create_index("id", unique=True)` with `create_index("slug", unique=True, name="uniq_service_slug", partialFilterExpression={"slug": {"$type": "string"}})` and keep `create_index("active")`.
   - Add `async def drop_legacy_service_id_index(db: AsyncIOMotorDatabase) -> bool`: check `if "services" not in await db.list_collection_names(): return False`, inspect `await db["services"].index_information()`, drop any index where `list(info.get("key", [])) == [("id", 1)]`, return `True` if dropped else `False`.
   - Add `async def verify_service_schema_migrated(db: AsyncIOMotorDatabase) -> None`: if `"services"` exists in `await db.list_collection_names()`, check `index_information()` for `key == [("id", 1)]` and `await db["services"].find_one({"id": {"$exists": True}}, {"_id": 1})`; raise `RuntimeError(...)` naming `scripts/migrate_service_ids.py` if either is present.
3. **`main.py`**: Inside `lifespan` right before `await ensure_indexes(app.state.db)` (`line 40-41`), import and call `await verify_service_schema_migrated(app.state.db)`.
4. **`app/repositories/service.py`**:
   - `find_by_service_id(self, service_id: str) -> Optional[Service]`: return `await self.get_by_id(service_id)`.
   - `find_by_ids(self, ids: Sequence[str]) -> Dict[str, Service]`: convert valid `ObjectId` strings (`ObjectId(i)` for `isinstance(i, str) and ObjectId.is_valid(i)`), query `{"_id": {"$in": valid_oids}}`, return `{str(doc["_id"]): Service(**doc) for doc in docs}`.
   - `find_by_slug(self, slug: str) -> Optional[Service]`: `find_one({"slug": slug})`.
   - `find_active(self, category: Optional[ServiceCategory] = None) -> List[Service]`: `.sort([("category", 1), ("name", 1)])`.
   - `upsert_many(self, services: Sequence[Service], *, overwrite: bool = False) -> Dict[str, str]`: implement exact `$setOnInsert` / `$set` split from Spec §4.3 (`"slug"` ONLY in `$setOnInsert` when filtering by `{"slug": service.slug}` for MongoDB SERVER-37124 compliance), using `find_one_and_update(..., upsert=True, return_document=ReturnDocument.AFTER)`, returning `{(doc.get("slug") or str(doc["_id"])): str(doc["_id"])}`.
5. **`app/services/service_catalog.py`**:
   - Add `get_by_slug(self, slug: str) -> Optional[Service]`.
   - Update `get_many(self, ids: Sequence[str], *, active_only: bool = False) -> List[Service]`: canonicalize lookup key via `str(ObjectId(service_id))` when valid, raise `UnknownServiceError` if missing or (`active_only and not service.active`).
   - Update `duration_for(self, ids: Sequence[str], *, active_only: bool = True) -> int` calling `await self.get_many(ids, active_only=active_only)`.
   - Update `upsert_many(self, services: Sequence[Service], *, overwrite: bool = False) -> Dict[str, str]`.
6. **`data/mock/services.json`**: Rename `"id"` -> `"slug"` on all 11 entries.
7. **`tests/conftest.py`**: In `clean_db(test_db)` (right before `await ensure_indexes(test_db)`), call `await drop_legacy_service_id_index(test_db)`.

- [ ] **Step 4: Run `tests/test_service_catalog.py` and `ruff check`**

Run:
```bash
.venv/bin/pytest tests/test_service_catalog.py tests/test_regex_budget.py tests/test_write_fence.py -v
.venv/bin/ruff check app/models/service.py app/infrastructure/database.py main.py app/repositories/service.py app/services/service_catalog.py tests/conftest.py tests/test_service_catalog.py
```
Expected: All tests PASS, `ruff check` clean on all new/changed lines (fix any lint issue introduced).

- [ ] **Step 5: Commit Task 1**

```bash
git add app/models/service.py app/infrastructure/database.py main.py app/repositories/service.py app/services/service_catalog.py data/mock/services.json tests/conftest.py tests/test_service_catalog.py
git commit -m "refactor(service): migrate Service model and repository to BaseDocument ObjectId with partial unique slug"
```

---

### Task 2: Backend Callers, `describe_appointments` Fail-Soft, Evals, Scripts & Frontend Test

**Files:**
- Modify: `app/services/appointment.py`
- Modify: `app/agents/salon/subagents/service/tools.py`
- Modify: `app/agents/salon/subagents/appointment/tools.py`
- Modify: `app/agents/salon/shared/context.py`
- Modify: `app/agents/salon/booking/lifecycle.py`
- Modify: `evals/runner.py`
- Modify: `scripts/seed_services.py`
- Modify: `scripts/test_live_10_turns.py`
- Modify: `scripts/smoke_native_booking.py`
- Modify: `frontend/src/components/AppointmentCard.test.tsx`
- Test: `tests/evals/test_runner.py`, `tests/test_service_catalog.py` (or dedicated test in `tests/test_service_catalog.py` for `describe_appointments` fail-soft + `AppointmentService.create` inactive rejection)

**Interfaces:**
- Consumes: Task 1's `Service(BaseDocument)`, `ServiceRepository.find_by_ids`, `ServiceCatalogService.upsert_many(..., overwrite=...) -> dict[str, str]`, `drop_legacy_service_id_index`.
- Produces: Canonical `str(service.id)` serialization across all backend/agent/eval callers, fail-soft `describe_appointments`, uppercase 24-hex normalization in `submit_proposal`, and `--overwrite` flag on `scripts/seed_services.py`.

- [ ] **Step 1: Write failing tests for fail-soft `describe_appointments`, inactive booking rejection, and `evals/runner.py` `_id` resolution**

1. In `tests/evals/test_runner.py`: update lines `41` and `122` (`service["id"]` -> `str(service["_id"])`) and add assertion that `reset_db` succeeds even when legacy `id_1` index existed on `test_db.services` beforehand (Review Focus #5).
2. In `tests/test_service_catalog.py` (append 2 focused integration tests):
   - `test_describe_appointments_is_fail_soft_and_normalizes_uppercase_oid`: seed `"nail-son-gel"`, create an appointment referencing `[gel_id.upper(), str(ObjectId())]` (one uppercase valid + one missing/orphan ID), call `describe_appointments(catalog, [appt])`, assert it returns `[ServiceRef(id=gel_id.upper(), name="Sơn gel")]` without raising `UnknownServiceError` (Review Focus #1 & #4).
   - `test_appointment_create_rejects_inactive_service`: deactivate `"nail-son-gel"`, call `AppointmentService(test_db).create(..., service_ids=[gel_id])`, assert raises `UnknownServiceError` (Review Focus #4).

- [ ] **Step 2: Run the focused tests to verify RED failures**

Run:
```bash
.venv/bin/pytest tests/evals/test_runner.py tests/test_service_catalog.py -k "describe_appointments or rejects_inactive or runner" -v
```
Expected: FAIL (`describe_appointments` raises `UnknownServiceError` via `get_many`; `evals/runner.py` reads `doc["id"]`).

- [ ] **Step 3: Update all backend callers, eval runner, scripts, and frontend test**

1. **`app/services/appointment.py:69-80, 134-146, 265-276`**:
   - In `describe_appointments`: use `by_id = await catalog.repo.find_by_ids(all_ids)` (fail-soft, never raises `UnknownServiceError`); normalize lookup key `canonical = str(ObjectId(sid)) if isinstance(sid, str) and ObjectId.is_valid(sid) else sid`; look up `by_id.get(canonical)`.
   - In `AppointmentService.create` & `reschedule`: when `service_ids` is non-None, normalize valid ObjectIds to canonical lowercase (`[str(ObjectId(s)) if isinstance(s, str) and ObjectId.is_valid(s) else s for s in service_ids]`) before passing to `duration_for` and `_create_booked`.
2. **`app/agents/salon/subagents/service/tools.py:22,33`**:
   - `_view(service)`: `"id": str(service.id)`.
   - `make_service_tools`: `active_ids = [str(service.id) for service in await catalog.list()]`.
3. **`app/agents/salon/subagents/appointment/tools.py:207-218`**:
   - Normalize `selected_service_id`: `sel_sid = str(ObjectId(selected_service_id)) if ObjectId.is_valid(selected_service_id) else selected_service_id`.
   - `service_matches = [{"id": str(s.id), "name": s.name} for s in found]`.
   - `found_ids = {str(s.id) for s in found}`.
   - *(0-regex constraint: import `ObjectId` from `bson`, zero `re` imports!)*
4. **`app/agents/salon/shared/context.py:151-160` (`_service_names`)**:
   - Return `{str(service.id): service.name for service in services}` and normalize `canonical = str(ObjectId(service_id))` on lookup when mapping into `names`.
5. **`app/agents/salon/booking/lifecycle.py:720-735` (`submit_proposal`)**:
   - Normalize incoming `sids` (`service_ids`): `[str(ObjectId(s)) if isinstance(s, str) and ObjectId.is_valid(s) else s for s in (service_ids or [])]` (0 regexes!).
6. **`evals/runner.py:91-143`**:
   - In `reset_db(db)`: call `await drop_legacy_service_id_index(db)` before `await ensure_indexes(db)`.
   - In `prepare`: `ids = {doc["name"]: str(doc["_id"]) async for doc in db["services"].find({}, {"name": 1})}`.
   - In `_service_names`: `{str(doc["_id"]): doc["name"] async for doc in db["services"].find({}, {"name": 1})}`.
7. **`scripts/seed_services.py`**:
   - Add `argparse` `--overwrite` flag (`action="store_true"`), call `seeded = await ServiceCatalogService(db).upsert_many(services, overwrite=args.overwrite)`, print `f"Đã nạp {len(seeded)} dịch vụ"`.
8. **`scripts/test_live_10_turns.py`**: pass `overwrite=True` to `upsert_many` and update docstring if needed.
9. **`scripts/smoke_native_booking.py:95-108`**: construct `Service(slug="nail-son-gel", ...)`, capture `ids = await ServiceCatalogService(db).upsert_many([...], overwrite=True)`, assert `proposal["service_ids"] == [ids["nail-son-gel"]]`.
10. **`frontend/src/components/AppointmentCard.test.tsx:20`**: change `{ id: "toc-nhuom", name: "Nhuộm" }` -> `{ id: "65f1a2b3c4d5e6f708192a3b", name: "Nhuộm" }`.

- [ ] **Step 4: Run focused backend + frontend tests and `ruff check`**

Run sequentially:
```bash
.venv/bin/pytest tests/evals/ tests/test_service_catalog.py tests/test_regex_budget.py tests/test_write_fence.py -v
PATH="/home/henryb1/.nvm/versions/node/v24.23.0/bin:$PATH" npm --prefix frontend test -- --run src/components/AppointmentCard.test.tsx
.venv/bin/ruff check app/services/appointment.py app/agents/salon/subagents/service/tools.py app/agents/salon/subagents/appointment/tools.py app/agents/salon/shared/context.py app/agents/salon/booking/lifecycle.py evals/runner.py scripts/seed_services.py scripts/test_live_10_turns.py scripts/smoke_native_booking.py tests/evals/test_runner.py tests/test_service_catalog.py
```
Expected: All backend & frontend tests PASS, `ruff check` clean.

- [ ] **Step 5: Commit Task 2**

```bash
git add app/services/appointment.py app/agents/salon/subagents/service/tools.py app/agents/salon/subagents/appointment/tools.py app/agents/salon/shared/context.py app/agents/salon/booking/lifecycle.py evals/runner.py scripts/seed_services.py scripts/test_live_10_turns.py scripts/smoke_native_booking.py frontend/src/components/AppointmentCard.test.tsx tests/evals/test_runner.py tests/test_service_catalog.py
git commit -m "refactor(callers): serialize Service ObjectIds across agents, fail-soft describe_appointments, and update eval/seed scripts"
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

Create `tests/test_migrate_service_ids.py` covering:
1. `test_dry_run_makes_zero_mutations`: seed legacy DB (`id_1` unique index, 2 `services` docs with `"id": "nail-son-gel"` / `"toc-nhuom"`, 1 `appointment` with `service_ids: ["nail-son-gel"]`, 1 `pending` proposal + 1 `approved` proposal with `service_ids`, `recovery.request.service_ids`, `recovery.request.next_requests[0].service_ids`, plus 1 doc each in `checkpoints` & `checkpoint_writes`); run `await migrate(test_db, apply=False)`; assert counts reflect planned work AND zero documents/indexes changed.
2. `test_apply_migrates_all_collections_drops_legacy_index_and_is_strictly_idempotent`:
   - Run `res1 = await migrate(test_db, apply=True)`.
   - Assert `id_1` dropped, `uniq_service_slug` created, `await verify_service_schema_migrated(test_db)` passes, `services` docs have `slug` + `created_at` + `updated_at` and NO `"id"` field, `appointments.service_ids` rewritten to `str(_id)`, `proposals` top-level + `recovery.request` + `next_requests` rewritten, `pending` proposal marked `"expired"`, `approved` proposal preserved with unchanged `assembly_key`, `checkpoints` & `checkpoint_writes` empty, and `db.migrations` marker has `status == "completed"`.
   - Insert 2 new post-cutover `slug=None` services (verifying no `E11000`), 1 new `pending` proposal, and 1 new `checkpoints` doc.
   - Run `res2 = await migrate(test_db, apply=True)` (second run): assert `res2["services"] == 0`, `res2["appointments"] == 0`, `res2["proposals"] == 0`, `res2["expired_pending"] == 0`, `res2["checkpoints_deleted"] == 0` AND the newly inserted post-cutover `pending` proposal & `checkpoints` doc remain untouched!
3. `test_preflight_guards_block_approving_proposals_incomplete_turns_and_unresolved_ids`:
   - `status == "approving"` proposal -> raises `ValueError` before any writes.
   - Incomplete reserved `salon_turns` (`{"turn_id": "t1", "request": {"action": "message"}}` without `"complete"`) -> raises `ValueError` before any writes.
   - Unresolved slug (`"deleted-svc"`) AND orphan 24-hex ObjectId (`str(ObjectId())` not in `db.services`) -> raises `ValueError` when `allow_unresolved=False`, succeeds when `allow_unresolved=True` leaving unresolved IDs untouched.
   - Conflicting `id` vs `slug` on same service doc OR duplicate slug across two service docs -> raises `ValueError`.
4. `test_crash_recovery_resumes_when_marker_is_in_progress`:
   - Simulate a mid-migration crash: `services`/`appointments`/`proposals` already rewritten and `id_1` dropped, `db.migrations` has `{"_id": MIGRATION_ID, "status": "in_progress"}`, while a stale `checkpoints` doc and `pending` proposal remain (Review Focus #3).
   - Run `res = await migrate(test_db, apply=True)`: assert `res["resumed"] is True`, `pending` proposal expired, `checkpoints` cleared, `uniq_service_slug` ensured, and `db.migrations` marker flipped to `"completed"`.

- [ ] **Step 2: Run `tests/test_migrate_service_ids.py` to verify RED failure**

Run: `.venv/bin/pytest tests/test_migrate_service_ids.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'scripts.migrate_service_ids'`.

- [ ] **Step 3: Implement `scripts/migrate_service_ids.py`**

Implement `MIGRATION_ID`, `_rewrite_ids(sids, slug_to_oid, existing_oids)`, `migrate(db, *, apply=False, allow_unresolved=False) -> dict`, and `argparse` CLI (`--db`, `--apply`, `--allow-unresolved`) following Spec §4.6's exact crash-safe order:
1. Pre-flight guards (`approving` proposals, incomplete reserved `salon_turns`, slug conflicts, unresolved slugs & orphan 24-hex ObjectIds).
2. Check `marker = await db.migrations.find_one({"_id": MIGRATION_ID})`, `resuming = bool(marker and marker.get("status") == "in_progress")`, `has_legacy_work = bool(service_updates or appointment_updates or proposal_updates or legacy_index)`.
3. When `apply=True and (has_legacy_work or resuming)`:
   - Mark `db.migrations` `status="in_progress"`
   - Expire `pending` proposals & clear `checkpoints` / `checkpoint_writes` FIRST
   - Drop legacy `id_1` index via `drop_legacy_service_id_index(db)`
   - Apply `services`, `appointments`, `proposals` rewrites
   - Call `await ensure_indexes(db)`
   - Mark `db.migrations` `status="completed"`
4. When `apply=True and not has_legacy_work and not resuming`: call `await ensure_indexes(db)` only, 0 mutations.

- [ ] **Step 4: Run `tests/test_migrate_service_ids.py` and `ruff check`**

Run:
```bash
.venv/bin/pytest tests/test_migrate_service_ids.py -v
.venv/bin/ruff check scripts/migrate_service_ids.py tests/test_migrate_service_ids.py
```
Expected: All tests PASS, `ruff check` clean.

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
- Produces: `seed_services(db) -> dict[str, str]` and `seed_mock_catalogue(db) -> dict[str, str]` in `tests/salon/subagents/__init__.py` returning `slug -> str(_id)` for Task 5's salon agent tests.

- [ ] **Step 1: Update `tests/salon/subagents/__init__.py` seed helpers**

- `seed_services(db) -> dict[str, str]`: replace `id=...` with `slug=...` and `return await ServiceCatalogService(db).upsert_many([...], overwrite=True)`.
- `seed_mock_catalogue(db) -> dict[str, str]`: `return await ServiceCatalogService(db).upsert_many([Service(**row) for row in rows], overwrite=True)`.

- [ ] **Step 2: Update the 5 root backend test suites to real `ObjectId` IDs**

- `tests/test_service_durations.py`: `seed_services(db)` returns `dict[str, str]`; pass `ids["toc-nhuom"]`, `ids["nail-son-gel"]`, `ids["toc-goi-say"]`; update `test_db.services.update_one({"id": "toc-nhuom"}, ...)` -> `{"slug": "toc-nhuom"}`.
- `tests/test_proposal_validator.py`: capture `ids = await seed_mock_catalogue(test_db)` (or local seed helper); replace hardcoded `"nail-son-gel"` / `"toc-nhuom"` / `"nail-off"` with `ids[...]` / `str(ObjectId())`; update `update_one({"id": ...})` -> `{"slug": ...}`.
- `tests/test_api_flow.py`: replace `Service(id="nail-son-gel", ...)` with `Service(slug="nail-son-gel", ...)` and capture `ids = await catalog.upsert_many([...])`; pass `ids["nail-son-gel"]`.
- `tests/test_socket_notifier.py` & `tests/test_telegram_notify.py`: replace `Service(id=...)` with `Service(slug=...)` and pass the returned `str(_id)` to appointments / assertions.

- [ ] **Step 3: Run all root backend test suites sequentially + `ruff check`**

Run:
```bash
.venv/bin/pytest tests/test_service_durations.py tests/test_proposal_validator.py tests/test_api_flow.py tests/test_socket_notifier.py tests/test_telegram_notify.py -v
.venv/bin/ruff check tests/salon/subagents/__init__.py tests/test_service_durations.py tests/test_proposal_validator.py tests/test_api_flow.py tests/test_socket_notifier.py tests/test_telegram_notify.py
```
Expected: All tests PASS, `ruff check` clean.

- [ ] **Step 4: Commit Task 4**

```bash
git add tests/salon/subagents/__init__.py tests/test_service_durations.py tests/test_proposal_validator.py tests/test_api_flow.py tests/test_socket_notifier.py tests/test_telegram_notify.py
git commit -m "test(catalog): update subagent seed helpers and root backend test suites to Service ObjectIds"
```

---

### Task 5: Migrate Salon Agent Tests (`tests/salon/**`) & Full Offline Verification Gate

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
- Produces: Zero remaining legacy slug `Service(id=...)` / hardcoded slug `service_ids` across the entire test suite; full green offline verification gate.

- [ ] **Step 1: Update pure unit tests (no DB) to realistic 24-hex ObjectId strings**

Update `tests/salon/booking/test_contracts.py`, `tests/salon/guard/test_templates.py`, `tests/salon/orchestrator/test_tool_rules.py` (keep invariant schema check ensuring active service ObjectId does not leak into orchestrator tool schemas), and `tests/salon/shared/test_artifacts.py` to use valid lowercase 24-hex ObjectId strings.

- [ ] **Step 2: Update DB-backed salon tests (13 files) to capture `ids = await seed_mock_catalogue(test_db)` / `await seed_services(test_db)`**

Update:
- `tests/salon/booking/test_lifecycle.py`, `tests/salon/booking/test_submit_proposal.py` (including `Service(slug="nail-off", ...)` at line 277, `update_one({"slug": "nail-son-gel"}, ...)` at line 674, and add an uppercase 24-hex `submit_proposal` test pinning Review Focus #1!), `tests/salon/booking/test_validator_and_repo.py`.
- `tests/salon/orchestrator/test_decide.py`, `tests/salon/orchestrator/test_graph.py`, `tests/salon/orchestrator/test_middleware.py`, `tests/salon/orchestrator/test_verify.py`.
- `tests/salon/shared/test_context.py` (replace `Service(id=...)` at lines 37, 39 with `Service(slug=...)`).
- `tests/salon/subagents/test_appointment.py`, `tests/salon/subagents/test_dispatch.py`, `tests/salon/subagents/test_service.py` (replace `Service(id="toc-cu", ...)` at line 28 with `Service(slug="toc-cu", ...)` and use `ids["toc-nhuom"]` / `ids["toc-cu"]`).
- `tests/salon/turn/test_native_booking_flows.py`, `tests/salon/turn/test_run.py`.

- [ ] **Step 3: Run `tests/salon/` and `ruff check` on all 17 modified files**

Run:
```bash
.venv/bin/pytest tests/salon/ -q
.venv/bin/ruff check tests/salon/
```
Expected: All `tests/salon/` tests PASS, `ruff check` clean on all touched files.

- [ ] **Step 4: Commit Task 5**

```bash
git add tests/salon/booking/test_contracts.py tests/salon/booking/test_lifecycle.py tests/salon/booking/test_submit_proposal.py tests/salon/booking/test_validator_and_repo.py tests/salon/guard/test_templates.py tests/salon/orchestrator/test_decide.py tests/salon/orchestrator/test_graph.py tests/salon/orchestrator/test_middleware.py tests/salon/orchestrator/test_tool_rules.py tests/salon/orchestrator/test_verify.py tests/salon/shared/test_artifacts.py tests/salon/shared/test_context.py tests/salon/subagents/test_appointment.py tests/salon/subagents/test_dispatch.py tests/salon/subagents/test_service.py tests/salon/turn/test_native_booking_flows.py tests/salon/turn/test_run.py
git commit -m "test(salon): migrate all salon agent test suites to canonical Service ObjectIds"
```

- [ ] **Step 5: Full Offline Verification Gate & Local Eval/Dev Dry-Run Check**

Run sequentially:
```bash
.venv/bin/pytest tests/test_regex_budget.py tests/test_write_fence.py tests/test_llm_limits.py tests/test_provider_config.py tests/test_service_catalog.py tests/test_migrate_service_ids.py tests/test_service_durations.py tests/test_proposal_validator.py tests/test_api_flow.py tests/test_socket_notifier.py tests/test_telegram_notify.py tests/evals/ -q
.venv/bin/pytest tests/salon/ -q
.venv/bin/pytest tests/test_socketio_chat.py -q
.venv/bin/python scripts/eval_langfuse.py validate
PATH="/home/henryb1/.nvm/versions/node/v24.23.0/bin:$PATH" npm --prefix frontend test -- --run src/components/AppointmentCard.test.tsx
PYTHONPATH=. .venv/bin/python scripts/migrate_service_ids.py --db salon_booking
```
Expected:
- Every pytest suite PASSES (0 failures, 0 errors).
- `eval_langfuse.py validate` reports all 20 scenarios valid.
- Frontend `AppointmentCard.test.tsx` PASSES.
- `migrate_service_ids.py --db salon_booking` dry-run prints clean migration counts with `unresolved=0` (and user confirms before running `--apply` on `salon_booking` after backup).
