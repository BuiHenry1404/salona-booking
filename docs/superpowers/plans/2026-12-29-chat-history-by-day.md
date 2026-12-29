# Lưu lịch sử chat theo ngày — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Mỗi khách, mỗi ngày Việt Nam có đúng 1 document lịch sử chat trong `conversation_days`, thay cho 1 document chứa mọi tin.

**Architecture:** `ConversationService` ghi cả lượt bằng một update pipeline cho mỗi ngày; số đếm và dòng xem trước luôn tính từ chính danh sách tin. `TurnLedger.complete` vẫn ghi lịch sử và câu trả lời trong một transaction. Script chuyển dữ liệu dùng lại đúng pipeline đó và chỉ gộp thêm, không thay.

**Tech Stack:** FastAPI, motor, MongoDB 7 (replica set 1 node), pytest.

**Spec:** [2026-12-29-chat-history-by-day-design.md](../specs/2026-12-29-chat-history-by-day-design.md)

**Thứ tự:** sau [gói vá bảo mật](2026-12-28-prod-security-hardening.md), trước khi mở cho khách thật. Không phụ thuộc kế hoạch Redis.

## Global Constraints

- Collection `conversation_days`; index duy nhất `(user_id, day)`; `day` là chuỗi `YYYY-MM-DD` theo giờ Việt Nam của `created_at` **từng tin**.
- `messages` giữ đúng 4 trường: `role`, `content`, `created_at`, `source`.
- `preview`: 80 ký tự (không phải byte) đầu của câu đầu tiên khách nói trong ngày; không có tin khách thì lấy tin đầu tiên.
- Trần 2.000 tin/ngày, xét trước khi ghi, bỏ cả lượt của ngày đó. Câu trả lời vẫn tới khách. Không áp cho script chuyển dữ liệu.
- Log không chứa chữ khách.
- Không đổi API `/api/v1/conversations/*`, không sửa `frontend/**`.
- Index chỉ tạo trong `ensure_indexes`, không tạo giữa lượt chat.
- Không gọi Azure. Chỉ chạy **một** `pytest` một lúc: mọi test dùng chung `chatbot_test_db`.
- Làm trên `henry/develop`, commit message tiếng Anh. Không stage `CONTEXT.md` nguyên file: file đang có sửa đổi chưa commit của chủ dự án.

## Review Focus

- Khách gửi tin `$messages` hoặc `$$ROOT`: lưu đúng nguyên văn (Task 1).
- Lượt bắt đầu 23:59 và trả lời 00:00: mỗi tin đúng ngày, cùng lưu hoặc cùng không (Task 1, 2).
- Hai tab gửi hai tin đầu ngày cùng lúc: đủ 4 tin, không lượt nào lỗi (Task 2).
- App cũ còn chạy và ghi thêm sau khi chuyển dữ liệu: app mới từ chối khởi động, chạy lại script thì đủ tin (Task 3).
- Chạy script lần hai sau khi khách đã nhắn ở collection mới: tin mới còn nguyên, tin cũ không nhân đôi (Task 3).

---

### Task 1: Ghi và đọc theo ngày

**Files:**
- Modify: `app/services/conversation.py`, `app/infrastructure/database.py` (`ensure_indexes`), `app/agents/salon/shared/ledger.py` (`complete`)
- Test: `tests/test_conversation.py`, `tests/salon/turn/test_run.py`, `tests/test_api_flow.py`

**Interfaces:**
- Produces, trong `app/services/conversation.py`:
  - `DAYS_COLLECTION = "conversation_days"`, `MAX_MESSAGES_PER_DAY = 2000`
  - `split_by_day(messages: Sequence[ChatMessage]) -> dict[str, list[ChatMessage]]`
  - `day_append_pipeline(entries: list[dict], *, created_at: datetime, updated_at: datetime, cap: int | None) -> list[dict]`
  - `ConversationService.append_turn(user_id: str, messages: Sequence[ChatMessage], *, session=None) -> None`, thay cho `append` (xoá `append` và `_all_messages`)
  - `list_days`, `messages_on`: giữ nguyên chữ ký và kiểu trả về

- [ ] **Step 1: Test hành vi MongoDB (đỏ vì chưa có `append_turn`).** Trong `tests/test_conversation.py`:

