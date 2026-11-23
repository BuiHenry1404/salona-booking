# Đợt 1 — giữ yêu cầu đặt lịch (P10, P11), ép `tool_choice`, giá dạng số máy — Implementation Plan

> **Đã thay một phần (23/11):** P10 / P11 và các task 3–12 thay bởi `docs/superpowers/specs/2026-11-23-agent-loop-design.md`. Còn hiệu lực: giá dạng nói và `machine_price` (Task 1–2, đã commit).

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Bot không còn "quên" yêu cầu đặt / đổi lịch mà chính Orchestrator đã nhận ra: code giữ yêu cầu thành dữ kiện, guard chặn câu trả lời chưa có đề xuất, lần viết lại bị ép gọi agent Đặt lịch; và giá không còn viết dạng số máy.

**Architecture:** Orchestrator khai intent bằng tham số bắt buộc (`service_task.for_booking/booking_request`, `decide_pending.new_request`). Code biến chúng thành `BookingRequestFact` (giữ qua lượt trong phiên chờ agent Dịch vụ), planner dựng hành động `booking_pending`, validator chặn mã `booking_pending`, lần viết lại mở và **ép** `appointment_task` một lần, sai tiếp thì câu mẫu hỏi giờ + mở phiên agent Đặt lịch. Giá: dữ kiện mang chuỗi giá dạng nói, validator thêm mã `machine_price`.

**Tech Stack:** Python 3.12, LangChain 1.4.6 `create_agent` + middleware, LangGraph, Motor/Mongo (replica set), pydantic v2, pytest + `tests/fakes.py` (`scripted`, `tool_call`).

**Spec:** `docs/superpowers/specs/2026-11-21-booking-request-and-machine-price-design.md` (thắng plan khi lệch). Đọc kèm `CONTEXT.md` và `docs/architech-agent.md`.

## Global Constraints

- Gói `app/agents/salon/` **0 regex** (`tests/test_regex_budget.py`): mọi bộ quét viết bằng duyệt ký tự.
- **Không từ điển ý định / ngữ pháp** trong code (bẫy 21); code chỉ quét dữ kiện (giờ, ngày, tiền, chữ số).
- Prompt, mô tả tham số tool, lời nhắc viết lại: **tiếng Anh, không câu mẫu tiếng Việt** (bẫy 17–18). Câu tiếng Việt chỉ ở `app/agents/salon/guard/templates.py`.
- Cổng ghi duy nhất `orchestrator/decide.py::apply_decision` (`tests/test_write_fence.py`). Không `interrupt()`.
- Không tin chữ model agent con (`SubagentResult.status` / `error_code`): dữ kiện từ ToolMessage và DB.
- Không gọi Azure khi chưa hỏi chủ dự án (quyết định 7) — mọi test dùng model giả.
- Pytest **một lệnh một lần** (chung `chatbot_test_db`): `.venv/bin/python -m pytest -q <path>`. Trước mỗi commit chạy file test của task; trước commit cuối chạy **toàn bộ** backend (~4–6 phút; chỉ được hỏng `tests/salon/subagents/test_shop_info.py::test_parse_then_is_open_at_answers_a_relative_question`, có sẵn).
- Git: làm trong worktree riêng (mục Chuẩn bị), **không** `stash` / `checkout` / `reset` working tree chính (dùng chung với phiên khác). Kiểm `git branch --show-current` trước mỗi commit. Commit message **tiếng Anh**, ngắn, kết thúc bằng dòng attribution `Co-Authored-By` mà phiên của implementer cung cấp. Không add `docs/superpowers/review.md`, `image.png`, `scripts/terminal_chat.py`.
- Mọi chữ khách / chữ model đưa vào bối cảnh hay fact: lọc `<` `>`, cắt **200 ký tự** (`booking_request`, `new_request`).
- Lời nhắc viết lại theo mã nằm ở dict `HINTS` (`orchestrator/middleware/reply_guard.py:60`); `tests/salon/test_prompts.py:143` và `tests/salon/orchestrator/test_middleware.py:1070` assert `set(HINTS) == set(CODES)` — **thêm mã vào `CODES` thì thêm `HINTS` cùng commit**.
- Mỗi task chạy test của mình **và** mọi file test chứa chỗ task đó đổi (grep tên hàm / tool trước khi chạy).

## Review Focus

1. Khách trả lời câu hỏi dịch vụ bằng chuyện khác (hỏi giờ mở cửa) khi yêu cầu đặt lịch đang được giữ → không hai câu hỏi trong một tin, phiên Dịch vụ vẫn giữ yêu cầu (test ở Task 7).
2. Lượt chạm trần thời gian / số lần gọi khi plan còn `booking_pending` → câu mẫu hỏi giờ có tên dịch vụ, phiên `appointment` được mở, không `GENERIC_FALLBACK` chen giữa (test ở Task 8, `run.py::_fallback`).
3. Phiên Dịch vụ hết hạn (10 phút) giữa hai lượt → không có `BookingRequestFact` cũ, hành vi như hiện nay (test ở Task 4).
4. Đổi giờ một đề xuất **dời** → đề xuất mới là `move` cùng lịch đích, không bao giờ thành lịch thứ hai (bẫy 22) (test ở Task 5 và Task 11).
5. Câu có SĐT tiệm, ngày "15.11.2026", năm "2026", giá có đơn vị → không bị `machine_price` (test ở Task 2).

