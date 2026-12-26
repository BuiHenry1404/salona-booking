# Salona Booking — Spec thiết kế: MongoDB là nguồn sự thật duy nhất cho trạng thái đặt lịch (Hướng 2 + Cách A)

- **Ngày:** 2026-12-13
- **Nhánh:** `henry/develop` (nền: commit `bcfd3ef`)
- **Phạm vi review kiến trúc liên quan:** Mục **3.1**, **3.2**, **3.3**, **3.4** trong `docs/2026-12-12-architecture-review.md`
- **Tài liệu chuẩn tham chiếu:** `docs/research/2026-12-13-langgraph-persistence-interrupts-vi.md` (*Persistence*, *Thinking in the Graph API*, *Interrupts*, *Memory overview*, *Checkpointers*)
- **Trạng thái:** Đã qua Builder Check (đã sửa đủ 6 Critical + 5 Important), chờ anh duyệt trước khi lập Implementation Plan

---

## 1. Mục tiêu & Ràng buộc cứng

### 1.1 Vấn đề cần giải quyết
Hiện tại một yêu cầu đặt lịch tồn tại song song ở **3 nơi**:
1. Collection `proposals` (MongoDB) — đề xuất kèm bản sao yêu cầu gốc & hàng chờ `recovery.request.next_requests`.
2. Collection `salon_turns` (MongoDB — `TurnLedger`) — quyết định Đồng ý / Từ chối / Đổi giờ ghi chung transaction với `proposals`.
3. LangGraph Checkpoint (`SalonState` / `SalonGraphState`) — sao chép lặp 6 trường trạng thái đặt lịch (`booking_intent`, `booking_committed_turn_id`, `booking_commit_result`, `booking_control_result`, `pending_outcome`, `retime_revision`).

Vì Checkpoint ghi riêng sau Mongo transaction, hệ thống buộc phải duy trì bộ máy đồng bộ ngược phức tạp (`reconcile`, `replay_turn`, `BookingIntentController`, `previous_digest`, `proposal_invariant_conflict`, dict 20 khóa ở `turn_entry`), kéo `booking/lifecycle.py` lên 1.122 dòng, tạo 3 vòng import (`booking ↔ orchestrator ↔ turn`), và phát sinh 31 chỗ gọi thẳng `.repo.` / `.repository.` / `*Repository(` trong `agents/salon/`.

### 1.2 Ràng buộc cứng (Không được vi phạm)
1. **Giữ nguyên kiến trúc Agent hiện tại:** Giữ nguyên **Orchestrator + 3 subagents** (`appointment`, `service`, `shop_info`). Không gộp agent, không đổi prompt hệ thống, không đổi JSON schema của các tool gửi cho LLM, không sửa frontend.
2. **Không đổi hành vi hội thoại hay câu hỏi chen:** Mọi dòng trong `<context>` mà Orchestrator và `appointment` subagent nhận được (bao gồm `Pending proposal`, `Recently verified`, `Pending card queue`, `Re-time available`) giữ nguyên 100% nội dung ngữ nghĩa — kể cả xuyên qua nhiều vòng tool / retry trong cùng một lượt.
3. **Giữ chặt Write Fence (`tests/test_write_fence.py`):** Trong toàn bộ `app/agents/`, **chỉ `orchestrator/decide.py`** được gọi `ProposalService(db).approve(...)` (giữ nguyên chuỗi receiver `ProposalService(db)` vì `test_the_fence_actually_sees_calls` kiểm khớp chính xác), không nơi nào được gọi `AppointmentService.{create,reschedule,cancel}`, và trong `app/services/proposal.py` chỉ `_execute` được gọi phương thức ghi của `self.appointments`.
4. **Giữ chặt 0-regex (`tests/test_regex_budget.py`) & Serializer chặt (`app/agents/checkpoint.py`):** `JsonPlusSerializer(allowed_msgpack_modules=None)` không nhận custom Pydantic `BaseModel` bên trong LangGraph state — mọi trường trong `SalonGraphState` phải là kiểu JSON thuần (`TypedDict`, `Literal`, `str`, `int`, `bool`, `None`, `list`) + LangChain messages.
5. **Tách riêng pha tối ưu tốc độ:** Spec này chỉ dọn cấu trúc (3.1–3.4), không chỉnh `reasoning_effort` hay prompt để giữ nguyên 100% độ ổn định của bộ test (`1.099` backend) và bộ eval (`20/20`).

### 1.3 Ngoài phạm vi (Out of Scope)
- Không đổi mô hình đa-thợ / đa-ghế (mục 3.7).
- Không đổi kiến trúc single-worker in-memory locks (mục 3.6).
- Không chuyển `services/socketio_service.py` hay đổi tên `guard/` (mục 3.8).
- Không chỉnh `reasoning_effort` hay hành vi gọi tool của 3 subagents (để riêng pha tối ưu tốc độ sau).

---

## 2. Kiến trúc đích (Theo chuẩn LangGraph — Cách A)

Áp dụng đúng mô hình 3 tầng lưu trữ trong tài liệu chính thức LangGraph:

| Tầng | Thành phần trong Salona | Vai trò duy nhất |
|---|---|---|
| **Tầng 1: Checkpointer** | `MongoDBSaver` (`checkpoints`, `checkpoint_writes`, có TTL) | Operational log ngắn hạn theo `thread_id`: chỉ lưu `messages` (lịch sử hội thoại + tool `artifact` + summary), vị trí dừng của `interrupt()`, và biến điều khiển tạm sống trong 1 lượt. **Không chứa bất kỳ sự thật đặt lịch bền vững nào.** |
| **Tầng 2: Store** | `BaseStore` (`memory/long_term.py`) | Bộ nhớ dài hạn xuyên phiên (cách xưng hô, ghi nhớ khách). Giữ nguyên 100%. |
| **Tầng 3: External DB (SSOT)** | MongoDB nghiệp vụ (`proposals`, `appointments`, `salon_turns`) | **Nguồn sự thật duy nhất (100%)** cho toàn bộ vòng đời đặt lịch: đề xuất, hàng chờ `next_requests`, quyết định nút bấm, và ngữ cảnh **"Chọn giờ khác" (`retime_revision`)**. |