```python
async def test_first_turn_of_a_day_upserts_inside_a_transaction(test_db):
    svc = ConversationService(test_db)
    async with await test_db.client.start_session() as s:
        async with s.start_transaction():
            await svc.append_turn("u1", [msg("user", "chào", T), msg("assistant", "dạ", T)], session=s)
    doc = await test_db.conversation_days.find_one({}, {"_id": 0})
    assert (doc["user_id"], doc["day"], doc["message_count"], doc["preview"]) == ("u1", "2026-12-28", 2, "chào")
    assert [m["role"] for m in doc["messages"]] == ["user", "assistant"]
    assert set(doc["messages"][0]) == {"role", "content", "created_at", "source"}
```

`T = datetime(2026, 12, 28, 7, 0, tzinfo=timezone.utc)`; `msg(role, content, at, source="llm")` dựng `ChatMessage`. Cùng `created_at` cho hai tin là cố ý.

- [ ] **Step 2: Các test còn lại của Task 1:**
  - lượt 23:59:50 / 00:00:05 giờ Việt Nam → hai document `2026-12-28` và `2026-12-29`; document sau có `preview` là câu của AI;
  - abort transaction của lượt vắt đêm → `count_documents({}) == 0`;
  - thêm một lượt có giờ **sớm hơn** → đứng trước, `preview` đổi theo;
  - `content` là `"$messages"` và `"$$ROOT"` → đọc lại y nguyên;
  - câu 200 ký tự có dấu và emoji → `preview == content[:80]`;
  - document có sẵn 1.999 tin → sau một lượt là 2.001; có 2.000 tin → document trước và sau **bằng nhau hoàn toàn**, log có `chat_history_day_full` và không có chữ khách. Tạo dữ liệu mẫu bằng `day_append_pipeline(..., cap=None)`, vì document chèn tay lệch `preview` sẽ bị sửa. Bắt log bằng `structlog.testing.capture_logs()` như `tests/salon/orchestrator/test_middleware.py`; `caplog` không thấy log của app;
  - `list_days` trả mới nhất trước, và lệnh `find` dùng projection không có `messages` (bắt bằng `pymongo.monitoring.CommandListener`);
  - `u2` không thấy tin của `u1`; ngày không có tin → `[]`.
  - Viết lại **cả file** `tests/test_conversation.py`, vì mọi test cũ gọi `append` hoặc `_all_messages`; giữ các luật cũ về ngày Việt Nam, dòng xem trước, không cắt theo token. Bỏ hai test về document cũ (`legacy_fields`, `without_source`): Task 3 kiểm lại ở script.

- [ ] **Step 3: Chạy, phải đỏ.** `.venv/bin/python -m pytest tests/test_conversation.py -q` → lỗi thiếu `append_turn`.

- [ ] **Step 4: Cài `day_append_pipeline`.** Biểu thức trong một `$set` đều đọc document **trước** khi sửa, nên số đếm phải ở stage thứ hai:

```python
def day_append_pipeline(entries, *, created_at, updated_at, cap):
    current = {"$ifNull": ["$messages", []]}
    merged = {"$sortArray": {
        "input": {"$concatArrays": [current, {"$literal": entries}]},
        "sortBy": {"created_at": 1, "role": -1},   # trùng giờ: user trước assistant
    }}
    touched = {"$max": ["$updated_at", updated_at]}
    if cap is not None:
        full = {"$gte": [{"$size": current}, cap]}
        merged = {"$cond": [full, "$messages", merged]}
        touched = {"$cond": [full, "$updated_at", touched]}
    first_user = {"$first": {"$filter": {
        "input": "$messages", "as": "m", "cond": {"$eq": ["$$m.role", "user"]}}}}
    return [
        {"$set": {"messages": merged, "updated_at": touched,
                  "created_at": {"$ifNull": ["$created_at", created_at]}}},
        {"$set": {"message_count": {"$size": "$messages"},
                  "preview": {"$let": {
                      "vars": {"m": {"$ifNull": [first_user, {"$first": "$messages"}]}},
                      "in": {"$substrCP": ["$$m.content", 0, PREVIEW_CHARS]}}}}},
    ]
```

- [ ] **Step 5: Cài `append_turn`, `list_days`, `messages_on`.** `append_turn` gọi `update_one({"user_id", "day"}, pipeline, upsert=True, session=session)` cho từng ngày, `cap=MAX_MESSAGES_PER_DAY`. `modified_count == 0` và `upserted_id is None` nghĩa là ngày đã đầy: dùng `get_logger` của `app.core.logging`, `logger.warning("chat_history_day_full", extra={"user_id": ..., "day": ...})`.