---

## Chuẩn bị (trước Task 1)

- Nhánh `feat/langfuse-evals` (bộ eval) phải được **commit** trước (chủ dự án duyệt) — Task 12 chạy eval trên code của đợt này nên nhánh đợt này tách **từ nhánh eval**.
- Tạo worktree: `git worktree add ../salona-booking-dot1 -b feat/booking-request-guard feat/langfuse-evals`; symlink `.venv` và `.env` từ working tree chính (cả hai đã git-ignore).
- Chép vào worktree và commit một lần (`docs: add Đợt 1 spec, plan and tool_choice decision`): spec, plan này, `docs/2026-11-18-bugfix-approach.md`, thay đổi `CONTEXT.md` quyết định 1 (ngoại lệ `tool_choice`).

---

### Task 1: Giá dạng nói trong dữ kiện dịch vụ (M.1)

**Files:**
- Modify: `app/agents/salon/subagents/dispatch.py` (`_summary`, ~345-356)
- Modify: `app/agents/salon/shared/context.py` (`_render_fact`, ~407)
- Modify: `app/agents/salon/shared/text_scan.py` (nhận `spoken_price`), `app/agents/salon/guard/results.py` (import lại)
- Test: `tests/salon/subagents/test_dispatch.py`, `tests/salon/shared/test_context.py`

**Interfaces:**
- **Chuyển** `_amount`, `spoken_price`, `_MILLION`, `_THOUSAND` từ `guard/results.py` sang `shared/text_scan.py` (`guard/results.py` import `shared/context.py`, nên `shared/` import ngược sẽ vòng); `guard/results.py` re-export `spoken_price` để `planner.py` và test cũ không đổi. Chữ ký giữ nguyên: `spoken_price(low: int, high: int) -> str`.
- Produces: trong JSON tóm tắt, mỗi fact `kind == "service"` có khoá `price` (chuỗi nói), **không** có `price_min` / `price_max`; dòng fact dịch vụ trong `Facts this turn` có `price=<chuỗi nói>`.

- [ ] **Step 1: Test** `test_service_summary_shows_spoken_price_not_raw_numbers`: dựng `Extracted` với `ServiceFact(price_min=100000, price_max=150000, ...)`, gọi `_summary(...)`, `json.loads` → fact có `"price": "100 đến 150 nghìn"`, không có `price_min`/`price_max`; fact khác loại (time) giữ nguyên. Và `test_render_fact_service_includes_spoken_price` trong `test_context.py`: dòng chứa `price=100 đến 150 nghìn`.
- [ ] **Step 2:** Chạy hai test → FAIL.
- [ ] **Step 3:** Sửa `_summary` (đổ riêng `ServiceFact`) và `_render_fact`. Cập nhật các test hiện có đang kiểm `price_min` trong tóm tắt agent Dịch vụ.
- [ ] **Step 4:** `.venv/bin/python -m pytest -q tests/salon/subagents/test_dispatch.py tests/salon/shared/test_context.py tests/salon/subagents/test_service.py` → PASS.
- [ ] **Step 5:** Commit `feat(dispatch): show service prices in spoken form to the Orchestrator`.

### Task 2: Mã `machine_price` (M.2)

**Files:**
- Modify: `app/agents/salon/guard/validator.py` (`CODES`, `validate`, helper mới)
- Modify: `app/agents/salon/orchestrator/middleware/reply_guard.py` (`HINTS["machine_price"]`)
- Modify: `app/agents/salon/orchestrator/prompt.py` (luật giá: dẫn về chuỗi `price`)
- Modify: `tests/salon/guard/accuracy/cases.json`
- Test: `tests/salon/guard/test_validator.py`, `tests/salon/guard/test_accuracy.py`

**Interfaces:**
- Produces: `CODES` có `"machine_price"` ngay sau `"machine_time"`; `_has_machine_price(text: str, shop_phone_digits: str) -> bool`.

- [ ] **Step 1: Test** `test_machine_price_cases` (parametrize, `results.shop_phone="0901234567"`):
  - bắt: `"Dạ giá 100000-150000 ạ"`, `"Dạ giá 100.000-150.000 ạ"`, `"Dạ 1.200.000 ạ"`, `"Dạ giá 100.000 VND ạ"` (ghi rõ: "vnd" không là đơn vị);
  - không bắt: `"Dạ 350.000 - 700.000đ ạ"`, `"Dạ 350.000 – 700.000đ ạ"` (gạch dài), `"Dạ 100.000 đến 150.000 đồng ạ"`, `"Dạ 120 đến 150 nghìn ạ"`, `"Anh chị gọi 0901.234.567 ạ"`, `"…0901234567…"` (có và không có hành động `failed`), `"Anh chị gọi +84901234567 ạ"` và `"+84 901 234 567"` (so phần sau mã nước với SĐT bỏ số 0 đầu), `"Dạ ngày 15.11.2026 ạ"`, `"Dạ năm 2026 ạ"`, `"Dạ 14/11 ạ"`.