---

## 3. Thiết kế chi tiết từng phần

### 3.1 Mục 3.1 + Cách A: Lưu `retime_revision` trên MongoDB (`proposals`) & Xóa trạng thái booking trùng ở Checkpoint

#### A. Schema mới trên `app/models/proposal.py` & Index trong `app/infrastructure/database.py`

Thêm Pydantic model `RetimeRevisionDoc` (chỉ dùng trong Mongo & tầng service/snapshot, **không** đưa instance vào Checkpoint) và gắn trường tùy chọn `retime_revision` vào `Proposal`:

```python
from copy import deepcopy

class RetimeMoment(BaseModel):
    iso: str
    spoken: str


class RetimeRevisionDoc(BaseModel):
    """Ngữ cảnh 'Chọn giờ khác' (TTL 30 phút) gắn trực tiếp trên Proposal đã đóng
    (status = superseded hoặc failed với slot_taken). Ghi cùng 1 Mongo transaction
    với thao tác chuyển trạng thái proposal để đảm bảo atomic 100%."""

    kind: Literal["book", "move"]
    day: str                              # YYYY-MM-DD (giờ VN)
    day_spoken: str                       # vd: "Thứ Sáu 18/12"
    service_ids: list[str] = Field(default_factory=list)
    target_id: Optional[str] = None
    previous_at: Optional[RetimeMoment] = None
    next_requests: list[dict] = Field(default_factory=list)
    source_proposal_id: str
    expires_at: datetime
    consumed_at: Optional[datetime] = None
    consumed_by_turn_id: Optional[str] = None
    dropped_reported: bool = False

    @field_validator("expires_at", "consumed_at", mode="before")
    @classmethod
    def _ensure_retime_tz(cls, v: Any) -> Any:
        if isinstance(v, datetime) and v.tzinfo is None:
            return v.replace(tzinfo=timezone.utc)
        return v

    def to_context_dict(self) -> dict:
        """Dạng dict tương thích 100% với contract `RetimeRevision` đang dùng ở
        context/tools/dispatch/verify (`expires_at` đã là UTC-aware datetime từ validator)."""
        return {
            "kind": self.kind,
            "day": self.day,
            "day_spoken": self.day_spoken,
            "service_ids": list(self.service_ids),
            "target_id": self.target_id,
            "previous_at": self.previous_at.model_dump() if self.previous_at else None,
            "next_requests": deepcopy(self.next_requests),
            "source_proposal_id": self.source_proposal_id,
            "expires_at": self.expires_at.isoformat(),
        }
```

- **Quy tắc serialize BSON Date (BẮT BUỘC):** Khi ghi `RetimeRevisionDoc` vào MongoDB (qua `ProposalService.supersede` / `ProposalService.mark_failed`), **bắt buộc dùng `retime_revision.model_dump()` (Python mode)** — **TUYỆT ĐỐI không dùng `mode="json"`** — để `expires_at` được lưu là **BSON Date** thay vì BSON String (nếu lưu String thì mọi truy vấn `$gt: now` / `$lte: now` sẽ âm thầm trả về 0 kết quả).
- Trên `Proposal`: thêm `retime_revision: Optional[RetimeRevisionDoc] = None`.
- Trên `AssemblyRecovery`: giữ `previous_digest: str | None = None` chỉ để đọc tương thích ngược các document cũ đang tồn tại trong MongoDB, **không còn ghi giá trị mới nữa**.
- Trên `app/infrastructure/database.py` (`PROPOSAL_INDEXES`): bổ sung partial index nhẹ cho các truy vấn `retime_revision`:
  ```python
  IndexModel(
      [("user_id", 1), ("thread_id", 1), ("created_at", -1), ("_id", -1)],
      name="idx_proposal_thread_retime",
      partialFilterExpression={"retime_revision.expires_at": {"$type": "date"}},
  )
  ```
  *(Dùng `{"$type": "date"}` thay vì `$exists: True` để loại bỏ các document có `retime_revision: None` khỏi index.)*

#### B. Vòng đời 4 bước của `retime_revision` trên MongoDB

1. **Tạo mới (Atomic trong cùng Mongo transaction của nút bấm):**
   - Trong `orchestrator/decide.py`:
     - **`apply_decision._write(session)`:** Đọc `current = await ProposalService(db).get(user, pending.id, thread_id=thread_id, session=session)` bất cứ khi nào `require_pending or label == "change"` (không chỉ khi `require_pending=True`, để `apply_decision(..., label="change")` gọi trực tiếp trong test vẫn có đủ `Proposal` gồm `recovery.request.next_requests` và `target_snapshot`). Khi `label == "change"` và `current is not None and current.kind != "cancel"`, dựng `rev = build_retime_revision(current, queue, expires_at=ensure_aware(asked_at) + timedelta(minutes=30))` và truyền vào `ProposalService(db).supersede(..., retime_revision=rev, session=session)`.
     - **`_record_failure(...)`:** Bổ sung tham số `asked_at: datetime` (truyền từ `apply_decision`). Khi `slot_taken and proposal is not None and proposal.kind != "cancel"`, dựng `rev = build_retime_revision(proposal, queue, expires_at=ensure_aware(asked_at) + timedelta(minutes=30))` và truyền vào `ProposalService(db).mark_failed(..., retime_revision=rev, session=session)`.
   - `ProposalService.supersede` và `ProposalService.mark_failed` truyền `{"retime_revision": retime_revision.model_dump()}` (Python mode, BSON Date) vào `ProposalRepository.transition(...)` → ghi `status` mới **và** `retime_revision` trong **cùng 1 lệnh `update_one`** nằm trong **cùng Mongo transaction** với `ledger.set_decision(turn_id, outcome, session=session)`.
   - **Hệ quả:** Atomic 100% — dù server crash ngay sau transaction và trước khi LangGraph lưu checkpoint, `retime_revision` vẫn còn nguyên vẹn trong MongoDB.