- [ ] **Step 6: Index và nơi gọi.** Trong `ensure_indexes`: bỏ index của `conversations`, thêm index duy nhất `[("user_id", 1), ("day", 1)]`, `name="uniq_user_day"` cho `conversation_days`. `TurnLedger.complete` gọi `append_turn` một lần với tin khách (`created_at=record["asked_at"]`) và tin trả lời (`source=source`, `created_at=answered_at`).

- [ ] **Step 7: Sửa test đọc thẳng collection cũ.** `grep -n 'conversations' tests/salon/turn/test_run.py` (hiện có 12 chỗ; số dòng sẽ đổi sau gói bảo mật), đổi hết, **gồm cả hai vòng lặp** `("salon_turns", "conversations", "rate_limits", "appointments")`: chúng khẳng định collection rỗng, nếu quên đổi thì luôn xanh. `tests/test_api_flow.py`, hai chỗ gọi `append(`: gọi `append_turn`; ngày cũ thì truyền `created_at` của hôm kia, không sửa document bằng tay. Xong thì `grep -rn 'conversations' tests/` chỉ còn đường dẫn API, test của `drop_legacy_agent_data.py`, và không còn chỗ nào đọc lịch sử.

- [ ] **Step 8: Chạy.** `.venv/bin/python -m pytest tests/test_conversation.py tests/test_api_flow.py tests/salon/turn/test_run.py -q` → PASS.

- [ ] **Step 9: Commit** (không merge vào `main`, không deploy trước khi xong Task 3: giữa chừng app mở được nhưng lịch sử trống) `feat(chat): store visible chat history per customer per day`

---

### Task 2: Hai lượt cùng tạo một ngày

**Files:**
- Modify: `app/agents/salon/shared/ledger.py` (`complete`)
- Create: `tests/test_history_commit.py`

**Interfaces:**
- Consumes: `ConversationService.append_turn` (Task 1).
- Produces: `TurnLedger.complete` giữ nguyên chữ ký.

- [ ] **Step 1: Viết test.** Mỗi lượt dựng bằng `ledger.start(...)` rồi `ledger.complete(turn_id, {"answer": ...}, facts=[], ended_by="answer", source="llm", customer_text=..., answered_at=...)`.
  - `test_two_first_turns_of_a_day_keep_four_messages`: phiên A mở transaction và `append_turn`, **chưa commit**; chạy `complete` của lượt B bằng `asyncio.create_task`; đợi 0,2 giây; `assert not task.done()`; commit A; đợi B tối đa 10 giây. Kết quả: 1 document, 4 tin, lượt B có `complete` trong `salon_turns`.
  - `test_duplicate_day_reruns_the_whole_transaction`: monkeypatch `append_turn` ném `DuplicateKeyError("dup", 11000, {"keyPattern": {"user_id": 1, "day": 1}})` ở lần gọi đầu, sau đó gọi hàm thật → 2 tin, `complete` đã lưu, đúng 2 lần gọi.
  - `test_duplicate_day_gives_up_after_three_attempts`: luôn ném lỗi đó → `DuplicateKeyError`, đúng 3 lần gọi, `salon_turns` **không** có `complete`.
  - `test_other_duplicate_keys_are_not_retried`: `keyPattern` khác → ném ngay, 1 lần gọi.

- [ ] **Step 2: Chạy.** `.venv/bin/python -m pytest tests/test_history_commit.py -q` → test thứ hai và thứ ba đỏ. Nếu test đầu tiên đã xanh thì ghi vào commit là MongoDB báo `WriteConflict` (được `with_transaction` tự chạy lại); vẫn giữ phần chạy lại cho `DuplicateKeyError`.

- [ ] **Step 3: Cài đặt.** Trong `complete`, bọc `start_session` + `with_transaction` bằng vòng lặp tối đa 3 lần, chỉ bắt `DuplicateKeyError` có `(exc.details or {}).get("keyPattern") == {"user_id": 1, "day": 1}`. Mỗi lần là một session mới, chạy lại cả `write`.

