# BookingState (bản nháp đặt lịch trong state của graph) + vòng hỏi – gọi agent — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Việc đặt / dời / huỷ đang dở là một bản nháp `booking` trong state của graph (checkpointer), câu hỏi lại của việc chỉ hỏi thông tin là `open_questions`; Orchestrator đọc hai khối đó để biết còn thiếu gì, tự chọn agent, khách hỏi chen thì câu trả lời nhắc lại tối đa 2 lần; agent Đặt lịch chỉ giữ giờ, code ghép đề xuất ở một chỗ; phiên chờ Mongo bị xoá hẳn.

**Architecture:** Tool không bao giờ ghi `booking`: lần gọi agent con chỉ phát dữ kiện vào `turn_facts`. Module thuần `app/agents/salon/shared/booking.py` giữ mọi phép đổi (`fold`, `after_decision`, `align`, `start_turn`, `missing`, `service_ready`). `BookingMiddleware.abefore_model` (trước mọi lần gọi model) gộp dữ kiện, gọi `orchestrator/compose.py::compose` — chỗ duy nhất tạo đề xuất đặt / dời — rồi `align` với Mongo. Đầu lượt (gõ chữ và nút bấm) dùng chung `orchestrator/turn_state.py::start_of_turn`. Lịch và đề xuất vẫn chỉ ở Mongo.

**Tech Stack:** Python 3.12, LangChain 1.4.6 `create_agent` + middleware, LangGraph 1.2.16 (checkpointer Mongo), Motor/Mongo replica set, pydantic v2, pytest + `tests/fakes.py` (`scripted`, `tool_call`, `tool_calls`); frontend React + vitest.

**Spec:** `docs/superpowers/specs/2026-11-24-booking-state-design.md` (gọi "spec 24/11"; thắng khi lệch) **và** `docs/superpowers/specs/2026-11-23-agent-loop-design.md` (gọi "spec 23/11"; nguồn cho mọi hành vi spec 24/11 không nhắc: `hold_slot`, luật "dịch vụ sẵn sàng", khung 60 phút, guard). Executor đọc cả hai, cùng `CONTEXT.md` (Quyết định, Chốt cứng, Bẫy) và `docs/architech-agent.md`. **Thay** plan `2026-11-23-agent-loop.md`. Lệch tên so với spec 24/11 (spec để builder quyết): module thuần đặt ở `shared/booking.py` (spec viết `booking/state.py`) để `guard/` import được.

## Global Constraints

- Gói `app/agents/salon/` **0 regex** (`tests/test_regex_budget.py`).
- **Không từ điển ý định / ngữ pháp** (bẫy 21): code chỉ đọc dữ kiện có cấu trúc (tham số tool, ToolMessage, DB, state), không đọc chữ khách để đoán ý.
- Prompt, docstring / mô tả tool, mô tả tham số, `ask_text` / `task` code dựng, lời nhắc viết lại: **tiếng Anh, không câu mẫu tiếng Việt** (bẫy 17–18). Câu tiếng Việt chỉ ở `app/agents/salon/guard/templates.py` (và chuỗi hiển thị ngoài gói agent).
- **Write fence** (`tests/test_write_fence.py`): chỉ `orchestrator/decide.py::apply_decision` gọi `ProposalService.approve`; `ProposalService.create` chỉ ở `subagents/appointment/tools.py` (sau Task 6: chỉ kind `"cancel"`) và `orchestrator/compose.py`. Không `interrupt()`.
- **State chỉ mang JSON thuần** (`app/agents/checkpoint.py` điều 3): `booking`, `open_questions` là `dict` / `list` / `str` / `int` / `bool` / `None`; mốc giờ là `Moment.model_dump(mode="json")` = `{"iso", "spoken"}`; không `datetime`, `set`, `tuple`, pydantic.
- **Tool không ghi `booking` / `open_questions`.** Chỉ bốn nơi ghi, không bao giờ chung một bước của graph: `TurnStartMiddleware`, `BookingMiddleware`, `ReplyGuardMiddleware` (chỉ `reminders`), `aupdate_state` trong `turn/run.py`.
- `shared/` **không import** `guard/`, `orchestrator/`, `subagents/`, `turn/`, `memory/`; `guard/` không import `orchestrator/`; `orchestrator/middleware/tool_rules.py` không import `orchestrator/tools.py`.
- Hạn bản nháp, câu hỏi mở và đề xuất đều **30 phút**; bản nháp và câu hỏi mở tính **từ tin cuối của khách** (`last_customer_at`, phép so `>=` — cùng `< 30` của `app/services/conversation_thread.py:28`); `now` của lượt = `context.asked_at`. Đề xuất hết hạn không mở lại gì.
- **Không ép tool:** không `tool_choice`. `MAX_REMINDERS = 2` cho bản nháp và cho từng câu hỏi mở; hết lượt nhắc vẫn giữ.
- Mọi lịch chiếm khung cố định `settings.booking_slot_minutes`.
- Không tin chữ model agent con: `status` qua `reconcile`, dữ kiện từ ToolMessage và DB (bẫy 16).
- **Không gọi Azure** trong test (model giả); không chạy `scripts/test_live_*`, eval Langfuse hay benchmark — Task 14 do controller hỏi chủ dự án.
- Test có **nhiều agent con chạy cùng vòng** dùng `subagents_by_agent` (Task 6).
- Pytest **một lệnh một lần** (chung `chatbot_test_db`): `.venv/bin/python -m pytest -q <paths>`. Mỗi task chạy test của nó và mọi file test tham chiếu code nó đổi (grep trước). Trước commit cuối của mỗi task chạy **toàn bộ** backend `.venv/bin/python -m pytest -q` (~3–6 phút). **Không chạy suite vắt qua nửa đêm** (một số test phụ thuộc ngày; hỏng kiểu đó chạy lại). Hỏng có sẵn được phép duy nhất: `tests/salon/subagents/test_shop_info.py::test_parse_then_is_open_at_answers_a_relative_question`.
- `validator.CODES` và `HINTS` (`orchestrator/middleware/reply_guard.py:60`) cùng tập; mỗi mã từ chối của `ToolRulesMiddleware` có câu gợi ý riêng trong `_HINTS` (`tool_rules.py:58`) — thêm mã thì thêm hint **cùng commit**.
- Task đổi schema tool phải cập nhật **mọi** tool call giả: `grep -rnE '"(appointment_task|service_task|shop_info_task|decide_pending|propose_appointment|hold_slot|close_task)"' tests scripts evals`.
- Task đổi hành vi mà test khác dựa vào thì sửa các test đó **trong cùng task** để mỗi commit giữ suite xanh. Phần đánh dấu **(tạm)** trong một task tồn tại để giữ suite xanh giữa đợt và bị task ghi rõ xoá đi.
- Git: làm trong worktree riêng `/home/henryb1/Desktop/HenryB1/data/salona-booking-state`, nhánh `feat/booking-state` tách từ `henry/develop` (tạo bằng skill `superpowers:using-git-worktrees`; spec 24/11 và plan này phải được commit vào `henry/develop` trước). Kiểm `git branch --show-current` trước mỗi commit; **không** `stash` / `checkout` / `reset` thư mục chính. Commit message **tiếng Anh**, ngắn, kết thúc bằng dòng `Co-Authored-By` mà phiên của implementer cung cấp. Không add `docs/superpowers/review.md`, `image.png`, `scripts/terminal_chat.py`.

## Review Focus

1. **Hai tin gửi liền nhau, tin đầu bị huỷ giữa vòng tool** ("3h chiều mai" rồi "cắt tóc nữ") — khách không phải nói lại giờ: agent nhận cả tin chưa được trả lời (Task 5: `test_subagent_sees_unanswered_customer_messages`; Task 12: `test_two_quick_messages_keep_the_time`).
2. **Quyết định bị áp hai lần trong một lượt nhiều vòng tool** (P11: `decide_pending(change)` → giữ 15:00 → thêm dịch vụ) — giờ 15:00 không bị xoá, không đề xuất lại 14:00 (Task 5: `test_decision_is_folded_once`; Task 12: `test_p11_three_rounds_keeps_the_new_time`).
3. **Đề xuất đã tạo trong Mongo nhưng state chưa kịp lưu** (lượt bị huỷ sau `ProposalService.create`, agent quá giờ sau `propose_cancel`) — lượt sau bản nháp trỏ đúng đề xuất, nút Đồng ý không xoá nhầm bản nháp khác (Task 3: `test_align_rebuilds_the_draft_from_a_pending_proposal`; Task 5: `test_turn_start_aligns_with_mongo`).
4. **Khách hỏi chen khi vừa có bản nháp vừa có câu hỏi mở cùng hỏi dịch vụ** — trả lời "nữ" một lần đóng cả hai, không bị hỏi lại (Task 3: `test_identified_candidate_closes_the_open_service_question`; Task 12: `test_one_answer_settles_the_price_question_and_the_booking`).
5. **Bấm nút khi bản nháp đã hết hạn, hoặc bấm Không khi còn lịch kế** — không lỗi, không hồi sinh bản nháp cũ; lịch kế vẫn được đề xuất (Task 5: `test_button_turn_expires_a_stale_draft`; Task 8: `test_rejecting_the_first_request_still_proposes_the_next`).

---

### Task 1: Khung lịch cố định, "dự kiến khoảng X", hạn đề xuất 30 phút

Đặt đầu tiên để `check_hold` và bộ ghép chỉ kiểm một độ dài khung. Thêm: `app/services/proposal.py:42` `PROPOSAL_MAX_AGE_MINUTES = 30` và `tests/test_proposal_service.py:45` `assert PROPOSAL_MAX_AGE_MINUTES == 30` (spec 23/11 quyết định 6).

**Files:**
- Modify: `app/services/service_catalog.py:67-73` (xoá `duration_for` — quyết định 21), `app/services/appointment.py:128, 230-238` (`create`, `reschedule`), `app/services/proposal.py:117-122` (`create`), `app/agents/salon/subagents/appointment/tools.py:140-144, 355-363` (`_duration`, mô tả `find_free_slots`)
- Modify: `app/services/appointment.py:23-80` (`AppointmentDetail.estimated_minutes`, `describe_appointments`), `app/api/v1/schemas.py:64-73` (`AppointmentResponse.estimated_minutes`)
- Modify: `app/core/vi_format.py` (`format_vi_duration`), `app/telegram/notify.py:29-46`
- Modify: `frontend/src/lib/viDate.ts` (`formatViDuration`), `frontend/src/lib/api.ts:57` (kiểu lịch), `frontend/src/components/AppointmentCard.tsx:15-25, 59-61`
- Test: `tests/test_service_durations.py`, `tests/test_service_catalog.py:53-57`, `tests/test_telegram_notify.py`, `tests/test_vi_format.py`, `tests/test_api_flow.py`, `frontend/src/components/AppointmentCard.test.tsx`, và mọi test assert thời lượng theo dịch vụ (`grep -rn "duration_minutes ==\|duration_minutes) ==\|, 120)\|, 45)" tests`)

**Interfaces:**
- Produces: mọi lịch / đề xuất mới và dời có `duration_minutes == settings.booking_slot_minutes`; `reschedule(service_ids=None)` vẫn giữ `service_ids` cũ nhưng không giữ thời lượng cũ. `fits_before_closing` (`app/services/shop.py:176`) không đổi — được gọi với khung cố định.
- **Giữ kiểm id dịch vụ lạ:** `AppointmentService.create`, `reschedule` và `ProposalService.create` vẫn gọi `catalog.get_many(service_ids)` khi có id (ném `UnknownServiceError`) — `tests/test_api_flow.py:168::test_unknown_service_id_is_400` phải còn xanh.
- Produces: `AppointmentDetail.estimated_minutes: Optional[int]` = tổng `Service.duration_minutes` của các dịch vụ tra được; `None` khi không dịch vụ hoặc `catalog is None`. `AppointmentResponse.estimated_minutes: Optional[int] = None`. Frontend `AppointmentCardData.estimated_minutes?: number | null` là **tuỳ chọn** (payload socket `appointment_created` của `app/services/socket_notifier.py` không có nó).
- Produces: `format_vi_duration(minutes: int) -> str`: `< 60` → `"{m} phút"`; bội 60 → `"{h} tiếng"`; dư 30 → `"{h} tiếng rưỡi"`; còn lại → `"{h} tiếng {r} phút"`. TS `formatViDuration(minutes: number): string` cùng luật.