- [ ] **Step 2:** Chạy → FAIL.
- [ ] **Step 3:** Viết bộ quét riêng (không dùng `_tokenize_money` — nó gộp nhóm chữ số): số máy = ≥ 5 chữ số liền, hoặc nhóm `[.,]` + đúng 3 chữ số lặp; theo sau (bỏ khoảng trắng) không phải đơn vị trong `_MONEY_UNITS` (`shared/text_scan.py:43-51`); số trái của khoảng (`-`, `–`, `đến`, `tới`) mượn đơn vị số phải; bỏ mọi dãy chữ số là chuỗi con của chữ số SĐT tiệm, hoặc — khi đứng sau `+84` — chuỗi con của SĐT tiệm bỏ số `0` đầu. Lời nhắc viết lại tiếng Anh: `"Write prices exactly as the price strings in the facts or the reply plan say them; never as raw digits."` Prompt Orchestrator: luật giá dẫn về chuỗi `price`, không ví dụ tiếng Việt.
- [ ] **Step 4:** Thêm vào `cases.json`: `"100000-150000"` (bad, `machine_price`), `"350.000 - 700.000đ"` (ok). Chạy `tests/salon/guard tests/test_regex_budget.py tests/salon/test_prompts.py tests/salon/orchestrator/test_middleware.py` → PASS; 30 câu đúng cũ vẫn qua.
- [ ] **Step 5:** Commit `feat(guard): reject prices written as raw digits (machine_price)`.

### Task 3: Schema dữ kiện, tham số tool, luật chéo trường

**Files:**
- Modify: `app/agents/salon/shared/schemas.py`, `app/agents/salon/shared/context.py` (`_render_fact`)
- Modify: `app/agents/salon/orchestrator/tools.py` (`service_task`, `decide_pending` — **chỉ tham số + mô tả**, chưa dùng)
- Modify: `app/agents/salon/orchestrator/middleware/tool_rules.py` (`_violation`, `_HINTS`, `_service_choices`)
- Test: `tests/salon/orchestrator/test_tool_rules.py`, `tests/salon/shared/test_context.py`, `tests/salon/orchestrator/test_state.py`

**Interfaces:**
- Produces:
  ```python
  class BookingRequestFact(BaseModel):
      kind: Literal["booking_request"] = "booking_request"
      source: Literal["service", "change"]
      booking_request: Optional[str]          # đã lọc <> và cắt 200
      service_ids: list[str]
      asked_price: bool = False
      previous_at: Optional[Moment] = None    # nguồn "change"
      target_appointment_id: Optional[str] = None  # nguồn "change", đề xuất cũ là move
  ```
  thêm vào union `TurnFact`; `AgentStatusFact.booking_handled: bool = False`; `ProposalFact.target_appointment_id: Optional[str] = None`.
- `service_task(request, continue_session, asks_price, for_booking: bool, booking_request: Optional[str], runtime)`; `decide_pending(label, aside, reason, new_request: Optional[str], runtime)` — mọi tham số mới **required trong schema** (không default), `Optional` chỉ là cho phép `null`.
- Mã `ToolRulesMiddleware`: `"missing_booking_request"` (service_task, `for_booking=true` và `booking_request` null/rỗng), `"missing_new_request"` (decide_pending, `label="change"` và `new_request` null/rỗng); kiểm ngay sau `bad_args`. `_service_choices` thêm `service_ids` của mọi fact `kind == "booking_request"` trong `state["turn_facts"]`.
- Hàm dùng chung: `clip_request(text: Optional[str]) -> Optional[str]` trong `app/agents/salon/shared/text_scan.py`: bỏ `<` `>`, rồi `app.core.text.single_line(text, 200)`; rỗng → `None` (không regex).

- [ ] **Step 1: Test** `test_missing_booking_request_is_refused`, `test_missing_new_request_is_refused_for_change_only` (nhãn `approve` + `new_request=None` → không vi phạm), `test_booking_request_services_are_known_choices` (sau khi state có `BookingRequestFact(service_ids=["toc-cat-nu"])`, `appointment_task(service_ids=["toc-cat-nu"])` không bị `unknown_service`), `test_booking_request_fact_round_trips_through_state` (dump/validate qua `TurnFact`), `test_render_fact_booking_request`, và theo mẫu `test_service_task_schema_requires_asks_price` (`test_tool_rules.py:443`): `test_service_task_schema_requires_for_booking_and_booking_request`, `test_decide_pending_schema_requires_new_request` (có trong `required`, không default).
- [ ] **Step 2:** Chạy → FAIL.
- [ ] **Step 3:** Cài schema, tham số (mô tả tiếng Anh theo spec P10.1 / P11.1: `booking_request` = "the booking the customer asked for, day and time in their words, never computed"; `new_request` = "the full booking after the change: what the customer changed in their words, everything else from the pending proposal's spoken label in the context"), luật, `_HINTS` (gợi ý nói rõ thiếu tham số nào). Cập nhật **mọi** tool call giả: `grep -rnE '"(service_task|decide_pending)"' tests scripts evals` — đã biết: `tests/salon/turn/test_run.py` (kể cả hằng `DYE_PRICE` / `DYE` / `HAIR_LIST` ~910-912), `tests/salon/orchestrator/test_middleware.py`, `tests/salon/orchestrator/test_tool_rules.py` (`_DECIDE`), `tests/test_socketio_chat.py:532` (thêm `for_booking=False, booking_request=None` / `new_request=None`).
- [ ] **Step 4:** Chạy `tests/salon/orchestrator tests/salon/shared tests/salon/subagents tests/salon/turn/test_run.py tests/test_socketio_chat.py` → PASS.
- [ ] **Step 5:** Commit `feat(orchestrator): add booking intent params and BookingRequestFact`.

