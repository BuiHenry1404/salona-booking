# Native booking HITL — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Khách có thể đặt, dời, hủy lịch, hỏi chen và quay lại xác nhận trong cùng thread. Mỗi lần xác nhận chỉ tạo một quyết định nghiệp vụ.

**Architecture:** Outer `SalonGraph` giữ checkpoint và native interrupt. Orchestrator gọi ba specialist stateless rồi phát `TurnOutcomeDict`. Controller commit intent, validator đọc lại DB, ProposalService tạo đề xuất, còn `apply_decision` duyệt trong transaction hiện có.

**Tech Stack:** Python, LangChain 1.4.6, LangGraph 1.2.16, langgraph-checkpoint-mongodb 0.5.1, Mongo replica set, Motor/PyMongo, pytest, Socket.IO, React và Vitest.

**Spec:** [Booking state design](../specs/2026-11-24-booking-state-design.md). [Review PASS ngày 26/11](../2026-11-26-booking-state-design-review.md). Dùng plan này cho bản 890 dòng. Plan ngày 24/11 mô tả đường reducer/fold/assembler cũ.

## Global Constraints

- Chỉ outer graph sở hữu `MongoDBSaver`. Orchestrator là compiled subgraph với `checkpointer=None`. Ba specialist dùng `checkpointer=False`, mỗi invocation nhận một HumanMessage.
- `messages` dùng message types của LangChain. Dữ liệu booking, artifact và payload lưu trong checkpoint là JSON thuần. Chỉ tool evidence thành công của lượt hiện tại và DB có quyền cung cấp hard facts.
- Mỗi thread có tối đa một intent hiện tại và queue tuần tự. Semantic TTL của intent là đúng 30 phút từ customer activity, độc lập với business expiry của Proposal và TTL hạ tầng checkpoint.
- Giữ `settings.booking_slot_minutes` (60 phút), unique index `uniq_active_slot_keys` cho Appointment `status="booked"`, Write Fence và transaction chung quyết định/ledger. Slot occupancy vẫn dùng chung giữa các thread.
- Không thêm distributed lock toàn lượt. Không ép model hỏi phần booking còn thiếu trong câu trả lời inquiry. Inquiry và thao tác đổi dữ kiện cần đi được qua cùng một lượt.
- Các task là các commit trên một nhánh tích hợp. Sau các release gate, rollout migration/index → backend phát đồng thời `complete.interrupt` và `complete.proposal` → frontend mới. Giữ legacy adapter trong cửa sổ tương thích của Task 11. Dùng `tests/conftest.py` với Mongo replica set `chatbot_test_db`; chạy lệnh từ repo root, dùng `.venv/bin/python -m pytest`.

## Review Focus

1. Hai mutation cùng dùng dịch vụ sơn gel nhưng chỉ có một hold thành công. Cả outcome phải bị bác nếu cùng dùng lại hold đó (task 2).
2. Target khách vừa chọn trong danh sách hủy đã đổi giờ hoặc thuộc khách khác. Phải re-read trước khi phát ref và trước khi tạo Proposal (task 3–4).
3. Worker chết sau khi tạo Proposal kế tiếp nhưng trước checkpoint. Recovery phải nhận lại đúng queue item và Proposal đã có (task 6).
4. Retry đến sau khi interrupt cũ đã được consume. Cùng payload nhận lại đúng kết quả, kể cả interrupt kế tiếp. Payload khác báo conflict (task 9).
5. Tin nhắn đến khi transaction của nút chưa xong, hoặc sau khi Proposal hết hạn. Quyết định đang ghi phải hoàn tất và tin hợp lệ được xử lý đúng một lần (task 8–9).

## Bản đồ file và thứ tự tích hợp

| Thành phần | File sở hữu | Task |
|---|---|---|
| Schema, state, controller | `orchestrator/state.py`, mới `booking/contracts.py`, `booking/controller.py` | 1–2 |
| Evidence và specialist | `subagents/dispatch.py`, ba package dưới `subagents/`, `orchestrator/tools.py` | 3 |
| Recheck, lưu và chuyển trạng thái Proposal | mới `app/services/proposal_validator.py`, `app/services/proposal.py`, model/repository cùng tên, `app/infrastructure/database.py` | 4–6 |
| Commit, guard, graph | `orchestrator/middleware/`, `guard/`, `orchestrator/agent.py`, mới `orchestrator/graph.py` | 7–8 |
| Resume, ledger, giao diện | `turn/run.py`, `turn/ledger.py`, `app/services/socketio_service.py`, hook và nút của frontend | 9–10 |
| Cutover và release | script migration mới, `RUNBOOK.md`, scripted flows và live smoke | 11–12 |

Các đường dẫn `booking/`, `orchestrator/`, `subagents/`, `guard/`, `shared/`, `turn/` bên dưới tính từ `app/agents/salon/`. File test tính từ repo root. Mỗi lệnh pytest bên dưới chạy hai lần trong task, lần đầu sau khi thêm test để thấy đúng lỗi và lần sau sau khi triển khai để xác nhận PASS.

### Task 1 — Schema checkpoint và structured output (§5)

**Files:** Tạo `booking/__init__.py`, `booking/contracts.py`, `tests/salon/booking/test_contracts.py`. Sửa `orchestrator/state.py`.

**Interfaces:** Xuất `EvidenceRef`, `QueuedBookingRequest`, `BookingMutationDict`, `BookingDecisionDict`, `TurnOutcomeDict`, `ProposalInterruptResume` đúng fields, enums và ref pattern §5.2–5.4. Thêm keys §5.1 vào `SalonState`.