2. **Đọc ngữ cảnh đang mở & Tiêu thụ atomic (`cutoff = asked_at`, Transaction, `$type: "object"`):**
   - **`ProposalService.active_retime_revision(user: User | str, *, thread_id: str, now: datetime, turn_id: str | None = None) -> Optional[RetimeRevisionDoc]`:**
     - `now = ensure_aware(now)`.
     - Truy vấn trên `proposals` thuộc `(user_id, thread_id)` với:
       - `"status": {"$in": ["superseded", "failed"]}`
       - `"retime_revision": {"$type": "object"}` *(chặn document có `retime_revision: None` / thiếu trường)*
       - `"retime_revision.expires_at": {"$gt": now}` *(áp dụng cho **cả hai** nhánh `turn_id is None` và `turn_id is not None` để không bao giờ match bản ghi đã hết hạn!)*
       - Điều kiện tiêu thụ:
         - Nếu `turn_id is None`: `"retime_revision.consumed_at": None`
         - Nếu `turn_id is not None`: `"$or": [{"retime_revision.consumed_at": None}, {"retime_revision.consumed_by_turn_id": turn_id}]`
       - Sắp theo `[("created_at", -1), ("_id", -1)]`, trả về `proposal.retime_revision` của bản ghi đầu tiên.
   - **Tiêu thụ atomic trong `ProposalService.create_from_intent(...)`:**
     - Bổ sung tham số tùy chọn `asked_at: datetime | None = None` (mặc định dùng `now = now_utc()`); tính `cutoff = ensure_aware(asked_at or now)` để đồng bộ mốc thời gian với `turn_entry` và `submit_proposal` (tránh lỗi lệch đồng hồ khi LLM gọi mất vài giây vượt qua ranh giới 30 phút!).
     - Chạy `repo.insert(..., session=session)` **và** `repo.consume_active_retime(user_id, thread_id=thread_id, now=now, cutoff=cutoff, turn_id=commit_turn_id, exclude_id=inserted.id, session=session)` trong **cùng 1 MongoDB transaction (`with_transaction`)**, bắt `DuplicateKeyError` bên ngoài `with_transaction` để xử lý idempotent `by_assembly_key` / `PendingProposalConflict`.
       - Nếu `insert` bị `DuplicateKeyError` (`PendingProposalConflict`): transaction abort sạch → **không phá hủy `retime_revision` đang mở**.
       - Nếu `insert` thành công: `consume_active_retime` chắc chắn commit cùng lúc → **không bao giờ có cửa sổ crash tạo zombie `retime_revision`**.
     - Filter của `consume_active_retime` (`update_many`):
       ```python
       {
           **_scope(user_id, thread_id),
           "_id": {"$ne": exclude_id},
           "retime_revision": {"$type": "object"},
           "retime_revision.consumed_at": None,
           "retime_revision.expires_at": {"$gt": cutoff},
       }
       ```
       *(Chỉ tiêu thụ bản ghi còn hạn `> cutoff` và có `retime_revision` là BSON object — không bao giờ đụng tới bản ghi đã hết hạn đang chờ báo rớt, và không bao giờ gặp `WriteError` trên `retime_revision: None`!)*

3. **Bảo toàn `retime_revision` trong cùng 1 lượt đa-proposal & Option B drop-and-tell (`turn_id` trong `SnapshotHolder`):**
   - Bổ sung `turn_id: str | None = None` vào `SnapshotHolder.__init__` và `load_snapshot(...)` (truyền từ `turn/run.py:_build_turn` và graph harness).
   - Bổ sung trường schema:
     - `PendingView` (`app/agents/salon/shared/schemas.py`): thêm `next_requests: list[dict] = Field(default_factory=list)` (điền trong `pending_view(proposal)` từ `proposal.recovery.request.get("next_requests") or []`).
     - `TurnSnapshot` (`app/agents/salon/shared/context.py`): thêm `retime_revision: Optional[RetimeRevisionDoc] = None`.
   - Trong `load_snapshot`'s `asyncio.gather(...)`, **luôn gọi `proposals.active_retime_revision(user, thread_id=thread_id, now=asked_at, turn_id=turn_id)`** (không đi đường tắt qua `proposals.latest(...)`).
   - Nhờ vậy, trong một lượt `T8` có nhiều lệnh gọi tool liên tiếp (vd `propose_book` tạo `prop_2` và gọi `holder.mark_stale()`, sau đó Orchestrator gọi `appointment_task` hoặc `propose_move` cho lịch cũ, hoặc `verify_reply` chạy retry/fallback):
     - Cả `load_snapshot`, `submit_proposal`, `verify_reply`, lẫn `code_fallback_reply` đều thấy đúng `prop_1.retime_revision` nhờ `consumed_by_turn_id == T8` (và `expires_at > asked_at`).
     - Sang lượt `T9` (`turn_id != T8`), `consumed_at != None` nên `prop_1.retime_revision` biến mất vĩnh viễn, kể cả nếu `prop_2` sau đó bị từ chối.

