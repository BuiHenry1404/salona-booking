# Review Implementation Plan: `2026-11-26-native-booking-hitl.md` (Bản 225 dòng — PASS)

- **Plan được review:** `docs/superpowers/plans/2026-11-26-native-booking-hitl.md` (225 dòng, 12 tasks, cập nhật 26/11/2026)
- **Spec đối chiếu:** `docs/superpowers/specs/2026-11-24-booking-state-design.md` (890 dòng — PASS review ngày 26/11/2026)
- **Ngày chốt review:** 26/11/2026
- **Kiểm chứng thực tế:** Đối chiếu docs chính thức LangChain / LangGraph và chạy thử trực tiếp trong `.venv` (`langchain==1.4.6`, `langgraph==1.2.16`, `langgraph-checkpoint-mongodb==0.5.1`, `app/agents/checkpoint.py::make_serde`)
- **Kết luận:** **PASS — 0 `P0`, 0 `P1`, 0 `P2`.** Toàn bộ hạng mục của vòng 1 (`3 P0` + `5 P1` + `2 lỗi nhỏ`) và vòng 2 (`2 P1` + `3 P2`) đã được đóng sạch. Plan sẵn sàng để triển khai theo từng task.

---

## 1. Xác nhận các hạng mục đã đóng

### Vòng 1 (10/10)

- [x] **P0-1 (Task 7 `L127–133`):** Mixed-call defer đặt ở `TurnCommitMiddleware.awrap_model_call`; kích hoạt commit/guard theo `state.get("structured_response")`; tách nhánh `ToolStrategy` validation retry vs plain text 0-tool; strip toàn bộ cặp response-format trước khi xuất visible `AIMessage`; gỡ ẩn/chặn `appointment_task` khi pending ở `ContextMiddleware`/`ToolRulesMiddleware`.
- [x] **P0-2 (Task 9 `L158–169`):** Chuyển toàn bộ dedupe của `send_message`/`confirm_proposal` sang `salon_turns` trước `rate_limit.check_and_hit`; bổ sung `thread_id: str | None = None`, `ResumeAction(action="approve"|"reject"|"change_time")`, partial unique `(user_id, auto_open_day)` chống race tạo thread mới qua nửa đêm, binding fallback cho client cũ và quota idempotent theo `turn_id`.
- [x] **P0-3 (Global Constraints `L20`, Task 9 `L169`, Task 11 `L199`):** Nhất quán rollout: migration/index → backend phát đồng thời `complete.interrupt` và `complete.proposal` cùng legacy adapter → frontend mới.
- [x] **P1-1 (Task 3 `L70, L77–78`):** Cập nhật `ToolRulesMiddleware` trong cùng commit với đổi schema `orchestrator/tools.py`.
- [x] **P1-2 (Task 8 `L150, L152`):** Chốt công thức `recursion_limit = (outer_nodes + inner_nodes) * (settings.salon_model_calls_per_turn + 1)` và tách ranh giới `turn_entry` (outer) vs `TurnStartMiddleware` (inner chỉ repair `broken_message_ids`).
- [x] **P1-3 (Task 5 `L101`):** Chốt `partialFilterExpression={"status": "pending", "thread_id": {"$type": "string"}}` cho unique index 1 pending/thread.
- [x] **P1-4 (Task 10 `L178, L182–183`):** Khớp `complete` theo `client_message_id` đang active + ghi nhận `turn_id`; giữ projection và chỉ disable nút khi hỏi chen (`phase !== "idle"` / offline / hết hạn).
- [x] **P1-5 (Task 7 `L135`, Task 9 `L170`, Task 11 `L197`):** Bỏ `announced_turn_ids` và `TurnLedger.unannounced`.
- [x] **2 lỗi nhỏ:** Đổi `tests/salon/orchestrator/test_prompts.py` → `tests/salon/test_prompts.py` (`L136`) và `rg -n` → `git grep --untracked -nE` (`L102, L196`).

### Vòng 2 — Đối chiếu LangChain 1.4.6 / LangGraph 1.2.16 (5/5)