### Task 4: Dispatch giữ yêu cầu qua lượt (P10.2, P10.3)

**Files:**
- Modify: `app/agents/salon/subagents/dispatch.py` (`run_subagent`, `_write_session`, `render_session`), `app/agents/salon/orchestrator/tools.py` (`service_task` truyền `extra_memory`, bỏ đoạn OR `asks_price` ở wrapper — chuyển vào dispatch), `app/agents/salon/shared/context.py` (`_render_sessions`)
- Test: `tests/salon/subagents/test_dispatch.py`, `tests/salon/shared/test_context.py`

**Interfaces:**
- Consumes: Task 3 (`BookingRequestFact`, `clip_request`).
- Produces: `run_subagent(..., extra_memory: Optional[dict] = None)` — khoá của `extra_memory` đúng là `BOOKING_KEYS` (wrapper đổi `asks_price` → `asked_price`); hằng `BOOKING_KEYS = ("for_booking", "booking_request", "asked_price")` và `CHANGE_KEYS = ("target_appointment_id", "previous_at")` (memory phiên agent `service`); `render_session` **không** in `BOOKING_KEYS` lẫn `CHANGE_KEYS`; `_render_sessions` in thêm `holds_booking_request` cho phiên có `for_booking`.
- `continue_session=false` làm `session=None` (`dispatch.py:379`): luật "giữ khi dịch vụ nằm trong `candidates`" đọc `snapshot.sessions.get("service")` riêng.

Luật (spec P10.2–P10.3), mỗi luật một test:
- [ ] **Step 1: Tests**
  - `test_need_info_for_booking_keeps_request_in_service_session` (memory có ba khoá; `need_info` lần hai giữ nguyên);
  - `test_ok_identified_emits_booking_request_fact_before_closing` (phiên đã giữ yêu cầu, `continue_session=true`, agent `ok` + 1 dịch vụ `identified` → `BookingRequestFact(source="service", booking_request=<đã lưu>, service_ids=[id], asked_price=<OR>)`, phiên đóng);
  - `test_single_turn_for_booking_emits_fact` (lần gọi đầu `for_booking=true`, `ok` + `identified`);
  - `test_price_list_without_identified_emits_nothing`;
  - `test_continue_false_keeps_request_when_service_was_a_candidate` / `..._drops_when_not` (log `booking_request_dropped`);
  - `test_ok_without_identified_keeps_session_open` (không gọi `close`, hạn không đổi, log `booking_request_unresolved`);
  - `test_asked_price_is_ored_into_identified_service_facts`;
  - `test_turn_two_for_booking_false_still_keeps_saved_request` (log `booking_request_kept`);
  - `test_service_failed_on_turn_one_logs_request_lost` (không mở phiên, log `booking_request_lost`);
  - `test_booking_keys_hidden_from_service_agent_render` và `test_orchestrator_sees_holds_booking_request`;
  - Review Focus 3: `test_expired_service_session_yields_no_booking_fact`.
- [ ] **Step 2:** Chạy → FAIL.
- [ ] **Step 3:** Cài. Log không chứa chữ khách / `booking_request`.
- [ ] **Step 4:** `tests/salon/subagents tests/salon/shared tests/salon/orchestrator tests/salon/turn/test_run.py` → PASS (`test_service_task_marks_asked_price_facts`, `test_asks_price_on_a_price_list_marks_no_fact`, `test_tool_rules.py:457-499`, phải còn xanh).
- [ ] **Step 5:** Commit `feat(dispatch): keep a booking request across a service question`.

### Task 5: `booking_handled` và lịch đích (P10.4, P11.3)

**Files:**
- Modify: `app/agents/salon/subagents/dispatch.py` (`Extracted.booking_handled`, `RunContext.target_appointment_id`, `_write_session`, `AgentStatusFact` ghi cờ)
- Modify: `app/agents/salon/subagents/appointment/agent.py` (`extract_appointment`), `app/agents/salon/subagents/appointment/tools.py` (`propose_appointment`)
- Test: `tests/salon/subagents/test_appointment.py`, `tests/salon/subagents/test_dispatch.py`

**Interfaces:**
- Consumes: Task 3 (`ProposalFact.target_appointment_id`, `AgentStatusFact.booking_handled`, `BookingRequestFact`).
- Produces: `Extracted.booking_handled: bool = False`; `Extracted.tool_errors: list[str] = []` (`extract_appointment` gom `data["error"]` của ToolMessage `propose_appointment` / `find_free_slots`); hằng `TIME_ERRORS = frozenset({"time_passed", "closed_day", "outside_hours", "slot_unavailable", "already_yours"})`; hàm thuần trong `dispatch.py` `_booking_handled(extracted: Extracted, *, opened_session: bool, question_fields: list[str], target: Optional[str]) -> bool`, gọi **sau** `_write_session`; `RunContext.target_appointment_id: Optional[str] = None` (dispatch đặt từ `BookingRequestFact(source="change")` của lượt, hoặc `memory.target_appointment_id` của phiên `appointment` đang tiếp); `propose_appointment` có lịch đích: `replaces_appointment_id` null → tự điền; khác → lỗi `"wrong_target"`. `ProposalFact.target_appointment_id` lấy từ `proposal.appointment_id` trong DB (`_proposal_fact`, `appointment/agent.py:68`), không từ payload. `replaces_appointment_id` chỉ có trong schema khi khách có lịch sắp tới (`appointment/tools.py:333`): tự điền làm trong **thân** `propose_appointment`; lịch đích không còn trong `upcoming` thì trả lỗi sẵn có của `own_booked`. `extract_appointment` **chép** `target_appointment_id` (từ `ctx.target_appointment_id` hoặc memory phiên cũ) và `previous_at` vào `memory` (hiện dựng lại 5 khoá cố định, `appointment/agent.py:206-212`, sẽ làm rơi chúng). Phiên `appointment` mở vì lỗi giờ khi status `failed` (hiện `_write_session` trả `False`): `fields=["time"]`, `question.text` chuỗi tiếng Anh cố định, `task` = `booking_request` của fact hoặc hằng `REBOOK_TASK = "Rebook the released proposal at the new time the customer asked for"` (định nghĩa ở `dispatch.py`, Task 8 dùng lại), `memory.time_error=<mã>`, `opened_turn_id` = lượt hiện tại, rồi `holder.mark_stale()`.