4. **Hết hạn sau 30 phút & Báo rớt bền vững (`dropped_reported`):**
   - Trong `turn_entry` (lượt gõ chữ): gọi 1 hàm duy nhất `drops = await proposals.expire_and_collect_unreported_drops(user, thread_id=ctx.thread_id, now=ctx.asked_at)`:
     1. `expire_pending` cho các proposal `pending` quá hạn (`expires_at <= now`).
     2. Gom các proposal `expired` có `recovery.request.next_requests.0` và `recovery.dropped_reported != True`.
     3. Gom các proposal `status in ("superseded", "failed")` có `"retime_revision": {"$type": "object"}`, `"retime_revision.consumed_at": None`, `"retime_revision.expires_at": {"$lte": now}`, `"retime_revision.dropped_reported": {"$ne": True}`.
   - `turn_entry` chuyển từng `RetimeRevisionDoc` hết hạn sang dict qua `.to_context_dict()` (kèm `*rev.next_requests`) trước khi truyền vào `format_expired_drop_notice(...)`, rồi lưu `dropped_notices`, `dropped_proposal_ids`, `dropped_retime_proposal_ids` vào state tạm của lượt.
   - Sau khi `turn/run.py` publish câu trả lời (cả nhánh chạy bình thường ở `_execute` lẫn nhánh recovery `_unpublished`), gọi `await ProposalService(db).mark_drops_reported(user, thread_id=thread_id, proposal_ids=..., retime_proposal_ids=...)` để đặt `recovery.dropped_reported = True` và `retime_revision.dropped_reported = True` trên MongoDB.
   - **Quan trọng:** Chế độ `turn_entry(prepare_only=True)` **không** được reset `decision_status`, `dropped_proposal_ids`, `dropped_retime_proposal_ids` để recovery sau `prepare_only` luôn giữ đủ ID cần đánh dấu đã báo.

---

#### C. `SalonState`, `SalonGraphState` & Hợp đồng có kiểu (Mục 3.1 + 3.4)

Xóa **7 trường** khỏi Checkpoint:
- ❌ `booking_intent`
- ❌ `booking_committed_turn_id`
- ❌ `booking_commit_result`
- ❌ `booking_control_result`
- ❌ `pending_outcome`
- ❌ `retime_revision`
- ❌ `pending_decided`

Định nghĩa **1 nơi duy nhất** trong `app/agents/salon/booking/contracts.py` (không lặp lại) rồi import sang `app/agents/salon/orchestrator/state.py` (đúng chiều `orchestrator → booking`):

```python
# app/agents/salon/booking/contracts.py
EntryRoute = Literal["orchestrator", "decision", "prepare_approval", "__end__"]
VerifyRoute = Literal["retry", "done"]
DecisionRoute = Literal["prepare_approval", "__end__"]
DecisionStatus = Literal["decided", "stale", "invalid_action"]


class ApprovalAction(TypedDict):
    action: Literal["approve", "reject", "change_time"]
    label: str


class ApprovalPayload(TypedDict):
    type: Literal["booking_proposal"]
    proposal_id: str
    kind: Literal["book", "move", "cancel"]
    expires_at: str
    actions: list[ApprovalAction]
    summary: str
```

```python
# app/agents/salon/orchestrator/state.py
class SalonState(AgentState[dict]):
    """Per-turn controls; conversation messages are the only cross-turn memory."""

    turn_id: NotRequired[str]
    turn_kind: NotRequired[Literal["typed", "button"]]
    verify_retries: NotRequired[int]
    dropped_notices: NotRequired[list[str]]
    dropped_proposal_ids: NotRequired[list[str]]
    dropped_retime_proposal_ids: NotRequired[list[str]]
    last_customer_at: NotRequired[Optional[str]]
    # Ephemeral UI projection built fresh from Mongo in prepare_approval before interrupt().
    proposal_interrupt_payload: NotRequired[Optional[ApprovalPayload]]


class SalonGraphState(SalonState):
    messages: list
    prepare_only: NotRequired[bool]
    prepared_turn_id: NotRequired[Optional[str]]
    resume_turn_id: NotRequired[Optional[str]]
    resume_request: NotRequired[Optional[dict]]
    decision_action: NotRequired[Optional[Literal["approve", "reject", "change_time"]]]
    decision_target: NotRequired[Optional[str]]
    decision_status: NotRequired[Optional[DecisionStatus]]
    entry_route: NotRequired[EntryRoute]
    verify_route: NotRequired[VerifyRoute]
    decision_route: NotRequired[DecisionRoute]
```

*(Tương thích ngược checkpoint cũ: LangGraph `StateGraph(SalonGraphState)` tự bỏ qua các khóa cũ không còn khai báo như `booking_intent` khi nạp checkpoint cũ; mọi trường còn lại là JSON thuần tương thích 100% với `JsonPlusSerializer(allowed_msgpack_modules=None)`.)*

---

#### D. Tách gọn gói `app/agents/salon/booking/` (Xóa `reconcile`, `replay_turn`, `BookingIntentController`)

Thay thế `booking/lifecycle.py` (1.122 dòng) + `booking/controller.py` (169 dòng) bằng 3 module gọn, 1 trách nhiệm mỗi file:

