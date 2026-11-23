# Vòng hỏi – gọi agent (việc dở không bị mất, nhắc lại, code ghép đề xuất) — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Việc dở của mỗi agent con là dữ kiện code giữ trong phiên chờ (hạn 30 phút từ tin cuối của khách); Orchestrator tự chọn agent, khách hỏi chen thì câu trả lời nhắc lại câu hỏi của việc dở tối đa 2 lần (guard kiểm, không ép tool); agent Đặt lịch chỉ giữ giờ, code ghép đề xuất ở một chỗ khi đủ giờ + dịch vụ; mọi lịch chiếm khung cố định `booking_slot_minutes`.

**Architecture:** Phiên chờ (`waiting_sessions`) có thêm `created_turn_id`, `opened_by`, `asks`, `stage` và khoá code giữ trong `memory`; `shared/pending.py` là chỗ DUY NHẤT định nghĩa "việc dở" (`pending_work`) và "dịch vụ sẵn sàng" (`service_readiness`) — luật tool, planner, bộ ghép cùng đọc. Agent Đặt lịch gọi `hold_slot` (không ghi DB); `BookingAssemblerMiddleware.abefore_model` gọi `orchestrator/assemble.py::assemble_booking` — chỗ duy nhất tạo đề xuất đặt / dời. Planner dựng act `held` và **một** `PlanAsk` gộp câu hỏi của phiên hỏi trong lượt và câu nhắc của việc dở còn nhắc (`asks < 3`) — câu nhắc chỉ có ở plan của validator / câu mẫu, không ở plan đưa vào context; validator dùng mã sẵn có `missing_question`; lần sai thứ hai chỉ thiếu câu hỏi thì code nối câu hỏi mẫu. Không ép tool, không `tool_choice`.

**Tech Stack:** Python 3.12, LangChain 1.4.6 `create_agent` + middleware, LangGraph, Motor/Mongo replica set (transaction), pydantic v2, pytest + `tests/fakes.py` (`scripted`, `tool_call`, `tool_calls`, `ScriptedChatModel.bind_kwargs`); frontend React + vitest.

**Spec:** `docs/superpowers/specs/2026-11-23-agent-loop-design.md` (thắng plan khi lệch; bản vòng 5: Đặt lịch không nhận dịch vụ, `service_task(for_booking="none"|"add"|"replace")`, chỉ đổi dịch vụ → đề xuất lại ở giờ cũ). Đọc kèm `CONTEXT.md` (Quyết định, Chốt cứng, Bẫy) và `docs/architech-agent.md`. Đường file viết tắt dưới đây là từ gốc repo; "§N" là mục của spec.

## Global Constraints

- Gói `app/agents/salon/` **0 regex** (`tests/test_regex_budget.py`); bộ quét viết bằng duyệt ký tự.
- **Không từ điển ý định / ngữ pháp** (bẫy 21): code chỉ đọc dữ kiện có cấu trúc (tham số tool, ToolMessage, DB), không đọc chữ khách để đoán ý.
- Prompt, docstring / mô tả tool, mô tả tham số, `question_text` / `task` code dựng, lời nhắc viết lại: **tiếng Anh, không câu mẫu tiếng Việt** (bẫy 17–18). Câu tiếng Việt chỉ ở `app/agents/salon/guard/templates.py` (và chuỗi hiển thị ngoài gói agent: Telegram, frontend).
- **Write fence** (`tests/test_write_fence.py`): chỉ `orchestrator/decide.py::apply_decision` gọi `ProposalService.approve`; `ProposalService.create` chỉ ở `subagents/appointment/tools.py` (sau Task 3b: chỉ kind `"cancel"`) và module bộ ghép `orchestrator/assemble.py`. Không `interrupt()`. Checkpoint không phải nguồn sự thật.
- `shared/` **không import** `guard/`, `orchestrator/`, `subagents/`, `turn/`, `memory/`; `guard/` không import `orchestrator/` (`service_readiness` vì thế ở `shared/pending.py`); `orchestrator/middleware/tool_rules.py` không import `orchestrator/tools.py` (vòng import).
- Hạn phiên chờ và hạn đề xuất đều **30 phút** (`salon_session_ttl_minutes`, `PROPOSAL_MAX_AGE_MINUTES`); hạn phiên chờ **tính từ tin cuối của khách** (gia hạn mỗi lượt, không hồi sinh phiên đã quá hạn); hạn đề xuất cố định từ lúc tạo; đề xuất hết hạn thì việc đó hết, không tự mở lại.
- **Không ép tool:** không `tool_choice`, không luật chặn `continue_session=false`; quyết định 1 không ngoại lệ. Câu nhắc tối đa `MAX_ASKS = 3` lần hỏi mỗi phiên (hỏi đầu + 2 nhắc); hết lượt nhắc phiên vẫn sống.
- Mọi lịch chiếm khung cố định `settings.booking_slot_minutes` (đặt mới lẫn dời); "dự kiến khoảng X" chỉ để hiển thị.
- Không tin chữ model agent con: `status` qua `reconcile`, dữ kiện từ ToolMessage và DB (bẫy 16).
- **Không gọi Azure** trong test (model giả); không chạy `scripts/test_live_*`, eval Langfuse hay benchmark (quyết định 7) — Task 13 do controller hỏi chủ dự án.
- Test có **nhiều agent con chạy cùng vòng** dùng `subagents_by_agent` (Task 3b) — một model giả cho từng agent; một `scripted` chung bị hai agent chạy song song rút lẫn câu.
- Pytest **một lệnh một lần** (chung `chatbot_test_db`): `.venv/bin/python -m pytest -q <paths>`. Mỗi task chạy test của nó **và** mọi file test tham chiếu code nó đổi (grep tên hàm / tool / hằng trước khi chạy). Trước commit cuối của mỗi task chạy **toàn bộ** backend `.venv/bin/python -m pytest -q` (~6 phút). Hỏng có sẵn được phép duy nhất: `tests/salon/subagents/test_shop_info.py::test_parse_then_is_open_at_answers_a_relative_question`.
- `validator.CODES` và `HINTS` (`orchestrator/middleware/reply_guard.py:60`) phải cùng tập: `tests/salon/test_prompts.py::test_guard_hints_are_english` và `tests/salon/orchestrator/test_middleware.py::test_every_code_has_a_hint` — thêm mã thì thêm `HINTS` **cùng commit**. Mỗi mã từ chối của `ToolRulesMiddleware` có câu gợi ý riêng, cụ thể trong `_HINTS` (`tool_rules.py:58`).
- Task đổi schema tool của Orchestrator / agent con phải cập nhật **mọi** tool call giả: `grep -rnE '"(appointment_task|service_task|shop_info_task|decide_pending|propose_appointment|hold_slot|close_task)"' tests scripts evals`.
- Task đổi hành vi mà test khác dựa vào thì sửa các test đó **trong cùng task** để mỗi commit giữ suite xanh.
- Git: làm trong worktree `/home/henryb1/Desktop/HenryB1/data/salona-booking-dot1` (nhánh `feat/booking-request-guard`); kiểm `git branch --show-current` trước mỗi commit; **không** `stash` / `checkout` / `reset` working tree chính. Commit message **tiếng Anh**, ngắn, kết thúc bằng dòng `Co-Authored-By` mà phiên của implementer cung cấp. Không add `docs/superpowers/review.md`, `image.png`, `scripts/terminal_chat.py`.

## Review Focus

1. **Khách hỏi xen giá dịch vụ khác khi phiên `service` (for_booking) đang chờ** — Orchestrator gọi rời `service_task(continue_session=false)` → giá được báo, phiên giữ câu hỏi cũ và `asks`, đề xuất sau đó **không** gắn dịch vụ lạ (test ở Task 1: `test_detached_call_leaves_the_pending_session`; Task 4: `test_price_aside_keeps_the_booking_question`; Task 11: `test_price_aside_while_booking_keeps_the_old_service`).
2. **Khách hỏi chen có giờ khi đang chờ giờ** ("tiệm mở tới 8h tối không?") và Orchestrator lỡ gọi Đặt lịch → `not_applicable`, phiên y nguyên, không giữ 20:00 (test ở Task 6: `test_not_applicable_with_pending_work_keeps_the_question`; Task 11: `test_side_question_with_a_time_is_not_applicable`).
3. **Lượt bị huỷ ngay sau `decide_pending(change)`** → phiên do code mở vẫn còn (cùng transaction), lượt sau khách nói giờ thì làm tiếp được (test ở Task 5: `test_superseded_session_is_written_in_the_decision_transaction`; Task 11 `test_two_quick_messages_during_a_change_keep_the_work`).
4. **Giờ đang giữ bị người khác lấy giữa hai lượt** (giữ ở lượt 1, dịch vụ chốt ở lượt 2) → `TimeFact(taken)` + phiên hỏi giờ với 3 giờ trống gần nhất, không đề xuất (test ở Task 4: `test_held_time_taken_before_the_service_answer`).
5. **Khách hỏi chen lâu** (bốn tin cách nhau 10 phút) → việc dở còn vì hạn tính từ tin cuối; im 31 phút → hết, không hồi sinh (test ở Task 1: `test_extend_open_never_revives_an_expired_session`, `test_each_customer_message_extends_waiting_work`; Task 4: `test_service_write_extends_the_waiting_appointment`; Task 11: `test_chatting_for_forty_minutes_keeps_the_work`).

---

### Task 1: Phiên chờ — 30 phút từ tin cuối của khách, trường mới, giữ memory, đóng đúng phiên, gọi rời

**Files:**
- Modify: `app/core/config.py:82` (`salon_session_ttl_minutes = 30`), `app/services/proposal.py:42` (`PROPOSAL_MAX_AGE_MINUTES = 30`)
- Modify: `app/models/waiting_session.py` (`WaitingSession`)
- Modify: `app/repositories/waiting_session.py:45-59`, `app/services/waiting_session.py:30-34` (`close_opened_in_turn`, `extend_open`)
- Create: `app/agents/salon/shared/pending.py`
- Modify: `app/agents/salon/subagents/dispatch.py:274-290, 357-442` (`_session`, hằng `CODE_KEYS`, gọi rời trong `run_subagent`), `app/agents/salon/shared/schemas.py:73-76` (`AgentStatusFact.detached`), `app/agents/salon/subagents/appointment/agent.py:206-212`
- Modify: `app/agents/salon/orchestrator/tools.py:50-53` (`_CONTINUE_DESCRIPTION`), `app/agents/salon/orchestrator/middleware/tool_rules.py:58-76` (`_HINTS["no_session"]`), `app/agents/salon/shared/context.py:374-384` (`_render_sessions`)
- Modify: `app/agents/salon/turn/run.py:193-204, 365, 619-624` (`keep` dạng danh sách; gia hạn phiên đầu lượt), `app/agents/salon/orchestrator/middleware/reply_guard.py:165-167` (`keep` dạng danh sách)
- Modify: `app/agents/salon/orchestrator/prompt.py:123-127`
- Modify: `app/models/waiting_session.py` (`MAX_ASKS`)
- Test: `tests/test_waiting_session_service.py`, `tests/salon/shared/test_pending.py` (mới), `tests/salon/subagents/test_dispatch.py`, `tests/salon/orchestrator/test_tool_rules.py`, `tests/salon/shared/test_context.py`, `tests/test_proposal_service.py:45`, `tests/salon/test_prompts.py`, `tests/salon/turn/test_run.py`

**Interfaces:**
- Produces (model):
  ```python
  class WaitingSession(BaseDocument):
      ...                                   # trường cũ giữ nguyên, `opened_turn_id` = lượt ghi gần nhất
      created_turn_id: Optional[str] = None # lượt tạo; validator "before": thiếu thì = opened_turn_id
      opened_by: Literal["agent", "code"] = "agent"
      asks: int = 0                         # số lần câu hỏi của phiên đã tới khách
      stage: Literal["asking", "waiting_service"] = "asking"
  ```
  (`waiting_service` = phiên `appointment` đang giữ giờ chờ dịch vụ — spec §1 "Tên trạng thái": một tình trạng, status vẫn `waiting`.)