- [ ] **Step 4: Chạy.** `.venv/bin/python -m pytest tests/test_history_commit.py tests/salon/turn/test_run.py -q` → PASS.

- [ ] **Step 5: Commit** `fix(chat): retry the turn commit when two turns open the same day`

---

### Task 3: Chuyển dữ liệu cũ và chặn khởi động

**Files:**
- Create: `scripts/migrate_conversation_days.py`, `tests/test_migrate_conversation_days.py`
- Modify: `app/infrastructure/database.py`, `main.py` (lifespan, ngay sau `verify_service_schema_migrated`)

**Interfaces:**
- Consumes: `split_by_day`, `day_append_pipeline`, `DAYS_COLLECTION` (Task 1).
- Produces:
  - `app/infrastructure/database.py`: `CONVERSATION_DAYS_MIGRATION_ID = "conversation_days_v1"`; `verify_conversations_migrated(db) -> None`, ném `RuntimeError`
  - `scripts/migrate_conversation_days.py`: `migrate(db, *, apply: bool) -> dict` trả `{"users", "days", "messages", "added"}`; dòng lệnh `--db <tên>` bắt buộc, `--apply` tuỳ chọn

- [ ] **Step 1: Test script** (dựng document cũ bằng `insert_one` thẳng vào `conversations`):
  - chạy thử: đếm đúng; `conversation_days` và `migrations` vẫn trống;
  - chạy thật: 2 khách, 3 ngày, đủ tin, đúng `message_count` và `preview`; tin thiếu `source` thành `llm`; trường cũ `state`, `pending_confirmation` không đi theo; `conversations` không đổi;
  - document ngày mới có `created_at` / `updated_at` bằng giờ tin đầu / tin cuối;
  - chạy lần hai: `added == 0`, dữ liệu không đổi;
  - khách đã có tin mới ở `conversation_days` cùng ngày: tin mới còn nguyên, tin cũ được thêm đúng chỗ;
  - hai tin giống hệt nhau trong bản cũ: vẫn đủ hai, chạy lại vẫn hai;
  - chết giữa chừng (monkeypatch ném lỗi ở khách thứ hai): chưa có dấu `completed`; chạy lại thì đủ tin;
  - tin thiếu `created_at`, và document thiếu `user_id`: `ValueError` nêu `_id`, chưa ghi gì, cả khi chạy thử;
  - ngày cũ có 2.100 tin: chuyển đủ 2.100;
  - `capsys` không chứa chữ khách.

- [ ] **Step 2: Test chặn khởi động** (`verify_conversations_migrated`):
  - không có `conversations`, hoặc có nhưng rỗng, hoặc document có `messages: []` → qua;
  - còn tin, chưa có dấu → `RuntimeError` có chuỗi `scripts/migrate_conversation_days.py --db`;
  - có dấu `completed`, document cũ có `updated_at` trước `started_at` → qua;
  - có dấu, document cũ có `updated_at = now_utc()` lấy **sau** lần `migrate` đầu (không đặt giờ tương lai) → `RuntimeError`; chạy lại script → qua và tin ghi thêm có mặt ở `conversation_days`.

- [ ] **Step 3: Chạy, phải đỏ.** `.venv/bin/python -m pytest tests/test_migrate_conversation_days.py -q`

- [ ] **Step 4: Cài script.** Trình tự: ghi nhớ `started_at = now_ms()`; kiểm mọi document (đọc thô, trước khi dựng `ChatMessage`, vì model tự điền `created_at` khi thiếu); nếu `--apply` thì `ensure_indexes`; với mỗi khách và ngày, lấy tin cũ trừ đi tin đã có theo `collections.Counter` trên khoá `(created_at, role, content, source)`, phần còn thiếu ghi bằng `day_append_pipeline(..., cap=None)`; đọc lại và kiểm mọi tin cũ đều có, sai thì `RuntimeError` nêu `user_id`; cuối cùng `replace_one({"_id": CONVERSATION_DAYS_MIGRATION_ID}, ..., upsert=True)` vào `migrations` (chạy lại không được lỗi trùng `_id`) với `status="completed"`, `started_at`, `completed_at`. Client `tz_aware=True` như `migrate_service_ids.py`.

- [ ] **Step 5: Cài `verify_conversations_migrated`** và gọi trong lifespan của `main.py` trước `ensure_indexes`.