1. **`app/agents/salon/booking/contracts.py`** *(nguồn duy nhất cho mọi kiểu hợp đồng booking)*:
   - `BookingKind`, `BookingAsk`, `QueuedBookingRequest`, `RetimeRevision`, `ProposalInterruptResume`, `EntryRoute`, `VerifyRoute`, `DecisionRoute`, `DecisionStatus`, `ApprovalAction`, `ApprovalPayload`.
   - `@dataclass` / `BaseModel` cho biên hàm Python (không lưu vào checkpoint): `PromotionResult(next_proposal, failures, outcome)` và `DecisionResult(status, outcome, next_proposal)`.

2. **`app/agents/salon/booking/queue.py`** *(thuần Mongo + thuần Python, không biết `SalonState` hay `graph`)*:
   - `day_moment(day_str: str) -> dict` *(dời từ `controller.py` để cả `queue.py` và `submit.py` cùng dùng)*.
   - `build_retime_revision(proposal: Proposal, queue: list[dict], *, expires_at: datetime) -> RetimeRevisionDoc`: dựng bản ghi `RetimeRevisionDoc` từ `proposal`.
   - `missing_fields(request: dict) -> list[str]` và `request_key(request: dict, user: User, thread_id: str) -> str | None`.
   - `promote_next_requests(db, user, *, thread_id: str, proposal: Proposal, outcome: PendingOutcome, asked_at: datetime, holder: SnapshotHolder, ledger: TurnLedger, turn_id: str) -> PromotionResult`:
     - **Điều kiện chạy:** Chỉ promote khi `proposal.recovery is not None` và `outcome.outcome in ("approved", "rejected") or (outcome.outcome == "failed" and outcome.reason != "slot_taken")`.
     - Lấy `queue = list(proposal.recovery.request.get("next_requests") or [])`; nếu rỗng trả ngay `PromotionResult(None, [], outcome)`.
     - Tính hạn mới cho phần tử được promote: `fresh_deadline = (ensure_aware(asked_at) + timedelta(minutes=30)).isoformat()` *(giữ đúng hành vi hiện tại ở `controller.py:158` — **không** loại bỏ mục hàng chờ theo `head["expires_at"]` cũ sau khi vừa trải qua lượt `change_time`!)*.
     - **Thuật toán 2 lượt (2-pass) chống trùng & chống mất `PromotionFailure` tuyệt đối khi crash replay:**
       - **Pass 1 (Idempotency scan — chỉ đọc):** Duyệt `idx, item` trong `queue`:
         - Tính `key = request_key(item, user, thread_id)`. Nếu `key is None` thì bỏ qua bước tra `assembly_key` (tránh khớp nhầm `assembly_key: None` của document cũ!).
         - Gọi `existing = await proposals.find_by_assembly_key(user, key, thread_id=thread_id)`. Nếu có, chuẩn hóa qua `existing = await proposals.get(user, str(existing.id), thread_id=thread_id)`:
           - Nếu `existing.status == "pending"`: đây chính là card đã được promote trước lúc crash! Đặt `next_proposal = existing`. Nếu `not outcome.promotion_failures`, chạy kiểm tra chỉ-đọc `queue[:idx]` để khôi phục đủ danh sách `failures` của các mục đứng trước `idx`, rồi **thoát sang bước ghi ledger cuối hàm** (không `return` sớm bỏ qua `ledger.set_decision`!).
           - Nếu `existing.status in {"approving", "approved", "rejected", "superseded", "expired", "failed"}`: hàng chờ đã đi tiếp ở lượt sau → trả ngay `PromotionResult(None, [], outcome)` (tuyệt đối không promote lại!).
       - **Kiểm tra an toàn đề xuất đang sống:** Nếu Pass 1 không thấy `next_proposal`, gọi `live = await proposals.get_outstanding(user, thread_id=thread_id)`. Nếu đã có proposal `pending`/`approving` khác đang mở trong thread → trả `PromotionResult(None, [], outcome)` không chèn đè.
       - **Pass 2 (Promote mục hợp lệ đầu tiên — chỉ chạy khi Pass 1 chưa thấy `next_proposal`):** Duyệt `idx, raw_head` trong `queue`:
         - Làm mới `head = {**deepcopy(raw_head), "expires_at": fresh_deadline}`, `remaining = [{**deepcopy(q), "expires_at": fresh_deadline} for q in queue[idx + 1:]]`.
         - Kiểm `asks = missing_fields(head)` → thiếu thì thêm `PromotionFailure(reason=f"missing_{asks[0]}")`, `continue`.
         - Gọi `checked = await ProposalValidator(db).validate(user, head, asked_at=asked_at)` → `invalid` thì thêm `PromotionFailure`, `continue`.
         - Hợp lệ → gọi `proposals.create_from_intent(user, thread_id=thread_id, intent=head, validated=checked, recovery={"request": {**head, "next_requests": remaining}, "commit_turn_id": None, "dropped_reported": False}, asked_at=asked_at)` (bắt `PendingProposalConflict` phòng thủ, gọi `holder.mark_stale()`), gán `next_proposal`, `break`.
       - **Bước cuối hàm (chạy chung cho cả Pass 1 & Pass 2):** Nếu `failures` khác rỗng và `not outcome.promotion_failures`: cập nhật `outcome = outcome.model_copy(update={"promotion_failures": failures})` và lưu `await ledger.set_decision(turn_id, outcome)`.
       - Trả `PromotionResult(next_proposal=next_proposal, failures=failures, outcome=outcome)`.
   - `format_expired_drop_notice(items, *, address, catalog_names)` và `evaluate_option_b_drop_notice(retime_revision, messages, *, turn_id, address, catalog_names)`.