- Produces: `WaitingSessionService.close_opened_in_turn(user_id: str, turn_id: str, *, reason: str, keep: Sequence[str] = ()) -> list[str]` — lọc `created_turn_id == turn_id`, `opened_by != "code"` (`{"$ne": "code"}` — document cũ chưa có trường), `status == "waiting"`, `memory.held` không có (`{"memory.held": None}`), `agent $nin keep`.
- Produces: `WaitingSessionService.extend_open(user_id: str, *, now: datetime) -> int` — `update_many` phiên `status == "waiting"` **và** `expires_at > now` → `expires_at = now + timedelta(minutes=settings.salon_session_ttl_minutes)`; trả số phiên được gia hạn. Phiên đã quá hạn không được hồi sinh (bẫy 4). `run_turn` gọi nó ngay sau `ledger.start` và **trước** `SnapshotHolder(...)` (`turn/run.py:619-624`), cho cả lượt chữ lẫn lượt bấm nút (`now = now_utc()`); lỗi chỉ log `session_extend_failed`, không chặn lượt. Không đụng đề xuất (hạn đề xuất cố định 30 phút từ lúc tạo).
- Produces: `app/agents/salon/shared/pending.py::pending_work(snapshot: TurnSnapshot) -> dict[str, WaitingSession]` — phiên `waiting`, `expires_at > now_utc()`, trừ phiên chỉ chờ `["confirm"]`, trừ phiên `appointment` khi `snapshot.pending is not None`. Gồm cả phiên `stage == "waiting_service"`. Hằng `MAX_ASKS = 3` (câu hỏi đầu + 2 lần nhắc) đặt ở `app/models/waiting_session.py` (cạnh trường `asks`; `shared/pending.py` và `shared/context.py` cùng import từ đó — tránh vòng import `pending` ↔ `context`). (Task 3a thêm `service_readiness` vào cùng module.)
- Produces: `dispatch.CODE_KEYS = ("service_wanted", "held", "held_turn_id", "kind", "target_appointment_id", "previous_at", "retry", "for_booking")`. `_session()` khi làm tiếp (`ctx.session` khác None): chép mọi khoá `CODE_KEYS` có trong phiên cũ rồi đè bằng `extracted.memory` (giá trị `None` tường minh = xoá); giữ `created_turn_id` và `opened_by` của phiên cũ; `asks` = của phiên cũ nếu `question.fields`, `question.options`, `memory.asked`, `memory.held` **đều không đổi**, ngược lại `0` (không so cả memory: `_session()` ghi lại memory mỗi lần — spec §1). Việc mới: `created_turn_id = ctx.turn_id`, `opened_by = "agent"`, `asks = 0`.
- Produces (**gọi rời**, spec §1, thay luật `session_open` của bản cũ): `run_subagent(..., continue_session=False)` cho agent có mặt trong `pending_work(snapshot)` → chạy agent **không** đọc phiên (`ctx.session = None`), **không** gọi `_write_session` (phiên đang dở giữ nguyên, kể cả `asks`), `AgentStatusFact` ghi `detached=True` (trường mới `AgentStatusFact.detached: bool = False`); `RunContext.detached: bool = True` cho tool của agent đọc (Task 3b dùng). Kết quả gọi rời: ToolMessage và `AgentStatusFact.status` giữ đúng status của agent (cả `need_info` kèm `question_fields` / `question_text`), **không** ghi phiên nào. Agent không có việc dở + `continue_session=False` → như hiện nay (việc mới, mở phiên khi `need_info`). Không có luật `ToolRulesMiddleware` nào chặn `continue_session=false`. Luật `no_session` (`tool_rules.py:153`) **giữ nguyên** kiểm `agent not in snapshot.sessions` (phiên chỉ `confirm` vẫn làm tiếp được); chỉ việc nhận ra gọi rời dùng `pending_work`.
- Produces: `_CONTINUE_DESCRIPTION = "true: continue this agent's unfinished work (its waiting session): the customer answers it or changes it. false: a new task, or, when this agent has unfinished work, a side question that neither reads nor changes that work."`; `_HINTS["no_session"] = "This agent has no unfinished work (none, or it expired). Call it with continue_session=false as a new task."`
- Produces: dòng `Waiting sessions:` (`_render_sessions`) mỗi phiên: `- {agent}: waiting for {fields | "the service"}, question: {question.text}, asked {asks} times, {"may re-ask" if asks < MAX_ASKS else "do not ask again"}, holds: requested={memory.asked.spoken}, held={memory.held.spoken}, previous={memory.previous_at.spoken}, expires {iso}` — chỉ in khoá `holds` có mặt; không in id dịch vụ.