- [ ] **Step 1: Viết test**
  - `tests/test_service_durations.py` viết lại: `test_dye_booking_takes_the_fixed_slot` (nhuộm 120' → `duration_minutes == settings.booking_slot_minutes`, `len(slot_keys) == settings.booking_slot_minutes // SLOT_MINUTES`); `test_next_customer_can_book_right_after_a_long_service` (nhuộm 12:00, khách khác đặt 13:00 được); `test_move_uses_the_fixed_slot` (lịch cũ 120' trong DB, dời không mang dịch vụ → `booking_slot_minutes`, `service_ids` giữ nguyên); `test_long_service_still_books_at_the_last_hour` (đóng cửa 19:00, nhuộm lúc 18:00 được); `test_proposal_create_uses_the_fixed_slot`; `test_unknown_service_id_is_still_refused` (create / proposal với id lạ → `UnknownServiceError`).
  - `tests/test_vi_format.py`: `test_format_vi_duration` parametrize `(45, "45 phút"), (60, "1 tiếng"), (90, "1 tiếng rưỡi"), (135, "2 tiếng 15 phút")`.
  - `tests/test_telegram_notify.py`: `test_new_appointment_message_has_services_and_estimate` → có `"Nhuộm"`, `"dự kiến khoảng 2 tiếng"`, không có `"xong lúc"`; `test_message_without_service_has_no_estimate`.
  - `tests/test_api_flow.py`: lịch có dịch vụ trả `estimated_minutes == 120`, lịch không dịch vụ `None`.
  - `AppointmentCard.test.tsx`: có dịch vụ + `estimated_minutes: 45` → `getByText(/dự kiến khoảng/i)` và `"45 phút"`; không `estimated_minutes` (thiếu khoá) → không có `/dự kiến/`; không còn `/xong lúc/`; vẫn không có `/còn \d+ phút/`.
- [ ] **Step 2:** Chạy → FAIL.
- [ ] **Step 3:** Cài đặt. Xoá `duration_for` và `test_duration_for_sums_and_defaults`; `_duration` của tool trả `settings.booking_slot_minutes`; mô tả `find_free_slots` thay "Slot length follows the services of this task." bằng "Every appointment blocks one fixed slot." Cập nhật mọi assertion thời lượng theo dịch vụ còn lại (đã biết: `tests/salon/subagents/test_appointment.py:144, 297, 316`, `tests/salon/turn/test_run.py` `test_dye_booking_proposes_a_two_hour_slot` → đổi tên `test_dye_booking_proposes_the_fixed_slot`, `test_service_known_earlier_is_reusable`, `test_move_after_a_price_question_keeps_its_length`). `tests/salon/subagents/test_dispatch.py::test_need_info_opens_a_session_with_code_extracted_options`: dựng lại fixture cho khung 60' — tiệm 15:00–19:00, khách khác 15:00 và 17:00 → 15:00 kín, `options` đúng 16:00 và 18:00.
- [ ] **Step 4:** `.venv/bin/python -m pytest -q tests/test_service_durations.py tests/test_service_catalog.py tests/test_vi_format.py tests/test_telegram_notify.py tests/test_api_flow.py tests/test_proposal_service.py tests/test_appointment_service.py tests/test_socket_notifier.py tests/salon` → PASS. Frontend (worktree chưa có `node_modules`: `ln -s /home/henryb1/Desktop/HenryB1/data/salona-booking/frontend/node_modules frontend/node_modules`, không add): `cd frontend && npx vitest run src/components/AppointmentCard.test.tsx` → PASS. Rồi toàn bộ backend.
- [ ] **Step 5:** Commit `feat(booking): fixed slot length for every booking; show the estimated service time`.

### Task 2: Trạng thái `not_applicable` và đối chiếu agent Dịch vụ / Thông tin tiệm

Độc lập với chỗ lưu; làm trên code phiên chờ hiện tại (spec 23/11 mục 5).

**Files:**
- Modify: `app/agents/salon/subagents/dispatch.py:79-108, 293-310` (`SubagentResult.status`, `Extracted.tool_calls` / `tool_errors`, `_write_session`)
- Modify: `app/agents/salon/shared/schemas.py:73-76` (`AgentStatusFact.status`)
- Modify: `app/agents/salon/subagents/service/agent.py` (`reconcile_service`), `app/agents/salon/subagents/shop_info/agent.py` (`reconcile_shop_info`), `app/agents/salon/subagents/{appointment,service,shop_info}/prompt.py`
- Test: `tests/salon/subagents/test_dispatch.py`, `tests/salon/subagents/test_service.py`, `tests/salon/subagents/test_shop_info.py`, `tests/salon/test_prompts.py`

**Interfaces:**
- Produces: `SubagentResult.status: Literal["ok", "need_info", "not_applicable", "failed"]`, mô tả thêm `"not_applicable: the customer's message is not for this agent (also when it does not answer the work this agent left open); nothing was done."`; `AgentStatusFact.status` thêm `"not_applicable"`.
- Produces: `not_applicable` → `_write_session` không mở / đóng / ghi phiên; dữ kiện duy nhất là `AgentStatusFact`.
- Produces: `Extracted.tool_calls: int = 0`, `Extracted.tool_errors: int = 0` (agent Thông tin tiệm đếm ToolMessage và cái có `status == "error"` hoặc JSON có khoá `"error"`).
- Produces: `reconcile_service(result, extracted) -> SubagentResult`: `ok` mà không có `ServiceFact` nào → `need_info`, `question_fields=["service"]`, `question_text = SERVICE_ASK = "No service matched; ask which service the customer means."`. `reconcile_shop_info`: `ok` mà `tool_calls > 0` và `tool_errors == tool_calls` → `failed`, `error_code="tool_error"`; không gọi tool nào → giữ `ok`.

- [ ] **Step 1: Viết test** — `test_dispatch.py`: `test_not_applicable_writes_nothing`, `test_not_applicable_keeps_an_open_session` (phiên có sẵn y nguyên: fields, memory, `opened_turn_id`). `test_service.py`: `test_empty_search_ok_becomes_need_info_service`, `test_price_list_stays_ok`, `test_several_matches_stay_ok`. `test_shop_info.py`: `test_all_tool_errors_ok_becomes_failed`, `test_answer_from_context_without_tools_stays_ok`. `test_prompts.py`: `test_subagent_prompts_describe_not_applicable`.
- [ ] **Step 2:** Chạy → FAIL.
- [ ] **Step 3:** Cài đặt theo Interfaces.
- [ ] **Step 4:** `.venv/bin/python -m pytest -q tests/salon/subagents tests/salon/test_prompts.py tests/salon/orchestrator/test_state.py tests/salon/turn/test_run.py` → PASS; rồi toàn bộ suite.
- [ ] **Step 5:** Commit `feat(subagents): not_applicable status; reconcile the service and shop info agents`.

### Task 3: Dữ kiện bản nháp và module thuần `shared/booking.py` (chưa nối)

**Files:**
- Modify: `app/agents/salon/shared/schemas.py` (năm dữ kiện mới vào union `TurnFact`; `PendingOutcome` thêm trường)
- Create: `app/agents/salon/shared/booking.py`
- Modify: `app/agents/salon/shared/context.py::_render_fact` (in năm dữ kiện mới, không in id dịch vụ thô ngoài `services=[...]`)
- Test: `tests/salon/shared/test_booking.py` (mới), `tests/salon/orchestrator/test_state.py`, `tests/salon/shared/test_context.py`

**Interfaces:**
- Produces (`schemas.py`):
  ```python
  DraftKind = Literal["book", "move", "cancel"]
  ServiceUse = Literal["add", "set"]
  class DraftTimeFact(BaseModel):
      kind: Literal["draft_time"] = "draft_time"
      mode: Literal["continue", "new"]
      status: Literal["ok", "need_info"]
      task: str
      draft_kind: DraftKind = "book"
      target_appointment_id: Optional[str] = None
      service_wanted: bool = False
      day: Optional[str] = None                    # "YYYY-MM-DD" như extract_appointment hiện trả (agent.py:120-125)
      held: Optional[Moment] = None
      options: list[Moment] = []
      taken: list[Moment] = []
      ask_fields: list[QuestionField] = []
      ask_text: Optional[str] = None
      next_requests: list[Moment] = []
      service_ids: Optional[list[str]] = None      # (tạm) Task 6 dùng, Task 7 xoá
  class BookingServiceFact(BaseModel):
      kind: Literal["booking_service"] = "booking_service"; service_ids: list[str]; use: ServiceUse
  class ServiceChoiceFact(BaseModel):
      kind: Literal["service_choice"] = "service_choice"; candidates: list[str]; use: ServiceUse
  class OpenQuestionFact(BaseModel):
      kind: Literal["open_question"] = "open_question"
      agent: AgentName; status: Literal["ok", "need_info", "not_applicable", "failed"]
      answers_open_question: bool = False
      task: str = ""; fields: list[QuestionField] = []; text: Optional[str] = None
      options: list[Moment] = []; candidates: list[str] = []; identified_ids: list[str] = []
  class CloseFact(BaseModel):
      kind: Literal["close"] = "close"
      targets: list[Literal["booking", "appointment", "service", "shop_info"]]
      reason: Literal["customer_declined", "customer_paused"]
  class PendingOutcome: ...  # thêm: target_appointment_id: Optional[str] = None
                             #       changes: Optional[Literal["time", "service", "both"]] = None
  ```
- Produces (`shared/booking.py`, thuần, không I/O, không `now_utc()`):
  ```python
  MAX_REMINDERS = 2
  PROGRESS_IGNORED = ("ask_text", "taken", "reminders", "progress_turn_id")
  class OwnProposal(BaseModel):            # đề xuất mang booking["proposal_id"], đọc từ Mongo
      id: str; status: str; kind: str; at: Moment
      service_ids: list[str] = []; target_appointment_id: Optional[str] = None
  def new_draft(*, kind: str, task: str, turn_id: str) -> dict        # đủ mọi khoá của bảng spec 24/11 mục 1, giá trị rỗng
  def missing(booking: Optional[dict]) -> list[str]
  def service_ready(booking: dict) -> Optional[list[str]]             # None = chưa sẵn sàng
  def expired(last_customer_at: Optional[str], now: datetime, ttl_minutes: int) -> bool
  def fold(booking: Optional[dict], open_questions: dict, facts: Sequence[TurnFact], *, turn_id: str,
           upcoming: Sequence[AppointmentView]) -> tuple[Optional[dict], dict]
  def after_decision(booking: Optional[dict], outcome: PendingOutcome, *, turn_id: str) -> Optional[dict]
  def align(booking: Optional[dict], *, pending: Optional[PendingView], own: Optional[OwnProposal],
            nearest: Sequence[Moment], turn_id: str) -> Optional[dict]
  def start_turn(booking: Optional[dict], open_questions: dict, last_customer_at: Optional[str], *,
                 now: datetime, ttl_minutes: int, pending: Optional[PendingView], own: Optional[OwnProposal],
                 nearest: Sequence[Moment], turn_id: str) -> tuple[Optional[dict], dict, str]
  def remind_targets(booking: Optional[dict], open_questions: dict, *, turn_id: str) -> tuple[bool, list[str]]
      # (bản nháp còn được nhắc?, các agent có câu hỏi mở còn được nhắc) — lượt không tiến triển, reminders < MAX_REMINDERS
  def bump_reminders(booking: Optional[dict], open_questions: dict, *, draft: bool, agents: Sequence[str]
                     ) -> tuple[Optional[dict], dict]
  ```
  Khoá của `booking`: `task, kind, target_appointment_id, service_wanted, service_ids, service_choice, day, requested_at, held, held_turn_id, options, taken, ask_fields, ask_text, previous_at, keep_time, retry, next_requests, proposal_id, reminders, opened_turn_id, progress_turn_id`. `open_questions[agent]`: `task, fields, text, options, candidates, reminders, opened_turn_id`.
