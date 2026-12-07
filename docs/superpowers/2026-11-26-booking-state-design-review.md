# Review thiết kế: `2026-11-24-booking-state-design.md` (Bản 890 dòng — PASS)

- **Spec được review:** `docs/superpowers/specs/2026-11-24-booking-state-design.md` (890 dòng, cập nhật 26/11/2026)
- **Ngày chốt review:** 26/11/2026
- **Tham chiếu thực tế:** `scripts/native_interrupt_spike.py`, `langgraph==1.2.16`, `langchain==1.4.6`, `langgraph-checkpoint-mongodb==0.5.1`, và codebase `app/agents/salon/`
- **Kết luận:** **PASS — 0 `P0`, 0 `P1`.** Toàn bộ 8/8 hạng mục (`3 P0` + `5 P1`) từ vòng review bản 804 dòng đã được sửa sạch và đồng bộ trên toàn tài liệu. Spec đã đủ chặt để chốt và chuyển sang viết implementation plan.

---

## 1. Xác nhận các hạng mục đã được đóng (8/8)

### P0 — Đã đóng toàn bộ

- [x] **P0-1. Ma trận `service_wanted` & `service_action` theo `kind` (`§5.3 L279–283`, `§7.1 L446–453`):**
  - `book`: `service_wanted=False` ⇔ `service_action="clear"`; cho phép `open|replace book` với `service_wanted=True` + `service_action="keep"` khi `service_task` trả `need_info` (`service_ids=[]`, `asks` chứa `service`).
  - `move`: `service_wanted=False`; hỗ trợ `keep` (`service_ids=None`, giữ dịch vụ/duration lịch cũ), `set`, `add`; reject `clear`.
  - `cancel`: `service_wanted=False`, `service_action="clear"`, `service_refs=[]`.
- [x] **P0-2. Luồng resume đi chung `turn_entry` & nhánh `action="message"` khi Proposal hết hạn (`§4.3 L133–151`, `§9.4 L578–583, L613–620`):**
  - `turn_entry` chạy chung cho cả ordinary turn và interrupt resume (reset `booking_committed_turn_id`, `booking_commit_result`, `booking_control_result`, `guard_rewrites`, reconcile Mongo, áp semantic TTL).
  - Proposal đã expired/terminal chỉ trả `stale` + `END` cho button (`approve|reject|change_time`); riêng `action="message"` normalize expired Proposal, clear queue bị block và `proposal_interrupt_payload`, append `HumanMessage` rồi route vào Orchestrator bình thường.
- [x] **P0-3. Nhánh `approve` thất bại do slot conflict & dedupe trước `Command(resume=...)` (`§9.3 L571–574`, `§9.4 L590–593`):**
  - `approve` gặp `failed` do slot conflict: `after_decision` khôi phục intent về `status="collecting"` (giữ `service_ids`, `target_id`, `previous_at`, `day`, `next_requests`; clear `held` và `blocked_by_proposal_id`; đặt `asks=["time"]`), báo giờ vừa kín kèm tối đa 3 slot trống gần nhất từ DB rồi `END`.
  - `run_turn` kiểm tra dedupe trong `salon_turns` **trước** khi kiểm tra interrupt còn current và **trước** khi gọi `Command(resume=...)`: trùng key + trùng payload trả kết quả đã lưu (gồm interrupt mới nếu có); trùng key + khác payload trả conflict; retry cùng payload khi lượt đầu đang chạy thì chờ kết quả, không supersede.

### P1 — Đã đóng toàn bộ

- [x] **P1-1. Chế độ nhúng Orchestrator vào outer `SalonGraph` (`§4.1 L102–104`, `§14.1 L789–790`):** Chốt **compiled subgraph** `create_agent(checkpointer=None)` kế thừa `MongoDBSaver` của outer graph, giữ nguyên `astream_events`, fallback khi timeout và `TurnStartMiddleware.broken_message_ids`.
- [x] **P1-2. Khôi phục 4 quy tắc guard / commit / typed decision (`§7 L408–411, L426–427`, `§7.2 L466–469`, `§10 L640–648`, `§12.2 L722–737`):**
  - `booking_committed_turn_id` chỉ ghi khi commit status là `committed | cleared | noop_keep` (để trống khi `rejected`); giữ kết quả `after_decision` và Proposal kế tiếp khi outcome cuối có `booking.action="keep"`.
  - Guard rewrite cho `must_decide_pending` chỉ mở `decide_pending`, đóng cả 3 specialist.
  - Typed `decide_pending(change)` hỗ trợ `time | service | both`, trong đó `change=service` được miễn veto `same_time_as_pending` và vẫn qua `ProposalValidator` với thời lượng mới.
  - Mixed-call defer lọc cả `AIMessage.tool_calls` lẫn `AIMessage.invalid_tool_calls`; khôi phục ngữ pháp seed và ngoại lệ (`để`, `để em`, điều kiện/phủ định/câu hỏi) của `ungrounded_booking_claim`.