- [ ] **Step 1: Viết test**
  - `tests/test_waiting_session_service.py`: `test_close_opened_in_turn_closes_only_agent_sessions_created_this_turn` (phiên `created_turn_id="t2", opened_by="agent"` → đóng; `opened_by="code"` cùng lượt → giữ; phiên tạo `t1` được ghi lại ở `t2` (`opened_turn_id="t2"`) → giữ); `test_close_opened_in_turn_skips_a_held_session` (`memory={"held": {...}}` → giữ); `test_close_opened_in_turn_keeps_every_listed_agent` (`keep=["appointment", "service"]`); `test_old_document_without_created_turn_id_reads_opened_turn_id`; `test_extend_open_moves_every_live_session_to_now_plus_30` (hai phiên còn hạn → `expires_at == now + 30'`, trả 2); `test_extend_open_never_revives_an_expired_session` (phiên `expires_at < now` → không đổi). Sửa helper của file để đặt `created_turn_id`.
  - `tests/salon/shared/test_pending.py`: `test_pending_work_lists_waiting_sessions`, `test_confirm_only_session_is_not_pending`, `test_appointment_session_is_not_pending_while_a_proposal_waits`, `test_waiting_service_session_is_pending`, `test_max_asks_is_three`.
  - `tests/salon/subagents/test_dispatch.py`: `test_rewrite_keeps_code_keys_and_creation` (phiên cũ memory `{"service_wanted": True, "held": M, "previous_at": M}`, `created_turn_id="turn-0"`, `opened_by="code"`, `asks=1`; agent `need_info` câu khác → memory còn ba khoá, `created_turn_id == "turn-0"`, `opened_by == "code"`, `asks == 0`); `test_same_question_keeps_asks` (cùng fields/options/`asked`/`held`, memory khác ở khoá khác → `asks == 1`); `test_new_session_uses_the_30_minute_ttl` (`expires_at - asked_at == timedelta(minutes=30)`); `test_detached_call_leaves_the_pending_session` (phiên `appointment` chờ giờ, `asks=2`; `appointment_task(continue_session=false)` agent `need_info` câu khác → phiên trong DB y nguyên (fields, memory, `asks == 2`, `opened_turn_id` cũ), `AgentStatusFact.detached is True`); `test_detached_need_info_reports_the_question_and_writes_nothing`; `test_new_call_without_pending_work_opens_a_session_as_before`.
  - `tests/salon/orchestrator/test_tool_rules.py`: `("continue_false_on_pending_work_is_allowed", "appointment_task", _APPT, {"session": ("appointment", 0, {})}, None)`, `("confirm_only_session_not_open", "appointment_task", _APPT, {"session_fields": ("appointment", ["confirm"])}, None)` (thêm khoá setup `session_fields` cho `_open_session`).
  - `tests/salon/shared/test_context.py`: `test_session_line_shows_question_asks_and_held_times` (memory có `held`, `previous_at`, `asks=1` → dòng có `question: `, `asked 1 times`, `may re-ask`, `held=`, `previous=`; `asks=3` → `do not ask again`; stage `waiting_service` → `waiting for the service`).
  - `tests/salon/turn/test_run.py`: `test_each_customer_message_extends_waiting_work` (lượt 1 mở phiên; lượt 2 lúc +25' (monkeypatch `now_utc` theo mẫu `test_session_expires_after_ten_minutes`) → phiên còn, `expires_at == lượt 2 + 30'`); `test_button_turn_also_extends_waiting_work`.
  - `tests/test_proposal_service.py:45`: `assert PROPOSAL_MAX_AGE_MINUTES == 30`.
- [ ] **Step 2:** Chạy các test trên → FAIL.
- [ ] **Step 3:** Cài đặt theo Interfaces. `extract_appointment` (`appointment/agent.py:206`) bắt đầu từ `dict(prior)` rồi đặt các khoá nó tính (không dựng memory mới). `run.py::_close_sessions(..., keep: Sequence[str] = ())`, `_fallback` truyền `[plan.asked_session] if plan.asked_session else []`; `reply_guard.py:165` cùng cách. Prompt `orchestrator/prompt.py:123-127`: thay câu "For a new request use continue_session=false, which replaces that agent's waiting session." bằng "continue_session=false on an agent with unfinished work is a side question: it neither reads nor changes that work." (giữ heading "Waiting sessions:" và các câu khác; cập nhật assertion tương ứng nếu `tests/salon/test_prompts.py` kiểm câu cũ).
- [ ] **Step 4:** Sửa test cũ phụ thuộc: kịch bản trong `tests/salon/turn/test_run.py` / `tests/salon/orchestrator/test_middleware.py` gọi lại agent còn phiên với `continue_session=false` **mà khách đang trả lời phiên** (trước đây thay phiên, nay là gọi rời) → `True`; ca nào cố ý "đổi ý, thay phiên" → `continue_session=True` với yêu cầu mới. Chạy `.venv/bin/python -m pytest -q tests/test_waiting_session_service.py tests/salon/shared tests/salon/subagents tests/salon/orchestrator tests/salon/turn/test_run.py tests/test_proposal_service.py tests/salon/test_prompts.py tests/test_live_script.py` → PASS; rồi toàn bộ suite.
- [ ] **Step 5:** Commit `feat(sessions): 30-minute sessions from the last message, creation fields, kept code memory, side calls`.

### Task 2: Khung lịch cố định và "dự kiến khoảng X"

Đặt trước `hold_slot` (khác thứ tự gợi ý của spec) để `check_hold` và bộ ghép chỉ kiểm một độ dài khung.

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

### Task 3a: Kiểm giờ giữ, dịch vụ sẵn sàng, module bộ ghép (thêm vào, chưa nối)

**Files:**
- Create: `app/agents/salon/subagents/appointment/slots.py` (`check_hold`)
- Modify: `app/agents/salon/subagents/appointment/tools.py:203-254` (`_propose` gọi `check_hold` rồi `create` — không lặp logic kiểm)
- Modify: `app/agents/salon/shared/pending.py` (`service_readiness`)
- Create: `app/agents/salon/orchestrator/assemble.py`
- Modify: `app/agents/salon/orchestrator/state.py` (`assembled`), `app/agents/salon/orchestrator/middleware/turn_start.py:81-92` (reset)
- Modify: `tests/test_write_fence.py` (`ALLOWED` thêm dòng bộ ghép)
- Test: `tests/salon/subagents/test_appointment.py`, `tests/salon/shared/test_pending.py`, `tests/salon/orchestrator/test_assemble.py` (mới), `tests/salon/orchestrator/test_middleware.py` (reset), `tests/test_write_fence.py`

**Interfaces:**
- Consumes: Task 1 (`WaitingSession.stage`, `CODE_KEYS`), Task 2 (khung cố định).
- Produces: `async def check_hold(db, user: User, start: datetime, *, replaces_appointment_id: Optional[str]) -> dict` — đúng các kiểm của `_propose` (`tools.py:203-244`: `time_passed`, `closed_day`, `appointment_not_found`/`not_your_appointment`, `outside_hours` (+`open`/`close`), `already_yours` (+`existing`), `slot_unavailable` (+`nearest` 3 mốc)), độ dài `settings.booking_slot_minutes`, **không ghi gì**. Thành công: `{"held": Moment-dict, "kind": "book"|"move", "target": {"id", "was"} | None}`; lỗi: `{"error": code, "asked": Moment-dict, ...}`.
- Produces (`shared/pending.py`):
  ```python
  def service_readiness(memory: dict, *, service_question_open: bool = False) -> Optional[list[str]]
      # None = chưa sẵn sàng. service_question_open (còn phiên `service` for_booking đang chờ, hoặc lần gọi
      # for_booking khác "none" cuối của lượt trả need_info) → None TRƯỚC mọi nhánh (Fable vòng 4 #1: dời / service_wanted
      # false / phiên code sau change không được ghép khi khách đang chọn dịch vụ mới).
      # Thứ tự còn lại (spec §3, vòng 4): memory["service_ids"] khác rỗng → chúng;
      # memory.get("service_wanted") is False → []; memory.get("kind") == "move" → [].
      # Dịch vụ từ agent Dịch vụ được bộ ghép GHI vào memory["service_ids"] trước khi đọc (Task 4).
  ```
- Produces (`orchestrator/assemble.py`):
  ```python
  @dataclass
  class Assembled:
      facts: list[TurnFact]
      proposal_id: Optional[str] = None
  async def assemble_booking(db, user: User, holder: SnapshotHolder, *, turn_id: str,
                             turn_facts: list[TurnFact], assembled: list[str]) -> Optional[Assembled]
  ```
  **Điều kiện chạy:** phiên `appointment` có `memory.held` **và** (phiên đó được ghi trong lượt này — `opened_turn_id == turn_id` — **hoặc** lượt có `BookingServiceFact` (Task 4; trước Task 4 chưa có fact này)). Điều kiện này phủ nhánh 1 và 3 cho giờ giữ từ lượt trước được làm tiếp ở lượt này. Không có đề xuất chờ (`snapshot.pending is None`). (Task 4 thêm bước gắn `BookingServiceFact` vào `memory.service_ids` trước khi gọi `service_readiness`.)
  Sẵn sàng (`service_readiness` khác None) → `check_hold` lại; được → `ProposalService(db).create(user, kind, start, note, target=<own_booked nếu move>, service_ids=ids or None)` với `note` = tên dịch vụ nối `", "` (hoặc None); `ProposalFact`; memory bỏ `held`/`held_turn_id`/`kind`/`target_appointment_id`; phiên `appointment` đóng (`reason="assembled"`) hoặc còn `next_requests` → `fields=["confirm"]`, `stage="asking"`; `holder.mark_stale()`. Không được → `TimeFact(role="taken")` khi `slot_unavailable` (lỗi khác: `TimeFact(role="asked")`), bỏ `held`, phiên `fields=["time"]`, `stage="asking"`, `options` = `nearest` của `check_hold`. Chưa sẵn sàng → không ghi gì, trả None.
  **Thay trong lượt:** `assembled` có đúng 1 id và `held` mới khác giờ đề xuất đó → tạo lại một lần (`create` tự supersede); `held` mới không có id dịch vụ (readiness trả `[]` hoặc None vì không id) → lấy `service_ids` của đề xuất bị thay; `len(assembled) >= 2` → không ghép nữa.
- Produces: `SalonState.assembled: NotRequired[Annotated[list[str], facts_reducer]]`; `TurnStartMiddleware` đặt `RESET`.
- Write fence: `ALLOWED` thêm `("app/agents/salon/orchestrator/assemble.py", "ProposalService(db)", "create")` (receiver đúng như code viết). Test AST "tools.py chỉ tạo đề xuất huỷ" **ở Task 3b**: ở task này `_propose` vẫn tạo `book`/`move` nên test đó sẽ đỏ.

- [ ] **Step 1: Viết test**
  - `tests/salon/subagents/test_appointment.py`: `test_check_hold_writes_nothing` (trả `held`, `kind == "book"`, `proposals.count_documents({}) == 0`); `test_check_hold_move_returns_the_target`; `test_check_hold_reports_taken_with_nearest`; `test_check_hold_own_time_is_already_yours`. Test `propose_appointment` hiện có vẫn xanh (refactor).
  - `tests/salon/shared/test_pending.py`: `test_readiness_order` parametrize: `{"service_ids": ["a"]}`→`["a"]`; `{"service_wanted": False}`→`[]`; `{"kind": "move", "service_wanted": True}`→`[]`; `{"service_wanted": True}`→`None`; `test_open_service_question_blocks_every_branch` (cả bốn memory trên với `service_question_open=True` → `None`).
  - `tests/salon/orchestrator/test_assemble.py` (seed phiên `appointment` trực tiếp trong DB): `test_assembles_a_book_proposal_with_services_and_note` (`proposal.service_ids == ["toc-cat-nu"]`, `note == "Cắt tóc nữ"`, phiên đóng); `test_assembles_a_move_on_its_target`; `test_not_ready_writes_nothing`; `test_hold_not_written_this_turn_is_not_assembled` (`opened_turn_id="turn-0"`, không fact); `test_earlier_hold_rewritten_this_turn_with_ids_is_assembled` (`held_turn_id="turn-0"`, `opened_turn_id == turn_id`, memory `service_ids` → đề xuất); `test_runs_once_per_hold`; `test_taken_hold_opens_a_time_question` (`TimeFact(taken)`, `fields == ["time"]`, 3 `options`); `test_own_appointment_is_not_reported_taken`; `test_in_turn_replacement_happens_once` (đề xuất 14:00 của lượt, `held` mới 15:00 → đề xuất 15:00, cái cũ `superseded`; lần thứ ba → None); `test_in_turn_replacement_keeps_the_replaced_services` (held mới không id → đề xuất mới có `service_ids` của cái bị thay); `test_next_request_keeps_a_confirm_session`.
  - `tests/salon/orchestrator/test_middleware.py`: `test_turn_start_resets_per_turn_keys` thêm `assembled == []`.
- [ ] **Step 2:** Chạy → FAIL.
- [ ] **Step 3:** Cài đặt theo Interfaces; `_propose` = `check_hold` + `proposals.create` (hành vi tool không đổi).
- [ ] **Step 4:** `.venv/bin/python -m pytest -q tests/salon/subagents tests/salon/shared tests/salon/orchestrator tests/test_write_fence.py tests/test_regex_budget.py` → PASS; rồi toàn bộ suite.
- [ ] **Step 5:** Commit `feat(booking): slot check, service readiness and the proposal assembler (not wired yet)`.

### Task 3b: `hold_slot`, `service_wanted`, nối bộ ghép

**Files:**
- Modify: `app/agents/salon/subagents/appointment/tools.py` (thay `propose_appointment` bằng `hold_slot`; xoá `_propose`, `_service_refusal` `:129-138`, tham số `note` `:330-331`)
- Modify: `app/agents/salon/subagents/appointment/agent.py` (`extract_appointment`, `reconcile_appointment`), `app/agents/salon/subagents/appointment/prompt.py`
- Modify: `app/agents/salon/subagents/dispatch.py` (`Extracted.held`, `RunContext` bỏ `service_state`/`require_service`, xoá `_service_state`/`_service_identified` `:330-344`, `_session_service_ids` `:313-327`, `_write_session` `:293-310`, `render_session` `:174-184`, `run_subagent(extra_memory=...)`)
- Modify: `app/agents/salon/orchestrator/tools.py:82-99` (`appointment_task(service_wanted)`)
- Create: `app/agents/salon/orchestrator/middleware/assembler.py`
- Modify: `app/agents/salon/orchestrator/middleware/__init__.py:52-78`, `app/agents/salon/orchestrator/middleware/tool_rules.py:167-168` (`one_proposal_per_turn`)
- Modify: `app/agents/salon/guard/planner.py:182-187` (`_opened_session` bỏ qua phiên `waiting_service` — tạm, Task 8 thay)
- Modify: `app/agents/salon/shared/tool_names.py:17-27`, `app/agents/salon/turn/events.py:36`
- Modify: `tests/test_write_fence.py`, `tests/salon/subagents/__init__.py` (`subagents_by_agent`)
- Test: `tests/salon/subagents/test_appointment.py`, `tests/salon/subagents/test_dispatch.py`, `tests/salon/orchestrator/test_middleware.py`, `tests/salon/orchestrator/test_tool_rules.py` (gồm chú thích `:208`), `tests/salon/turn/test_run.py`, `tests/test_socketio_chat.py:532-593`, `tests/evals/test_runner.py`, `tests/salon/guard/test_validator.py:336-352`, `tests/salon/memory/test_long_term.py:91`, `tests/test_write_fence.py`

**Interfaces:**
- Consumes: Task 3a (`check_hold`, `service_readiness`, `assemble_booking`, `assembled`); Task 1 (`CODE_KEYS`, `stage`).
- Produces: tool `hold_slot(start_at: str, replaces_appointment_id: Optional[<enum id lịch sắp tới>] = None) -> str`: `missing_time` / `bad_time_format` như cũ; `ctx.snapshot.pending is not None` → `{"error": "pending_proposal", "asked": ...}`; `ctx.detached` (gọi rời, Task 1) → `{"error": "detached_call", "asked": ...}` (mô tả: "to hold a time, continue the waiting work with continue_session=true") — không để bot nói "đã giữ" mà phiên không giữ gì; còn lại trả `check_hold(...)`. `propose_cancel` giữ nguyên (`_refusal` / `allow_propose`).
- Produces: `Extracted.held: bool = False` (lần gọi này có `hold_slot` thành công). `extract_appointment`: `hold_slot` thành công → `TimeFact(role="held")`, memory `held` (Moment-dict), `held_turn_id = ctx.turn_id`, `kind`, `target_appointment_id` (id hoặc None), `asked` (Moment-dict giờ khách xin gần nhất), **và `done.add(instant)`** để giờ đó rời `next_requests`; lỗi giờ xử lý như nhánh `propose_appointment` cũ (`taken`, `nearest` → `offered`, `existing`). `reconcile_appointment`: coi `extracted.held` như `proposal_created`.
- Produces: **xoá** `_session_service_ids` (`dispatch.py:313-327`) cùng luật "id truyền khác id lưu" (spec vòng 4). **Tạm** trong task này: `appointment_task` giữ tham số `service_ids`, truyền **thẳng** vào `memory.service_ids` (không luật) để suite xanh; Task 4 xoá tham số này khi dịch vụ đã đi qua `service_task(for_booking)`.
- Produces: `run_subagent(..., extra_memory: Optional[dict] = None)` — trộn vào `extracted.memory` trước khi ghi phiên. `appointment_task(request, continue_session, service_ids, service_wanted: bool, runtime)` truyền `extra_memory={"service_wanted": service_wanted}`; mô tả: `"true when the customer wants a service done in this appointment, chosen or not yet clear; false for a time-only request, a move, a cancel or a lookup."` — bắt buộc, không default.
- Produces `_write_session` (thứ tự nhánh quan trọng):
  1. `failed` → giữ phiên cũ (như nay).
  2. **Phiên đang giữ giờ** (`extracted.held`, hoặc phiên cũ có `memory.held` và lần gọi này không `hold_slot` mới) với `ok` / `not_applicable` → ghi lại phiên: giữ `held` (và `held_turn_id`, `kind`, `target_appointment_id`), `stage="waiting_service"`, `fields=[]`, `text="Holding a time until the service is settled."`, cập nhật `service_wanted` (và `service_ids` tạm, xem trên). `need_info` trên phiên đang giữ giờ: `fields` có một trong `day/time/week/part_of_day` → bỏ `held`, `stage="asking"`, mở câu hỏi; trường khác → giữ `held`, `stage="asking"`, mở câu hỏi. Nhánh này đứng **trước** nhánh `next_requests`.
  3. `need_info` → mở phiên (như nay).
  4. `ok` + `next_requests` → `confirm` (như nay); `ok` còn lại → đóng.
- Produces: `render_session(session)` không in khoá `service_ids`, `service_wanted`, `for_booking`, `retry`, `held_turn_id` (hằng `HIDDEN_MEMORY_KEYS`).
- Produces: `BookingAssemblerMiddleware(db, user, holder).abefore_model(state, runtime) -> Optional[dict]` trả `{"turn_facts": [dump...], "proposals_created": 1, "assembled": [proposal_id]}` (hoặc chỉ `turn_facts`). Trong `orchestrator_middleware` đặt ngay **sau** `SummarizationMiddleware`, **trước** `ContextMiddleware` và `ModelCallLimitMiddleware`.
- Produces: luật `one_proposal_per_turn`: từ chối `appointment_task` khi `proposals_created >= 1` **trừ khi** `proposals_created == len(assembled) == 1` (đề xuất do bộ ghép tạo, khách chưa thấy, còn quyền thay một lần). Hint giữ nguyên.
- Produces: `planner._opened_session` bỏ qua phiên `stage == "waiting_service"` (tạm; Task 8 viết lại phần hỏi).
- Produces: `SUBAGENT_TOOLS` thay `propose_appointment` bằng `hold_slot`; `TOOL_LABELS["hold_slot"] = "Đang giữ chỗ cho anh chị…"` (bỏ khoá cũ).
- Produces (test helper, `tests/salon/subagents/__init__.py`): `subagents_by_agent(monkeypatch, replies: dict[str, list]) -> dict[str, ScriptedChatModel]` — monkeypatch `dispatch.build_chat_model` chọn model theo `kwargs["tags"][0]` (`dispatch.py:215` truyền `tags=[spec.name]`). Từ task này mọi test có nhiều agent con cùng vòng dùng nó.

- [ ] **Step 1: Viết test**
  - `tests/test_write_fence.py`: `test_appointment_tools_create_only_cancel_proposals` (AST `subagents/appointment/tools.py`: mọi `X.create(...)` có đối số vị trí thứ hai là `ast.Constant("cancel")`).
  - `tests/salon/subagents/test_appointment.py`: thay test `propose_appointment` bằng `test_hold_slot_creates_nothing`, `test_hold_slot_refuses_while_a_proposal_waits` (`error == "pending_proposal"`), `test_extract_puts_the_hold_in_memory` (memory `held`, `held_turn_id == TURN_ID`, `kind`, `target_appointment_id`, `extracted.held`), `test_held_time_leaves_next_requests`, `test_ok_with_a_hold_stays_ok` (reconcile). Xoá `test_new_booking_refused_while_the_service_is_unclear`, `..._without_ids_refused...`, `test_run_subagent_reads_the_service_state_of_the_turn`; `test_move_and_cancel_ignore_the_service_rules` → `test_hold_and_cancel_have_no_service_rules`.
  - `tests/salon/subagents/test_dispatch.py`: `test_hold_opens_a_waiting_service_session` (stage `waiting_service`, memory `service_wanted` từ `extra_memory`); `test_continue_without_new_hold_keeps_the_hold` (phiên giữ 14:00 từ `turn-0`, làm tiếp, agent `ok` không gọi `hold_slot` → phiên còn `held` 14:00, `stage == "waiting_service"`, `opened_turn_id == TURN_ID`); `test_need_info_for_a_time_drops_the_hold`; `test_need_info_for_another_field_keeps_the_hold`; `test_service_ids_param_goes_straight_to_memory` (tạm, Task 4 xoá); `test_hold_slot_refuses_a_detached_call` (`error == "detached_call"`); `test_render_session_hides_service_keys`. Các test dùng `propose_appointment` chuyển sang `hold_slot` (không còn đề xuất trong DB từ agent con).
  - `tests/salon/orchestrator/test_middleware.py`: `test_assembler_runs_before_the_model_call_limit` (`salon_model_calls_per_turn` nhỏ, chạm trần ngay sau tool `appointment_task` → state có `ProposalFact`); `test_assembler_sits_before_context_and_limit` (thứ tự lớp trong `orchestrator_middleware`).
  - `tests/salon/orchestrator/test_tool_rules.py`: `("replace_assembled_once", "appointment_task", _APPT, {"state": {"proposals_created": 1, "assembled": ["p1"]}}, None)`, `("replace_used_up", ..., {"state": {"proposals_created": 2, "assembled": ["p1", "p2"]}}, "one_proposal_per_turn")`; `test_appointment_task_schema_requires_service_wanted` (theo mẫu `test_service_task_schema_requires_asks_price`, `:443`). Sửa chú thích `:208` (luật dịch vụ R16 đã bỏ; dịch vụ chưa rõ giờ là `waiting_service`).
  - `tests/salon/turn/test_run.py`: `test_continue_next_does_not_reassemble_the_booked_time` (nút Đồng ý có `next_requests` → đúng một đề xuất mới cho giờ kế, không đề xuất lại giờ vừa đặt).
- [ ] **Step 2:** Chạy → FAIL.
- [ ] **Step 3:** Cài đặt theo Interfaces. Mô tả `hold_slot` (English): giữ một giờ để code ghép đề xuất, không tạo đề xuất, liệt kê mã lỗi như mô tả `propose_appointment` cũ + `pending_proposal` ("decide the pending proposal first"). Prompt agent Đặt lịch: `hold_slot` thay `propose_appointment` ở mọi luật; xoá luật `service_unclear`/`service_required` (`prompt.py:37-42`); "ok: a time is held, or the information asked for is in the tool results". Không còn chữ "propose_appointment" trong `app/`.
- [ ] **Step 4:** Cập nhật mọi tool call giả (grep ở Global Constraints): `appointment_task` thêm `"service_wanted"` (`BOOK_15`, `PICK_16`, `book_9`, `task()`, `_APPT`, `tests/test_socketio_chat.py`, `tests/evals/test_runner.py`); kịch bản agent con `propose_appointment` → `hold_slot` (`propose_16_from_session`, `two_requests`, `propose_9`, `tests/test_socketio_chat.py:539, 591`); `tests/salon/memory/test_long_term.py:91` đổi chuỗi thành `"gọi hold_slot cho khách"` (tên tool phải còn trong `SUBAGENT_TOOLS`/`CONTROL_TOOLS` để bị lọc). Test chỉ còn ý nghĩa với luật cũ: `test_service_known_earlier_is_reusable` → lượt 2 truyền id + `service_wanted=true` → đề xuất có id; `test_named_but_unclear_service_is_asked_not_proposed` → agent Đặt lịch `hold_slot` + `service_wanted=true`, không đề xuất, phiên `appointment` `waiting_service` (dùng `subagents_by_agent` nếu hai agent cùng vòng). Chạy `.venv/bin/python -m pytest -q tests/salon tests/test_write_fence.py tests/test_socketio_chat.py tests/evals tests/test_regex_budget.py` → PASS; rồi toàn bộ suite.
- [ ] **Step 5:** Commit `feat(booking): appointment agent only holds a time; code assembles the proposal`.

### Task 4: Dịch vụ cho việc đặt — `service_task(for_booking)`, gắn vào bản nháp, bỏ `service_ids` của Đặt lịch

**Files:**
- Modify: `app/agents/salon/shared/schemas.py` (`BookingServiceFact`, union `TurnFact`)
- Modify: `app/agents/salon/orchestrator/tools.py:82-130` (`service_task(for_booking)`, `appointment_task` **bỏ** `service_ids`)
- Modify: `app/agents/salon/subagents/dispatch.py` (phát `BookingServiceFact`, ghi phiên `service` `for_booking`, xoá đường `service_ids` tạm của Task 3b), `app/agents/salon/shared/context.py::_render_fact`
- Modify: `app/repositories/waiting_session.py`, `app/services/waiting_session.py` (`patch`, cascade hai chiều trong `close`)
- Modify: `app/agents/salon/orchestrator/assemble.py` (gắn dịch vụ, mở bản nháp code), `app/agents/salon/orchestrator/middleware/assembler.py`, `app/agents/salon/orchestrator/state.py` (`booking_attached`), `app/agents/salon/orchestrator/middleware/turn_start.py:81-92` (reset)
- Modify: `app/agents/salon/subagents/appointment/agent.py:208` (bỏ dòng `"service_ids": list(ctx.service_ids)`), `RunContext.service_ids` (xoá), `dispatch.CODE_KEYS` thêm `"service_ids"`
- Modify: `app/agents/salon/orchestrator/middleware/tool_rules.py` (xoá luật `unknown_service`, `_service_choices`, hint của nó — chỉ phục vụ `service_ids` của `appointment_task`), docstring tool trong `app/agents/salon/orchestrator/tools.py` (bỏ "pass to appointment_task", "It only creates a proposal"), `app/agents/salon/orchestrator/prompt.py:97-115` (xoá câu bảo truyền `service_ids` vào `appointment_task`; phần còn lại của prompt ở Task 10)
- Test: `tests/salon/subagents/test_dispatch.py`, `tests/salon/orchestrator/test_assemble.py`, `tests/salon/orchestrator/test_tool_rules.py` (xoá các dòng `_RULES` của `unknown_service` `:160-220`), `tests/test_waiting_session_service.py`, `tests/salon/shared/test_context.py`, `tests/salon/orchestrator/test_state.py`, `tests/salon/turn/test_run.py`

**Interfaces:**
- Consumes: Task 1 (`detached`, `opened_by`), Task 3a/3b (`service_readiness(memory)`, `assemble_booking`, `stage`, tham số `service_ids` tạm).
- Produces: `service_task(request, continue_session, asks_price, for_booking: Literal["none", "add", "replace"], runtime)` — bắt buộc, không default; mô tả: `"replace: this is the service of the booking (a new booking, changing to this service, or reusing a service chosen earlier). add: the customer wants this done in addition to the booking's current services. none: they only ask about price or details."`. `appointment_task(request, continue_session, service_wanted, runtime)` — **không còn** `service_ids` (xoá đường tạm của Task 3b và test `test_service_ids_param_goes_straight_to_memory`).
- Produces: `run_subagent(..., for_booking: Literal["none", "add", "replace"] = "none")` — `service_task` truyền tham số của nó; chỉ agent `service` dùng (phát fact, đánh dấu phiên).
- Produces: `class BookingServiceFact(BaseModel): kind: Literal["booking_service"] = "booking_service"; service_ids: list[str]; mode: Literal["add", "replace"]` — chỉ dispatch phát, khi agent `service`, lần gọi **không rời**, status `ok`, có id `identified` của chính lần gọi đó, **và** (a) `for_booking != "none"` (`mode` = tham số), hoặc (b) lần gọi `"none"` làm tiếp phiên có `memory.for_booking` và các id đó nằm trong `memory.candidates` của phiên (candidates rỗng → mọi id identified; `mode` = `memory.for_booking` của phiên). Lần gọi khác `"none"` luôn theo (a), không kiểm candidates. Gọi rời, hoặc `"none"` không làm tiếp phiên đặt lịch → không bao giờ phát.
- Produces: lần gọi `for_booking` khác `"none"` trả `need_info` → phiên `service` có `memory.for_booking` = chế độ (`"add"` / `"replace"`); ghi phiên `service` `for_booking` khi có phiên `appointment` `waiting_service` → `WaitingSessionService.patch(user_id, "appointment", expires_at=<hạn mới của phiên service>)`. Phiên `service` for_booking được làm tiếp bởi lần gọi `for_booking="none"`, `ok` nhưng **không** id identified nào trong `candidates` → giữ phiên nguyên (không đóng, không ghi), ToolMessage báo `need_info` với `fields`/`text` của phiên cũ (dữ kiện giá vẫn có).
- Produces (`assemble.py`, bước **gắn** chạy đầu `assemble_booking`, trước `service_readiness`): `assemble_booking(..., attached: int) -> Optional[Assembled]` nhận số `BookingServiceFact` đã gắn trong lượt; `Assembled.attached: int` trả số mới; `SalonState.booking_attached: NotRequired[int]` (một middleware ghi, không reducer), `TurnStartMiddleware` đặt `0`; `BookingAssemblerMiddleware` truyền / ghi lại. Các fact có chỉ số `>= attached`: nền = `[]` nếu có fact `mode == "replace"`, ngược lại = `memory.service_ids` của phiên `appointment` (phiên dời chưa có → `service_ids` của lịch đích trong `snapshot.upcoming`, `shared/context.py:104`); cộng **hợp** id mọi fact, giữ thứ tự — hai lần gọi cùng vòng đều được gắn — rồi: có phiên `appointment` (mọi stage) → `patch(..., memory={"service_ids": ids})`; không có phiên `appointment` → `WaitingSessionService.open(draft_session(user_id, ids, turn_id=...))`. `def draft_session(user_id: str, service_ids: list[str], *, turn_id: str) -> WaitingSession` — `agent="appointment"`, `opened_by="code"`, `created_turn_id = opened_turn_id = turn_id`, `fields=["day", "time"]`, `task = DRAFT_TASK = "Book the service the customer chose; the day and time are still missing."`, `question.text = DRAFT_QUESTION = "Which day and time does the customer want?"`, memory `{"service_wanted": True, "service_ids": ids}`, hạn 30 phút. Sau bước gắn, điều kiện chạy ghép như Task 3a; khi **tạo đề xuất** → đóng phiên `service` có `for_booking` (`reason="assembled"`).
- Produces: `WaitingSessionService.patch(user_id: str, agent: str, *, memory: Optional[dict] = None, expires_at: Optional[datetime] = None, stage: Optional[str] = None, db_session=None) -> None` (`memory` là các khoá đặt thêm, `$set memory.<k>`). `WaitingSessionService.close(user_id, agent, *, reason)`: `agent == "service"` và `reason in ("customer_declined", "customer_paused")` → đóng luôn phiên `appointment` đang `waiting_service` cùng reason; `agent == "appointment"` (mọi reason) → đóng luôn phiên `service` có `memory.for_booking` cùng reason (spec §1 "Đóng dây chuyền hai chiều"). `close` trả `bool` (có đóng được dòng nào); dây chuyền **chỉ** chạy khi `True` (`_write_session` gọi `close("appointment", reason="ok")` cả khi không có phiên).
- Readiness: `assemble_booking` truyền `service_question_open` = còn phiên `service` `for_booking` `waiting`, hoặc fact `AgentStatusFact` cuối của lần gọi `for_booking` khác `"none"` trong lượt là `need_info`.
- Task 8 dựng câu tự hỏi `service` khi `waiting_service` chưa sẵn sàng và không còn phiên `service` (không ở task này).

- [ ] **Step 1: Viết test**
  - `tests/salon/subagents/test_dispatch.py`: `test_for_booking_call_emits_booking_service_fact` (`service_ids == ["toc-cat-nu"]`); `test_add_and_replace_modes_reach_the_fact`; `test_price_call_never_emits_booking_service_fact` (`for_booking="none"`); `test_detached_call_never_emits_booking_service_fact`; `test_for_booking_need_info_marks_the_session`; `test_continued_for_booking_answer_emits_booking_service_fact`; `test_price_aside_keeps_the_booking_question` (Review Focus 1: làm tiếp phiên for_booking, candidates `["toc-cat-nu", "toc-cat-nam"]`, agent chốt `toc-nhuom` → không `BookingServiceFact`, phiên `service` còn nguyên câu hỏi, tóm tắt `status == "need_info"`, có `ServiceFact` nhuộm); `test_service_write_extends_the_waiting_appointment` (Review Focus 5: phiên `appointment` mở 25 phút trước, ghi phiên `service` for_booking → `expires_at` của `appointment` == của `service`).
  - `tests/salon/orchestrator/test_tool_rules.py`: `test_service_task_schema_requires_for_booking`; `test_appointment_task_schema_has_no_service_ids`.
  - `tests/salon/subagents/test_dispatch.py`: `test_continued_appointment_call_keeps_the_attached_services` (phiên có `memory.service_ids=["toc-cat-nu"]`, làm tiếp, agent `hold_slot` → `service_ids` còn nguyên).
  - `tests/salon/orchestrator/test_assemble.py`: `test_parallel_service_and_hold_assemble_in_the_same_turn` (phiên `appointment` giữ 14:00 ghi lượt này + `BookingServiceFact(["toc-cat-nu"])` cùng lượt → đề xuất gắn `toc-cat-nu`); `test_booking_service_event_assembles_an_earlier_hold` (`held_turn_id="turn-0"`, `opened_turn_id="turn-0"` + `BookingServiceFact` → đề xuất gắn dịch vụ đó); `test_replace_drops_the_old_ids`; `test_add_keeps_the_old_ids`; `test_add_on_a_move_starts_from_the_target_services` (lịch đích cắt tóc, `add` gội đầu → đề xuất dời có cả hai); `test_booking_service_without_a_draft_opens_a_code_draft` (`opened_by == "code"`, `fields == ["day", "time"]`, memory `service_ids`, không đề xuất); `test_booking_service_attaches_only_once` (gọi `assemble_booking` hai lần cùng lượt, lần hai với `attached` trả về → không `patch`, không mở bản nháp thừa); `test_two_parallel_for_booking_calls_are_both_attached`; `test_move_waits_while_a_service_question_is_open` (phiên `appointment` `kind="move"` giữ giờ + phiên `service` for_booking `need_info` cùng lượt → không đề xuất, phiên `service` còn); `test_code_session_after_change_waits_for_the_new_service` (phiên code có `service_ids` cũ + lần gọi `for_booking="replace"` `need_info` → không đề xuất); `test_two_services_settled_together_are_both_attached`; `test_identified_service_without_a_fact_is_not_attached` (chỉ `ServiceFact(identified=True)` → chưa sẵn sàng); `test_held_time_taken_before_the_service_answer` (Review Focus 4); `test_assembling_closes_the_for_booking_service_session`.
  - `tests/test_waiting_session_service.py`: `test_closing_a_dropped_service_session_closes_the_waiting_booking` (parametrize `customer_declined`, `customer_paused`), `test_closing_a_service_session_as_ok_keeps_the_waiting_booking`, `test_closing_the_booking_closes_its_for_booking_service_session`, `test_closing_a_missing_booking_cascades_nothing`, `test_patch_sets_memory_keys_and_expiry`.
  - `tests/salon/orchestrator/test_state.py`: `BookingServiceFact` dump/validate qua `TurnFact`; `tests/salon/shared/test_context.py`: `_render_fact` → `"booking_service services=[toc-cat-nu]"`.
- [ ] **Step 2:** Chạy → FAIL.
- [ ] **Step 3:** Cài đặt theo Interfaces.
- [ ] **Step 4:** Cập nhật mọi tool call giả (grep ở Global Constraints): `service_task` thêm `"for_booking"` (`"none"` cho ca hỏi giá, `"replace"` cho ca đặt); `appointment_task` bỏ `"service_ids"` (`BOOK_15`, `PICK_16`, `book_9`, `task()`, `_APPT`, `tests/test_socketio_chat.py`, `tests/evals/test_runner.py`). Kịch bản cần dịch vụ trong lịch viết lại theo đường mới: `test_service_known_earlier_is_reusable` → lượt 2 `service_task(for_booking="replace")` + `appointment_task` cùng vòng (dùng `subagents_by_agent`) → đề xuất có id; `test_dye_booking_proposes_the_fixed_slot`, `test_move_after_a_price_question_keeps_its_length`, `test_named_but_unclear_service_is_asked_not_proposed` tương tự. Chạy `.venv/bin/python -m pytest -q tests/salon tests/test_waiting_session_service.py tests/test_socketio_chat.py tests/evals` → PASS; rồi toàn bộ suite.
- [ ] **Step 5:** Commit `feat(booking): services reach the booking only through the service agent (for_booking)`.

### Task 5: Code mở việc dở cho agent Đặt lịch (đổi giờ đề xuất chờ, ghi lịch thất bại)

**Files:**
- Modify: `app/agents/salon/shared/schemas.py:95-106` (`PendingOutcome.target_appointment_id`)
- Modify: `app/agents/salon/orchestrator/decide.py:175-188, 239-328` (`_outcome`, `_write`, `_record_failure`, helper mở phiên)
- Modify: `app/repositories/waiting_session.py::upsert`, `app/services/waiting_session.py::open` (`db_session`)
- Modify: `app/models/proposal.py` (`origin`), `app/services/proposal.py::create` (`origin`), `app/agents/salon/orchestrator/assemble.py` (truyền `origin`)
- Modify: `app/agents/salon/subagents/appointment/tools.py` (`hold_slot` tự điền đích / `wrong_target`), `app/agents/salon/subagents/dispatch.py::render_session`
- Test: `tests/salon/orchestrator/test_decide.py`, `tests/salon/subagents/test_appointment.py`, `tests/salon/subagents/test_dispatch.py`, `tests/salon/orchestrator/test_assemble.py`, `tests/test_proposal_service.py`, `tests/salon/turn/test_run.py`

**Interfaces:**
- Consumes: Task 1 (`opened_by`, `created_turn_id`), Task 3a/3b (`hold_slot`, `check_hold`, `assemble_booking`).
- Produces: `PendingOutcome.target_appointment_id: Optional[str] = None` (chép `pending.target_id` trong `_outcome`).
- Produces: `WaitingSessionService.open(session, *, db_session=None)` → `upsert(..., session=db_session)`. Có `db_session` thì `upsert` **không** bắt / thử lại `DuplicateKeyError` (lỗi đó làm Mongo abort transaction; để `with_transaction` chạy lại cả callback). Không `db_session` giữ hành vi cũ.
- Produces (`decide.py`): `def code_session(user_id: str, pending: PendingView, *, turn_id: str, retry: bool, options: list[Moment]) -> WaitingSession` — `agent="appointment"`, `opened_by="code"`, `created_turn_id = opened_turn_id = turn_id`, `fields=["time"]`, `task` / `question.text` tiếng Anh cố định (hằng `CHANGE_TASK = "Book the new time the customer asks for, replacing the earlier proposal."`, `MOVE_TASK = "Move the appointment to the new time the customer asks for."`, `CHANGE_QUESTION = "Which new time does the customer want?"`), memory `previous_at` (= `pending.at`), `service_ids`, `service_wanted = bool(service_ids)`, `kind="move"` + `target_appointment_id` khi `pending.kind == "move"`, `retry` khi `retry=True`; hạn 30 phút.
- `apply_decision`: `label == "change"` và lật được `superseded` → `WaitingSessionService(db).open(code_session(..., retry=False, options=[]), db_session=session)` **trong `_write`** (cùng transaction với ledger). `_record_failure`: `result.proposal is None` → không mở (log `retry_session_skipped`); kind `book`/`move` và `proposal.origin != "retry"` → mở `code_session(..., retry=True, options=nearest)` trong transaction của nó. `not_approvable` và hết hạn → không mở.
- Produces (spec §4 vòng 5, chỉ đổi dịch vụ): luật `must_decide_pending` (`tool_rules.py:157-158`) áp thêm cho `service_task` khi `args["for_booking"] != "none"`, đề xuất chờ chưa quyết; hint giữ nguyên. `assemble_booking`: phiên `appointment` `opened_by == "code"` có `memory.previous_at`, **không** `held`, lần chạy này vừa gắn `BookingServiceFact`, sẵn sàng → `check_hold(previous_at, replaces_appointment_id=target nếu move)` → đề xuất như nhánh thường; không được → `TimeFact(taken)` + `fields=["time"]`, `options` = `nearest`. Có `held` mới cùng lượt → `held` thắng.
- Produces: `Proposal.origin: Optional[Literal["retry"]] = None`; `ProposalService.create(..., origin: Optional[str] = None)`; `assemble_booking` truyền `origin="retry"` khi memory phiên có `retry`.
- Produces: `hold_slot`: phiên làm tiếp có `opened_by == "code"` và `memory.kind == "move"` → `replaces_appointment_id` mặc định là `memory.target_appointment_id`; model truyền id khác → `{"error": "wrong_target", "asked": ...}`. `render_session` in `previous proposal: {previous_at.spoken} ({iso})`, `requested: …`, `held: …`, `target appointment: {id}`.
- Hệ quả cho kịch bản: phiên code mở là việc dở → sau `decide_pending(change)`, Orchestrator làm tiếp bằng `appointment_task(continue_session=True)` ở **vòng sau** `decide_pending` (`continue_session=false` lúc đó là gọi rời: không giữ giờ vào phiên).

- [ ] **Step 1: Viết test**
  - `tests/salon/orchestrator/test_decide.py`: `test_change_opens_a_code_session_with_the_old_proposal` (`opened_by == "code"`, `fields == ["time"]`, memory `previous_at.iso` = giờ đề xuất cũ, `service_ids`, `PendingOutcome.target_appointment_id is None`); `test_change_of_a_move_keeps_move_and_target`; `test_vetoed_approve_change_also_opens_the_session` (qua `veto` → `change` rồi `apply_decision`); `test_superseded_session_is_written_in_the_decision_transaction` (Review Focus 3: monkeypatch `ledger.set_decision` ném lỗi → không có phiên, đề xuất vẫn `pending`); `test_failed_approve_opens_one_retry_session` (options = `nearest`, memory `retry is True`); `test_failure_of_a_retry_proposal_opens_nothing` (đề xuất `origin="retry"`); `test_failure_without_a_proposal_opens_nothing`; `test_expired_and_not_approvable_open_nothing`.
  - `tests/salon/subagents/test_appointment.py`: `test_hold_on_a_code_move_session_fills_the_target`, `test_hold_on_a_code_move_session_refuses_another_target` (`error == "wrong_target"`).
  - `tests/salon/subagents/test_dispatch.py`: `test_render_session_shows_previous_and_target`.
  - `tests/salon/orchestrator/test_assemble.py`: `test_retry_session_marks_the_proposal_origin`; `test_code_move_session_assembles_a_move` (dời giữ dời, kind `move`, cùng lịch đích).
  - `tests/test_proposal_service.py`: `test_create_stores_origin`.
  - `tests/salon/orchestrator/test_tool_rules.py`: `("service_change_needs_decide", "service_task", {**_SERVICE, "for_booking": "replace"}, {"pending": True}, "must_decide_pending")`, `("price_question_while_pending_ok", "service_task", {**_SERVICE, "for_booking": "none"}, {"pending": True}, None)`.
  - `tests/salon/orchestrator/test_assemble.py`: `test_service_only_change_reproposes_at_the_old_time`; `test_service_only_change_with_the_old_time_taken_asks_a_time` (3 `options`); `test_new_hold_beats_the_old_time`.
- [ ] **Step 2:** Chạy → FAIL.
- [ ] **Step 3:** Cài đặt theo Interfaces.
- [ ] **Step 4:** Sửa test cũ: **mọi kịch bản cũ gọi `appointment_task` sau `decide_pending(change)` (hoặc sau nút / chữ duyệt thất bại) đổi sang `continue_session=True` và đặt ở vòng riêng sau `decide_pending`** (grep `"label": "change"` và các ca `failed` trong `tests/salon/turn/test_run.py`, `tests/salon/orchestrator/test_middleware.py`, `tests/salon/orchestrator/test_tool_rules.py`); test thấy phiên mới sau `change` / `failed` (vd `test_decide.py::test_change_supersedes_proposal_and_records_superseded`). Chạy `.venv/bin/python -m pytest -q tests/salon/orchestrator tests/salon/subagents tests/test_proposal_service.py tests/test_waiting_session_service.py tests/salon/turn/test_run.py tests/test_write_fence.py` → PASS; rồi toàn bộ suite.
- [ ] **Step 5:** Commit `feat(decide): reopen the booking work when a proposal is changed or fails to book`.

### Task 6: Trạng thái `not_applicable` và đối chiếu agent Dịch vụ / Thông tin tiệm

**Files:**
- Modify: `app/agents/salon/subagents/dispatch.py:79-108, 293-310, 357-442` (`SubagentResult.status`, `Extracted.tool_calls/tool_errors`, `_write_session`, `run_subagent`)
- Modify: `app/agents/salon/shared/schemas.py:73-76` (`AgentStatusFact.status`)
- Modify: `app/agents/salon/subagents/service/agent.py` (`reconcile_service`), `app/agents/salon/subagents/shop_info/agent.py` (`extract_shop_info` đếm, `reconcile_shop_info`)
- Modify: prompt ba agent con (`subagents/*/prompt.py`): mô tả `not_applicable`
- Test: `tests/salon/subagents/test_dispatch.py`, `tests/salon/subagents/test_service.py`, `tests/salon/subagents/test_shop_info.py`, `tests/salon/test_prompts.py`

**Interfaces:**
- Produces: `SubagentResult.status: Literal["ok", "need_info", "not_applicable", "failed"]`, mô tả thêm `"not_applicable: the task is not for this agent and nothing was done."`; `AgentStatusFact.status` thêm `"not_applicable"`.
- Produces: `not_applicable` → không mở / đóng / ghi phiên, không dữ kiện ngoài `AgentStatusFact` — **trừ** phiên đang giữ giờ (nhánh 2 của `_write_session`, Task 3b: ghi lại để nhận `service_wanted`, status vẫn `not_applicable`, **không** đổi thành `need_info` — `fields=[]` sẽ phạm validator của `SubagentResult`). Agent có phiên `stage == "asking"` trong `pending_work` (Task 1) trả `not_applicable` → phiên giữ nguyên (memory không đổi), ToolMessage `status == "need_info"` với `question_fields` / `question_text` của phiên cũ, `AgentStatusFact(status="need_info")`.
- Produces: `Extracted.tool_calls: int = 0`, `Extracted.tool_errors: int = 0` (shop_info đếm ToolMessage và cái có `status == "error"` hoặc JSON có `"error"`).
- Produces: `reconcile_service(result, extracted)`: `ok` và không có `ServiceFact` nào → `need_info`, `question_fields=["service"]`, `question_text = SERVICE_ASK = "No service matched; ask which service the customer means."`; `SERVICE = SubagentSpec(..., reconcile=reconcile_service)`. `reconcile_shop_info`: `ok` và `tool_calls > 0 and tool_errors == tool_calls` → `failed`, `error_code="tool_error"`; không gọi tool → giữ `ok`.

- [ ] **Step 1: Viết test**
  - `tests/salon/subagents/test_dispatch.py`: `test_not_applicable_writes_nothing` (không phiên trước → không phiên sau, `AgentStatusFact.status == "not_applicable"`); `test_not_applicable_with_pending_work_keeps_the_question` (phiên `appointment` `asking` cũ → memory, fields, `asks` không đổi; tóm tắt `status == "need_info"`, `question_fields` = phiên cũ); `test_not_applicable_on_a_held_session_stays_not_applicable` (phiên `waiting_service` → tóm tắt `status == "not_applicable"`, phiên còn `held`, không lỗi validator).
  - `tests/salon/subagents/test_service.py`: `test_empty_search_ok_becomes_need_info_service`; `test_price_list_stays_ok`; `test_several_matches_stay_ok`.
  - `tests/salon/subagents/test_shop_info.py`: `test_all_tool_errors_ok_becomes_failed`; `test_answer_from_context_without_tools_stays_ok`.
  - `tests/salon/test_prompts.py`: `test_subagent_prompts_describe_not_applicable` (ba prompt chứa `not_applicable`; vẫn không chữ tiếng Việt).
- [ ] **Step 2:** Chạy → FAIL.
- [ ] **Step 3:** Cài đặt theo Interfaces.
- [ ] **Step 4:** `.venv/bin/python -m pytest -q tests/salon/subagents tests/salon/test_prompts.py tests/salon/orchestrator/test_state.py tests/salon/turn/test_run.py` → PASS; rồi toàn bộ suite.
- [ ] **Step 5:** Commit `feat(subagents): not_applicable status; reconcile the service and shop info agents`.

### Task 7: Tool `close_task`

**Files:**
- Modify: `app/agents/salon/orchestrator/tools.py` (tool mới), `app/agents/salon/shared/tool_names.py:13-15`
- Modify: `app/agents/salon/orchestrator/middleware/tool_rules.py` (luật cho `close_task`)
- Test: `tests/salon/orchestrator/test_tool_rules.py`, `tests/salon/guard/test_validator.py`

**Interfaces:**
- Consumes: Task 1 (`pending_work`), Task 4 (cascade `close` hai chiều).
- Produces: `close_task(agents: list[Literal["appointment", "service", "shop_info"]], reason: Literal["customer_declined", "customer_paused"], runtime) -> Command` — docstring English: "The customer said they no longer want this or will come back later: close the unfinished work of these agents. Use decide_pending with reject for a pending proposal instead." Thân: `WaitingSessionService.close(user_id, agent, reason=reason)` cho từng agent, `holder.mark_stale()`, ToolMessage `{"closed": [agents]}`. Không nhãn trong `TOOL_LABELS` (như `decide_pending`).
- Produces: `CONTROL_TOOLS` thêm `"close_task"`. Luật trong `_violation` (sau `bad_args`): `close_task` mà không agent nào trong `args["agents"]` có mặt trong `pending_work(snapshot)` → `"nothing_to_close"`, hint riêng: `"None of these agents has unfinished work, so there is nothing to close. Just answer the customer."`; cùng AIMessage có `close_task` chứa agent X **và** `*_task` của X với `continue_session=true` → từ chối **cả hai** call với mã `"close_and_continue"`, hint: `"In one step either continue an agent's work or close it, not both. Close only what the customer dropped."`

- [ ] **Step 1: Viết test**
  - `test_tool_rules.py` `_RULES`: `("close_without_work", "close_task", {"agents": ["service"], "reason": "customer_declined"}, {}, "nothing_to_close")`, `("close_pending_work", "close_task", {...}, {"session": ("service", 0, {})}, None)`, hai dòng `close_and_continue` (phía `close_task` và phía `service_task(continue_session=true)`; mở rộng `setup["round"]` để mang args từng call).
  - `test_close_task_closes_and_cascades` (agents `["service"]`, `customer_declined`, phiên `appointment` `waiting_service` cũng đóng; holder đọc lại không còn phiên); `test_close_task_paused_also_closes_the_waiting_booking` (`customer_paused`, chỉ `service` → phiên `appointment` `waiting_service` cũng đóng); `test_close_task_on_the_booking_closes_its_service_question`.
  - `test_orchestrator_tool_schemas_do_not_change_between_turns`: tập tên có `"close_task"`.
  - `tests/salon/guard/test_validator.py`: `strip_tool_text` xoá `close_task` (qua `CONTROL_TOOLS`).
- [ ] **Step 2:** Chạy → FAIL.
- [ ] **Step 3:** Cài đặt.
- [ ] **Step 4:** `.venv/bin/python -m pytest -q tests/salon/orchestrator tests/salon/guard/test_validator.py tests/salon/turn/test_run.py` → PASS; rồi toàn bộ suite.
- [ ] **Step 5:** Commit `feat(orchestrator): close_task tool for work the customer dropped`.

### Task 8: Guard — kế hoạch: nhắc việc dở, hỏi gộp, act `held`, câu mẫu chung

Không có ép tool, không mã validator mới: câu nhắc là một `PlanAsk` bình thường, validator đã có `missing_question` (`guard/validator.py:347-349`).

**Files:**
- Modify: `app/agents/salon/guard/planner.py` (`ActKind`, `PlanAsk`, `ReplyPlan`, `build_plan(remind=...)`, `_reminder_sessions` thay `_earlier_session` `:190-213, 358-375`, ask gộp, `held`, bỏ phần tạm của Task 3b ở `_opened_session`)
- Modify: `app/agents/salon/guard/results.py:152-174, 217-256` (`_turn_service_ids`, `_valid_clocks`)
- Modify: `app/agents/salon/guard/templates.py` (câu `held`, `_FIELD_CORE["service"]`, `ask_sentence` (đổi tên công khai từ `_ask_sentence`), `fallback_reply`)
- Modify: `app/agents/salon/orchestrator/middleware/reply_guard.py:99-112, 164-176` (`reply_inputs_for(..., remind=True)`; nhánh câu mẫu dùng `fallback_reply`, `keep=plan.asked_sessions`), `app/agents/salon/orchestrator/middleware/context.py:142` (`remind=False`), `app/agents/salon/turn/run.py:332, 352-368, 430-436` (`_fallback`, `_continue_next` dùng `fallback_reply`)
- Modify: `tests/salon/guard/builders.py::a_session` (thêm tham số `asks`, `stage`, `memory`, `created_turn_id`)
- Test: `tests/salon/guard/test_planner.py`, `tests/salon/guard/test_templates.py`, `tests/salon/guard/test_results.py`, `tests/salon/orchestrator/test_middleware.py`, `tests/salon/turn/test_run.py`

**Interfaces:**
- Consumes: Task 1 (`pending_work`, `MAX_ASKS`, `asks`, `stage`, `AgentStatusFact.detached`), Task 3a (`service_readiness`), Task 3b–5 (memory `held`/`previous_at`/`asked`/`service_ids`), Task 4 (`BookingServiceFact`), Task 6 (`not_applicable` → `need_info` với câu cũ, phiên không đổi).
- Produces (`planner.py`):
  ```python
  ActKind += "held"   # thứ tự: failed → done → released → proposal → held → offer → price → appointments → hours → busy
  class PlanAsk(BaseModel): fields: list[str]; options: list[str]; agents: list[str]
  class ReplyPlan: asked_sessions: list[str] = []   # thay asked_session
  def build_plan(results: TurnResults, *, remind: bool = True) -> ReplyPlan
  ```
  `readiness(A)` = `service_readiness(session.memory)` (bộ ghép đã gắn dịch vụ vào memory, Task 4).
- **Phiên hỏi trong lượt:** phiên trong `pending_work`, `stage == "asking"`, `opened_turn_id == turn_id` (agent vừa mở / ghi câu hỏi).
- **Câu nhắc** `_reminder_sessions(results, *, remind: bool) -> list[str]` (thay `_earlier_session`): trả `[]` khi `snapshot.pending is not None` (có đề xuất chờ khách quyết — spec §6, như `planner.py:202` hiện nay); còn lại: phiên trong `pending_work(snapshot)`, `stage == "asking"`, `opened_turn_id != turn_id`, `asks < MAX_ASKS`. `remind=True` (validator, câu mẫu): không thêm điều kiện nào — kể cả khi không agent nào chạy, khi agent của phiên chạy rời (`detached`) hoặc trả `not_applicable`. `remind=False` (plan đưa vào **context** cho model, spec §6 "Chỉ ở plan lúc guard kiểm"): giữ điều kiện của `_earlier_session` hiện nay: `ran` = agent của mọi `AgentStatusFact` trong lượt, `continued` = agent của các fact **không** `detached`; nhắc khi `ran` khác rỗng **và** agent của phiên không thuộc `continued`. Cả hai chế độ: không nhắc khi có act `proposal`, hoặc khi cổng `asks_already` (`planner.py:361-364`: `offer`, `done`, `failed` có `nearest`) đúng.
- Hỏi gộp: **một** `PlanAsk` từ (a) mọi phiên hỏi trong lượt, trừ phiên chỉ `confirm` (luật cũ: có `proposal` → vào `asked_sessions`, không hỏi) và phiên đã được `offer` dùng; (b) mọi phiên của `_reminder_sessions`. Phiên retry mở trong lượt sau `failed` → vào `asked_sessions`, không thêm trường (act `failed` đã mời giờ). Phiên `appointment` `waiting_service` không góp câu hỏi; nhưng `readiness` None **và** không còn phiên `service` → thêm trường `"service"` (agents `["appointment"]`) **theo luật câu nhắc**: tính vào `asks` của phiên `appointment`, dừng ở `MAX_ASKS`, không có ở plan `remind=False` trừ khi phiên vừa vào `waiting_service` trong lượt. Thứ tự trường: `service, day, week, part_of_day, time, which_appointment, confirm`. `asked_sessions` = mọi agent đóng góp `ask` / `offer`.
- Không `offer` khi có phiên `appointment` `waiting_service` (`planner.py:327-343`). Act `held`: phiên `appointment` `waiting_service` có `memory.held` và không có act `proposal` → `{"at": label(held), "waiting": "service"}`, `clocks=[held]`; `_BOOKING_ACTS` thêm `"held"`.
- `reply_guard.reply_inputs_for(db, holder, state, context, *, remind: bool = True)` → `build_plan(results, remind=remind)`; `ContextMiddleware.awrap_model_call` gọi với `remind=state.get("guard_rewrites", 0) >= 1` (lần viết lại không có tool nên được thấy câu nhắc — lời nhắc guard "End with the question of the Reply plan" mới khớp `<reply_plan>`); `ReplyGuardMiddleware` và `run.py:332` (`_fallback`) dùng mặc định.
- `results.py`: `_valid_clocks` thêm `memory.held`, `memory.previous_at`, `memory.asked` của mọi phiên trong snapshot; `_turn_service_ids` thêm `memory.service_ids` của các phiên đó.
- `templates.py`: `HELD_REPLY = "Dạ em giữ {at} cho {address} ạ."`; `_FIELD_CORE["service"] = "làm dịch vụ gì"`; nhiều trường → `"Dạ {address} muốn {cores nối ', '} ạ?"` gồm cả `service`; `which_appointment` / `confirm` chỉ hỏi riêng. `def ask_sentence(ask: PlanAsk, *, address: str) -> str` (công khai, Task 9 dùng). `def fallback_reply(plan: ReplyPlan, address: str) -> tuple[str, list[str]]` = `(compose(plan, address), plan.asked_sessions)` — hàm DUY NHẤT cho câu mẫu ở `reply_guard.py` và `run.py` (`_fallback`, `_continue_next`); câu mẫu không chứa "đã đặt" / "đã đổi" khi không có act `done`.

- [ ] **Step 1: Viết test**
  - `tests/salon/guard/test_planner.py` (thay các test `_earlier_session` `:206-269`): `test_reminder_when_another_agent_ran`; `test_reminder_when_no_agent_ran` (`remind=True`, không fact nào → `ask.agents == ["appointment"]`); `test_reminder_after_a_detached_or_not_applicable_call`; `test_context_plan_has_no_reminder_before_any_agent_ran` (`remind=False`, không fact → `ask is None`); `test_context_plan_keeps_the_old_reminder_rule` (`remind=False`, agent khác đã chạy → có ask); `test_no_reminder_at_max_asks` (`asks=3` → không ask, phiên vẫn trong `pending_work`); `test_no_reminder_with_a_proposal`; `test_no_reminder_while_a_proposal_waits` (phiên `service` chờ + `snapshot.pending`, quyết định `kept` → không ask); `test_no_reminder_next_to_an_offer_or_done`; `test_session_asked_this_turn_is_asked_not_reminded` (phiên `opened_turn_id == turn_id`, `asks=0` → trong ask); `test_ask_merges_every_asked_session` (service hỏi trong lượt + appointment nhắc → `fields == ["service", "day", "time"]`, `agents == ["service", "appointment"]`); `test_waiting_service_adds_no_offer_and_no_question`; `test_unready_waiting_service_without_service_session_asks_service`; `test_held_act_names_the_held_time`; `test_retry_session_after_failed_counts_as_asked`.
  - `tests/salon/guard/test_templates.py`: `test_ask_sentence_keeps_service_with_day_and_time` (`"Dạ chị Lan muốn làm dịch vụ gì, ngày nào, mấy giờ ạ?"`); `test_held_sentence`; `test_fallback_reply_never_says_booked_or_moved` (plan `ask` + `held` → không chứa `"đã đặt"` / `"đã dời"` / `"đã đổi"`, có `?`, trả agents đúng).
  - `tests/salon/guard/test_results.py`: `test_session_memory_times_and_services_are_valid`.
  - `tests/salon/orchestrator/test_middleware.py`: `test_template_keeps_every_asked_session` (thay `test_second_rejection_keeps_the_session_its_fallback_asks_about`: hai phiên → cả hai giữ); `test_context_block_plan_has_no_reminder_on_the_first_call` (phiên lượt trước, lần gọi model đầu: `<reply_plan>` trong `SystemMessage` không có `"ask"` cho phiên đó; dòng `Waiting sessions:` vẫn có `may re-ask`); `test_rewrite_call_sees_the_reminder` (sau một lần guard từ chối, `<reply_plan>` có `ask`).
- [ ] **Step 2:** Chạy → FAIL.
- [ ] **Step 3:** Cài đặt theo Interfaces; `ContextMiddleware.offered_tools` không đổi.
- [ ] **Step 4:** `tests/salon/turn/test_run.py::test_session_continues_on_the_next_turn` (`:378`): lượt 2 `shop_info_task` → `HOURS_REASK_TEXT` (có câu hỏi giờ) vẫn qua → giữ nguyên. Test nào có phiên lượt trước, không agent chạy, câu cuối không có `?` → nay bị `missing_question`: thêm câu hỏi vào câu giả nếu kịch bản là khách hỏi chen; nếu kịch bản là khách thôi → dùng `close_task` (Task 7). Chạy `.venv/bin/python -m pytest -q tests/salon/guard tests/salon/orchestrator tests/salon/turn/test_run.py tests/salon/test_prompts.py tests/salon/subagents/test_dispatch.py` → PASS; rồi toàn bộ suite.
- [ ] **Step 5:** Commit `feat(guard): re-ask unfinished work, one merged question, held act, shared template`.

### Task 9: Guard — nối câu hỏi mẫu, đếm `asks`, bộ đo câu

**Files:**
- Modify: `app/agents/salon/orchestrator/middleware/reply_guard.py:121-176` (nhánh nối, `asked_sessions`)
- Modify: `app/agents/salon/orchestrator/state.py` (`asked_sessions`), `app/agents/salon/orchestrator/middleware/turn_start.py:81-92`
- Modify: `app/repositories/waiting_session.py`, `app/services/waiting_session.py` (`bump_asks`)
- Modify: `app/agents/salon/turn/run.py:107-115, 291-304, 352-368, 655-658` (`_Answer.asked`, `_after_reply`)
- Modify: `tests/salon/guard/accuracy/cases.json`, `tests/salon/guard/test_accuracy.py` (khoá `session.asks`)
- Test: `tests/salon/guard/test_validator.py`, `tests/salon/guard/test_accuracy.py`, `tests/salon/orchestrator/test_middleware.py`, `tests/test_waiting_session_service.py`, `tests/salon/turn/test_run.py`

**Interfaces:**
- Consumes: Task 8 (`PlanAsk.agents`, `ReplyPlan.asked_sessions`, `ask_sentence`, `fallback_reply`).
- Produces: `SalonState.asked_sessions: NotRequired[list[str]]`; `TurnStartMiddleware` đặt `[]`.
- Produces (nhánh **nối**, spec §6 "Thiếu câu nhắc"): lần từ chối thứ hai (đã viết lại một lần) mà `verdict.codes == ["missing_question"]` **và** `plan.ask is not None` → câu gửi = `f"{with_taken(plan, address, verdict.text).rstrip()} {ask_sentence(plan.ask, address=address)}"` (câu **đã làm sạch** như nhánh đạt, không phải `reply.text` thô); đối xử như câu đã qua guard: xoá các lời nhắc guard như nhánh đạt, **không** gắn `salon_source="code"` (để `_final_answer` báo nguồn `llm`), trả `announced_turn_ids` như nhánh đạt, **không** `close_opened_in_turn`, `"asked_sessions": plan.asked_sessions`, log `guard_reask_appended` (codes, agents). Mọi ca khác của lần từ chối thứ hai → `text, keep = fallback_reply(plan, address)`, `"asked_sessions": keep`, `close_opened_in_turn(..., keep=keep)` như hiện nay. Câu đạt → `"asked_sessions": plan.asked_sessions`. Không `tool_choice`, không đổi `offered_tools`.
- Produces: `WaitingSessionService.bump_asks(user_id: str, agents: Sequence[str]) -> None` (`$inc asks` phiên `waiting` của các agent đó). **Không** đóng phiên vì lờ (không `close_ignored`).
- Produces: `_Answer.asked: list[str]`; `_final_answer` đọc `state["asked_sessions"]` (cùng lượt); `_fallback` / `_continue_next` lấy từ `fallback_reply`. `async def _after_reply(turn: _Turn, answer: _Answer) -> None` gọi ngay sau `_mark_announced` (`run.py:658`, trong `_shielded`): `bump_asks(answer.asked)`; lỗi chỉ log `after_reply_failed`.

- [ ] **Step 1: Viết test**
  - `tests/salon/guard/test_validator.py`: `test_reminder_ask_requires_a_question_mark` (plan có ask nhắc, câu không `?` → `["missing_question"]`; có `?` → qua).
  - `cases.json` + `test_accuracy.py`: khoá `session.asks` (mặc định 0) truyền vào `a_session`; thêm 1 ca `ok` (khách hỏi chen giờ mở cửa, phiên giờ lượt trước `asks: 1`, câu trả lời giờ mở cửa + hỏi lại giờ) và 1 ca `bad` (cùng lượt, câu không hỏi lại, `codes: ["missing_question"]`), ghi chú "Constructed 23/11". Tập có **32 ca `ok`**: giữ **0/32** chặn nhầm.
  - `tests/salon/orchestrator/test_middleware.py` (quan sát `model.bind_kwargs`): `test_second_miss_of_only_the_question_appends_the_template_question` (phiên giờ lượt trước; model hai lần trả "Dạ tiệm mở tới 8 giờ tối ạ." → câu gửi bắt đầu bằng đúng câu đó và kết thúc bằng `ask_sentence`; phiên còn mở; `asked_sessions == ["appointment"]`); `test_second_miss_with_other_codes_uses_the_full_template`; `test_missing_question_without_an_ask_uses_the_full_template` (plan `proposal` không ask); `test_no_call_ever_sets_tool_choice` (mọi `bind_kwargs` không có khoá `tool_choice`).
  - `tests/test_waiting_session_service.py`: `test_bump_asks`.
  - `tests/salon/turn/test_run.py`: `test_asked_sessions_count_after_complete` (lượt hỏi phiên → `asks == 1`); `test_reminders_stop_at_three_and_the_work_stays` (lượt 1 hỏi giờ; lượt 2, 3 khách hỏi chen, model không gọi agent, câu có hỏi lại → `asks == 2`, `3`; lượt 4 hỏi chen → plan không ask, câu không `?` vẫn qua, phiên vẫn `waiting`); `test_answer_after_the_reminders_still_books` (tiếp lượt 5: `appointment_task(continue_session=true)` giờ trống → đề xuất).
- [ ] **Step 2:** Chạy → FAIL.
- [ ] **Step 3:** Cài đặt theo Interfaces. Cập nhật docstring đầu `reply_guard.py` (nhánh nối).
- [ ] **Step 4:** Ca `ok` cũ của `cases.json` mới bị chặn **chỉ** vì `missing_question` do câu nhắc (phiên lượt trước, không agent chạy): đọc câu — nếu câu thật đã hỏi việc khác thì đó là chặn nhầm → **dừng và báo controller** (không tự đổi nhãn; đổi ca thành `bad` cần dòng `Ruling:`). Chạy `.venv/bin/python -m pytest -q tests/salon/guard tests/salon/orchestrator tests/salon/turn tests/test_waiting_session_service.py tests/salon/test_prompts.py` → PASS; rồi toàn bộ suite.
- [ ] **Step 5:** Commit `feat(guard): append the waiting question when it is the only miss; count asks`.

### Task 10: Prompt Orchestrator

**Files:**
- Modify: `app/agents/salon/orchestrator/prompt.py`
- Test: `tests/salon/test_prompts.py`

**Interfaces:**
- Consumes: tên tool / tham số / act từ Task 1–9 (`hold_slot`, `service_wanted`, `for_booking` ba giá trị, `close_task`, `held`, `not_applicable`, gọi rời, dòng `Waiting sessions:` với `may re-ask` / `do not ask again`).
- Produces: `ORCHESTRATOR_PROMPT` mới; chỉ thay các đoạn dưới, giữ nguyên phần còn lại (và các test đang khoá nó), giữ heading `"Waiting sessions:"`.

- [ ] **Step 1: Viết test** (`tests/salon/test_prompts.py`, kiểm theo `_flat` / `_section`):
  - `test_orchestrator_prompt_answers_from_context_first` — "Answer from the context block when it has the answer; otherwise call the agent the message needs."
  - `test_orchestrator_prompt_continues_work_when_the_message_answers_it` — "When the new message answers or changes an agent's unfinished work, call that agent with continue_session=true."
  - `test_orchestrator_prompt_side_question_keeps_the_waiting_work` — "When the customer asks about something else, answer it and, if that waiting session says may re-ask, end the same reply with its question; do not call that agent for it." và "continue_session=false on an agent with unfinished work is a side question: it neither reads nor changes that work."
  - `test_orchestrator_prompt_books_a_named_time_before_the_service_is_clear` — "call appointment_task even when the service is not clear yet" và có `service_wanted`.
  - `test_orchestrator_prompt_declares_for_booking` — "for_booking: replace when this is the service of the booking (a new booking, a change of service, or one chosen earlier); add when the customer wants it in addition to the booking's services; none when they only ask about price or details." và "To change only the service of a pending proposal, call decide_pending with change first." và "When one message names both a service and a time, call service_task and appointment_task in the same round."
  - `test_orchestrator_prompt_never_passes_services_to_appointment_task` — prompt không chứa `service_ids` trong đoạn nói về `appointment_task`.
  - `test_orchestrator_prompt_changes_a_pending_time_with_decide_first` — "decide_pending with change first".
  - `test_orchestrator_prompt_asks_all_missing_in_one_question`, `test_orchestrator_prompt_closes_dropped_work` (`close_task`), `test_orchestrator_prompt_calls_durations_estimates`, `test_orchestrator_prompt_never_claims_booked_without_proposal` ("Never say a time is booked or changed unless a `done` act or a `proposal` act says so; a `held` act is only held").
  - `test_orchestrator_prompt_appointment_tool_only_holds` — mục *Tools* (`:75-77`) không còn "it creates a proposal"; nói agent Đặt lịch giữ giờ / tìm giờ / liệt kê / đề xuất huỷ và code tạo đề xuất.
  - `test_orchestrator_prompt_never_forces_every_agent` — prompt **không** chứa "Every turn, call again every agent".
  - Bỏ `test_orchestrator_prompt_continues_a_booking_after_a_service_answer`; thêm `test_orchestrator_prompt_drops_the_old_service_rules` (không còn "do not ask for a booking until the service is clear" `:105-106`, luật P10 `:107-111`, `service_required` / `service_unclear` `:112-115`).
  - `test_orchestrator_prompt_lets_the_customer_drop_a_request` đổi câu kiểm thành "When the customer drops a request (for example \"never mind\" or \"let me think\"), call close_task for that agent and do not ask that question again."; **xoá** `test_orchestrator_prompt_lets_the_plan_ask_win_over_a_dropped_request` (sau `close_task` phiên đóng nên plan không còn `ask` đó) và câu tương ứng trong prompt.
  - `test_prompts_are_english_without_vietnamese_samples` vẫn đạt.
- [ ] **Step 2:** Chạy → FAIL.
- [ ] **Step 3:** Viết lại các đoạn: *Tools* (`:75-77` + `close_task`); *Services* bỏ `:105-115`, thêm luật `service_wanted`, `for_booking`, gọi hai agent cùng vòng khi tin có cả dịch vụ lẫn giờ; *Pending proposal* thêm đổi giờ → `decide_pending(change)` trước, `appointment_task(continue_session=true)` ở vòng sau; *Waiting sessions* = unfinished work, trả lời trước từ context, làm tiếp khi tin trả lời việc dở, câu chen + nhắc theo `may re-ask`, gọi rời, `close_task`; *Reply plan* thêm `held`; "Service durations are estimates". Không ví dụ tiếng Việt; không câu bảo model lặp nguyên văn — câu hỏi lấy từ dòng phiên chờ (bẫy 17).
- [ ] **Step 4:** `.venv/bin/python -m pytest -q tests/salon/test_prompts.py tests/salon/turn/test_run.py tests/salon/orchestrator/test_middleware.py` → PASS; rồi toàn bộ suite.
- [ ] **Step 5:** Commit `docs(prompts): orchestrator prompt for the agent loop`.

### Task 11: Kịch bản nhiều lượt bằng model giả, bộ eval, tài liệu

**Files:**
- Modify: `tests/salon/turn/test_run.py` (kịch bản mới; ngày từ `now_utc()` thật)
- Modify: `evals/data/booking.json`, `evals/data/flows.json`
- Modify: `CONTEXT.md`, `docs/architech-agent.md`, `docs/superpowers/specs/2026-11-21-booking-request-and-machine-price-design.md` (dòng đầu), `docs/superpowers/specs/2026-11-23-booking-state-design.md` (dòng đầu)
- Test: `tests/salon/turn/test_run.py`, `tests/evals/test_scenarios.py`

**Interfaces:**
- Consumes: toàn bộ Task 1–10. Model Orchestrator giả `orchestrator(monkeypatch, replies)` (`AzureLike`); agent con qua **`subagents_by_agent`** (Task 3b) khi có hai agent cùng vòng; câu trả lời model giả phải qua guard thật (nói đúng giờ / giá / dịch vụ của plan; có câu hỏi khi plan có `ask`).

- [ ] **Step 1: Viết test** (`tests/salon/turn/test_run.py`, danh mục `seed_mock_catalogue`, thứ Tư tuần sau tính từ `now_utc()`):
  - `test_example_table_four_turns` — bảng Ví dụ đầu của spec: lượt 1 `service_task(for_booking="replace")` + `appointment_task(service_wanted=true)` cùng vòng (`tool_calls(...)`) → không đề xuất, phiên `service` (for_booking) + `appointment` `waiting_service` giữ 14:00, câu có giá hai loại + "giữ" + một `?`; lượt 2 "cắt tóc nữ" → `service_task(continue_session=true)` → đề xuất 14:00 có `toc-cat-nu`, `duration_minutes == settings.booking_slot_minutes`, phiên `service` đóng; lượt 3 "à đổi sang 3 giờ đi" → vòng 1 `decide_pending(change)`, vòng 2 `appointment_task(continue_session=true)` → `hold_slot` 15:00 → đề xuất 15:00 cùng dịch vụ; lượt 4 nút Đồng ý → lịch 15:00–16:00.
  - `test_side_question_table_five_turns` — bảng "Khách hỏi chen" của spec (dịch vụ một loại của danh mục giả thay "sơn gel", giờ lượt 5 là giờ trống cuối ngày của tiệm seed): lượt 1 hai agent cùng vòng, Dịch vụ `ok` chốt, Đặt lịch `need_info` (giờ), `asks == 1` sau lượt; lượt 2 `shop_info_task` + câu có hỏi lại → `asks == 2`; lượt 3 không tool, câu có hỏi lại → `asks == 3`; lượt 4 `service_task(continue_session=false)` (gọi rời) → câu không `?` qua, phiên `appointment` vẫn `waiting`; lượt 1 Dịch vụ gọi với `for_booking="replace"` (bộ ghép gắn id vào bản nháp); lượt 4 `service_task(for_booking="none")`; lượt 5 `appointment_task(continue_session=true)` → đề xuất có đúng id lượt 1.
  - `test_forgotten_service_answer_is_reminded_then_proposed` — lượt 2 khách "cắt tóc nữ", model trả lời không gọi tool → validator đòi câu hỏi, câu gửi có hỏi lại "nữ hay nam"; không lần gọi nào có `tool_choice`; lượt 3 khách nói lại → `service_task(continue_session=true)` → đề xuất.
  - `test_side_question_with_a_time_is_not_applicable` — đang chờ giờ, khách hỏi giờ đóng cửa; Orchestrator gọi `appointment_task(continue_session=true)`, agent con `not_applicable` → phiên y nguyên, không `held`, không đề xuất, câu có hỏi lại giờ.
  - `test_parallel_service_and_hold_propose_in_the_first_round` — lượt 1 một vòng `service_task(for_booking="replace")` (chốt) + `appointment_task` (giữ giờ) → đề xuất ngay trong lượt, **không** có lần gọi `appointment_task` thứ hai.
  - `test_service_first_then_time_uses_the_code_draft` — lượt 1 chỉ `service_task(for_booking="replace")` chốt → bản nháp `appointment` do code mở, câu hỏi ngày giờ; lượt 2 khách nói giờ → `appointment_task(continue_session=true)` → đề xuất có dịch vụ lượt 1.
  - `test_price_aside_while_booking_keeps_the_old_service` — đang chờ "nữ hay nam", khách hỏi giá nhuộm → `service_task(continue_session=false, for_booking="none")` (gọi rời) → câu báo giá nhuộm + hỏi lại; lượt sau chốt dịch vụ cũ → đề xuất không có `toc-nhuom`.
  - `test_opening_hours_only_never_asks_about_booking` — không phiên, plan không `ask`.
  - `test_never_mind_closes_two_pending_works_once` — hai việc dở, "thôi khỏi em" → đúng một `close_task(["service", "appointment"], "customer_declined")`, không phiên, không câu hỏi.
  - `test_two_quick_messages_during_a_change_keep_the_work` — lượt "đổi sang 3 giờ" bị lượt mới huỷ ngay sau `decide_pending` → phiên `appointment` (code) vẫn mở; lượt mới khách nói giờ → `appointment_task(continue_session=true)` → đề xuất.
  - `test_chatting_for_forty_minutes_keeps_the_work` — bốn lượt hỏi chen cách nhau 10 phút (monkeypatch `now_utc` theo mẫu `test_session_expires_after_ten_minutes`) → phiên còn; lượt cuối trả lời giờ → đề xuất. `test_thirty_one_minutes_of_silence_ends_the_work` — lượt kế sau 31 phút → không còn phiên, plan không ask.
  - `test_limit_hit_still_assembles` — chạm `salon_model_calls_per_turn` sau khi giờ giữ sẵn sàng → `_fallback` có câu đề xuất.
- [ ] **Step 2:** Chạy → FAIL những ca chưa khớp; sửa **kịch bản** (không sửa code sản phẩm ở task này — lỗi code thật thì dừng, báo controller).
- [ ] **Step 3:** Eval data (không chạy eval): `long-service-overlaps-taken` đổi kỳ vọng sang có đề xuất 13:00; thêm kịch bản dùng đúng khoá schema `evals/scenarios.py` cho: hỏi xen giá khi đặt dở, hỏi chen chuyện tiệm khi đặt dở (ngày nghỉ: "Chủ nhật tiệm có nghỉ không?"), hỏi chen có giờ ("tiệm mở tới 8h tối không?") khi đang chờ giờ, hỏi chen 3 lần rồi trả lời giờ, chỉ hỏi giờ mở cửa, hỏi chỗ trống không đặt, "thôi khỏi em", đổi giờ khi model có thể gắn sai nhãn. Kịch bản P10 (`p10-service-then-booking`, `missing-time-asks`, `change-time-while-pending`) chấm **chặt**: lượt khách trả lời phải có lần gọi agent của việc dở ngay lượt đó (khách phải nói lại = trượt). "Trả lời sau 15 phút" không viết được (schema không có khoá chờ) — đã bù bằng test model giả ở Step 1. `.venv/bin/python -m pytest -q tests/evals` → PASS.
- [ ] **Step 4:** Tài liệu: `CONTEXT.md` — quyết định 1 (**bỏ** ngoại lệ ép đã ghi 23/11; không `tool_choice`), 12 (khung cố định), 14 (luật code: chưa sẵn sàng → `waiting_service`), 18, 19 + bảng Chốt cứng "Phiên chờ" (30 phút từ tin cuối của khách), "Ghi lịch" ("agent giữ giờ / đề xuất huỷ; code tạo đề xuất đặt / dời; chỉ `approve` ghi"; hạn đề xuất 30 phút), 22 (nhắc lại thay ép, gọi rời), 26 (nhắc tối đa 2 lần, không đóng vì lờ); dòng "Lịch dài theo dịch vụ" → khung cố định + "dự kiến khoảng X"; bộ đo câu 0/32; mục Trạng thái. `docs/architech-agent.md`: luật 5, mọi chỗ "10 phút" (`:59, 112-115, 120`), sơ đồ (`hold_slot`, bộ ghép, `close_task`, câu nhắc). Hai spec cũ: dòng đầu "Thay bởi `2026-11-23-agent-loop-design.md`".
- [ ] **Step 5:** `.venv/bin/python -m pytest -q tests/salon/turn/test_run.py` → PASS; toàn bộ suite. Commit `test(turn): multi-turn agent-loop scenarios; docs for the agent loop`.

### Task 12: Giữ tool call / kết quả agent của lượt trước (sau cờ, tắt mặc định)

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

### Task 13: Eval Langfuse thật (controller, không giao subagent)

Gọi Azure — **controller hỏi chủ dự án trước** (quyết định 7). Mốc nền trên code trước đợt (`fbb14e1` / nhánh eval) rồi trên HEAD: mỗi kịch bản 4 lần, ghi pass^1, pass^4, token / lượt, p95. Đạt khi `p10-service-then-booking`, `missing-time-asks`, `change-time-while-pending` đạt cả 4 lần theo **chấm chặt** (khách phải nói lại = trượt; trượt → làm phương án B của spec, không hạ chuẩn), đếm riêng số lượt khách trả lời mà Orchestrator không gọi agent, không kịch bản đang đạt nào trượt, các kịch bản mới của Task 11 đạt. Bật cờ Task 12 đo riêng một lượt eval. Đọc transcript theo anti-goals của spec (bẫy 20); câu mới vào `tests/salon/guard/accuracy/cases.json`.