- [ ] **Step 1: Tests** (bảng spec P10.4, mỗi dòng một test): tạo được `book` (không lịch đích) → `True`; có lịch đích mà tạo `book` → `False`; tạo `move` đúng đích → `True`; `TimeFact taken` → `True`; `need_info` mở phiên hỏi giờ → `True`; `need_info(["service"])` hay ToolMessage `service_unclear` → `False`; `outside_hours` trong lượt có `BookingRequestFact` → phiên `appointment` mở `fields=["time"]` và `True`; cùng lỗi khi lượt **không** có fact → không mở phiên (hành vi cũ); `timeout` / `schema_invalid` / tự khai `failed` không dữ kiện → `False`; `propose_appointment` tự điền `replaces_appointment_id`, và `wrong_target` (Review Focus 4); `test_need_info_keeps_target_appointment_in_session_memory`; `test_continued_session_twice_still_proposes_a_move`.
- [ ] **Step 2:** Chạy → FAIL.
- [ ] **Step 3:** Cài.
- [ ] **Step 4:** `tests/salon/subagents` → PASS.
- [ ] **Step 5:** Commit `feat(appointment): mark when a booking request was really handled`.

### Task 6: `decide_pending` sinh yêu cầu khi đề xuất bị nhả (P11.2)

**Files:**
- Modify: `app/agents/salon/orchestrator/tools.py` (`decide_pending`)
- Modify: `app/agents/salon/subagents/dispatch.py` (agent `service`: mang `CHANGE_KEYS`)
- Test: `tests/salon/orchestrator/test_tool_rules.py` (test wrapper `decide_pending` ở ~339-430, helper `_orchestrator_turn` ~317), `tests/salon/subagents/test_dispatch.py`

**Interfaces:**
- Consumes: Task 3. `PendingView` (`snapshot.pending`: `at`, `kind`, `target_id`, `service_ids`).
- Produces: khi `outcome.outcome == "superseded"` và `pending.kind != "cancel"`: thêm `BookingRequestFact(source="change", booking_request=clip_request(new_request), service_ids=pending.service_ids, previous_at=pending.at, target_appointment_id=pending.target_id if pending.kind == "move" else None)` vào `turn_facts` cùng `DecisionFact`.

- Produces (P11.4): khi lượt có `BookingRequestFact(source="change")` và agent `service` trả `need_info`, dispatch chép `CHANGE_KEYS` vào memory phiên `service` (ẩn khi render, Task 4); khi phiên đó đóng và sinh fact `service` (Task 4), fact mang lại `target_appointment_id` / `previous_at`.

- [ ] **Step 1: Tests:** `test_change_then_service_question_keeps_target_in_service_session`, `test_service_fact_after_change_carries_target_back`; `change` → fact đúng các trường; `approve` bị veto hạ thành `change` (`decide.py:159-160`) → fact với `booking_request=None`; đề xuất `cancel` bị đổi → không fact; `same_time_as_pending` → không fact; `reject` / `approve` thành công → không fact.
- [ ] **Step 2:** Chạy → FAIL. **Step 3:** Cài. **Step 4:** `tests/salon/orchestrator tests/salon/subagents` → PASS.
- [ ] **Step 5:** Commit `feat(decide): keep the change request when a pending proposal is superseded`.

### Task 7: Planner `booking_pending` + mã validator (P10.5, P10.6, P11.4)

**Files:**
- Modify: `app/agents/salon/guard/planner.py`, `app/agents/salon/guard/validator.py`, `app/agents/salon/orchestrator/middleware/reply_guard.py` (`HINTS["booking_pending"]` — câu tạm, Task 10 chỉnh chữ)
- Modify: `tests/salon/guard/test_accuracy.py` (+ `builders.py` nếu cần): ca nhận khoá `turn.booking_request` (`{"source", "services", "booking_request", "previous_at"?}`) dựng `BookingRequestFact`
- Test: `tests/salon/guard/test_planner.py`, `tests/salon/guard/test_validator.py`, `tests/salon/guard/accuracy/cases.json`