- Luật (đúng spec 24/11 mục 1 và 3, chép giá trị):
  - `missing`: `proposal_id` có → `[]`; thứ tự `service` → `day` → `time` → còn lại; `service` khi `service_choice` có, hoặc `kind == "book"` và `service_wanted` và `service_ids` rỗng; `ask_fields` khác rỗng → thêm chúng; ngược lại `kind in ("book", "move")`, không `held`, không `keep_time` → `time` (thêm `day` khi không có `day` lẫn `requested_at`); `kind == "cancel"` chỉ theo `ask_fields`.
  - `service_ready`: `service_choice` có → `None`; `service_ids` khác rỗng → chúng; `service_wanted is False` → `[]`; `kind == "move"` → `[]`; còn lại `None`.
  - `fold`, thứ tự cố định bất kể thứ tự dữ kiện: (a) `CloseFact` → bỏ bản nháp nếu có `"booking"`, xoá câu hỏi mở của các agent được nêu; `OpenQuestionFact` `need_info` → ghi / thay (`reminders` về 0 chỉ khi `fields` / `options` / `candidates` khác câu đang mở), `ok` + `answers_open_question` → xoá, `failed` / `not_applicable` / `ok` không cờ → giữ; mọi dữ kiện dịch vụ (`OpenQuestionFact.identified_ids`, `BookingServiceFact.service_ids`) có id nằm trong `open_questions["service"]["candidates"]` → xoá câu hỏi đó. (b) `DraftTimeFact(mode="new")` có tạo ra bản nháp (`status == "need_info"`, có `held`, hoặc cùng `facts` có `ProposalFact` kind `cancel`) → `new_draft` thay bản cũ và xoá `open_questions["appointment"]`; `new` không tạo ra gì → bản cũ giữ. (c) `DraftTimeFact` còn lại ghi các ô ngày giờ; có `held` → xoá `ask_fields` / `options` / `taken` / `requested_at`, đặt `held_turn_id`. (d) `BookingServiceFact`: `set` → thay; `add` → hợp với `service_ids` đang có (bản nháp `move` chưa có → `service_ids` của lịch đích trong `upcoming`; không tìm thấy → rỗng), giữ thứ tự, bỏ trùng; xoá `service_choice`. (e) `ServiceChoiceFact` → `service_choice = {"candidates", "use"}`. (f) (d) / (e) mà không có bản nháp → `new_draft(kind="book")` với `service_wanted=True`, `task = "Book the service the customer chose."`. `ProposalFact` trong `facts` → `proposal_id` = id của nó (nếu `ProposalFact` chưa có trường id thì thêm `proposal_id: Optional[str] = None`). Tiến triển = một khoá ngoài `PROGRESS_IGNORED` đổi giá trị → `progress_turn_id = turn_id`, `reminders = 0`.
  - `after_decision`: chỉ khi `booking["proposal_id"] == outcome.proposal_id`, hoặc `booking is None` và outcome là `superseded` / `failed` (dựng từ outcome). Bảng: `kept` / `clarify` → không đổi; `approved` / `rejected` → `None`, còn `next_requests` → `new_draft(kind="book")` với `requested_at` = phần tử đầu, `day` = ngày địa phương `YYYY-MM-DD` của nó, `next_requests` = phần còn lại, **`service_ids` và `service_wanted` chép từ bản nháp vừa quyết** (hành vi "hai lịch một tin" hiện có: lịch kế giữ dịch vụ của lịch đầu, `subagents/appointment/agent.py:208`); `superseded` (kind `book` / `move`) → mở lại với `service_ids`, `kind`, `target_appointment_id`, `previous_at = outcome.at`, `day` = ngày địa phương `YYYY-MM-DD` của `previous_at`, `keep_time = (outcome.changes == "service")`; `failed` (kind `book` / `move`) → như trên, `options = outcome.nearest`, `retry=True`, đã `retry` → `None`; `superseded` / `failed` kind `cancel` → `None`; `not_approvable` → không đổi (để `align` quyết theo trạng thái thật).
  - `align`: có `pending` mà `booking` không trỏ nó → dựng lại từ `pending` (`kind`, `target_appointment_id`, `service_ids`, `proposal_id`; không `held` / `ask_fields` / `options`); không `pending` mà `booking["proposal_id"]` còn → theo `own.status`: `pending` (đề xuất tạo trong **chính lượt này** — `snapshot.pending` bỏ qua nó, `shared/context.py:213-222`) → **giữ nguyên**; `approved` / `rejected` / `expired` / không tìm thấy (`own is None`) → như `after_decision` tương ứng (`expired` → `None`, không mở lịch kế); `superseded` / `failed` → mở lại như bảng trên với `nearest`.
  - `start_turn`: `expired(...)` → `booking=None`, `open_questions={}`; rồi `align`; trả `last_customer_at = now.isoformat()`.