- [ ] Viết `test_outcome_roundtrips`, `test_resume_schema`. Qua ToolStrategy và `make_serde()`, assert `type(decoded) is dict`, reject ref sai prefix/suffix, enum lạ. Resume thiếu `client_message_id`, message trắng hoặc đưa thêm ID/price/ISO bị từ chối trước effect. Kiểm schema hiển thị được trong `Interrupt.response_schema`.
- [ ] Chạy `.venv/bin/python -m pytest -q tests/salon/booking/test_contracts.py`, kỳ vọng đỏ vì thiếu contract.
- [ ] Dùng TypedDict/Annotated như spike và validate ràng buộc liên-field tại boundary. Giữ `progress_turn_id`, `opened_turn_id`, `last_customer_at`; đọc được checkpoint cũ thiếu các key mới.
- [ ] Định nghĩa `ProposalInterruptResume = Annotated[_ResumeTD, AfterValidator(validate_resume)]`. `_ResumeTD` dùng `typing_extensions.TypedDict` và `__pydantic_config__ = ConfigDict(extra="forbid")`. Khai báo `client_message_id` bắt buộc, `message` là `NotRequired` với `StringConstraints(strip_whitespace=True, min_length=1)`. Validator yêu cầu `message` khi `action="message"` và trả dict đã validate. Truyền kiểu Python này trực tiếp vào `interrupt(..., response_schema=ProposalInterruptResume)`. Trong `test_resume_schema`, đọc schema từ interrupt thật (`additionalProperties` bằng `False`), resume với key thừa, thiếu message, chuỗi toàn khoảng trắng, rồi resume hợp lệ cùng ID. Assert các lần lỗi chưa append history hay áp decision, lần hợp lệ chỉ append một lần. [LangGraph interrupt](https://reference.langchain.com/python/langgraph/types/interrupt) · [Pydantic configuration](https://docs.pydantic.dev/latest/concepts/config/)
- [ ] Chạy lại test trên và `tests/test_checkpoint.py`, kỳ vọng xanh.
- [ ] Commit `feat: define booking outcome and resume contracts`.

### Task 2 — Commit intent và queue (§5.2–5.3, §7.1, §11.1)

**Files:** Tạo `booking/controller.py`, `tests/salon/booking/test_controller.py`.

**Interfaces:** `BookingIntentController.commit(intent: dict | None, outcome: TurnOutcomeDict, evidence: dict, *, user_id: str, thread_id: str, turn_id: str, asked_at: datetime, pending_id: str | None) -> dict` trả state patch chứa intent và commit result. `missing(intent: dict) -> list[str]` derive asks. `start_turn(intent: dict | None, asked_at: datetime) -> dict | None` áp TTL.

- [ ] Viết `test_mutation_matrix` cho mọi transition §7.1, kể cả book mơ hồ, move keep/add/set/clear, cancel thiếu target. `test_reused_hold_rejects_batch` assert `patch["booking_intent"] == before`, status rejected. Đổi sang hai hold khác nhau cùng một svc thì có hai request độc lập. Test `asked_at == expires_at` clear, inquiry trước hạn gia hạn 30 phút.
- [ ] Chạy `.venv/bin/python -m pytest -q tests/salon/booking/test_controller.py`, thấy fail tại hành vi mới.
- [ ] Resolve refs theo current turn, domain và success, áp mọi mutation trên working copy. ID derive từ user/thread/origin turn/ordinal. Chỉ mutation đầu có thể continue/replace. Những mutation sau mở từ trắng, enqueue snapshot có ID ổn định. Ngày đổi clear held. Move keep lưu [] và giữ duration cũ ở validator. Move add dùng target baseline nếu chưa có lựa chọn mới. Pending chặn apply mới với `must_decide_pending`.
- [ ] Chạy lại test matrix kể cả fake/missing/error/prior-turn refs và clear_reason, kỳ vọng xanh.
- [ ] Commit `feat: commit booking mutations atomically`.

### Task 3 — Specialist phát evidence (§6)

**Files:** Sửa `orchestrator/tools.py`, `subagents/dispatch.py`, các `agent.py`, `prompt.py`, `tools.py` trong `subagents/{service,appointment,shop_info}/`, `shared/tool_names.py`, `turn/events.py` và `orchestrator/middleware/tool_rules.py`. Tests ở `tests/salon/orchestrator/test_tool_rules.py`, `tests/salon/subagents/` và `tests/test_write_fence.py`.

**Interfaces:** Public tools `service_task(request: str)`, `appointment_task(request: str)`, `shop_info_task(request: str)` trả summary và plain-dict artifact trên ToolMessage. Map `ref -> {turn_id, domain, source_tool, item}` lấy từ raw successful result. Tạo refs phân biệt từng item trong từng invocation, kể cả hai tool song song.

- [ ] Thêm `test_parallel_results_are_independent`, `test_only_successful_hold_has_ref`, `test_cancel_candidates`. Assert check-only/“check or hold” không có hold ref, explicit hold thành công có đúng một ref. Kiểm 0/1/nhiều lịch booked tương lai của đúng user, query lại khi khách chọn. Target stale/foreign không có ref. Inquiry danh sách chỉ trả facts.
- [ ] Chạy `.venv/bin/python -m pytest -q tests/salon/subagents tests/test_write_fence.py`, thấy đỏ ở tool schema/side effects cũ.
- [ ] Dựng specialist riêng mỗi lần, đưa trusted domain context vừa đủ. Appointment dùng parse/list/find/validate slot và resolve target, service trả catalog, shop trả giờ mở cửa. Loại session rendering/writes, legacy propose/remember tools và public mode/IDs. Test AST loại quyền tạo Proposal trong specialist và chặn parent-state writes/interrupt. Giữ nguyên nhánh approve đang được fence kiểm tra.
- [ ] Trong cùng commit đổi schema, sửa `ToolRulesMiddleware` để validate `request`, bỏ `no_session`, `unknown_service` và các check đọc `continue_session`, `service_ids`, `asks_price`. Test cả ba tool với request hợp lệ và public args cũ.
- [ ] Chạy lại nhóm test trên cùng `tests/salon/orchestrator/test_tool_rules.py`. Kiểm summary bịa ID hoặc lỗi lookup không tạo evidence, mỗi agent nhận đúng một HumanMessage.
- [ ] Commit `feat: emit verified evidence from stateless salon specialists`.

### Task 4 — Validator chỉ đọc (§7.1, §8)

**Files:** Tạo `app/services/proposal_validator.py`, `tests/test_proposal_validator.py`. Dùng các service Appointment và ServiceCatalog hiện có.

**Interfaces:** `ProposalValidator(db).validate(user: User, intent: dict, *, asked_at: datetime) -> dict`. Kết quả valid chứa dữ kiện đã đọc lại để tạo Proposal. Invalid chứa field hỏng và tối đa ba `nearest` khi lỗi slot.

- [ ] Viết `test_move_keeps_duration`, `test_invalid_fields_union`, `test_cancel_rechecks_target`. Assert move giữ dịch vụ truyền `service_ids=None` và lấy duration từ target, add/set dùng cả tập đã resolve. Recheck target id, owner, status và previous_at. Với cancel, áp kiểm tra target trước khi hủy, không yêu cầu hold/slot trống.
- [ ] Chạy `.venv/bin/python -m pytest -q tests/test_proposal_validator.py`, kỳ vọng đỏ vì chưa có validator.
- [ ] Dùng API đọc DB để kiểm service active/đúng salon, giờ quá khứ, mở cửa, xung đột và slot_keys theo quy tắc hiện hành (move loại chính target khi kiểm conflict). Controller áp union invalidations §7.1 và derive asks. Dừng trước validator nếu cancel đang chờ which_appointment.
- [ ] Chạy lại với DB trước/sau bằng nhau trên cả valid/invalid và các ca conflict giữa hold và validate. Kỳ vọng PASS.
- [ ] Commit `feat: validate booking proposals against current database facts`.

### Task 5 — Proposal theo thread, tạo idempotent (§8, §11.3)

**Files:** Sửa `app/models/proposal.py`, `app/repositories/proposal.py`, `app/services/proposal.py`, `app/infrastructure/database.py`, `shared/context.py`, `orchestrator/decide.py`, `orchestrator/tools.py`, `turn/run.py`, `tests/test_proposal_service.py`, `tests/salon/orchestrator/test_decide.py`.

**Interfaces:** `ProposalService.create_from_intent(user: User, *, thread_id: str, intent: dict, validated: dict) -> Proposal` (async). Service/repository nhận `thread_id: str` bắt buộc trên mọi thao tác Proposal scoped. `apply_decision(..., thread_id: str)` truyền scope vào mọi nhánh.

- [ ] Viết `test_same_assembly_key_race` chạy hai writer cùng key, assert cùng id và đúng một document. `test_thread_scoped_transitions` kiểm get/latest/create/approve/reject/supersede, mark_unclear/mark_failed và lookup lịch sử trên hai thread cùng user. Hai thread được có hai Proposal pending; duyệt cùng slot chỉ một Appointment thắng.
- [ ] Chạy `.venv/bin/python -m pytest -q tests/test_proposal_service.py tests/salon/orchestrator/test_decide.py tests/test_write_fence.py`, xác nhận thấy fail do scope/duplicate.
- [ ] Lưu thread_id/intent_id/assembly_key. Canonical hóa kind, held, service IDs, target và previous_at theo §8, tạo partial unique index cho assembly_key kiểu string. Scope lookup/index theo user/thread/status/expiry. Bảo đảm một pending/thread kể cả hai insert khác key tranh nhau bằng unique index `(user_id, thread_id)` với `partialFilterExpression={"status":"pending","thread_id":{"$type":"string"}}`. Test hai document legacy thiếu thread_id cùng tồn tại. Duplicate key chỉ recover document đúng key; khác intent trả conflict.
- [ ] Audit `git grep --untracked -nE 'ProposalService\(|ProposalRepository\(' app tests scripts evals`. Chuyển cả `load_snapshot`, `_proposal_payload`, `claim`, `transition`, `increment_unclear`, `mark_unclear`, `mark_failed` và error recovery sang trusted scope. Giữ session trong transaction và thứ tự gửi notice sau commit. Đọc legacy document cho migration ở task 11.
- [ ] Chạy lại lệnh test trên và `tests/test_appointment_service.py`. Kỳ vọng PASS, index slot không thay đổi.
- [ ] Commit `feat: scope proposals to threads and make creation idempotent`.

### Task 6 — Sau commit, sau decision và crash recovery (§8–10)

**Files:** Mở rộng `booking/controller.py`; tạo `booking/lifecycle.py`, `tests/salon/booking/test_lifecycle.py`. Sửa `orchestrator/decide.py`, `orchestrator/tools.py`.

**Interfaces:** Trong lifecycle, async `prepare_proposal(intent: dict, *, user: User, thread_id: str, db, holder, asked_at: datetime) -> dict` điều phối validator/writer và trả patch. `reconcile(state: SalonState, *, db, user: User, thread_id: str, holder, asked_at: datetime) -> dict` đối chiếu Mongo với checkpoint. Controller `after_decision(intent: dict | None, proposal: Proposal, outcome: PendingOutcome, *, change: str | None) -> dict` tạo patch theo outcome.

- [ ] Viết `test_recover_after_insert`, `test_recover_after_decision`, `test_next_already_inserted`. Cắt lần lượt sau insert, transaction quyết định, insert item kế và trước checkpoint. Replay hai lần phải cho cùng intent_id, Proposal id, queue và đúng một Appointment/decision.
- [ ] Chạy `.venv/bin/python -m pytest -q tests/salon/booking/test_lifecycle.py tests/salon/orchestrator/test_decide.py`, thấy fail ở recovery.
- [ ] Khi complete, validate rồi create/get. Chỉ consume khi có document bền. Queue rỗng thì clear; còn queue thì park và ghi blocked_by_proposal_id. Approved/rejected mới promote đúng một item rồi validate/create nếu đủ fields. Expired xóa queue bị block. Khi recover so cả active/blocked id và đầu queue; unrelated pending trả invariant conflict. Mark holder stale sau write/recover.
- [ ] Áp chung cho typed và button. Approve failed do slot conflict phục hồi collecting, giữ service/target/day/previous_at/queue, clear held và blocker, asks time, trả tối đa ba slot DB, END. Change time giữ dịch vụ, service giữ giờ rồi recheck duration và miễn same_time_as_pending, both lấy giờ/dịch vụ mới. Seed từ Proposal cả khi intent trước đó đã clear. Outcome chỉ approve khi DB transaction thành công.
- [ ] Chạy lại tests, thêm `test_change_service_same_time`, `test_failed_approve_preserves_queue` và ca queue kế chưa đủ dữ kiện. PASS cả khi replay.
- [ ] Commit `feat: reconcile pending proposals and resume booking queues`.

### Task 7 — Orchestrator commit và factual guard (§7, §10, §12)

**Files:** Sửa `orchestrator/agent.py`, `orchestrator/prompt.py`, `orchestrator/middleware/{__init__,context,tool_rules,turn_start,reply_guard}.py`, `shared/context.py`, `guard/{validator,templates,results}.py`. Tạo `orchestrator/middleware/tool_limit.py`, `orchestrator/middleware/turn_commit.py`, `tests/salon/orchestrator/test_turn_commit.py`. Mở rộng `tests/salon/guard/test_validator.py`.

**Interfaces:** `build_orchestrator(db, user, holder) -> CompiledStateGraph` compile với `checkpointer=None`, `ToolStrategy(TurnOutcomeDict)`. `TurnCommitMiddleware.aafter_model` dùng task 2 và 6. Guard đọc `booking_commit_result`, `booking_control_result`, active intent, live DB events và successful current-turn artifacts.

- [ ] Test `test_mixed_calls_defer_valid_and_invalid_outcomes`, `test_rejected_outcome_can_commit_after_rewrite`, `test_noop_keep_keeps_decision_result`. Assert domain tool chạy trước, chỉ một commit thành công, không orphan ToolMessage. Script hai phía của guard với “Em đã giữ chỗ” và “Chị cho em giờ cụ thể để em đặt lịch nhé”.
- [ ] Chạy `.venv/bin/python -m pytest -q tests/salon/orchestrator/test_turn_commit.py tests/salon/guard`, xác nhận đỏ tại contract mới. Giữ nguyên bộ golden cho unknown_time/price, wrong_service, machine_time, foreign_script.
- [ ] Trong `TurnCommitMiddleware.awrap_model_call`, sau `await handler(request)`, xử lý ModelResponse trước khi trả về model node. Với mixed domain/control + TurnOutcomeDict, lọc response-format khỏi cả `AIMessage.tool_calls` và `invalid_tool_calls`, gỡ synthetic ToolMessages theo tool_call_id tương ứng, trả response có `structured_response=None`. Giữ nguyên domain/control calls và IDs. Test compiled agent thực sự gọi tool, đọc kết quả ở vòng model kế và chỉ commit outcome mới.
- [ ] Trong stack Orchestrator, thay limiter tổng bằng subclass của `ToolCallLimitMiddleware`, giữ `run_limit=settings.salon_tool_calls_per_turn` và `exit_behavior="error"`. Với bản pin 1.4.6, override riêng `_matches_tool_filter(self, tool_call)` để bỏ tên response-format `TurnOutcomeDict` và chuyển các call khác cho `super()`. Đây là hook nội bộ của bản pin. Cả ba specialist và `decide_pending` dùng chung một ngân sách, kể cả batch song song. Validation retry vẫn tiêu một lượt gọi model theo budget hiện có. [LangChain tool call limit](https://docs.langchain.com/oss/python/langchain/middleware/built-in#tool-call-limit) · [ToolStrategy error handling](https://docs.langchain.com/oss/python/langchain/structured-output#error-handling)
- [ ] Test compiled agent với `run_limit=1`: một domain call thành công → một TurnOutcomeDict sai schema → outcome hợp lệ. Assert tool chạy một lần, booking commit một lần và retry hoàn tất. Ở ca đối chứng, gọi domain/control tool thật thứ hai phải ném `ToolCallLimitExceededError` trước khi tool đó chạy.
- [ ] TurnCommit và ReplyGuard đọc `state.get("structured_response")` để nhận final outcome dù message cuối là ToolMessage. Khi còn domain/control calls, để chúng chạy. Nếu response-format call có ToolMessage phản hồi cùng ID nhưng structured_response trống, cả hai hook trả `None` cho ToolStrategy retry theo quota. LangChain 1.4.6 có thể giữ status mặc định trên ToolMessage validation. Với plain text 0 tool calls và structured_response trống, chủ động jump về model yêu cầu outcome, hết quota trả fallback grounded. Test từng đường đi và assert không commit trước final outcome.
- [ ] Đặt `@hook_config(can_jump_to=["model", "end"])` trên cả `TurnCommitMiddleware.aafter_model` và `ReplyGuardMiddleware.aafter_model`. Nhánh yêu cầu model viết lại trả patch gồm `{"jump_to": "model", "structured_response": None}` cùng hint. Nhánh hết quota ghi visible fallback đã ground rồi chuyển tới end của **subgraph** để outer graph vẫn kiểm pending. Test plain text và guard rewrite sau một structured outcome cũ: không reuse outcome cũ, không commit hai lần. [LangChain custom middleware](https://docs.langchain.com/oss/python/langchain/middleware/custom)
- [ ] Sau guard, strip toàn bộ cặp AIMessage/ToolMessage response-format trong segment lượt, kể cả validation retry, rồi xuất đúng một visible `AIMessage(content=final_text)`. Dựng context trung lập từ history, intent và pending projection. Giữ history domain/control tool, middleware budget và timeout. Trong ContextMiddleware gỡ `hidden.add(APPOINTMENT)` khi pending và trong ToolRulesMiddleware gỡ veto cấp tool cho appointment inquiry. Test “chị có lịch nào?” trả facts khi Proposal vẫn pending, còn mutation mới bị controller Task 2 bác. Giữ policy rewrite bên dưới.
- [ ] Đăng ký ReplyGuard trước TurnCommit trong stack để after_model commit trước guard. Commit marker chỉ nhận turn_id sau committed/cleared/noop_keep. Rejected luôn có một rewrite khi guard_rewrites bằng 0. Rewrite sau commit chỉ sửa reply. Rewrite mặc định zero domain/control tool, riêng must_decide_pending mở đúng decide_pending, sau đó cho phép final structured response. Không ghi đè kết quả quyết định khi booking=keep.
- [ ] Bỏ enforcement ReplyPlan, giữ toàn bộ factual validators §12.2. Ground inquiry bằng cả artifact không được mutation tham chiếu. Kiểm claim theo từng mệnh đề, đúng event và kind; ngoại lệ gồm phủ định, điều kiện, mục đích “để/để em”, tương lai và câu hỏi. Classify content_filter non-transient; trả fallback từ committed facts, giữ pending, telemetry chỉ ghi category/model. Test guard không retry model qua content_filter và không commit draft output.
- [ ] Ngừng ghi `announced_turn_ids` từ `ReplyPlan.announce_turn_ids()`. Ground decision từ control result và ledger của lượt. Task 9 chịu trách nhiệm replay câu trả lời đã lưu, Task 11 dọn lookup unannounced toàn user.
- [ ] Chạy lại nhóm đỏ cùng `tests/salon/orchestrator/test_middleware.py`, `tests/salon/orchestrator/test_tool_rules.py` và `tests/salon/test_prompts.py`. PASS cả case inquiry + pending và rewrite dùng refs cùng lượt.
- [ ] Commit `feat: commit structured outcomes before factual reply validation`.

### Task 8 — Outer SalonGraph và native interrupt (§4, §9.1–9.4)

**Files:** Tạo `orchestrator/graph.py`, `tests/salon/orchestrator/test_graph.py`. Sửa `orchestrator/agent.py`, `orchestrator/state.py`, `orchestrator/middleware/turn_start.py`, `turn/run.py`, `turn/events.py`. Dùng saver và serde từ `app/agents/checkpoint.py`.

**Interfaces:** `build_salon_graph(db, user, holder) -> CompiledStateGraph`; gắn compiled Orchestrator trực tiếp làm node. `prepare_approval` trả patch chứa projection JSON. `approval_gate` gọi `interrupt(payload, response_schema=ProposalInterruptResume)` trước effect đầu tiên và chuyển resume tới `turn_entry`.

- [ ] Viết `test_resume_after_restart` bằng graph dựng lại cùng saver/thread. Ít nhất một integration test dùng MongoDBSaver + make_serde trên DB test. `test_expired_button_vs_message` assert stale+END cho nút, còn text append đúng một HumanMessage và tới Orchestrator. Assert nút trực tiếp có số model calls bằng 0.
- [ ] Chạy `.venv/bin/python -m pytest -q tests/salon/orchestrator/test_graph.py`, thấy fail do thiếu outer graph.
- [ ] Dùng một turn_entry cho START và resume. Truyền đúng trusted context của lượt mới khi invoke Command. Reset marker/results/guard_rewrites, reconcile Mongo và áp TTL trước dispatch. Định danh HumanMessage bằng turn_id để replay không nhân đôi. Với interrupt đã consume, xóa projection cũ; expired pending xóa queue tương ứng, terminal giữ outcome cho recovery.
- [ ] Khai báo input nội bộ `prepare_only: bool` cho outer graph (mặc định False, chỉ transport đặt). Sau reconcile, `turn_entry` tính route mới mỗi lần và consume cờ về False trong cùng patch. Dùng `add_conditional_edges("turn_entry", ...)` làm đường ra duy nhất. Với prepare_only và Proposal còn pending, đi `START → turn_entry → prepare_approval → approval_gate`; nếu đã terminal/hết hạn thì END sau reconcile. Lượt chuẩn bị chỉ dựng projection: không append HumanMessage, gia hạn TTL vì customer activity, áp decision, gọi model hoặc phát complete cho khách. Khi gate resume, entry chạy nhánh bình thường với trusted context của request thật. [LangGraph Graph API](https://docs.langchain.com/oss/python/langgraph/graph-api#conditional-edges)
- [ ] Trong `test_prepare_only_after_cancel`, hủy đúng lúc Orchestrator đã consume I1. Assert snapshot có `interrupts == ()` và `next == ("orchestrator",)`. Dựng lại graph cùng saver/thread rồi invoke plain dict `{"prepare_only": True}`. Assert nhận I_rec mới cho cùng Proposal, số lần gọi model không tăng và không resume bằng `ainvoke(None)`. Resume đúng I_rec bằng tin mới, kiểm một HumanMessage mới và duy nhất một lần xử lý tin đó. [LangGraph interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts)
- [ ] Inner `TurnStartMiddleware` chỉ repair `broken_message_ids`. Test state sau hook còn nguyên markers/results đã chuẩn bị tại outer `turn_entry`, gồm cả decision vừa reconcile.
- [ ] Sau guarded reply hoặc deterministic decision, END nếu không còn pending; nếu có, re-read DB, checkpoint summary/expires_at/actions, rồi vào approval_gate. Cancel chỉ approve/reject; input change_time trực tiếp trả invalid_action_for_proposal trước write. Book/move thêm change_time, trả câu hỏi giờ và END tới khi có hold mới. Trả event complete/interrupt ra ngoài một lần, giữ stream tool events qua compiled subgraph.
- [ ] Tính `recursion_limit = (outer_nodes + inner_nodes) * (settings.salon_model_calls_per_turn + 1)`, đếm node thực thi của outer graph và compiled Orchestrator, bỏ START/END. Truyền cùng limit trong config ordinary/resume ở `turn/run.py`. Test nhiều tool rounds kèm rewrite sát trần model và assert không chạm `GraphRecursionError` trước budget nghiệp vụ.
- [ ] Chạy lại nhóm trên với `test_inquiry_reissues_interrupt`, `test_cancel_change_time_rejected`, `test_fallback_preserves_pending`. Dùng fake model ở các test thường và so dữ liệu Proposal/Appointment trước/sau.
- [ ] Commit `feat: pause and resume approvals in the outer salon graph`.

### Task 9 — Transport, ledger và concurrent resume (§9.3, §11.4)

**Files:** Sửa `turn/{run,ledger,events}.py`, `app/agents/salon/__init__.py`, `app/services/{socketio_service,dedupe,rate_limit,conversation_thread}.py`, `app/repositories/conversation_thread.py`, `app/infrastructure/database.py`, `tests/salon/turn/{test_run,test_ledger}.py`, `tests/test_socketio_chat.py`, `tests/test_dedupe.py`, `tests/test_rate_limit.py`, `tests/test_conversation_thread_service.py`.

**Interfaces:** `run_turn(db, user, question: str | ResumeAction | ButtonReply, *, client_message_id: str, thread_id: str | None = None, interrupt_id: str | None = None) -> AsyncIterator[AgentEvent]`. Native button dùng `ResumeAction(action: Literal["approve", "reject", "change_time"])` và bắt buộc có interrupt_id. Text dùng str. Giữ `ButtonReply(proposal_id, decision)` cho client cũ. `complete` mang answer, thread_id, turn_id, client_message_id và `interrupt: {id, value} | null` theo §9.2. Ledger lưu canonical request, trusted asked_at và complete envelope để replay nguyên bản.

- [ ] Test `test_retry_consumed_interrupt`: gửi lại cùng key sau I1→I2, assert cùng stored reply/I2, cùng turn_id/asked_at, một HumanMessage/decision. Đổi payload báo conflict. Test hai request đồng thời với barrier quanh transaction và checkpoint, dùng cùng và khác message_id. Sai user/thread/interrupt không được append hoặc ghi decision.
- [ ] Chạy `.venv/bin/python -m pytest -q tests/salon/turn tests/test_socketio_chat.py tests/test_dedupe.py tests/test_rate_limit.py tests/test_conversation_thread_service.py`, xác nhận fail ở replay hoặc scope cũ.
- [ ] Kiểm ownership của thread_id tường minh trước khi đăng ký active run. Khi thiếu thread_id, giữ luật ngày VN và `CARRY_OVER_MINUTES` của `ConversationThreadService.current`. Khi cần tạo thread tự động, dùng `$setOnInsert` và unique partial index `(user_id, auto_open_day)` cho document có `auto_open_day` kiểu date (ngày VN theo kiểu BSON hiện dùng). Nếu insert tranh nhau, đọc lại document thắng. Thread legacy và thread chọn tường minh vẫn dùng được. Chỉ winner báo vừa mở thread. Test hai lượt đồng thời qua nửa đêm cả trong và ngoài khoảng carry-over đều chọn đúng một thread.
- [ ] Bỏ `MessageDedupe.begin/finish/abandon` và bước trừ quota tại hai socket handler. Cả `send_message` và `confirm_proposal` đi qua cùng entry run_turn: xác thực user/thread và input → reserve/read `salon_turns` nguyên tử → replay/conflict/join nếu đã có → chỉ owner của text mới gọi `rate_limit.check_and_hit` → supersede, kiểm current interrupt và dispatch. Nút miễn quota. Unique turn_id derive từ (user_id, thread_id, interrupt_id, client_message_id) cho native resume. Với client thiếu interrupt_id hoặc thread_id, lưu binding từ message_id gốc theo user tới record, thread và interrupt đã xử lý, để retry sau reconnect/đổi ngày vẫn tìm lại đúng lượt.
- [ ] Cùng key nhưng khác payload trả conflict trước quota. Retry in-flight chờ kết quả cùng lượt. Khi rate limited, trả error/retry_after cho cả waiter và cho phép thử lại sau cooldown. Ghi nhận quota theo turn_id idempotent để crash sau khi trừ quota không tính thêm lần nữa. Nếu decision đã commit, reconcile theo Task 6 và lưu complete trước emit. Test reconnect/concurrent retry chỉ có một quota hit cho lượt được nhận, replay/conflict và nút đều không tốn thêm quota.
- [ ] Scope active-run tracking theo thread. Với nút, shield transaction và giữ task đến khi ghi checkpoint xong. Lượt mới đợi `_supersede` hoàn tất **rồi mới** đọc `aget_state(config).interrupts`. Sau khi replay/conflict đã được xử lý, khi snapshot còn interrupt, so interrupt_id tường minh với ID hiện hành trước `Command`. Mismatch trả `stale` ngay cả khi runtime chỉ pause lại. Text mới gửi khi đang pause resume current interrupt bằng `action="message"`.
- [ ] Nếu I1 đã consume, lượt trước bị hủy, snapshot hết interrupt và Mongo còn pending, invoke `{"prepare_only": True}` trên cùng thread theo Task 8. Đây là đường phục hồi cho text mới thuộc đúng thread và Proposal (ID tường minh nếu có phải khớp I1 vừa bị hủy). Giữ nguyên dedupe key gốc, ghi I_rec làm ID thực thi riêng, rồi kiểm nó vẫn current trước khi gửi `Command(resume={I_rec.id: resume_value})`. Dùng lại reservation, turn_id và asked_at của request. Nếu recovery thấy Proposal đã terminal và không phát I_rec, xử lý text đúng một lần qua ordinary turn. Nút cũ trả stale. Test cả hai nhánh, assert một quota hit cho text, một complete và không tự đổi đích nút I1 sang I_rec.
- [ ] Map legacy yes/no sang approve/reject chỉ khi proposal_id khớp interrupt hiện hành của đúng thread. Retry tìm binding gốc trước khi map. Từ cùng Proposal đã xác minh cho interrupt, dựng thêm `complete.proposal = {id, kind, expires_at, when_spoken}` với format giờ hiện có. Cả hai projection bằng null khi hết pending. Test client cũ nhận nút và confirm được, client mới gửi change_time, retry nhận cùng envelope. Giữ conversation persistence, timeout/fallback và notices qua production graph.
- [ ] Bỏ mark/unmark announced trong run_turn. Ghi history và complete idempotent theo turn_id. Test mất kết nối sau decision và sau ghi complete: retry đúng request nhận lại câu quyết định, một lần ghi history và một decision.
- [ ] Chạy lại nhóm test với expired text, stale legacy button, content_filter, retry sau restart, duplicate in-flight, hai thread cùng user. Xác nhận đúng một complete cho mỗi logical request phía UI và một lần áp decision tại DB.
- [ ] Commit `feat: deduplicate native resumes before graph dispatch`.

### Task 10 — Client Socket.IO render actions và giữ ID khi retry (§9.2–9.4)

**Files:** Sửa `frontend/src/hooks/useAgentStream.ts`, `frontend/src/components/ConfirmButtons.tsx`, `frontend/src/screens/ChatScreen.tsx` và ba file test cùng tên. Dùng `frontend/src/lib/id.ts` cho logical message ID.

**Interfaces:** Đọc `complete.interrupt` từ task 9. Text dùng send_message với message, message_id, thread_id đã nhận và interrupt_id lúc gửi nếu đang pause. confirm_proposal gửi action, thread_id, interrupt_id và message_id. Server chuyển message_id sang client_message_id. Lưu nguyên envelope của request đang chờ để retry.

- [ ] Test hook `retry retains original interrupt and message ids`, `inquiry replaces buttons with the new interrupt`. Component test kiểm cancel chỉ “Hủy lịch/Không hủy”, book/move theo đúng action labels từ server, expired disable, complete có interrupt=null gỡ nút.
- [ ] Chạy `npm --prefix frontend test -- src/hooks/useAgentStream.test.ts src/components/ConfirmButtons.test.tsx src/screens/ChatScreen.test.tsx`, thấy fail vì hook còn chỉ đọc rawProposal/yes-no.
- [ ] Thay `completed.current` bằng so khớp `client_message_id` với request đang active và ghi nhận `turn_id` đã xử lý trước khi cập nhật answer, phase hoặc projection. Test complete của request I1 đến trễ sau I2 không đổi UI, replay cùng lượt chỉ có một bong bóng.
- [ ] Khi send() hỏi chen ở I1, giữ projection và disable nút lúc `phase !== "idle"`, offline hoặc hết hạn. Chỉ complete của request khớp mới thay I1 bằng I2 hoặc null. Test nút còn hiển thị nhưng disabled trong lúc hỏi chen, reconnect retry nguyên envelope và double click chỉ gửi một action.
- [ ] Chạy lại Vitest trên và `npm --prefix frontend run build`, kỳ vọng PASS và TypeScript build thành công.
- [ ] Commit `feat: render native approval actions in salon chat`.

### Task 11 — Migration, bỏ state cũ và runbook (§13)

**Files:** Tạo `scripts/migrate_booking_proposals.py`, `tests/test_booking_migration.py`. Sửa `RUNBOOK.md`, `app/infrastructure/database.py`, `shared/{context,schemas}.py`, `guard/{planner,templates}.py`, `turn/{run,ledger}.py`, `subagents/dispatch.py`, `evals/runner.py` và các caller còn import theo audit. Xóa `app/{models,repositories,services}/waiting_session.py` sau khi gỡ hết consumer.

**Interfaces:** `migrate_booking_proposals.py --db <tên-db> [--apply]` mặc định dry-run, in DB/collection, số backfill, expire, conflict và skip. Các status cũ vẫn đọc được khi replay ledger.

- [ ] Test dry-run không đổi DB; pending legacy có đúng một origin thuộc user trong salon_turns thì backfill thread_id, nhiều hoặc không có origin thì expire. Chạy apply hai lần trên DB test cho cùng kết quả. Thêm case có nhiều pending sau backfill trong một thread: report và resolve trước khi dựng unique partial pending index; không chọn hộ khách một Proposal để duyệt.
- [ ] Chạy `.venv/bin/python -m pytest -q tests/test_booking_migration.py`, kỳ vọng đỏ vì chưa có script.
- [ ] Triển khai migration chỉ sửa legacy pending còn khớp điều kiện khi write. Soát trùng, backfill, normalize, rồi tạo/kiểm index task 5 trước khi bật writer mới. Legacy không có assembly_key nằm ngoài partial unique. Với pending đã backfill nhưng chưa có interrupt, mở thread invoke `{"prepare_only": True}` theo Task 8. Kiểm graph dừng tại interrupt cho đúng Proposal mà không sinh tin khách hay quyết định. Tin nhắn đến cùng lúc đi qua cùng đường resume ở Task 9. Không dùng waiting_session làm booking evidence.
- [ ] Gỡ session reads/writes/index, BookingDraft/fold/cursor, booking-only facts và ReplyPlan/reminders theo §13.1 ở những nơi đang có. Chuyển test behavior trước khi bỏ tests chỉ kiểm session cũ. Giữ historical messages, Appointment, Proposal, ledger facts cần cho migration/audit và long-term memory. Dùng `git grep --untracked -nE 'waiting_sessions|WaitingSession|BookingDraft|booking_folded|remember_next_request|propose_cancel|propose_appointment|ReplyPlan' app scripts evals tests` phân loại từng hit. Update scripts/evals sang graph input mới, bỏ imports cũ và đủ thread_id.
- [ ] Xóa `TurnLedger.unannounced`, mark/unmark, field `announced_turn_ids` cùng reader, prompt và render cũ. Bỏ qua field announced trong document/checkpoint legacy. Test thread B không đọc quyết định chưa báo của thread A và replay request tại A vẫn nhận đủ kết quả.
- [ ] Sau khi Task 9 chuyển cả hai socket handlers sang ledger, dùng `git grep --untracked -nE 'MessageDedupe|message_inbox' -- app scripts tests` kiểm từng caller. Chuyển assertions replay/conflict sang tests ledger/socket, xóa `app/services/dedupe.py` và test chỉ kiểm Redis/Mongo fallback cũ. Gỡ hai lệnh tạo index unique (user_id, message_id) và TTL expires_at của message_inbox trong ensure_indexes. RUNBOOK chỉ dọn index vật lý sau khi worker cũ dừng và hết cửa sổ rollback, cho TTL dọn hết record trước khi bỏ TTL index. Dry-run kiểm tên collection/index và không sửa dữ liệu. Giữ index dedupe của salon_turns.
- [ ] RUNBOOK ghi rollout sau release gates: migration/index → backend phát đồng thời `complete.interrupt` và `complete.proposal` cùng legacy adapter → frontend mới. Kiểm client cũ nhận nút và xác nhận được trên backend mới trước khi phát frontend. Giữ projection/adapter cũ suốt cửa sổ rollback client, chỉ gỡ khi hết client cũ được hỗ trợ. Kiểm hết worker cũ ghi session, giữ đúng collection `<business-db>.waiting_sessions` read-only 30 phút rồi operator mới drop theo tên DB đã kiểm. Test/dry-run không drop collection.
- [ ] Chạy lại test migration, thêm test legacy checkpoint bỏ keys cũ và pending lần đầu phát interrupt. Chạy `PYTHONPATH=. .venv/bin/python scripts/migrate_booking_proposals.py --db chatbot_test_db` trên fixture replica set. Kỳ vọng chạy lại an toàn và dry-run không ghi.
- [ ] Commit `refactor: retire waiting sessions and document booking cutover`.

### Task 12 — Verification đầu cuối (§14)

**Files:** Tạo `tests/salon/turn/test_native_booking_flows.py` và `scripts/smoke_native_booking.py`; sửa `tests/test_write_fence.py`, `evals/scenarios.py` cùng fixture hiện có khi cập nhật expected events. Dùng spike làm reference cho structured output và schema resume.

**Interfaces:** Script smoke dùng **production** run_turn/SalonGraph, deployment Azure đang cấu hình, khách test và DB thử nghiệm riêng. `PYTHONPATH=. .venv/bin/python scripts/smoke_native_booking.py --db <smoke-db>` chạy flow với ID thực trả về từ mỗi lượt.

- [ ] Viết scripted tests đi từ run_turn đến DB. “Mai sơn gel” → hỏi giá dịch vụ khác → “3 giờ” dùng ngày đúng. Pending → hỏi giá + giờ mở cửa → interrupt mới → approve. Typed “đồng ý, mấy giờ đóng?” ghi đúng một decision và trả lời giờ tiệm. Book hai giờ, approve/reject giờ đầu đều nối đúng giờ kế. Direct change_time quay lại collecting. Cancel 0/1/nhiều target, đọc lại target trước approve. Inquiry xem lịch chỉ đọc.
- [ ] Kiểm tại boundary: `assert first_interrupt.id != second_interrupt.id`, `assert first_proposal_id == second_proposal_id`, đếm Appointment trước/sau approve là 0/1 cho khách test. Thêm ca conflict giữa proposal và approve, cắt process trước checkpoint và model content_filter giữa inquiry. Assert golden validators và AST fence còn phát hiện vi phạm.
- [ ] Chạy `.venv/bin/python -m pytest -q tests/salon/turn/test_native_booking_flows.py tests/test_write_fence.py tests/salon/guard`. Nếu test fail, sửa ở task sở hữu hành vi rồi chạy lại đúng test.
- [ ] Chạy toàn bộ `.venv/bin/python -m pytest -q`, `npm --prefix frontend test`, `npm --prefix frontend run build`, migration/index dry-run task 11 và `git diff --check`. Kỳ vọng không có test/build lỗi và các gate DB có fixture thật.
- [ ] Chạy smoke trên Azure với ba specialist + TurnOutcomeDict. Book → interrupt I1 → hỏi chen qua I1 → interrupt I2 cùng Proposal → approve I2. Ghi deployment, turn IDs, interrupt IDs, kết quả Appointment/ledger và kết quả replay; ẩn credentials và nội dung nhận dạng khách. Nếu thiếu deployment hoặc DB test, ghi gate live còn mở.
- [ ] Commit `test: verify native booking lifecycle through production entry points` sau khi đối chiếu kết quả từng gate.

## Đối chiếu khi bàn giao

| Gate trong spec | Bằng chứng phải có khi triển khai |
|---|---|
| §14.1 Ownership | Task 3, 7, 8 — AST fence, saver thật qua restart, tool events và cleanup cặp tool dở |
| §14.2 Orchestrator/commit | Task 1–3, 7 — schema qua serde, matrix evidence/queue, mixed call, rewrite và budget |
| §14.3 Proposal/recovery | Task 4–6 — validator read-only, race hai thread, crash ở từng ranh giới DB/checkpoint |
| §14.4 Native interrupt | Task 8–10 — expiry theo action, dedupe trước Command, cancellation, UI thay interrupt |
| §14.5 Conversation | Task 3, 6–8, 12 — book/move/cancel, side inquiry, typed/direct decision, fallback |
| §14.6 Release | Task 11–12 — full suites, migration dry-run, golden validators, Azure smoke qua production graph |