**Interfaces:**
- Consumes: Task 3, Task 5 (`AgentStatusFact.booking_handled`).
- Produces: `ActKind` + `_BOOKING_ACTS` có `"booking_pending"` (thứ tự: … `released` → `booking_pending` → `proposal` …). `PlanAct(act="booking_pending", fields={"services": [tên], "booking_request": str|None, "previous_at": spoken|None, "source": "service"|"change"}, clocks=[], prices=[], service_names=[])` — **một** hành động mỗi plan. Helper gộp dùng chung với Task 8: `booking_request_of(results: TurnResults) -> Optional[BookingRequestFact]` (gộp fact `change` + `service`: dịch vụ từ fact `service` mới nhất, lịch đích / `previous_at` từ fact `change`; tên dịch vụ của fact `change` tra qua `results.services` / `PendingOutcome.service_ids`). `CODES` có `"booking_pending"` ngay sau `"pending_undecided"`; khi phát mã này validator nối JSON của act `booking_pending` vào `Verdict.missing` (để lời nhắc có `booking_request` / `previous_at`).

- [ ] **Step 1: Tests (planner):** dựng từ fact; gỡ khi có `AgentStatusFact(appointment, booking_handled=True)` bất kể thứ tự fact (hai thứ tự cùng vòng); giữ khi `booking_handled=False` (kể cả agent `failed`/`timeout`); không dựng khi `pending_undecided`; không dựng khi lượt vừa mở phiên `service` (`need_info`); fact `change` + fact `service` → một hành động, dịch vụ của fact `service` mới nhất, `previous_at` từ fact `change`; `released` đứng trước `booking_pending`; có `booking_pending` → không hỏi lại phiên chờ lượt trước (`_earlier_session`) và `asks_already` coi như đã có câu hỏi; `service_names` rỗng (không làm `plan_missing`). Review Focus 1: lượt khách hỏi giờ mở cửa khi phiên Dịch vụ giữ yêu cầu → plan có `hours` + hỏi lại phiên Dịch vụ, **không** `booking_pending`, một câu hỏi.
- [ ] **Step 2: Tests (validator):** plan còn `booking_pending` → mã `booking_pending` (câu "đã đổi … 9 giờ" có giờ cũ vẫn bị chặn); không ảnh hưởng `plan_missing`. `cases.json`: thêm ca P10 lượt 2 chỉ báo giá (bad, `booking_pending`) và ca P11 "đã được đổi rồi ạ" (bad).
- [ ] **Step 3:** Chạy → FAIL. **Step 4:** Cài. **Step 5:** `tests/salon/guard tests/salon/test_prompts.py tests/salon/orchestrator` → PASS (30 câu đúng cũ vẫn qua; `set(HINTS) == set(CODES)` xanh).
- [ ] **Step 6:** Commit `feat(guard): plan and enforce a pending booking request`.

### Task 8: Câu mẫu và phiên khi sai lần hai / hết giờ (P10.8, P11.4)

**Files:**
- Create: `app/agents/salon/guard/booking_pending.py`
- Modify: `app/agents/salon/guard/templates.py` (câu mới), `app/agents/salon/orchestrator/middleware/reply_guard.py`, `app/agents/salon/turn/run.py` (`_fallback` ~354-371 và nhánh nút ~427-437). Phiên: dựng **đủ** `WaitingSession` rồi `WaitingSessionService.open` (spec P10.8) — không thêm hàm cập nhật từng phần
- Test: Create `tests/salon/guard/test_booking_pending.py`; Modify `tests/salon/guard/test_templates.py`, `tests/salon/turn/test_run.py`

**Interfaces:**
- Consumes: Task 7 (hành động `booking_pending`), `PlanAsk`, `ReplyPlan.asked_session`, `WaitingSessionService`.
- Produces:
  ```python
  @dataclass
  class Settled:
      plan: ReplyPlan                       # không còn act "booking_pending"
      open_session: Optional[WaitingSession]  # phiên "appointment" cần mở/thay, hoặc None
  def settle_for_template(plan: ReplyPlan, results: TurnResults) -> Settled
  ```
  `PlanAsk` thêm `source: Optional[Literal["booking_pending"]] = None`, `service_names: list[str] = []`, `move: bool = False`. Dữ liệu dựng phiên lấy qua `booking_request_of(results)` (Task 7) — không viết lại luật gộp; `user_id` = `results.snapshot.customer.id`; `next_requests` từ `results.snapshot.sessions.get("appointment")`. Câu `released` riêng: `settle_for_template` đặt `fields["then_booking"] = True` trên act `released` trong **cả ba** nhánh (kể cả nhánh `offer` và nhánh ask của agent khác thắng); `_act_sentence` đọc cờ đó. Câu mẫu mới trong `templates.py`: hỏi giờ có nhắc dịch vụ (vd *"Dạ để em đặt lịch {services} cho {address}, {address} nói lại giúp em giờ muốn đặt ạ?"*; bản `move`: "đổi lịch"), câu `released` riêng khi theo sau là `booking_pending` (không dùng `REJECTED_REPLY`). Không nói "đã đặt" / "đã ghi" / "đã đổi".

Luật (spec P10.8, P11.4): plan đã có `ask` của phiên agent khác → gỡ act, không mở phiên, log `booking_request_lost`; plan có `offer` → không thêm câu hỏi giờ, vẫn mở phiên với các giờ đó làm `options`; còn lại → `PlanAsk(fields=["time"], options=[], agent="appointment", source="booking_pending", service_names=…)`, `asked_session="appointment"`; phiên: chưa có → mới (`task` = `booking_request` hoặc `REBOOK_TASK` (Task 5) khi null, `memory.service_ids`, `target_appointment_id`, `previous_at`); đã có → **thay**, chỉ giữ `next_requests`, `opened_turn_id` = lượt hiện tại.