3. **`app/agents/salon/booking/submit.py`** *(hàm độc lập `submit_proposal`, không còn class `_Lifecycle`)*:
   - Giữ nguyên 100% logic grounding (Check 0..Check 7).
   - **Bảo toàn 4 bất biến quan trọng:**
     1. **0 `await` trước khi lấy `lock`:** `await proposals.active_retime_revision(user, thread_id=thread_id, now=asked_at, turn_id=turn_id)` chạy **bên trong `_critical()`** (sau khi vào `async with lock`) để các lệnh gọi song song `propose_*` không vượt mặt nhau.
     2. **Check 1 dùng `proposals.get_outstanding(...)`** (chặn cả `"pending"` lẫn `"approving"` từ lượt trước, không dùng `get_live_pending`).
     3. **Dùng `turn_openers` từ `app.agents.salon.shared.artifacts`** (xóa import lén `orchestrator.middleware.turns`).
     4. **0 `.repo.`:** khởi tạo `proposals = ProposalService(db)` và `appts = AppointmentService(db)` (xóa `self.proposals.repo.collection.database`), truyền `asked_at=asked_at` vào `proposals.create_from_intent(...)` và gọi `proposals.append_next_request(...)`.

4. **Xóa hẳn** `booking/controller.py` và `booking/lifecycle.py`.

---

#### E. Luồng chạy mới trong `orchestrator/graph.py`, `orchestrator/decide.py`, `orchestrator/verify.py`, và `turn/run.py`

1. **`turn_entry` (`orchestrator/graph.py`):**
   - `prepare_only=True`: hỏi `await proposals.get_live_pending(user, thread_id=ctx.thread_id)` → `entry_route="prepare_approval"` nếu có, ngược lại `END`. **Giữ nguyên** `decision_status`, `dropped_proposal_ids`, `dropped_retime_proposal_ids` (không reset khi chỉ chạy `prepare_only`).
   - Lượt thông thường: reset các trường tạm của lượt (`verify_retries=0`, `verify_route="done"`, `decision_route="prepare_approval"`, `decision_status=None`, `dropped_notices=[]`, `dropped_proposal_ids=[]`, `dropped_retime_proposal_ids=[]`, `proposal_interrupt_payload=None`). Nếu lượt gõ chữ: gọi `drops = await proposals.expire_and_collect_unreported_drops(user, thread_id=ctx.thread_id, now=ctx.asked_at)` → tra tên dịch vụ qua `ServiceCatalogService(db).find_by_ids(...)` → dựng `dropped_notices`, `dropped_proposal_ids`, `dropped_retime_proposal_ids`.

2. **`decision` (`orchestrator/graph.py`) & `decide_and_advance` (`orchestrator/decide.py`):**
   - Trong `apply_decision._write`: khi `require_pending and outcome.outcome == "not_approvable"` thì **không** gọi `ledger.set_decision` (đồng nhất ở mọi nhánh `approve`/`reject`/`change`/`_record_failure`, tránh ghi nhầm `not_approvable` vào ledger khi chạy đua đóng thẻ).
   - Trong `decide_and_advance`: kiểm tra `if not proposal_id` và `ensure_aware(proposal.created_at) >= ensure_aware(asked_at)` → trả `DecisionResult(status="stale")`.
   - Trong node `decision`:
     - **Nhánh 1 — Crash replay (`record = await ledger.decision_for_turn(...)` khác `None`):**
       - Nếu `record.decision.proposal_id != target` **hoặc** `record.decision.outcome == "not_approvable"`: trả `BUTTON_STALE_REPLY`, `decision_status="stale"`, `decision_route=END`.
       - Đọc `proposal = await proposals.get(user, record.decision.proposal_id, thread_id=ctx.thread_id)`. Nếu `proposal is not None`, gọi `promo = await promote_next_requests(...)` (idempotent!) và lấy `outcome = promo.outcome`; ngược lại giữ `outcome = record.decision`.
       - Dựng câu trả lời tiếng Việt → trả `decision_status="decided"`, `decision_route="prepare_approval"`.
     - **Nhánh 2 — Lượt bấm nút mới (`record is None`):**
       - Gọi `res = await decide_and_advance(...)`:
         - `invalid_action` → `"Đề xuất hủy lịch chỉ có thể xác nhận hoặc từ chối."`, `decision_status="invalid_action"`, `decision_route="prepare_approval"`.
         - `stale` → `BUTTON_STALE_REPLY`, `decision_status="stale"`, `decision_route=END`.
         - `decided` → câu xác nhận / câu hỏi chọn giờ mới, `decision_status="decided"`, `decision_route="prepare_approval"`.
   - Conditional edge từ `decision`: `lambda state: state.get("decision_route", "prepare_approval")`.

3. **`prepare_approval` (`orchestrator/graph.py`):**
   - Hỏi `proposal = await proposals.get_live_pending(user, thread_id=ctx.thread_id)`.
   - Không có → `{"proposal_interrupt_payload": None, "resume_request": None, "decision_target": None}`.
   - Có → `snames = await proposals.resolve_service_names(proposal)` → `{"proposal_interrupt_payload": approval_payload(proposal, service_names=snames), "resume_request": None, "decision_target": None}`.

4. **`turn/run.py`:**
   - `_build_turn`: truyền `turn_id=turn_id` vào `SnapshotHolder(db, user, asked_at=asked_at, thread_id=thread_id, turn_id=turn_id)`.
   - `_final_answer`: dùng `state.get("decision_status") == "stale"` thay `booking_control_result`.
   - `_fallback`: dùng `ProposalService(turn.db).get_live_pending(turn.user, thread_id=turn.thread_id)` và bỏ kiểm `state.get("pending_outcome")` thừa.
   - `_checkpoint_answer`: bỏ `reconcile(...)`. Khi `record.get("decision")` tồn tại:
     - Nếu `receipt.outcome == "not_approvable"`: trả `_Answer(BUTTON_STALE_REPLY.format(address=address), "code", "stale_button")`.
     - Nếu `original_gate or unfinished`: đọc `proposal = await proposals.get(...)`; nếu `proposal is not None` gọi `promo = await promote_next_requests(...)` và lấy `receipt = promo.outcome`; cập nhật `messages` + `turn_id` + `decision_status="decided"` qua `aupdate_state(..., as_node="orchestrator")` rồi chạy `ainvoke({"prepare_only": True})`.
   - `_mark_dropped_reported` (gọi ở cả `_execute` và `_unpublished`): gọi `ProposalService(db).mark_drops_reported(user, thread_id=thread_id, proposal_ids=..., retime_proposal_ids=...)`.