- [ ] **Step 1: Viết test** (`tests/salon/shared/test_booking.py`, không DB):
  - `test_missing_order_and_branches` parametrize: bản nháp mới → `["day", "time"]`; có `day` → `["time"]`; `service_wanted` không id → `["service", "day", "time"]`; có `held` + id → `[]`; `proposal_id` → `[]`; `keep_time` → không có `time`; `requested_at` → `["time"]`; kind `cancel` + `ask_fields=["which_appointment"]` → đúng nó.
  - `test_service_ready_order` (bốn nhánh + `service_choice` chặn cả bốn).
  - `test_fold_new_plus_add_is_order_independent` (cặp `DraftTimeFact(new, held)` + `BookingServiceFact(add)`, bản nháp cũ có `["a"]` → kết quả `service_ids == ["b"]` ở **cả hai** thứ tự); `test_fold_set_replaces_and_add_unions`; `test_add_on_a_move_starts_from_the_target_services`; `test_new_that_produces_nothing_keeps_the_old_draft`; `test_service_fact_without_a_draft_opens_one`; `test_close_fact_then_new_in_one_round`; `test_held_clears_ask_and_options`.
  - `test_progress_ignores_ask_text_and_taken` (`reminders` giữ 1); `test_progress_resets_reminders`.
  - Câu hỏi mở: `test_detached_ok_keeps_the_open_question`; `test_answering_ok_closes_it`; `test_same_question_again_keeps_reminders`; `test_identified_candidate_closes_the_open_service_question` (cả qua `BookingServiceFact`); `test_new_draft_closes_the_appointment_question`.
  - `test_after_decision_table` parametrize mọi hàng (gồm `rejected` còn `next_requests` → bản nháp có `requested_at`; `changes="service"` → `keep_time is True`; `changes="both"` → `False`; `failed` lần hai → `None`; kind `cancel`); `test_after_decision_ignores_another_proposal`.
  - `test_align_rebuilds_the_draft_from_a_pending_proposal`; `test_align_keeps_a_proposal_created_this_turn` (`pending=None`, `own.status == "pending"` → bản nháp y nguyên, còn `next_requests` / `retry`); `test_align_orphan_proposal_id_follows_the_real_status` parametrize `approved`, `rejected`, `expired`, `superseded`, `failed`, `None`.
  - `test_expiry_is_at_thirty_minutes_exactly` (29'59" còn, 30'00" hết); `test_start_turn_sets_last_customer_at`.
  - `test_remind_targets_and_bump` (lượt tiến triển → không nhắc; `reminders == 2` → không nhắc; `bump` cộng đúng chỗ).
  - `test_draft_is_plain_json` (`json.dumps(new_draft(...))` và kết quả mọi hàm trên không ném).
  - `test_state.py`: năm dữ kiện dump / validate qua `TurnFact`; `test_context.py`: `_render_fact` cho từng loại.
- [ ] **Step 2:** Chạy → FAIL.
- [ ] **Step 3:** Cài đặt theo Interfaces.
- [ ] **Step 4:** `.venv/bin/python -m pytest -q tests/salon/shared tests/salon/orchestrator/test_state.py tests/test_regex_budget.py` → PASS; rồi toàn bộ suite.
- [ ] **Step 5:** Commit `feat(booking): draft facts and the pure booking-state module (not wired yet)`.

### Task 4: Kiểm giờ giữ và bộ ghép `orchestrator/compose.py` (chưa nối)

**Files:**
- Create: `app/agents/salon/subagents/appointment/slots.py` (`check_hold`)
- Modify: `app/agents/salon/subagents/appointment/tools.py:203-254` (`_propose` gọi `check_hold` rồi `create`)
- Create: `app/agents/salon/orchestrator/compose.py`
- Modify: `app/models/proposal.py` (`origin`), `app/services/proposal.py::create` (`origin`)
- Modify: `tests/test_write_fence.py` (`ALLOWED` thêm `("app/agents/salon/orchestrator/compose.py", "ProposalService(db)", "create")`)
- Test: `tests/salon/subagents/test_appointment.py`, `tests/salon/orchestrator/test_compose.py` (mới), `tests/test_proposal_service.py`, `tests/test_write_fence.py`

**Interfaces:**
- Consumes: Task 1 (khung cố định), Task 3 (`service_ready`, khoá `booking`).
- Produces: `async def check_hold(db, user: User, start: datetime, *, replaces_appointment_id: Optional[str]) -> dict` — đúng các kiểm của `_propose` hiện tại (`time_passed`, `closed_day`, `appointment_not_found` / `not_your_appointment`, `outside_hours` (+`open` / `close`), `already_yours` (+`existing`), `slot_unavailable` (+`nearest` 3 mốc)), độ dài `settings.booking_slot_minutes`, **không ghi gì**. Thành công: `{"held": Moment-dict, "kind": "book" | "move", "target": {"id", "was"} | None}`; lỗi: `{"error": code, "asked": Moment-dict, ...}`.
- Produces (`compose.py`):
  ```python
  @dataclass
  class Composed:
      booking: Optional[dict]
      facts: list[TurnFact]            # ProposalFact, hoặc TimeFact(taken / asked)
      proposal_id: Optional[str] = None
      counts: bool = False             # có cộng proposals_created không
  async def compose(db, user: User, holder: SnapshotHolder, booking: Optional[dict], *, turn_id: str,
                    new_service_fact: bool, composed_this_turn: Sequence[str]) -> Optional[Composed]
  ```
  Trả `None` khi không làm gì. Điều kiện (spec 24/11 mục 3 bước 3, theo **trạng thái**): `booking` có, `kind in ("book", "move")`, `service_ready(booking) is not None`, **và** (A) không `proposal_id`, `snapshot.pending is None`, có `held`; hoặc (B) như A nhưng không `held`, `keep_time` và `new_service_fact` → dùng `previous_at`; hoặc (C) **thay trong lượt**: `proposal_id` là phần tử duy nhất của `composed_this_turn`, có `held` khác giờ đề xuất đó. Thực hiện: `check_hold` lại; được → `ProposalService(db).create(user, kind, start, note, target=..., service_ids=ids or None, origin="retry" if booking["retry"] else None)` với `note` = tên dịch vụ nối `", "` (hoặc `None`); `ProposalFact`; `booking` bỏ `held` / `held_turn_id`, đặt `proposal_id`, `keep_time=False`; `holder.mark_stale()`. Không được → `TimeFact(role="taken")` khi `slot_unavailable` (lỗi khác `role="asked"`), `booking` bỏ `held`, `options` = `nearest`, `taken` thêm giờ đó, `ask_fields=["time"]`, `keep_time=False`. `counts = (booking["held_turn_id"] == turn_id)` cho nhánh A; nhánh B `True`; nhánh C `False`. Ở nhánh C, `service_ready` trả `[]` → lấy `service_ids` của đề xuất bị thay.
- Produces: `Proposal.origin: Optional[Literal["retry"]] = None`; `ProposalService.create(..., origin: Optional[str] = None)`; `PendingView.origin` và `OwnProposal.origin` chép nó, để `align` dựng lại bản nháp từ đề xuất chờ đặt `retry = (origin == "retry")` (không thì bản nháp `retry` mở lại được hai lần).
- Import: `turn/run.py:44` đã có `from ...guard.templates import compose`; nơi dùng bộ ghép import **module** (`from app.agents.salon.orchestrator import compose as composer`), không import hàm.

- [ ] **Step 1: Viết test**
  - `test_appointment.py`: `test_check_hold_writes_nothing`, `test_check_hold_move_returns_the_target`, `test_check_hold_reports_taken_with_nearest`, `test_check_hold_own_time_is_already_yours`. Test `propose_appointment` hiện có vẫn xanh.
  - `test_compose.py` (dựng `booking` bằng `new_draft` + khoá cần): `test_composes_a_book_proposal_with_services_and_note` (`service_ids == ["toc-cat-nu"]`, `note == "Cắt tóc nữ"`, `booking["proposal_id"]` có, không còn `held`, `counts is True`); `test_composes_a_move_on_its_target`; `test_not_ready_returns_none`; `test_cancel_draft_is_never_composed`; `test_pending_proposal_blocks`; `test_hold_from_an_earlier_turn_composes_without_counting` (`held_turn_id="turn-0"` → đề xuất, `counts is False`); `test_second_run_is_a_noop`; `test_taken_hold_asks_a_time_with_three_options`; `test_keep_time_reproposes_at_the_previous_time`; `test_changes_both_does_not_repropose` (`keep_time=False`, không `held` → `None`); `test_keep_time_with_the_old_time_taken_asks_a_time`; `test_replace_within_the_turn_once` (`composed_this_turn=["p1"]`, `held` khác giờ → đề xuất mới, `counts is False`; `composed_this_turn=["p1", "p2"]` → `None`); `test_retry_marks_the_proposal_origin`. `tests/salon/shared/test_booking.py`: `test_align_restores_retry_from_the_proposal_origin`.
  - `test_proposal_service.py`: `test_create_stores_origin`.
- [ ] **Step 2:** Chạy → FAIL.
- [ ] **Step 3:** Cài đặt; `_propose` = `check_hold` + `proposals.create` (hành vi tool không đổi).
- [ ] **Step 4:** `.venv/bin/python -m pytest -q tests/salon/subagents tests/salon/orchestrator tests/test_proposal_service.py tests/test_write_fence.py tests/test_regex_budget.py` → PASS; rồi toàn bộ suite.
- [ ] **Step 5:** Commit `feat(booking): slot check and the proposal composer over the draft (not wired yet)`.

### Task 5: Nối state — khoá mới, đầu lượt chung, `BookingMiddleware`, câu mẫu khi lỗi, tin chưa được trả lời

Sau task này chưa tool nào phát dữ kiện bản nháp và phiên chờ còn nguyên; `booking` chỉ khác `None` khi `align` dựng nó từ một đề xuất chờ (do `propose_appointment` cũ tạo). Test context khớp nguyên văn sẽ thấy thêm khối `Booking draft:` / `Open questions:` — sửa trong task này.

**Files:**
- Modify: `app/core/config.py:82` (`salon_session_ttl_minutes = 30`)
- Modify: `app/agents/salon/orchestrator/state.py` (khoá mới, docstring), `app/agents/salon/orchestrator/agent.py:47`
- Create: `app/agents/salon/orchestrator/turn_state.py` (`start_of_turn`)
- Modify: `app/agents/salon/orchestrator/middleware/turn_start.py:59-95`, `app/agents/salon/orchestrator/middleware/__init__.py:52-78`
- Create: `app/agents/salon/orchestrator/middleware/booking.py` (`BookingMiddleware`)
- Modify: `app/agents/salon/turn/run.py:337-394, 402-474` (`_fallback`, `_write_button_thread`, `_button_turn`, `_continue_next`, `_typed_turn`)
- Modify: `app/agents/salon/orchestrator/state.py::SalonContext` (`unanswered`), `app/agents/salon/subagents/dispatch.py:186-197` (`subagent_message`), `RunContext`
- Modify: `app/agents/salon/shared/context.py` (`_render_booking`, `_render_open_questions`; `render_context` nhận `booking`, `open_questions`)
- Test: `tests/salon/orchestrator/test_middleware.py`, `tests/salon/orchestrator/test_turn_state.py` (mới), `tests/salon/shared/test_context.py`, `tests/salon/subagents/test_dispatch.py`, `tests/salon/turn/test_run.py`, `tests/test_config.py`

**Interfaces:**
- Consumes: Task 3 (module thuần), Task 4 (`compose`).
- Produces (`SalonState`): `booking: NotRequired[Optional[dict]]`, `open_questions: NotRequired[dict]`, `last_customer_at: NotRequired[Optional[str]]`, `booking_folded: NotRequired[int]`, `decision_folded: NotRequired[bool]`, `composed: NotRequired[Annotated[list[str], facts_reducer]]` (id đề xuất bộ ghép tạo trong lượt). Không reducer cho ba khoá đầu. Docstring `state.py:10-14, 63-65` viết lại (bản nháp sống trong state; lịch / đề xuất ở Mongo).
- Produces (`turn_state.py`):
  ```python
  async def start_of_turn(db, user: User, holder: SnapshotHolder, values: Mapping[str, Any], *,
                          now: datetime, turn_id: str) -> dict
  # đọc snapshot.pending; own = ProposalService(db).get(user, booking["proposal_id"]) nếu có (→ OwnProposal);
  # nearest = decide._nearest_free_moments(db, proposal) chỉ khi own.status == "failed";
  # trả {"booking", "open_questions", "last_customer_at"} từ shared.booking.start_turn(...)
  ```
- Produces: `TurnStartMiddleware(db, user, holder)` — `abefore_agent` trộn `start_of_turn(...)` (`now = context.asked_at`) vào update, cùng `"booking_folded": 0`, `"decision_folded": preset is not None`, `"composed": RESET`. `orchestrator_middleware` truyền ba đối số.
- Produces: `BookingMiddleware(db, user, holder).abefore_model(state, runtime) -> Optional[dict]`, đặt ngay **sau** `SummarizationMiddleware`, **trước** `ContextMiddleware` và `ModelCallLimitMiddleware`. Mỗi lần: (1) `decision_folded` còn `False` và `pending_outcome` có → `after_decision`, đặt `True`; (2) `fold` trên `read_facts(state)[booking_folded:]`; (3) `compose(...)` với `new_service_fact` = phần vừa gộp có `BookingServiceFact`, `composed_this_turn = state["composed"]`; (4) `align` với `pending = (await holder.current()).pending` và `own` = `ProposalService(db).get(user, booking["proposal_id"])` mỗi khi `proposal_id` có mà khác `pending.id` (đề xuất vừa tạo trong lượt không nằm trong `snapshot.pending`); trả `None` khi không khoá nào đổi, ngược lại `{"booking", "open_questions", "booking_folded": <số `turn_facts` sẵn có + số fact `compose` thêm ở lần này> (để lần sau không gộp lại `ProposalFact` của chính nó), "decision_folded", "turn_facts": [dump các fact của compose], "proposals_created": 1 nếu `counts`, "composed": [proposal_id] nếu có}`. Chạy lại không có gì mới phải trả `None`.
- Produces (`run.py`): `_button_turn` — trước `apply_decision`: `values = (await turn.agent.aget_state(turn.config)).values`, `start = await start_of_turn(...)`. Nhánh **không chạy graph** (nút cũ `:447-452`, và nút không có lịch kế): `_write_button_thread(turn, note, reply, state_update)` ghi `booking` (= `after_decision(start["booking"], outcome, ...)` hoặc `start["booking"]` ở nhánh nút cũ), `open_questions`, `last_customer_at` trong **cùng** `aupdate_state`. Nhánh `_continue_next`: code nút không ghi state (TurnStart làm). `_fallback` và nhánh lỗi của `_continue_next`: đọc state, `fold` trên `turn_facts[booking_folded:]`, ghi `booking` / `open_questions` trong `aupdate_state` sẵn có của chúng.
- Produces: `SalonContext.unanswered: list[str]` (mặc định `[]`) — các tin khách (HumanMessage không mang `BUTTON_MARK`, không phải lời nhắc guard) nằm **sau** AIMessage câu trả lời cuối trong thread, trước tin của lượt này — **chỉ** tin còn trong thread (`conversations` chỉ ghi lượt đã xong, `turn/run.py:494`, nên không dùng làm nguồn dự phòng); `_typed_turn` đọc từ `aget_state` trước khi chạy. `RunContext.unanswered`; `subagent_message` in chúng trước tin hiện tại, cùng dưới `UNTRUSTED_LABEL`, mỗi tin một dòng theo thứ tự.
- Produces (`context.py`): khối `Booking draft:` (`Booking draft: none` khi không có; ngược lại các dòng `- kind:`, `- service:` (tên dịch vụ đã chốt | `MISSING, choosing between <tên ứng viên>` | `MISSING` | `not requested`), `- day:` (nhãn nói của ngày, dựng bằng `format_vi_datetime` / helper ngày sẵn có của `shared/context.py`, không in chuỗi `YYYY-MM-DD`), `- time:` (`held <spoken>` | `requested <spoken>` | `kept <previous_at.spoken>` | `MISSING, options: ...`), `- previous time:`, `- status:` (`waiting for the customer: <missing nối ", ">` | `proposed, waiting for the customer's decision`), `- reminders:` (`may re-ask` | `do not ask again`)) và khối `Open questions:` (mỗi agent một dòng: câu hỏi, lựa chọn, `may re-ask` / `do not ask again`; `Open questions: none`). Không in id dịch vụ, không in ISO. `ContextMiddleware` truyền `state["booking"]`, `state["open_questions"]`. Dòng `Waiting sessions:` **giữ** (Task 7 xoá).

- [ ] **Step 1: Viết test**
  - `test_turn_state.py`: `test_start_of_turn_expires_after_thirty_minutes`; `test_start_of_turn_keeps_a_live_draft_and_touches_the_clock`; `test_turn_start_aligns_with_mongo` (state không `booking`, Mongo có đề xuất chờ → `booking["proposal_id"]` = id đó); `test_orphan_proposal_id_follows_the_real_status` (đề xuất đã `rejected` → `None`).
  - `test_middleware.py`: `test_booking_middleware_sits_after_summary_before_context_and_limit`; `test_booking_middleware_is_a_noop_without_new_facts` (trả `None`); `test_decision_is_folded_once` (state có `pending_outcome` superseded, gọi `abefore_model` ba lần với dữ kiện mới lần hai → `after_decision` áp đúng một lần, `held` của lần hai còn); `test_fold_then_compose_writes_the_proposal_fact` (state có `DraftTimeFact(held)` + `BookingServiceFact` → update có `ProposalFact`, `proposals_created == 1`, `composed`, và `booking["proposal_id"]` = id đề xuất vừa tạo — không bị `align` xoá); `test_turn_start_resets_per_turn_keys` thêm ba khoá; `test_state_keys_are_declared` (update `booking` không bị bỏ sau một bước graph).
  - `test_context.py`: `test_booking_block_shows_each_cell`, `test_booking_block_none`, `test_open_questions_block`, `test_blocks_never_show_ids_or_iso`.
  - `test_dispatch.py`: `test_subagent_sees_unanswered_customer_messages` (`unanswered=["3h chiều mai"]` → chữ đó đứng sau nhãn untrusted, trước tin hiện tại).
  - `test_run.py`: `test_button_turn_writes_booking_state` (state có `booking` trỏ đề xuất; bấm Đồng ý → `booking is None`, `last_customer_at` mới); `test_button_turn_expires_a_stale_draft` (monkeypatch giờ +31' → không lỗi, `booking is None`); `test_fallback_folds_unfolded_facts` (lượt chết **giữa** vòng tool: hai tool cùng vòng, một tool xong và phát dữ kiện bản nháp, tool kia treo bằng `Hang` (`tests/fakes.py:26`) tới khi `orch_orchestrate_timeout_seconds` (đặt nhỏ) hết → state sau lượt có dữ kiện của tool đã xong được gộp vào `booking`; chạm trần model **không** dùng được cho test này vì `BookingMiddleware` đã gộp trước đó); `test_unanswered_message_of_a_cancelled_turn_reaches_the_agent`; sửa `test_session_expires_after_ten_minutes` → `..._after_thirty_minutes`.
  - `test_config.py`: `salon_session_ttl_minutes == 30`.
- [ ] **Step 2:** Chạy → FAIL.
- [ ] **Step 3:** Cài đặt theo Interfaces.
- [ ] **Step 4:** `.venv/bin/python -m pytest -q tests/salon tests/test_config.py tests/test_socketio_chat.py tests/test_checkpoint.py` → PASS; rồi toàn bộ suite.
- [ ] **Step 5:** Commit `feat(state): booking draft in graph state, shared start of turn, fold-and-compose middleware`.

### Task 6: Agent Đặt lịch — `hold_slot`, `draft`, `service_wanted`; phần Đặt lịch rời phiên chờ

**Files:**
- Modify: `app/agents/salon/subagents/appointment/tools.py` (thay `propose_appointment` bằng `hold_slot`; xoá `_propose`, `_service_refusal` `:129-138`, tham số `note` `:330-331`; `draft="none"` chỉ dựng tool đọc)
- Modify: `app/agents/salon/subagents/appointment/agent.py` (`extract_appointment`, `reconcile_appointment`), `app/agents/salon/subagents/appointment/prompt.py`
- Modify: `app/agents/salon/subagents/dispatch.py` (`RunContext`, `render_draft` thay `render_session` cho agent Đặt lịch, `run_subagent`, không ghi phiên cho `appointment`; xoá `_session_service_ids` `:313-327`, `_service_state` / `_service_identified` `:330-344`)
- Modify: `app/agents/salon/orchestrator/tools.py:56-100` (`appointment_task`, `protected_moments`)
- Modify: `app/agents/salon/orchestrator/middleware/tool_rules.py` (`no_draft`, `pending_proposal`, `must_decide_pending`, `one_proposal_per_turn`), `app/agents/salon/orchestrator/middleware/context.py:109-110` (giữ ẩn `appointment_task` khi đề xuất chờ chưa quyết)
- Modify: `app/agents/salon/orchestrator/middleware/booking.py` (**(tạm)** `service_blocked`), `app/agents/salon/guard/planner.py:182-213, 327-375` (**(tạm)** câu hỏi của bản nháp), `app/agents/salon/guard/results.py::build_turn_results` (`:262-266`, nhận `booking`), `app/agents/salon/orchestrator/middleware/reply_guard.py::reply_inputs_for` (`:96-112`) và `app/agents/salon/turn/run.py::_reply_inputs` (`:318-332`) truyền `state["booking"]` (Task 7 thêm `open_questions` qua đúng ba chỗ này)
- Modify: `app/agents/salon/turn/run.py:243-245, 397-399` (`button_note`, `_has_next_request`)
- Modify: `app/agents/salon/shared/tool_names.py:17-27`, `app/agents/salon/turn/events.py:36`
- Modify: `tests/test_write_fence.py`, `tests/salon/subagents/__init__.py` (`subagents_by_agent`)
- Test: `tests/salon/subagents/test_appointment.py`, `tests/salon/subagents/test_dispatch.py`, `tests/salon/orchestrator/test_tool_rules.py`, `tests/salon/orchestrator/test_middleware.py`, `tests/salon/guard/test_planner.py`, `tests/salon/turn/test_run.py`, `tests/test_socketio_chat.py`, `tests/evals/test_runner.py`, `tests/salon/memory/test_long_term.py:91`

**Interfaces:**
- Consumes: Task 3 (`DraftTimeFact`, `missing`), Task 4 (`check_hold`, `compose`), Task 5 (`BookingMiddleware`, khối `Booking draft`).
- Produces: `appointment_task(request, draft: Literal["continue", "new", "none"], service_wanted: bool, service_ids: Optional[list[str]], runtime)` — `service_ids` **(tạm)**, Task 7 xoá. Mô tả `draft`: `"continue: the customer answers or changes the booking draft shown in the context. new: the customer starts another booking, move or cancellation. none: a lookup only (their appointments, free times); it neither reads nor changes the draft."`; `service_wanted`: `"true when the customer wants a service done in this appointment, chosen or not yet clear; false for a time-only request, a move, a cancel or a lookup."`. Cả hai bắt buộc, không default.
- Produces: `RunContext.draft: Optional[dict]` (thay `session` cho agent Đặt lịch: `state["booking"]` khi `draft == "continue"`, ngược lại `None`), `RunContext.draft_mode: str`, `RunContext.pending_this_turn: bool` (đề xuất chờ có id nằm trong `state["composed"]`). `render_draft(booking: dict) -> str` — khối `Booking draft:` cho agent: `task`, `kind`, `day`, `requested_at`, `held`, `options`, `taken`, `previous_at`, `next_requests`, lịch đích; **không** dịch vụ, không `retry` / `keep_time` / `proposal_id` / `reminders`; mốc giờ in `spoken (iso)` như `_render_value`.
- Produces: tool `hold_slot(start_at: str, replaces_appointment_id: Optional[<enum id lịch sắp tới>] = None) -> str`: `missing_time` / `bad_time_format` như cũ; `ctx.snapshot.pending is not None` và **không** `ctx.pending_this_turn` → `{"error": "pending_proposal", "asked": ...}`; bản nháp `kind == "move"` có `previous_at` (mở lại từ đề xuất dời) → `replaces_appointment_id` mặc định là `target_appointment_id` của bản nháp, id khác → `{"error": "wrong_target", ...}`; còn lại trả `check_hold(...)`. `draft_mode == "none"` → tool list chỉ `parse_time`, `find_free_slots`, `list_my_appointments`. `propose_cancel` giữ (`_refusal` / `allow_propose`).
- Produces: `extract_appointment` trả thêm `Extracted.draft: Optional[DraftTimeFact]` — dựng từ ToolMessage như memory hiện nay (`day`, `offered` → `options`, `taken`, `next_requests`), `held` từ `hold_slot` thành công (kèm `draft_kind`, `target_appointment_id`); `propose_cancel` thành công → `draft_kind="cancel"`, `target_appointment_id` = lịch bị huỷ; `hold_slot` thành công cũng phát `TimeFact(role="held")` và bỏ giờ đó khỏi `next_requests`. `reconcile_appointment` coi `held` như `proposal_created`. `run_subagent` (agent `appointment`, `draft_mode != "none"`, status `ok` / `need_info`) thêm `DraftTimeFact(mode=draft_mode, status, task=request, service_wanted, ask_fields=result.question_fields, ask_text=result.question_text, service_ids=<tham số tạm>)` vào `turn_facts`; `fold` (Task 3) ghi `service_ids` tạm vào `booking["service_ids"]` khi khác `None`. Agent `appointment` **không còn** đọc / ghi `waiting_sessions`.
- Produces **(tạm)**: `BookingMiddleware` truyền `service_blocked = "service" in snapshot.sessions or <lần gọi agent Dịch vụ cuối của lượt là need_info / failed>` → khi `True` không gọi `compose` (thay `_service_state`); Task 7 xoá khi `service_choice` vào state.
- Produces: luật tool — `no_draft`: `draft == "continue"` mà `state["booking"] is None` (hint: "There is no booking draft. Call with draft=\"new\" for a new request."); `must_decide_pending`: `appointment_task` với `draft != "none"` khi đề xuất chờ chưa quyết (như nay); `pending_proposal`: đã quyết mà đề xuất **vẫn chờ** (`pending_outcome.outcome in ("kept", "clarify")`) và `draft == "new"` (hint: "The proposal is still waiting for the customer's decision. Ask them to decide it first."); `one_proposal_per_turn`: từ chối khi `proposals_created >= 1` **trừ khi** `len(state["composed"]) == 1 == proposals_created` (đề xuất của chính lượt, còn quyền thay một lần). Bỏ `no_session` cho `appointment_task`.
- Produces **(tạm)** (`planner.py`): `build_plan` nhận `booking` qua `TurnResults.booking`; câu hỏi của bản nháp = `PlanAsk(fields=missing(booking), options=<label của booking["options"]>, agent="appointment")` khi bản nháp tiến triển trong lượt (`progress_turn_id == turn_id`) — thay `_opened_session` cho agent Đặt lịch; nhắc lại theo đúng điều kiện `_earlier_session` hiện tại (có agent khác chạy, agent Đặt lịch không chạy). `offer` dựng từ `booking["options"]` khi `"time"` còn thiếu. Phần phiên `service` / `shop_info` giữ nguyên. Task 9 viết lại toàn bộ.
- Produces: `_has_next_request` và `protected_moments` đọc `state["booking"]["next_requests"]`; `button_note` nói `draft="continue"`.
- Produces: `SUBAGENT_TOOLS` thay `propose_appointment` bằng `hold_slot`; `TOOL_LABELS["hold_slot"] = "Đang giữ chỗ cho anh chị…"`.
- Produces (test helper): `subagents_by_agent(monkeypatch, replies: dict[str, list]) -> dict[str, ScriptedChatModel]` — monkeypatch `dispatch.build_chat_model` chọn model theo `kwargs["tags"][0]`.

- [ ] **Step 1: Viết test**
  - `test_write_fence.py`: `test_appointment_tools_create_only_cancel_proposals` (AST: mọi `X.create(...)` trong `subagents/appointment/tools.py` có đối số vị trí thứ hai là `ast.Constant("cancel")`).
  - `test_appointment.py`: `test_hold_slot_creates_nothing`; `test_hold_slot_refuses_while_a_proposal_waits`; `test_hold_slot_allows_replacing_this_turns_proposal`; `test_hold_on_a_reopened_move_fills_the_target`; `test_hold_on_a_reopened_move_refuses_another_target` (`wrong_target`); `test_lookup_mode_has_only_read_tools`; `test_extract_builds_the_draft_fact` (`held`, `draft_kind`, `target_appointment_id`); `test_cancel_proposal_makes_a_cancel_draft` (`draft_kind == "cancel"`, sau `fold` `booking["kind"] == "cancel"` và `proposal_id` có); `test_held_time_leaves_next_requests`; `test_ok_with_a_hold_stays_ok`. Xoá các test luật `service_unclear` / `service_required`.
  - `test_dispatch.py`: `test_new_call_emits_a_draft_fact_and_writes_no_session`; `test_continue_call_shows_the_draft_without_services`; `test_lookup_call_emits_no_draft_fact`; `test_not_applicable_emits_no_draft_fact`; `test_need_info_carries_ask_fields_and_options`.
  - `test_tool_rules.py` `_RULES`: `continue_without_draft` → `"no_draft"`; `new_while_kept_proposal` → `"pending_proposal"`; `lookup_while_kept_proposal` → `None`; `replace_composed_once` (`{"proposals_created": 1, "composed": ["p1"]}` → `None`); `replace_used_up` → `"one_proposal_per_turn"`; `test_appointment_task_schema_requires_draft_and_service_wanted`.
  - `test_planner.py`: `test_draft_question_is_asked_in_the_turn_it_progresses`; `test_offer_comes_from_the_draft_options`.
  - `test_run.py`: `test_time_only_booking_is_composed_by_code` (`appointment_task(draft="new", service_wanted=False)` → agent `hold_slot` → đề xuất do bộ ghép tạo trong lượt); `test_missing_time_opens_a_draft` (state `booking` thiếu `time`, không document `waiting_sessions` cho `appointment`); `test_draft_survives_a_restart` (thay `test_waiting_session_survives_a_restart`: dựng lại agent với checkpointer mới trên cùng DB → bản nháp còn); `test_continue_next_does_not_recompose_the_booked_time`.
- [ ] **Step 2:** Chạy → FAIL.
- [ ] **Step 3:** Cài đặt theo Interfaces. Mô tả `hold_slot` (English): giữ một giờ để code tạo đề xuất, không tạo đề xuất; liệt kê mã lỗi như `propose_appointment` cũ + `pending_proposal` + `wrong_target`. Prompt agent Đặt lịch: `hold_slot` thay `propose_appointment`; xoá luật `service_unclear` / `service_required` (`prompt.py:37-42`); "ok: a time is held, or the information asked for is in the tool results". Không còn chữ `propose_appointment` trong `app/`.
- [ ] **Step 4:** Cập nhật mọi tool call giả: `appointment_task` đổi `continue_session` → `draft` (`False` → `"new"`, `True` → `"continue"`, ca chỉ tra cứu → `"none"`), thêm `service_wanted` (`BOOK_15`, `PICK_16`, `book_9`, `task()`, `_APPT`, `tests/test_socketio_chat.py`, `tests/evals/test_runner.py`); kịch bản agent con `propose_appointment` → `hold_slot`; `active_sessions` trong `test_run.py` cho agent Đặt lịch thay bằng helper mới `booking_of(db, user) -> Optional[dict]` (đọc state của thread); `tests/salon/memory/test_long_term.py:91` đổi chuỗi thành `"gọi hold_slot cho khách"`. `.venv/bin/python -m pytest -q tests/salon tests/test_socketio_chat.py tests/evals tests/test_write_fence.py` → PASS; rồi toàn bộ suite.
- [ ] **Step 5:** Commit `feat(booking): the appointment agent only holds a time; its work lives in the booking draft`.

### Task 7: Dịch vụ và Thông tin tiệm — `booking_use`, câu hỏi mở, `close_task`; xoá phiên chờ

**Files:**
- Modify: `app/agents/salon/orchestrator/tools.py` (`service_task`, `shop_info_task`, `appointment_task`, tool mới `close_task`), `app/agents/salon/shared/tool_names.py:13-15`
- Modify: `app/agents/salon/subagents/dispatch.py` (phát `BookingServiceFact` / `ServiceChoiceFact` / `OpenQuestionFact`; `render_open_question`; xoá `_write_session`, `_session`, `render_session`, mọi import phiên), `app/agents/salon/subagents/service/agent.py`
- Modify: `app/agents/salon/orchestrator/middleware/tool_rules.py` (`no_open_question`, `nothing_to_close`, `bad_args` mở rộng, `must_decide_pending` / `pending_proposal` cho `service_task` và `close_task`; xoá `unknown_service`, `_service_choices`, `no_session`)
- Modify: `app/agents/salon/orchestrator/middleware/booking.py` (bỏ `service_blocked` tạm), `app/agents/salon/shared/booking.py` (bỏ `DraftTimeFact.service_ids` tạm trong `fold`), `app/agents/salon/shared/schemas.py`
- Modify: `app/agents/salon/shared/context.py` (xoá `TurnSnapshot.sessions`, `_render_sessions`, đọc phiên trong `load_snapshot`), `app/agents/salon/guard/planner.py` (**(tạm)** câu hỏi mở), `app/agents/salon/guard/results.py`, `app/agents/salon/orchestrator/middleware/reply_guard.py:164-167`, `app/agents/salon/turn/run.py:193-204, 365, 522, 587` (xoá `_close_sessions` và mọi chỗ gọi)
- Delete: `app/models/waiting_session.py`, `app/repositories/waiting_session.py`, `app/services/waiting_session.py`, `tests/test_waiting_session_service.py`; index `waiting_sessions` trong `app/infrastructure/database.py`
- Modify: `scripts/test_live_10_turns.py` (`:56` import `WaitingSessionService`) + `tests/test_live_script.py` (`:14-16`): đọc bản nháp từ state của thread thay cho phiên — **trong task này**, không thì suite đỏ ngay khi xoá module
- Modify: `evals/runner.py:38, 160-170` + `tests/evals/test_runner.py` (xem Interfaces)
- Modify: `scripts/drop_legacy_agent_data.py` + `tests/test_drop_legacy_agent_data.py` (thêm collection `waiting_sessions` vào danh sách xoá), `tests/salon/guard/builders.py` (`a_session` → `a_draft`, `an_open_question`)
- Test: `tests/salon/subagents/test_dispatch.py`, `tests/salon/subagents/test_service.py`, `tests/salon/orchestrator/test_tool_rules.py`, `tests/salon/orchestrator/test_middleware.py`, `tests/salon/shared/test_context.py`, `tests/salon/guard/test_planner.py`, `tests/salon/guard/plan_cases.py`, `tests/salon/guard/test_results.py`, `tests/salon/turn/test_run.py`

**Interfaces:**
- Consumes: Task 3 (dữ kiện, `fold`), Task 5, Task 6.
- Produces: `service_task(request, booking_use: Literal["info_only", "add", "set"], answers_open_question: bool, asks_price: bool, runtime)`; mô tả `booking_use`: `"set: this is the service of the booking (a new booking, changing to this service, or reusing a service chosen earlier). add: the customer wants this done in addition to the booking's current services. info_only: they only ask about price or details."`. `shop_info_task(request, answers_open_question: bool, runtime)`. `appointment_task(request, draft, service_wanted, answers_open_question: bool, runtime)` — **không còn** `service_ids`. Mô tả `answers_open_question`: `"true when the customer's message answers the open question this agent left (shown under Open questions); false otherwise."`. Không tool nào còn `continue_session`.
- Produces: `close_task(targets: list[Literal["booking", "appointment", "service", "shop_info"]], reason: Literal["customer_declined", "customer_paused"], runtime) -> Command` — docstring English: "The customer said they no longer want this, or want to decide later. Closes the booking draft and / or the open question of the named agents. A pending proposal is rejected with decide_pending, not here." Trả `Command` chỉ gồm ToolMessage `{"ok": true}` và `turn_facts: [CloseFact]`. `CONTROL_TOOLS` thêm `"close_task"`.
- Produces (`run_subagent`, agent `service`): `booking_use != "info_only"`: có id `identified` → `BookingServiceFact(service_ids, use=booking_use)`; `need_info(service)` → `ServiceChoiceFact(candidates=<id các ServiceFact được tra>, use=booking_use)`. `booking_use == "info_only"`: mọi id `identified` nằm trong `state["booking"]["service_choice"]["candidates"]` → `BookingServiceFact(use=<use của service_choice>)` (luật (b)); luôn phát `OpenQuestionFact(agent="service", status, answers_open_question, task=request, fields, text, candidates, identified_ids)`. Agent `shop_info` và agent `appointment` với `draft == "none"`: luôn phát `OpenQuestionFact` (với `options`). Agent thấy khối `Open question:` (`task`, `fields`, lựa chọn) khi `answers_open_question`; agent Dịch vụ thấy `Booking service choice: <tên ứng viên (id)>` khi `booking_use != "info_only"` và bản nháp có `service_choice`.
- Produces: luật tool — `bad_args`: `label`-độc lập, thêm `answers_open_question is True` mà (`appointment_task` với `draft != "none"`, hoặc `service_task` với `booking_use != "info_only"`); `no_open_question`: `answers_open_question is True` mà `state["open_questions"]` không có agent đó (hint: "This agent left no open question. Call it with answers_open_question=false."); `nothing_to_close`: `close_task` mà không mục nào trong `targets` đang mở (hint riêng); `must_decide_pending`: thêm `service_task` với `booking_use != "info_only"` và `close_task` có `"booking"` khi đề xuất chờ chưa quyết; `pending_proposal`: thêm `service_task` với `booking_use != "info_only"` khi đã quyết mà đề xuất vẫn chờ (hint: "…To change the service of the pending proposal, call decide_pending with label change and changes=\"service\" first."); từ chối `close_task` có `"booking"` cùng vòng với `appointment_task(draft="continue")` — mã mới `close_and_continue`, hint: "Do not close the booking draft and continue it in the same step. Do one of them."
- Produces **(tạm)** (`planner.py`): `PlanAsk` lấy thêm câu hỏi của `open_questions[agent]` mở trong lượt (`opened_turn_id == turn_id`); nhắc theo điều kiện `_earlier_session` cũ. Không còn đọc `snapshot.sessions` ở đâu. Task 9 viết lại.
- Produces: `TurnResults.open_questions`; `reply_guard` nhánh câu mẫu không đóng gì.
- Produces (`evals/runner.py`): `record.waiting: list[str]` **giữ kiểu tên agent** (`Expect.waiting` là `AgentName`, `evals/scenarios.py:99`, `evals/checks.py:130-132`), đọc từ state của thread mới nhất của khách: `"appointment"` khi `missing(booking)` có trường khác `service`; `"service"` khi `missing(booking)` có `service` hoặc có `open_questions["service"]`; tên agent của mọi câu hỏi mở khác. Không đọc collection `waiting_sessions` (xoá khỏi danh sách dọn `:38`).

- [ ] **Step 1: Viết test**
  - `test_dispatch.py`: `test_set_call_emits_booking_service_fact`; `test_add_and_set_reach_the_fact`; `test_info_only_never_emits_booking_service_fact`; `test_info_only_answering_the_booking_choice_emits_it` (luật (b): `service_choice` candidates `["toc-cat-nu", "toc-cat-nam"]`, agent chốt `toc-cat-nu` → `BookingServiceFact(use=<use đã lưu>)`); `test_price_aside_keeps_the_booking_choice` (agent chốt `toc-nhuom` → không fact dịch vụ, có `OpenQuestionFact(status="ok")`); `test_set_need_info_emits_service_choice`; `test_info_only_need_info_emits_open_question`; `test_shop_info_need_info_emits_open_question`; `test_lookup_need_info_emits_open_question`; `test_answering_call_shows_the_open_question_to_the_agent`.
  - `test_tool_rules.py`: `test_service_task_schema_requires_booking_use`; `test_no_tool_has_continue_session`; `_RULES`: `answers_without_question` → `"no_open_question"`; `answers_with_draft_new` → `"bad_args"`; `close_nothing` → `"nothing_to_close"`; `close_and_continue_same_round` → `"close_and_continue"`; `close_booking_while_pending` → `"must_decide_pending"`; `service_set_while_pending` → `"must_decide_pending"`; `service_set_while_kept` → `"pending_proposal"`; `price_question_while_pending` → `None`; xoá các dòng `unknown_service`, `no_session`.
  - `test_middleware.py`: `test_close_task_drops_the_draft_through_the_fold`; `test_orchestrator_tool_schemas_do_not_change_between_turns` (tập tên có `close_task`); `test_template_reply_closes_nothing`.
  - `test_context.py`: không còn dòng `Waiting sessions`; `test_validator.py`: `strip_tool_text` xoá `close_task`.
  - `test_run.py`: `test_price_question_opens_and_closes_an_open_question` (lượt 1 `service_task(info_only)` `need_info` → `open_questions["service"]`; lượt 2 `answers_open_question=true` `ok` → rỗng); `test_parallel_service_and_hold_propose_in_the_first_round` (một vòng `service_task(set)` chốt + `appointment_task(new)` giữ giờ → đề xuất gắn dịch vụ, không lần gọi thứ hai; dùng `subagents_by_agent`); `test_service_first_then_time_uses_the_code_draft`; `test_no_waiting_sessions_collection_is_written` (sau một cuộc chat đủ ca, `db.list_collection_names()` không có `waiting_sessions`).
- [ ] **Step 2:** Chạy → FAIL.
- [ ] **Step 3:** Cài đặt theo Interfaces; xoá file ở mục Delete; `grep -rn "waiting_session\|WaitingSession\|snapshot.sessions\|continue_session" app scripts evals tests` → chỉ còn `scripts/drop_legacy_agent_data.py` và test của nó.
- [ ] **Step 4:** Cập nhật mọi tool call giả (`service_task` thêm `booking_use` + `answers_open_question`, bỏ `continue_session`; `shop_info_task` tương tự; `appointment_task` bỏ `service_ids`, thêm `answers_open_question`); test cũ dựng phiên bằng `a_session` chuyển sang `a_draft` / `an_open_question`. Kịch bản cần dịch vụ trong lịch viết lại theo đường mới (`service_task(set)` + `appointment_task` cùng vòng). `.venv/bin/python -m pytest -q tests/salon tests/test_socketio_chat.py tests/evals tests/test_drop_legacy_agent_data.py tests/test_startup.py` → PASS; rồi toàn bộ suite.
- [ ] **Step 5:** Commit `feat(booking): services and info questions through graph state; drop waiting sessions`.

### Task 8: Quyết định — `changes`, `veto`, lịch kế sau khi từ chối, mở lại bản nháp

**Files:**
- Modify: `app/agents/salon/orchestrator/tools.py:143-165` (`decide_pending(changes)`), `app/agents/salon/orchestrator/decide.py:135-188, 239-328` (`veto(changes=...)`, `_outcome`, `apply_decision(changes=...)`)
- Modify: `app/agents/salon/orchestrator/middleware/tool_rules.py` (`bad_args` cho `changes`)
- Modify: `app/agents/salon/turn/run.py:402-474` (`_continue_next` sau nút Không; `button_note`)
- Test: `tests/salon/orchestrator/test_decide.py`, `tests/salon/orchestrator/test_tool_rules.py`, `tests/salon/turn/test_run.py`

**Interfaces:**
- Consumes: Task 3 (`PendingOutcome.changes` / `target_appointment_id`, `after_decision`), Task 5 (`BookingMiddleware` áp quyết định một lần), Task 6 (`hold_slot` tự điền đích).
- Produces: `decide_pending(label, aside, reason, changes: Optional[Literal["time", "service", "both"]], runtime)`; mô tả: `"With label change: what the customer changes — time, service, or both. null for every other label."`. Luật tool `bad_args`: `label == "change"` mà `changes is None`.
- Produces: `veto(label, aside, question, pending, now, protected=(), changes=None) -> Veto` — luật 2 (`decide.py:161-162`) **không áp khi `changes == "service"`**. `apply_decision(..., changes: Optional[str] = None)`; `_outcome` chép `pending.target_id` vào `target_appointment_id` và ghi `changes` (`approve` bị luật 1 hạ thành `change` → `"time"`; nút bấm → `None`).
- Produces: `_button_turn` gọi `_continue_next` khi `outcome.outcome in ("approved", "rejected")` và `booking["next_requests"]` (đọc **trước** `after_decision`) khác rỗng; `button_note(..., continue_next=True)` cho ca từ chối nói lịch kế còn chờ đề xuất.

- [ ] **Step 1: Viết test**
  - `test_decide.py`: `test_service_change_restating_the_time_is_allowed` (`label="change"`, `changes="service"`, câu khách nhắc đúng giờ đề xuất → không `reject_code`); `test_time_change_restating_the_time_is_still_refused` (`same_time_as_pending`); `test_outcome_carries_changes_and_target`; `test_vetoed_approve_counts_as_a_time_change`.
  - `test_tool_rules.py` `_RULES`: `change_without_changes` → `"bad_args"`.
  - `test_run.py`: `test_change_time_reopens_the_draft_and_proposes_again` (P11: đề xuất 15:00; "đổi sang 4 giờ" → vòng 1 `decide_pending(change, changes="time")`, vòng 2 `appointment_task(draft="continue")` giữ 16:00 → đề xuất 16:00, dịch vụ cũ); `test_service_only_change_reproposes_at_the_same_time` ("đổi sang nhuộm, vẫn 3 giờ nha": `decide_pending(change, changes="service")` rồi `service_task(set)` → đề xuất 15:00 với dịch vụ mới, không gọi Đặt lịch); `test_changes_both_waits_for_a_new_time`; `test_failed_approval_reopens_once` (nút Đồng ý, giờ vừa bị lấy → bản nháp `retry`, 3 `options`; thất bại lần hai → `booking is None`); `test_rejecting_the_first_request_still_proposes_the_next` (hai lịch một tin, bấm Không → Orchestrator chạy, đề xuất lịch kế **mang dịch vụ của lịch đầu**); `test_second_request_keeps_the_first_services_after_approval`; cùng ca bằng chữ `test_typed_reject_still_proposes_the_next`.
- [ ] **Step 2:** Chạy → FAIL.
- [ ] **Step 3:** Cài đặt theo Interfaces.
- [ ] **Step 4:** Cập nhật mọi tool call giả `decide_pending` (thêm `"changes"`: `null`, ca `change` → `"time"`). `.venv/bin/python -m pytest -q tests/salon tests/test_socketio_chat.py` → PASS; rồi toàn bộ suite.
- [ ] **Step 5:** Commit `feat(decide): say what a change changes; propose the next request after a rejection`.

### Task 9: Guard — kế hoạch: nhắc lại, hỏi gộp, act `held`, câu mẫu chung

Không ép tool, không mã validator mới: câu nhắc là `PlanAsk`, validator đã có `missing_question`.

**Files:**
- Modify: `app/agents/salon/guard/planner.py` (`ActKind`, `PlanAsk`, `ReplyPlan`, `build_plan(remind=...)`; xoá `_opened_session`, `_earlier_session`, `_REASK_AGENTS`, `asked_session` và các phần tạm của Task 6–7)
- Modify: `app/agents/salon/guard/results.py:152-174, 217-256` (`_turn_service_ids`, `_valid_clocks`)
- Modify: `app/agents/salon/guard/templates.py` (câu `held`, `_FIELD_CORE["service"]`, `ask_sentence` công khai, `fallback_reply`)
- Modify: `app/agents/salon/orchestrator/middleware/reply_guard.py:99-112, 164-176`, `app/agents/salon/orchestrator/middleware/context.py:142-149`
- Test: `tests/salon/guard/test_planner.py`, `tests/salon/guard/plan_cases.py`, `tests/salon/guard/test_templates.py`, `tests/salon/guard/test_results.py`, `tests/salon/orchestrator/test_middleware.py`

**Interfaces:**
- Consumes: Task 3 (`missing`, `remind_targets`), Task 5–8.
- Produces (`planner.py`):
  ```python
  ActKind += "held"   # thứ tự: failed → done → released → proposal → held → offer → price → appointments → hours → busy
  class PlanAsk(BaseModel):
      fields: list[str]                     # bỏ trùng, thứ tự: service → day → week → part_of_day → time → còn lại
      options: dict[str, list[str]]         # lựa chọn THEO TỪNG TRƯỜNG (nhãn nói); thay danh sách phẳng
      draft: bool                           # câu hỏi có phần của bản nháp
      agents: list[str]                     # agent có câu hỏi mở được hỏi
  class ReplyPlan: ...                      # bỏ asked_session
  def build_plan(results: TurnResults, *, remind: bool = True) -> ReplyPlan
  ```
  `to_json()` của `ask`: `{"fields": [...], "options": {"time": [...], "service": [...]}}`.
- **Hỏi trong lượt** (luôn hỏi, không tính là nhắc): bản nháp có `progress_turn_id == turn_id` và `missing(booking)` khác rỗng; câu hỏi mở có `opened_turn_id == turn_id`.
- **Nhắc** (chỉ khi `remind=True`): theo `remind_targets(booking, open_questions, turn_id=...)`. Không nhắc khi `snapshot.pending is not None` (luật `decide_pending` / `clarify` quyết), hoặc plan đã có `offer` / `done` / `failed` mời giờ gần nhất (cổng `asks_already`, `planner.py:361-364`).
- **Hỏi gộp:** một `PlanAsk` từ mọi nguồn trên; trường trùng (cùng `service` với cùng ứng viên) chỉ một lần; `options["time"]` = nhãn của `booking["options"]`, `options["service"]` = tên ứng viên. Không `offer` khi bản nháp còn thiếu `service` mà không thiếu `time`. Act `held`: bản nháp có `held`, không `proposal_id`, không act `proposal` → `{"at": label(held), "waiting": "service"}`.
- `reply_inputs_for(db, holder, state, context, *, remind: bool = True)`; `ContextMiddleware` gọi với `remind=state.get("guard_rewrites", 0) >= 1` (plan đưa vào context ở lần gọi đầu **không** có câu nhắc; validator, câu mẫu và lần viết lại có — spec 23/11 mục 6).
- `results.py`: `_valid_clocks` thêm `held`, `requested_at`, `previous_at`, `options` của bản nháp và `options` của câu hỏi mở; `_turn_service_ids` thêm `service_ids` và `service_choice.candidates` của bản nháp, `candidates` của câu hỏi mở. `booking["taken"]` **không** nạp vào `plan.taken`.
- `templates.py`: `HELD_REPLY = "Dạ em giữ {at} cho {address} ạ."`; `_FIELD_CORE["service"] = "làm dịch vụ gì"`; nhiều trường → `"Dạ {address} muốn {cores nối ', '} ạ?"` gồm cả `service`; `ask_sentence(ask: PlanAsk, *, address: str) -> str`; `fallback_reply(plan: ReplyPlan, address: str) -> str` dùng chung cho `reply_guard.py` và mọi `compose(plan)` ở `turn/run.py`, không bao giờ nói "đã đặt" / "đã đổi" khi plan không có act `done`.

- [ ] **Step 1: Viết test**
  - `test_planner.py` (thay các test `_earlier_session`): `test_reminder_without_any_agent_running` (`remind=True` → `ask.draft is True`); `test_no_reminder_in_the_context_plan` (`remind=False` → `ask is None`); `test_progress_turn_always_asks` (cả `remind=False`); `test_reminders_stop_after_two`; `test_no_reminder_while_a_proposal_waits`; `test_no_reminder_next_to_an_offer`; `test_merged_ask_orders_and_dedupes_fields` (bản nháp thiếu `service` + `time`, câu hỏi mở dịch vụ cùng ứng viên → `fields == ["service", "time"]`, `options` có cả hai khoá); `test_open_question_alone_is_asked`; `test_held_act_while_waiting_for_the_service`; `test_no_offer_when_only_the_service_is_missing`; `test_taken_of_the_draft_is_not_announced_again`.
  - `test_templates.py`: `test_ask_sentence_keeps_service_with_day_and_time` (`"Dạ chị Lan muốn làm dịch vụ gì, ngày nào, mấy giờ ạ?"`); `test_held_sentence`; `test_fallback_reply_never_says_booked_without_done`.
  - `test_results.py`: `test_draft_times_and_services_are_valid`.
  - `test_middleware.py`: `test_context_block_plan_has_no_reminder`; `test_rewrite_call_plan_has_the_reminder`.
- [ ] **Step 2:** Chạy → FAIL.
- [ ] **Step 3:** Cài đặt theo Interfaces; `ContextMiddleware.offered_tools` không đổi.
- [ ] **Step 4:** Sửa test / `plan_cases.py` phụ thuộc `options` phẳng và `asked_session`. `.venv/bin/python -m pytest -q tests/salon` → PASS; rồi toàn bộ suite.
- [ ] **Step 5:** Commit `feat(guard): re-ask unfinished work, one merged question, held act, shared template`.

### Task 10: Guard — nối câu hỏi mẫu, đếm `reminders`, bộ đo câu

**Files:**
- Modify: `app/agents/salon/orchestrator/middleware/reply_guard.py:121-176`, `app/agents/salon/turn/run.py:352-368, 402-440` (`_fallback`, nhánh lỗi `_continue_next`)
- Modify: `tests/salon/guard/accuracy/cases.json`, `tests/salon/guard/test_accuracy.py`
- Test: `tests/salon/guard/test_validator.py`, `tests/salon/guard/test_accuracy.py`, `tests/salon/orchestrator/test_middleware.py`, `tests/salon/turn/test_run.py`

**Interfaces:**
- Consumes: Task 3 (`bump_reminders`), Task 9 (`PlanAsk.draft` / `agents`, `ask_sentence`, `fallback_reply`).
- Produces (nhánh **nối**, spec 23/11 mục 6 "Thiếu câu nhắc"): lần từ chối thứ hai mà `verdict.codes == ["missing_question"]` **và** `plan.ask is not None` → câu gửi = `f"{with_taken(plan, address, verdict.text)} {ask_sentence(plan.ask, address=address)}"`, đối xử như câu đã qua guard (`announced_turn_ids` như thường). Khác đi → `fallback_reply` cả câu như hiện nay.
- Produces (đếm): khi câu được gửi mang câu nhắc — `plan.ask` có và phần đó **không** phải "hỏi trong lượt" — guard ghi `booking` / `open_questions` = `bump_reminders(..., draft=<phần nháp là nhắc>, agents=<câu hỏi mở là nhắc>)` trong **cùng** update, ở nhánh nhận câu, nhánh nối và nhánh câu mẫu; **không** ở nhánh `jump_to: "model"`. `_fallback` và nhánh lỗi `_continue_next` cộng tương tự trong `aupdate_state` của chúng (đã `fold` ở Task 5).

- [ ] **Step 1: Viết test**
  - `test_validator.py`: `test_reminder_ask_requires_a_question_mark`.
  - `cases.json` + `test_accuracy.py`: khoá `draft` / `open_questions` thay `session`; thêm 1 ca `ok` (khách hỏi chen giờ mở cửa khi bản nháp thiếu giờ, câu trả lời giờ mở cửa + hỏi lại giờ) và 1 ca `blocked` (cùng tình huống, câu không có `?`). **0/30 câu đúng bị chặn nhầm giữ nguyên.**
  - `test_middleware.py`: `test_second_miss_of_only_the_question_appends_the_template_question`; `test_second_miss_with_another_code_uses_the_whole_template`; `test_accepted_reminder_bumps_reminders`; `test_rewrite_jump_does_not_bump`; `test_progress_turn_question_is_not_counted`.
  - `test_run.py`: `test_reminders_stop_at_two_and_the_draft_stays` (lượt 1 hỏi giờ; lượt 2, 3 khách hỏi chen → nhắc, `reminders` 1 rồi 2; lượt 4 hỏi chen → không nhắc, bản nháp còn; lượt 5 khách nói giờ → đề xuất); `test_template_reply_also_counts_a_reminder`.
- [ ] **Step 2:** Chạy → FAIL.
- [ ] **Step 3:** Cài đặt theo Interfaces. Cập nhật docstring đầu `reply_guard.py`.
- [ ] **Step 4:** Ca `ok` cũ của `cases.json` mới bị chặn **chỉ** vì `missing_question` do câu nhắc: đọc câu — câu thật đã hỏi việc khác thì đó là ca đúng của luật mới, chuyển nhãn kèm ghi chú; không thì dừng, báo controller. `.venv/bin/python -m pytest -q tests/salon` → PASS; rồi toàn bộ suite.
- [ ] **Step 5:** Commit `feat(guard): append the open question when it is the only miss; count reminders in state`.

### Task 11: Prompt Orchestrator và agent con

**Files:**
- Modify: `app/agents/salon/orchestrator/prompt.py`, `app/agents/salon/subagents/{appointment,service,shop_info}/prompt.py`
- Test: `tests/salon/test_prompts.py`

**Interfaces:**
- Consumes: tên tool / tham số / khối context của Task 5–10.
- Produces: `ORCHESTRATOR_PROMPT` mới; chỉ thay các đoạn dưới, giữ phần còn lại và các test đang khoá nó. Heading `"Waiting sessions:"` đổi thành `"Booking draft and open questions:"`.

- [ ] **Step 1: Viết test** (`tests/salon/test_prompts.py`, kiểm theo `_flat` / `_section`):
  - `test_orchestrator_prompt_reads_the_booking_draft` — "The Booking draft block shows what the booking already has and what is MISSING."
  - `test_orchestrator_prompt_answers_from_context_first` — "Answer from the context block when it has the answer; otherwise call the agent the message needs."
  - `test_orchestrator_prompt_continues_the_draft_when_the_message_answers_it` — "When the new message gives or changes something the draft is MISSING or holds, call the agent for that part: appointment_task with draft=continue for a day or time, service_task with booking_use set or add for a service."
  - `test_orchestrator_prompt_side_question_keeps_the_draft` — "When the customer asks about something else, answer it and, if the draft or an open question says may re-ask, end the same reply with that question; do not call the booking agent for it."
  - `test_orchestrator_prompt_books_a_named_time_before_the_service_is_clear` — "call appointment_task even when the service is not clear yet" và có `service_wanted`.
  - `test_orchestrator_prompt_declares_booking_use` — ba giá trị `set`, `add`, `info_only` với đúng nghĩa của mô tả tool.
  - `test_orchestrator_prompt_declares_draft_modes` — `continue`, `new`, `none`.
  - `test_orchestrator_prompt_answers_open_questions` — `answers_open_question`.
  - `test_orchestrator_prompt_changes_a_pending_proposal_with_decide_first` — "decide_pending with change first" và `changes`.
  - `test_orchestrator_prompt_asks_all_missing_in_one_question`; `test_orchestrator_prompt_closes_dropped_work` (`close_task`); `test_orchestrator_prompt_calls_durations_estimates`; `test_orchestrator_prompt_never_claims_booked_without_done`.
  - `test_orchestrator_prompt_appointment_tool_only_holds` — mục *Tools* không còn "it creates a proposal".
  - `test_orchestrator_prompt_drops_the_old_rules` — không còn `continue_session`, `service_ids`, "do not ask for a booking until the service is clear", luật P10 cũ (`prompt.py:105-115`), "Waiting sessions".
  - `test_subagent_prompts_describe_their_inputs` — agent Đặt lịch nói tới `Booking draft`; ba agent nói tới `Open question`; không chữ tiếng Việt.
  - `test_prompts_are_english_without_vietnamese_samples` vẫn đạt.
- [ ] **Step 2:** Chạy → FAIL.
- [ ] **Step 3:** Viết lại các đoạn *What you receive* (khối `Booking draft`, `Open questions`; `ask.options` theo trường), *Tools*, *Services*, *Pending proposal* (`changes`), đoạn bản nháp / câu hỏi mở. Không ví dụ tiếng Việt; không bảo model "lặp lại câu hỏi" (bẫy 17) — câu hỏi lấy từ khối context.
- [ ] **Step 4:** `.venv/bin/python -m pytest -q tests/salon/test_prompts.py tests/salon/turn/test_run.py tests/salon/orchestrator/test_middleware.py` → PASS; rồi toàn bộ suite.
- [ ] **Step 5:** Commit `docs(prompts): prompts for the booking draft and open questions`.

### Task 12: Kịch bản nhiều lượt bằng model giả, bộ eval, script, tài liệu

**Files:**
- Modify: `tests/salon/turn/test_run.py` (kịch bản mới; ngày từ `now_utc()` thật)
- Modify: `evals/data/booking.json`, `evals/data/flows.json`
- Modify: `CONTEXT.md`, `docs/architech-agent.md`, `RUNBOOK.md`, dòng đầu `docs/superpowers/specs/2026-11-23-agent-loop-design.md`, `docs/superpowers/plans/2026-11-23-agent-loop.md`, `docs/superpowers/specs/2026-11-21-booking-request-and-machine-price-design.md`
- Test: `tests/salon/turn/test_run.py`, `tests/evals/test_scenarios.py`

**Interfaces:**
- Consumes: toàn bộ Task 1–11. Model Orchestrator giả `orchestrator(monkeypatch, replies)`; agent con qua `subagents_by_agent` khi hai agent cùng vòng; câu trả lời model giả phải qua guard thật.
- Consumes: `evals/runner.py` đã đọc state từ Task 7.

- [ ] **Step 1: Viết test** (`tests/salon/turn/test_run.py`, danh mục `seed_mock_catalogue`):
  - `test_simulation_table_five_turns` — bảng Mô phỏng của spec 24/11 (dịch vụ một loại của danh mục giả thay "sơn gel"): lượt 1 hai agent cùng vòng → bản nháp có dịch vụ + ngày, thiếu giờ; lượt 2 `service_task(info_only)` → báo giá + câu nhắc, dịch vụ bản nháp không đổi, `reminders == 1`; lượt 3 không gọi agent → `reminders == 2`; lượt 4 `appointment_task(continue)` + `service_task(add)` → đề xuất hai dịch vụ; lượt 5 nút Đồng ý → lịch ghi, `booking is None`.
  - `test_example_table_four_turns` — bảng Ví dụ đầu của spec 23/11 (cắt tóc nữ / nam, giữ 14:00, chốt dịch vụ, đổi 3 giờ, đồng ý).
  - `test_forgotten_answer_is_reminded_then_proposed` — lượt 2 khách trả lời, model không gọi tool → câu gửi có câu hỏi lại; lượt 3 gọi → đề xuất.
  - `test_side_question_with_a_time_is_not_applicable` — đang thiếu giờ, khách hỏi giờ đóng cửa, Orchestrator gọi `appointment_task(draft="continue")`, agent `not_applicable` → bản nháp y nguyên, không `held`.
  - `test_two_quick_messages_keep_the_time` (Review Focus 1); `test_p11_three_rounds_keeps_the_new_time` (Review Focus 2); `test_one_answer_settles_the_price_question_and_the_booking` (Review Focus 4).
  - `test_draft_holding_a_time_after_a_timeout_is_composed_next_turn` — lượt 1 chết giữa vòng tool (`appointment_task` giữ giờ xong, `service_task` cùng vòng treo bằng `Hang` tới hết `orch_orchestrate_timeout_seconds`) nên `held` được gộp mà chưa ghép; lượt 2 khách nói chuyện khác → lần gọi model đầu đã có đề xuất; khách nói "thôi 4 giờ đi" ngay lượt đó vẫn nhận đề xuất mới (không `one_proposal_per_turn`).
  - `test_new_time_in_the_same_turn_replaces_the_proposal_once` ("cắt tóc nữ, mà 3 giờ nha").
  - `test_lookup_never_holds_a_time`; `test_opening_hours_only_never_asks_about_booking`.
  - `test_never_mind_closes_the_draft_and_an_open_question_once` — "thôi khỏi em" → một `close_task(["booking", "service"], "customer_declined")`, không câu hỏi.
  - `test_chatting_for_forty_minutes_keeps_the_draft` (bốn lượt hỏi chen cách nhau 10 phút → còn; im 31 phút → hết).
  - `test_late_checkpoint_of_a_cancelled_turn_does_not_corrupt_the_draft` — lượt 1 bị lượt 2 huỷ giữa vòng tool (agent con treo bằng `Hang` của `tests/fakes.py`); sau khi lượt 2 xong, state `booking` là của lượt 2 và là JSON hợp lệ (spec 24/11 rủi ro 2).
  - `test_limit_hit_still_composes` — chạm `salon_model_calls_per_turn` sau khi đủ giờ + dịch vụ → câu mẫu có câu đề xuất.
- [ ] **Step 2:** Chạy → FAIL những ca chưa khớp; sửa **kịch bản** (không sửa code sản phẩm ở task này — lỗi code thật thì dừng, báo controller).
- [ ] **Step 3:** Eval data (không chạy eval): `long-service-overlaps-taken` đổi kỳ vọng sang có đề xuất 13:00; thêm kịch bản theo schema `evals/scenarios.py` cho: hỏi xen giá khi đặt dở, hỏi chen chuyện tiệm khi đặt dở (ngày nghỉ: "Chủ nhật tiệm có nghỉ không?"), hỏi chen có giờ ("tiệm mở tới 8h tối không?") khi đang thiếu giờ, hỏi chen 3 lần rồi trả lời giờ, chỉ hỏi giờ mở cửa, hỏi chỗ trống không đặt, "thôi khỏi em", đổi giờ khi model có thể gắn sai nhãn, chỉ đổi dịch vụ ("đổi sang nhuộm, vẫn giờ đó"), hai tin liền nhau, hỏi giá cần hỏi lại rồi hỏi chen. `tests/evals/test_scenarios.py` vẫn xanh.
- [ ] **Step 4:** Tài liệu: `CONTEXT.md` — quyết định 19 (bản nháp trong state của graph; agent con vẫn `checkpointer=False`), bảng Chốt cứng (hàng "Checkpoint", bỏ hàng "Phiên chờ", hàng "Ghi lịch": agent giữ giờ / đề xuất huỷ, code tạo đề xuất đặt / dời), quyết định 12 và 14, mục Trạng thái và mục "Kiến trúc đã dựng"; `docs/architech-agent.md` theo kiến trúc mới; `RUNBOOK.md` thêm lệnh xoá collection `waiting_sessions` (`scripts/drop_legacy_agent_data.py`); dòng đầu spec / plan 23/11 ghi "chỗ lưu thay bởi spec / plan 24/11".
- [ ] **Step 5:** `.venv/bin/python -m pytest -q tests/salon/turn/test_run.py tests/evals` → PASS; toàn bộ suite. Commit `test(turn): multi-turn booking-draft scenarios; evals and docs for the booking state`.

### Task 13: Giữ tool call / kết quả agent của lượt trước (sau cờ, tắt mặc định)

**Files:**
- Modify: `app/core/config.py` (`salon_keep_tool_history: bool = False`)
- Modify: `app/agents/salon/orchestrator/middleware/context.py:70-84` (`history_for_model`)
- Modify: `app/agents/salon/orchestrator/prompt.py` (`orchestrator_prompt`), `app/agents/salon/orchestrator/agent.py:41-46`
- Test: `tests/salon/orchestrator/test_middleware.py`, `tests/salon/test_prompts.py`, `tests/test_config.py`

**Interfaces:**
- Produces: `history_for_model(messages: list[BaseMessage], *, keep_tools: bool = False) -> list[BaseMessage]` — `keep_tools=True`: lượt trước giữ thêm mọi AIMessage có tool call của tool `*_task` / `close_task` cùng **đủ** ToolMessage của chúng (cặp thiếu → bỏ cả cặp, bẫy 13); lời nhắc guard không bao giờ giữ. `ContextMiddleware` truyền `settings.salon_keep_tool_history`.
- Produces: `orchestrator_prompt(keep_tool_history: bool) -> str`; `ORCHESTRATOR_PROMPT = orchestrator_prompt(False)` (không đổi chữ); bản `True` thay dòng `:32` bằng "Earlier turns show the customer's message, the agent tasks and their results, and your final reply; times and prices there may be outdated — use the context block for current facts."

- [ ] **Step 1: Viết test:** `test_tool_history_is_off_by_default` (như hiện nay); `test_tool_history_keeps_complete_task_pairs` (lịch sử qua `_check_history` không lỗi; có ToolMessage `appointment_task` của lượt trước); `test_tool_history_drops_an_unanswered_call`; `test_prompt_line_follows_the_flag`; `test_keep_tool_history_defaults_false`.
- [ ] **Step 2:** Chạy → FAIL.
- [ ] **Step 3:** Cài đặt.
- [ ] **Step 4:** `.venv/bin/python -m pytest -q tests/salon/orchestrator/test_middleware.py tests/salon/test_prompts.py tests/test_config.py tests/salon/turn/test_run.py` → PASS; toàn bộ suite.
- [ ] **Step 5:** Commit `feat(context): optional tool history for earlier turns (off by default)`.

### Task 14: Eval Langfuse thật (controller, không giao subagent)

Gọi Azure — **controller hỏi chủ dự án trước** (quyết định 7). Mốc nền trên code trước đợt (`fbb14e1` / nhánh eval) rồi trên HEAD: mỗi kịch bản 4 lần, ghi pass^1, pass^4, token / lượt, p95. Đạt khi `p10-service-then-booking`, `missing-time-asks`, `change-time-while-pending` đạt cả 4 lần theo **chấm chặt** (khách phải nói lại = trượt; trượt → làm phương án B của spec, không hạ chuẩn), đếm riêng số lượt khách trả lời mà Orchestrator không gọi agent, không kịch bản đang đạt nào trượt, các kịch bản mới của Task 12 đạt. Bật cờ Task 13 đo riêng một lượt eval. Đọc transcript theo anti-goals của spec (bẫy 20); câu mới vào `tests/salon/guard/accuracy/cases.json`.