- [ ] **Step 1: Tests** (`test_booking_pending.py`): ba nhánh trên; thay phiên giữ `next_requests`; `task` null → chuỗi cố định. `test_templates.py`: câu hỏi giờ có tên dịch vụ, bản `move`, không có "đã đặt"/"đã đổi". `test_run.py` (Review Focus 2): ép `_fallback` (trần hoặc timeout giả) khi plan còn `booking_pending` → câu có tên dịch vụ + hỏi giờ, phiên `appointment` mở, không `GENERIC_FALLBACK`.
- [ ] **Step 2:** Chạy → FAIL. **Step 3:** Cài; ở `reply_guard.py` (sai lần hai) và **mọi** chỗ `compose(plan…)` trong `run.py`, thứ tự: `settle_for_template` → mở phiên (trong `_shielded` ở `run.py`) → `close_opened_in_turn(keep=settled.plan.asked_session)` → `compose(settled.plan, …)`; `announce_turn_ids` lấy từ plan đã settle. Thêm test log `booking_request_lost` ở nhánh ask của agent khác thắng.
- [ ] **Step 4:** `tests/salon/guard tests/salon/turn` → PASS.
- [ ] **Step 5:** Commit `feat(guard): fall back to a time question that keeps the booking request`.

### Task 9: Lần viết lại: mở, ép và trả lại lượt (P10.7)

**Files:**
- Modify: `app/agents/salon/orchestrator/state.py` (`booking_retry_used: NotRequired[bool]`), `app/agents/salon/orchestrator/middleware/turn_start.py` (đặt lại `False` cạnh `guard_rewrites`, ~86), `app/agents/salon/orchestrator/middleware/context.py` (`offered_tools`, `awrap_model_call`), `app/agents/salon/orchestrator/middleware/reply_guard.py` (`aafter_model`)
- Test: `tests/salon/orchestrator/test_middleware.py`

**Interfaces:**
- Consumes: Task 7 (plan có `booking_pending`).
- Produces: `offered_tools(tools, *, has_pending, pending_decided, rewriting, codes, booking_pending: bool, appointment_called_after_hint: bool, booking_retry_used: bool) -> list`; `force_appointment(...) -> bool` (cùng điều kiện mở; đọc **plan tính lại**, không đọc mã của lời nhắc) → `awrap_model_call` gọi `request.override(tools=…, tool_choice="appointment_task")` — `ModelRequest.tool_choice: Any | None` (`langchain/agents/middleware/types.py:80`), `factory.py:1487` truyền thẳng vào `bind_tools`, `langchain_openai` nhận tên tool dạng chuỗi; mọi lần khác `tool_choice` là `None`. Quan sát trong test: `ScriptedChatModel.bind_tools` ghi `bind_kwargs` (`tests/fakes.py:70-73`), `Recorder` (`test_middleware.py:102`) ghi tools được đưa.
- Trả lại lượt viết lại — ba ca: câu sau tool đạt → gửi như thường; câu sai, plan tính lại hết `booking_pending`, `booking_retry_used=False` → coi là lần sai đầu: xoá lời nhắc cũ, thêm lời nhắc mới, `guard_rewrites=1`, `booking_retry_used=True`, `jump_to="model"` (lần gọi kế không mở `appointment_task`); sai nữa → câu mẫu (Task 8).

- [ ] **Step 1: Tests:** viết lại + `booking_pending` + chưa gọi + `booking_retry_used=False` → tools gồm `appointment_task` **và** `tool_choice` ép nó; đã có ToolMessage `appointment_task` sau lời nhắc (kể cả bị `ToolRulesMiddleware` từ chối) → không mở, không ép; `booking_retry_used=True` → không; lần gọi model ngay sau tool → không ép (`tool_choice` không đặt); không phải viết lại → không ép bao giờ; `pending_undecided` + `booking_pending` → lần viết lại mở `decide_pending` trước, không ép `appointment_task`; **sau** `decide_pending(change)` trong lần viết lại, plan tính lại có `booking_pending` → lần gọi model kế được mở **và ép** `appointment_task` (`test_force_after_decide_in_rewrite`). `aafter_model`: sau tool trong lần viết lại **và** plan tính lại hết `booking_pending` → xoá lời nhắc, `guard_rewrites=0`, `booking_retry_used=True`; plan vẫn còn → không trả lại (sai tiếp → câu mẫu).
- [ ] **Step 2:** Chạy → FAIL. **Step 3:** Cài. **Step 4:** `tests/salon/orchestrator tests/salon/turn/test_run.py` → PASS.
- [ ] **Step 5:** Commit `feat(guard): force appointment_task once when a rewrite owes a booking`.

### Task 10: Prompt và lời nhắc (P10.9, P11.5)

**Files:**
- Modify: `app/agents/salon/orchestrator/prompt.py` (dòng ~104-114 và phần Pending proposal), `app/agents/salon/orchestrator/tools.py` (`_REQUEST_DESCRIPTION` ~46-49), `HINTS["booking_pending"]` (`reply_guard.py:60`)
- Test: `tests/salon/test_prompts.py`