5. **`orchestrator/middleware/context.py`, `orchestrator/tools.py`, `orchestrator/verify.py`:**
   - `context.py`: đọc `pending_next_requests = snapshot.pending.next_requests if snapshot.pending else []` và `retime_revision = snapshot.retime_revision.to_context_dict() if snapshot.retime_revision else None` từ `snapshot` (đã nạp qua `holder.current()` với `turn_id`).
   - `tools.py`: `appointment_task` đọc `active_rev` từ `(await holder.current()).retime_revision`; `propose_book`/`propose_move`/`propose_cancel` gọi `submit_proposal(...)` không còn truyền `retime_revision` hay `previous_digest`.
   - `verify.py`:
     - `_live_pending(db, context)` gọi `ProposalService(db).get_live_pending(context.user_id, thread_id=context.thread_id)`.
     - Cả **`verify_reply`** lẫn **`code_fallback_reply`** (dùng bởi `verify_reply`, `ContentFilterMiddleware`, `HistorySummaryMiddleware`, `turn/run.py:_fallback`) đều gọi `rev_doc = await ProposalService(db).active_retime_revision(context.user_id, thread_id=context.thread_id, now=context.asked_at, turn_id=context.turn_id)` và truyền `rev_doc.to_context_dict() if rev_doc else None` vào `_resolve_service_info` và `evaluate_option_b_drop_notice`.
     - `verify_reply` truyền `pending_outcome=rec.decision.model_dump(mode="json") if (rec and rec.decision) else None` vào `verify_reply_truth`.

---

### 3.2 Mục 3.2: Gỡ sạch 3 vòng phụ thuộc trong `app/agents/salon/`

1. **Di chuyển `TurnLedger`:**
   - Chuyển `app/agents/salon/turn/ledger.py` → `app/agents/salon/shared/ledger.py`, xóa `app/agents/salon/turn/ledger.py`.
   - Cập nhật toàn bộ import sang `app.agents.salon.shared.ledger` ở tất cả các thư mục: `app/`, `tests/`, **`evals/runner.py`**, và **`scripts/test_live_10_turns.py`**.
2. **Xóa import ngược từ `booking/` lên `orchestrator/`:**
   - `booking/submit.py` dùng `turn_openers` từ `app.agents.salon.shared.artifacts`, không import `orchestrator.*`.
3. **Đồ thị phụ thuộc đích (100% 1 chiều, 0 vòng):**
   ```
   turn  ──→  orchestrator  ──→  booking    ──→  shared
                            ──→  subagents  ──→  shared
                            ──→  guard      ──→  shared
                            ──→  memory     ──→  shared
   ```
4. **Hàng rào tự động (`tests/salon/test_architecture_fence.py`):** Quét AST khẳng định vĩnh viễn 0 vòng import giữa các gói con trong `app/agents/salon/` và 0 import ngược tầng.

---

### 3.3 Mục 3.3: Xóa sạch toàn bộ `.repo.` / `.repository.` / `*Repository(` bypass trong `app/agents/salon/`

Bổ sung các method có tên nghiệp vụ rõ ràng ở 4 service hiện có (không thêm service mới; các hàm đọc/đánh dấu của `ProposalService` nhận `user: User | str` để phục vụ cả nơi chỉ có `context.user_id`):

| Service | Method bổ sung | Thay thế cho các lời gọi bypass hiện tại |
|---|---|---|
| `ServiceCatalogService` (`app/services/service_catalog.py`) | `find_by_ids(ids: Sequence[str]) -> dict[str, Service]` *(fail-soft, không ném lỗi với id đã xóa)* | 6 chỗ `catalog.repo.find_by_ids(...)` |
| `AppointmentService` (`app/services/appointment.py`) | `get_by_id(appointment_id: str, *, session=None) -> Optional[Appointment]` | 5 chỗ `appts.repo.get_by_id(...)` |
| `ConversationThreadService` (`app/services/conversation_thread.py`) | `owned(user_id, thread_id)`, `open_automatic(...)`, `touch(thread_id, last_turn_at=...)` | 5 chỗ `threads.repository.*` & `ConversationThreadRepository` trong `turn/run.py` |
| `ProposalService` (`app/services/proposal.py`) | `get_live_pending`, `get_outstanding` *(chuẩn hóa qua `self.get(...)` để tự chuyển `pending` quá hạn / `approving` treo >60s trước khi trả `None`)*, `get_owned_raw`, `find_by_commit_turn`, `find_by_assembly_key`, `append_next_request`, `active_retime_revision`, `expire_and_collect_unreported_drops`, `mark_drops_reported`, `resolve_service_names`; mở rộng `create_from_intent(asked_at=...)`, `supersede(retime_revision=...)`, `mark_failed(retime_revision=...)` | Toàn bộ 15 chỗ `proposals.repo.*` & `ProposalRepository(db).*` trong `graph.py`, `verify.py`, `turn/run.py`, `booking/` |