- [x] **P1-A (Task 7 `L121, L128–129`):** Tạo subclass `ToolCallLimitMiddleware` tại `orchestrator/middleware/tool_limit.py`, override `_matches_tool_filter(self, tool_call)` để loại trừ response-format `TurnOutcomeDict`, giữ chung ngân sách cho 3 specialist + `decide_pending`, kèm test `run_limit=1` (1 domain call → 1 validation retry → 1 outcome hợp lệ PASS; domain tool thứ 2 ném `ToolCallLimitExceededError`).
- [x] **P1-B (Task 8 `L148–149`, Task 9 `L167–168`, Task 11 `L195`):** Bổ sung input nội bộ `prepare_only: bool` cho outer `SalonGraph`, tiêu thụ về `False` tại `turn_entry` qua một `add_conditional_edges("turn_entry", ...)` duy nhất để đi `START → turn_entry → prepare_approval → approval_gate` (dùng chung cho recovery sau hủy giữa Orchestrator và legacy backfill). Không append `HumanMessage`, không gia hạn TTL, không tự đổi đích nút cũ `I1` sang `I_rec`, và kiểm khớp `interrupt_id` trước `Command`.
- [x] **P2-1 (Task 1 `L52`):** Định nghĩa `ProposalInterruptResume = Annotated[_ResumeTD, AfterValidator(validate_resume)]` với `typing_extensions.TypedDict`, `__pydantic_config__ = ConfigDict(extra="forbid")` và `StringConstraints(strip_whitespace=True, min_length=1)`, truyền trực tiếp vào `interrupt(..., response_schema=ProposalInterruptResume)`.
- [x] **P2-2 (Task 7 `L131`):** Khai báo `@hook_config(can_jump_to=["model", "end"])` trên cả `TurnCommitMiddleware.aafter_model` và `ReplyGuardMiddleware.aafter_model`, trả `{"jump_to": "model", "structured_response": None}` khi nhảy viết lại và rơi về subgraph `end` khi hết quota.
- [x] **P2-3 (Task 11 `L198`):** Chốt lộ trình kiểm caller `MessageDedupe`/`message_inbox`, xóa `app/services/dedupe.py`, gỡ index khỏi `ensure_indexes` và dọn index vật lý an toàn trong `RUNBOOK.md` sau cửa sổ rollback và TTL drain.

---

## 2. Các cơ chế nền tảng đã kiểm chứng trực tiếp trên `.venv`

1. **Thứ tự middleware (`langchain==1.4.6`):** `before_*` chạy đầu → cuối; `wrap_*` lồng ngoài → trong; `after_*` chạy cuối → đầu (`TurnCommit.aafter_model` chạy trước `ReplyGuard.aafter_model` khi đăng ký `ReplyGuard` trước `TurnCommit`).
2. **Mixed-call defer trong `awrap_model_call` + `ToolStrategy(TurnOutcomeDict)`:** Lọc response-format khỏi `tool_calls` và `invalid_tool_calls`, gỡ synthetic `ToolMessage` và trả `structured_response=None` giúp domain tool chạy trọn vẹn, bắn đủ `on_tool_start`/`on_tool_end` qua `astream_events(..., version="v2")`, rồi mới commit ở vòng model kế.
3. **`ToolCallLimitMiddleware._matches_tool_filter` override:** Đã xác minh trực tiếp trên `langchain==1.4.6` (`tool_call_limit.py:283-323`) và test chạy thật: `run_limit=1` cho phép `ToolStrategy` validation retry hoàn tất trong khi vẫn chặn domain tool thứ 2 bằng `ToolCallLimitExceededError`.
4. **Native `interrupt(..., response_schema=ProposalInterruptResume)` & `make_serde()`:** Xuất `additionalProperties: False` trong `Interrupt.response_schema`, chặn key thừa / chuỗi toàn khoảng trắng trước mọi side effect, roundtrip `Interrupt` qua `make_serde()`, sinh `I2.id != I1.id` qua vòng lặp `I1 -> inquiry -> I2` sau restart và truyền đúng `runtime.context` mới theo từng `Command(resume=...)`.
5. **Combined `recursion_limit` & `UntrackedValue`:** LangGraph đếm chung superstep giữa parent graph + compiled subgraph (`checkpointer=None`), reset bộ đếm mỗi lượt `Command(resume=...)`; `run_model_call_count` và `run_tool_call_count` dùng `UntrackedValue` nên không rò giữa các lượt.
6. **Stale `interrupt_id` & mid-Orchestrator cancel:** Gửi `Command(resume={I1: ...})` khi `I2` đang active im lặng pause lại ở `I2` (0 node chạy) → xác nhận bước kiểm khớp `interrupt_id` ở `run_turn` trước `Command` là bắt buộc; hủy giữa Orchestrator dừng ở `interrupts == ()` và `next == ("orchestrator",)` → nhánh `prepare_only` phục hồi sạch từ `START -> turn_entry -> prepare_approval -> approval_gate`.