- [x] **P1-3. Nới `appointment_refs` khi mở `cancel` intent chờ chọn lịch (`§6.5 L396–403`, `§14.5 L839–840`):** Cho phép `appointment_refs=[]` khi `asks=["which_appointment"]`; dừng trước `ProposalValidator` cho tới khi resolve đúng một `tgt_*`.
- [x] **P1-4. Quy tắc reuse ref giữa các mutation cùng lượt (`§7 L432–433`, `§14.2 L800`):** Cho phép dùng lại cùng `svc_*` ref qua nhiều mutation; cấm dùng lại cùng `hold_*` ref (reject toàn bộ outcome).
- [x] **P1-5. Bảo vệ button resume khỏi `_supersede` (`§11.4 L678–682`, `§14.4 L828–829`):** Giữ `apply_decision` của button resume trong task bảo vệ bằng `asyncio.shield`; `_supersede` chờ ghi xong transaction và checkpoint rồi lượt mới mới đọc `aget_state(config).interrupts`.

---

## 2. Điểm thiết kế đã xác minh khớp nền tảng

1. **Tách `ProposalValidator` (read-only DB) và `ProposalService.create_from_intent(...)` (idempotent writer theo `assembly_key`) (`§8 L471–515`):** Đã đồng bộ sạch trên toàn spec, không còn khái niệm `Proposal Assembler`.
2. **Structured output & Native HITL trên phiên bản thực tế (`.venv`):** Đã kiểm chứng trực tiếp `ToolStrategy(TurnOutcomeDict)` (`TypedDict` + `Annotated[str, Field(pattern=...)]` cho `EvidenceRef`) và `interrupt(payload, response_schema=ProposalInterruptResume)` cùng `make_serde()` (`JsonPlusSerializer(allowed_msgpack_modules=None)`) trên `langchain==1.4.6` + `langgraph==1.2.16`.
3. **Ranh giới checkpointer & đặt `interrupt()` (`§4.1`, `§9.1`):** Outer `SalonGraph` sở hữu `MongoDBSaver`, Orchestrator là compiled subgraph `checkpointer=None`, 3 specialist là `checkpointer=False`; `prepare_approval` checkpoint payload trước khi `approval_gate` gọi `interrupt()` đầu node.
4. **Luồng xem/hủy lịch hiện có (`§6.5`, `§9.2`):** Tách sạch lookup read-only với cancel intent; Proposal `cancel` chỉ có `approve`/`reject` và chặn `change_time`.

---

## 3. Lưu ý nhỏ khi viết implementation plan (không chặn)

1. **Đơn giản hóa nhánh cancel giữa Orchestrator (`§11.4 L681–682`):** Nếu lượt Orchestrator trước bị hủy sau khi đã consume interrupt `I1` (lúc này `aget_state(config).interrupts` rỗng) mà Mongo vẫn còn Proposal pending, với **tin nhắn text mới** có thể đi thẳng nhánh ordinary turn (`HumanMessage -> turn_entry -> Orchestrator`) thay vì dựng vòng `prepare_approval -> approval_gate` trung gian rồi resume lại ngay, vì `turn_entry` đã reconcile Proposal Mongo và outer graph sẽ tự phát interrupt mới cuối lượt nếu Proposal vẫn pending.
2. **Cập nhật đủ caller & index cho `thread_id: str` bắt buộc (`§13.3 L778`):** Audit codebase xác nhận không có caller `ProposalService` nào ngoài `app/agents/salon/`; khi bỏ fallback `Optional[str] = None`, nhớ cập nhật thêm `ProposalService.mark_unclear` và `ProposalService.mark_failed` (gọi tại `app/agents/salon/orchestrator/decide.py`) cùng index Mongo trong `app/infrastructure/database.py`.