- **Ngoại lệ duy nhất giữ nguyên:** `UserRepository(db).set_self_address(...)` ở `orchestrator/tools.py:277` (chưa có `UserService`). `test_architecture_fence.py` khóa cứng: **0 `.repo.` / `.repository.`** và **0 `ProposalRepository` / `ConversationThreadRepository` / `AppointmentRepository` / `ServiceRepository`** trong `app/agents/salon/`.

---

## 4. Cập nhật Write Fence, Scripts & Kiểm chứng

### 4.1 Cập nhật `tests/test_write_fence.py`
Giữ nguyên 100% nguyên tắc Write Fence với tên receiver chính xác (khớp set equality tại dòng 43 & 48):
- `ALLOWED`:
  - `("app/agents/salon/booking/submit.py", "proposals", "create_from_intent")`
  - `("app/agents/salon/booking/submit.py", "proposals", "append_next_request")`
  - `("app/agents/salon/booking/queue.py", "proposals", "create_from_intent")`
  - `("app/agents/salon/orchestrator/decide.py", "ProposalService(db)", "approve")` *(giữ nguyên văn receiver `ProposalService(db)`)*
  - `("app/agents/salon/turn/run.py", "previous.task", "cancel")`
  - `("app/agents/salon/turn/run.py", "running.task", "cancel")`
- `test_services_approve_is_the_only_appointment_writer_in_the_proposal_module` giữ nguyên không đổi.

### 4.2 Các file script / eval / test cần cập nhật đồng bộ
- `scripts/smoke_native_booking.py` & `tests/salon/turn/test_native_booking_flows.py`: bỏ assert `booking_commit_result` / `booking_committed_turn_id`, kiểm tra trực tiếp `proposal_interrupt_payload["proposal_id"]` và document trên MongoDB (`recovery.commit_turn_id`).
- `evals/runner.py` & `scripts/test_live_10_turns.py`: cập nhật import `LEDGER_COLLECTION` sang `app.agents.salon.shared.ledger`.
- `tests/test_proposal_validator.py`: bỏ import `BookingIntentController`, dùng `booking.queue.missing_fields` và kiểm tra trực tiếp đầu ra `ProposalValidator`.
- Nhóm test salon booking/orchestrator/turn (~11 file): chuyển từ assert dict trung gian cũ sang kiểm chứng hành vi thực tế trên MongoDB + `SalonGraphState` mới.

### 4.3 Ma trận kiểm thử bắt buộc (Offline, 0 chi phí LLM)
1. **Cách A (`retime_revision` trên MongoDB):**
   - `supersede` (*Chọn giờ khác*, cả `require_pending=True` và `False`) và `mark_failed(..., slot_taken=True)` ghi `retime_revision` với `expires_at` là **BSON Date** atomic cùng `salon_turns.decision`.
   - Xóa sạch collection `checkpoints` giữa lúc đang ở chế độ *Chọn giờ khác* → lượt sau khách gõ *"14h nhé"* vẫn đọc được `retime_revision` từ Mongo và tạo card đúng dịch vụ/ngày.
   - `create_from_intent` gặp `PendingProposalConflict` không phá hủy `retime_revision` đang mở; `create_from_intent` thành công thì consume `retime_revision` còn hạn trong cùng transaction, không bao giờ consume nhầm bản ghi đã hết hạn.
   - Multi-proposal trong cùng lượt `T8` (tạo `prop_2` rồi gọi `appointment_task` / `propose_move` / `verify_reply` / `code_fallback_reply`): tất cả vẫn thấy `prop_1.retime_revision` qua `consumed_by_turn_id == T8`, phát đúng Option B drop notice (không lặp), và lượt `T9` không còn thấy nữa.
   - Quá hạn 30 phút: `expire_and_collect_unreported_drops` gom đủ `[retime_revision, *next_requests]`, `mark_drops_reported` chặn lặp ở cả luồng thường và `_unpublished`; crash trước publish thì lượt sau vẫn báo không bị mất.
2. **Queue Promotion & Crash Replay (`booking/queue.py` + `graph.py` + `turn/run.py`):**
   - Crash sau Mongo commit `approve`/`reject` trước khi promote Card #2 → replay promote Card #2 đúng 1 lần.
   - Crash sau khi `item_A` fail (`PromotionFailure`) + `item_B` tạo `prop_2` nhưng trước `ledger.set_decision` → replay nhận diện `prop_2` qua Pass 1, khôi phục `PromotionFailure` của `item_A` (chỉ-đọc, không chèn lại kể cả khi `item_A` vừa hết kẹt giờ!) và ghi đủ vào `salon_turns.decision`.
   - `change_time` kéo dài vượt `T1 + 30m` rồi duyệt Card #1 → Card #2 vẫn được promote bình thường với hạn mới `asked_at + 30m` (không bị rớt âm thầm).
   - Race `not_approvable` khi `require_pending=True` không ghi vào `salon_turns`, trả đúng `BUTTON_STALE_REPLY` và `ended_by="stale_button"`.
   - Checkpoint cũ còn khóa `booking_intent` nạp lại mượt mà; roundtrip `SalonGraphState` qua `make_serde()` (`JsonPlusSerializer(allowed_msgpack_modules=None)`) đạt 100%.
3. **Cổng kiểm chứng toàn repo:**
   - `pytest tests/salon/test_architecture_fence.py tests/test_write_fence.py tests/test_regex_budget.py tests/salon/test_prompts.py`
   - Toàn bộ bộ test backend `pytest -q` (tuần tự trên `chatbot_test_db`), `ruff check app/ tests/`, và `scripts/eval_langfuse.py validate`.
   - Live Azure eval (`20` kịch bản) chỉ chạy sau khi anh xác nhận.