- [ ] **Step 6: Chạy.** `.venv/bin/python -m pytest tests/test_migrate_conversation_days.py -q` → PASS.

- [ ] **Step 7: Commit** `feat(chat): migrate legacy conversations into daily documents`

- [ ] **Step 8: Chuyển DB dev.** `tests/test_startup.py` khởi động app trên DB trong `.env`, nên DB dev còn tin cũ thì test này đỏ. Chủ dự án chốt 2026-12-29: DB dev **không cần sao lưu**. Kiểm tên DB đúng là DB dev trên máy này, chạy thử, rồi `--apply`. Script chỉ thêm vào `conversation_days`, không sửa hay xoá `conversations`. Không nới điều kiện chặn để test xanh. DB prod vẫn phải sao lưu trước (Task 4 Step 3).

---

### Task 4: Công cụ, tài liệu, kiểm tra cuối

**Files:**
- Modify: `evals/runner.py`, `scripts/test_live_10_turns.py`, `scripts/smoke_native_booking.py`, `scripts/chat_scenarios.py`, `scripts/llm_scenarios.py`, `app/core/config.py`, `app/models/conversation_thread.py`, `app/repositories/conversation_thread.py`, `RUNBOOK.md`, `CONTEXT.md`, `PROD_CHECKLIST.md`, `docs/ARCH_SECURITY_REVIEW.md`, `docs/images/architecture-light.svg`, `docs/images/architecture-dark.svg`

- [ ] **Step 1: Danh sách collection.** `evals/runner.py` và `scripts/test_live_10_turns.py`: **thêm** `conversation_days`, giữ `conversations`. `smoke_native_booking.py`: đổi sang `conversation_days`. Hai lệnh `deleteMany` trong `chat_scenarios.py`, `llm_scenarios.py`: đổi sang `conversation_days`. Không chạy các script này: chúng gọi Azure.
- [ ] **Step 2: Lời ghi cũ** trong `config.py`, hai file `conversation_thread.py`: đổi tên collection. `docs/ARCH_SECURITY_REVIEW.md` đang mô tả rủi ro chạm 16 MB: ghi là đã xử lý, kèm link spec.
- [ ] **Step 3: `RUNBOOK.md`.** Mục "Chuyển lịch sử chat": tắt app → sao lưu → chạy thử → `--apply` → khởi động → xem lại vài khách. Sửa câu đang nói lịch sử hiển thị nằm ở `conversations`. Thêm: quay lại bản app cũ thì không thấy tin nhắn sau khi chuyển, lên lại bản mới phải chạy script lần nữa; khôi phục bản sao lưu cũ cũng chạy lại script; khoảng 30 ngày sau, khi chủ dự án đồng ý, xoá bản cũ bằng `db.conversations.drop()`.
- [ ] **Step 4: `PROD_CHECKLIST.md` REL-05** đánh dấu xong, thay gợi ý `$slice` bằng link tới spec. `CONTEXT.md`: xem `git diff CONTEXT.md` trước khi sửa; còn sửa đổi của chủ dự án thì chỉ stage phần của gói này bằng patch và `git apply --cached`, không tách được thì hỏi.
- [ ] **Step 5: Hai ảnh kiến trúc.** Đổi chữ `conversations` thành `conversation_days`; mở ảnh bằng trình duyệt, kiểm chữ không tràn ô ở cả nền sáng và tối.
- [ ] **Step 6: Quét.** `git grep -n 'conversations' -- app scripts evals` chỉ còn: đường dẫn API, script chuyển dữ liệu, hàm chặn khởi động, `drop_legacy_agent_data.py`, hai danh sách dọn ở Step 1, và chữ tiếng Anh trong `app/agents/salon/memory/prompts.py` (không sửa prompt).
- [ ] **Step 7: Kiểm toàn bộ** (sau Task 3 Step 8). `.venv/bin/python -m pytest -q` → PASS, chạy nền vì mất 4–6 phút. Không sửa frontend nên không cần build lại.
- [ ] **Step 8: Commit** `docs(chat): document daily chat history and update tooling`

## Rủi ro còn lại

- Danh sách ngày của khách nhắn nhiều năm vẫn là một danh sách dài (mỗi ngày một dòng). Chưa chia trang vì mỗi dòng rất nhỏ.
- Chưa đo thật số lần vào MongoDB; giảm 1 lần ghi mỗi lượt là tính từ code.