- [ ] **Step 1: Tests** trong `test_prompts.py`: prompt nhắc `for_booking`, `booking_request`, `new_request`, `booking_pending`; **không** còn cụm "in that same turn" của luật P10 cũ; không ký tự tiếng Việt (luật sẵn có); lời nhắc `booking_pending` là tiếng Anh, bảo chép `booking_request` / `new_request` vào `appointment_task.request`, và lời nhắc dựng cho một plan nguồn `change` có `previous_at` (qua `Verdict.missing`, Task 7).
- [ ] **Step 2:** Chạy → FAIL. **Step 3:** Sửa theo spec P10.9 (thay `104-105`, thay `106-110`, ngoại lệ cho `111-114`) và P11.5 ("after decide_pending(change) call appointment_task in this turn with the full new booking; never say it was changed before a new proposal exists"). **Step 4:** PASS.
- [ ] **Step 5:** Commit `docs(prompts): describe booking intent params and the booking_pending rule`.

### Task 11: Kịch bản nhiều lượt bằng model giả, tài liệu, toàn bộ suite

**Files:**
- Modify: `tests/salon/turn/test_run.py`
- Modify: `CONTEXT.md` (quyết định 18 — ngoại lệ tool khi viết lại; bảng Chốt cứng hàng "Câu trả lời"; mục Trạng thái), `docs/architech-agent.md` luật 5

- [ ] **Step 1: Tests** (`scripted` cho Orchestrator + agent con; **không** vá đồng hồ — `now_utc` được import riêng ở nhiều module — mà dùng "thứ 4 tuần sau" và tính ngày mong đợi từ `now_utc()` thật như bộ eval; mỗi test P10/P11 assert `orchestrator_model.bind_kwargs` có **đúng một** lần `tool_choice == "appointment_task"` và tools lần đó chỉ gồm `appointment_task` — model giả trả tool call theo kịch bản dù tool bị ẩn, nên chỉ `bind_kwargs` chứng minh được "mở" và "ép"):
  - `test_p10_service_answer_then_booking_proposal`: lượt 1 *"cô muốn cắt tóc thứ 4 tuần sau lúc 2h chiều, giá bao nhiêu?"* (`service_task(for_booking=true, booking_request=…)` → `need_info`); lượt 2 *"cắt tóc nữ"*: model lần đầu chỉ viết câu giá → guard chặn `booking_pending` → lần viết lại bị ép `appointment_task` → đề xuất thứ Tư 14:00 Cắt tóc nữ; câu cuối có giá;
  - `test_p10_falls_back_to_time_question_when_rewrite_fails`;
  - `test_p11_change_creates_new_proposal`: đề xuất Sơn thường 9:00 → *"à đổi sang 10 giờ đi em"* → `decide_pending(change, new_request=…)` → model viết "đã đổi" → chặn → ép → đề xuất 10:00 Sơn thường;
  - `test_p11_change_of_a_move_proposal_stays_a_move` (Review Focus 4): sau khi khách đồng ý, chỉ còn **một** lịch.
  - Hai ca rủi ro còn lại của spec, ghi rõ là **hành vi hiện có** (không phải mong muốn): `test_residual_turn_one_for_booking_false_is_not_kept`, `test_residual_turn_two_without_service_task_has_no_booking_pending`.
  - `test_service_question_after_unclear_is_not_handled_multi_turn` (agent Đặt lịch `need_info(["service"])` sau `service_unclear` → câu cuối không hỏi lại dịch vụ vừa rõ) và `test_time_error_after_change_asks_new_time` (lỗi giờ sau `change` → câu "đã đổi" chỉ nhắc giờ cũ bị chặn, câu cuối hỏi giờ).
- [ ] **Step 2:** Chạy → sửa tới PASS (lỗi ở đây là lỗi tích hợp của Task 3–10; sửa ở task gốc, commit riêng).
- [ ] **Step 3:** Cập nhật tài liệu.
- [ ] **Step 4:** Toàn bộ backend `.venv/bin/python -m pytest -q` → chỉ hỏng test có sẵn.
- [ ] **Step 5:** Commit `test(turn): multi-turn coverage for booking requests; update CONTEXT`.

### Task 12: Đo bằng eval Langfuse (cần chủ dự án cho phép — gọi Azure)

- [ ] **Step 1:** **Hỏi chủ dự án** trước khi chạy.
- [ ] **Step 2:** `PYTHONPATH=. .venv/bin/python scripts/eval_langfuse.py run --yes --run-name "dot1-full"` (toàn bộ 20 kịch bản), rồi ba lần `--only p10-service-then-booking,missing-time-asks,change-time-while-pending,price-list-no-raw-digits --run-name "dot1-target-<n>"`.
- [ ] **Step 3:** So với mốc `toan-bo-v4-20261121-1412` (14/20) trên Langfuse (Datasets → `salon-booking` → Compare). Đích (spec Mục tiêu 6): 4 kịch bản đích đạt ở cả 3 lần; không kịch bản nào đang đạt bị trượt. Đọc transcript các lượt trượt theo anti-goals; thêm câu mới vào `cases.json` nếu có.
- [ ] **Step 4:** Ghi kết quả (tên run, tỉ lệ) vào `CONTEXT.md` mục Trạng thái; commit `docs: record Đợt 1 eval results`. Sau đó `superpowers:finishing-a-development-branch` → PR `feat/booking-request-guard` → `henry/develop`.
