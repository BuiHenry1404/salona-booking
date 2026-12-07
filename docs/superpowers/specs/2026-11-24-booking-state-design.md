# Native Orchestrator HITL, booking state và ba subagent stateless

Ngày 24/11/2026. Viết lại ngày 26/11/2026 sau khi kiểm chứng bằng spike gọi model API thật.

Đây là spec authoritative cho booking agent. Spec này thay phần “việc dở”, booking state, Proposal validation/creation,
Proposal confirmation và câu hỏi chen của `2026-11-23-agent-loop-design.md`. Khi hai tài liệu khác nhau, tài liệu
này thắng.

Các bất biến an toàn từ thiết kế cũ vẫn giữ nguyên 100%:

- lịch chiếm khung cố định `settings.booking_slot_minutes` (hiện là 60 phút);
- `slot_keys` + partial unique index `{status: "booked"}` là hàng rào conflict cuối;
- chỉ `apply_decision` được đi tới `ProposalService.approve`;
- `apply_decision` và `salon_turns` nằm trong cùng Mongo transaction;
- AST Write Fence tiếp tục chặn đường ghi Appointment trái phép;
- factual validators `unknown_time`, `unknown_price`, `wrong_service`, `machine_time`, `foreign_script` không bị
  nới lỏng.

Spike `scripts/native_interrupt_spike.py` đã chứng minh flow chính với model API thật và native LangGraph
`interrupt()`. Spike chỉ là bằng chứng kiến trúc: nó dùng fixture + `InMemorySaver`, không phải production code và
không thay các release gate ở §14.

## 1. Intent

Hệ thống giữ kiến trúc **1 Orchestrator + 3 specialist agents**:

- Orchestrator nắm toàn bộ mạch chat, `booking_intent` và Proposal pending của thread.
- Orchestrator là agent loop thật: model tự reasoning, gọi một hoặc nhiều specialist tools, đọc kết quả rồi phát
  structured `TurnOutcome` cuối lượt.
- `service`, `appointment`, `shop_info` là các agent riêng nhưng stateless. Chúng chỉ giải quyết nhiệm vụ được giao,
  không sở hữu conversation state và không quyết định state transition.
- Outer `SalonGraph` bao quanh Orchestrator agent loop, là graph duy nhất sở hữu checkpointer và native HITL
  interrupt.

Mục tiêu là để khách có thể nói tự nhiên, kể cả hỏi chen khi đang đặt lịch hoặc đang có Proposal chờ, mà không làm
mất booking draft và không cho model tự bịa hard facts.

## 2. Goals, non-goals và anti-goals

### 2.1 Goals

1. Một `booking_intent` JSON duy nhất trong checkpoint theo `thread_id`; không còn bảng draft/session rời.
2. Orchestrator nhìn full chat history + neutral booking context, tự chọn đúng specialist và tự quyết định semantic
   transition cuối lượt.
3. Ba specialist luôn `checkpointer=False`, chỉ nhận `request` ngắn và không đọc lịch sử dài.
4. Hard facts chỉ đến từ successful domain ToolMessages hoặc MongoDB; model chỉ chọn short evidence refs.
5. Proposal được tạo/recover deterministic ở Mongo, sau đó outer graph mới phát native interrupt.
6. Câu hỏi chen resume interrupt bằng `action="message"`, được Orchestrator trả lời, rồi Proposal tiếp tục chờ bằng
   interrupt mới.
7. Nút Proposal (`Đồng ý/Chọn giờ khác/Không đặt` hoặc `Hủy lịch/Không hủy`) đi deterministic path, không gọi
   model.
8. Booking intent tự hết hiệu lực sau đúng 30 phút không hoạt động trong thread.

### 2.2 Non-goals

- Không thêm memory cho specialist.
- Không cho specialist gọi `interrupt()` hoặc cập nhật parent state.
- Không thay Proposal Mongo bằng interrupt checkpoint; hai thứ có vai trò khác nhau.
- Không dùng model summary làm service ID, ISO, target ID, Proposal ID, price hoặc TTL.
- Không giải quyết nhiều booking intent độc lập song song trong cùng thread; chỉ một current intent + queue tuần tự.
- Không thêm distributed lock toàn turn trong đợt này.

### 2.3 Anti-goals

- Không khôi phục `waiting_sessions`, `BookingDraft`, booking facts reducer, cursor hoặc `fold()`.
- Không ép ReplyPlan (`plan_missing`, `missing_question`, `repeat`).
- Không thêm vòng phạt `agent_pending`, `booking_pending` hoặc `tool_choice="required"`.
- Không khóa toàn bộ appointment specialist khi Proposal pending; inquiry availability/lịch hiện tại vẫn được phép.
- Không dùng prebuilt `HumanInTheLoopMiddleware` để cho người dùng sửa trực tiếp ISO/tool arguments.
- Không diễn giải `hold_slot` thành reservation bền hoặc Appointment đã được đặt.

## 3. Approaches

### 3.1 Đã bỏ: facts reducer + `fold()`

Subagent phát booking facts, reducer hợp nhất song song, cursor đánh dấu rồi `fold()` vào draft. Phương án này giữ
provenance tốt nhưng tạo quá nhiều lớp và làm state transition khó theo dõi. Orchestrator hiện đã có đủ context để
phát một quyết định semantic duy nhất cuối lượt, nên không dùng.

### 3.2 Đã bỏ: subagent/wrapper ghi parent state

Cho specialist trả `Command(update=booking_intent)` làm code ngắn hơn nhưng phá single-writer, gây xung đột khi
service và appointment chạy song song, đồng thời làm specialist chịu trách nhiệm conversation state. Không dùng.

### 3.3 Đã bỏ: interrupt bên trong appointment agent

Subgraph interrupt sẽ propagate lên parent và cả parent node lẫn subgraph node chạy lại khi resume. Điều này làm
side effects, history và ownership khó kiểm soát. Specialist vẫn stateless; HITL thuộc outer Orchestrator graph.

### 3.4 Chọn: Orchestrator `TurnOutcome` + deterministic controller + outer native interrupt

Orchestrator reasoning và gọi specialist trong agent loop. Structured `TurnOutcome` chỉ mô tả semantic intent và
tham chiếu evidence. `BookingIntentController` validate/apply đúng một lần. `ProposalValidator` kiểm lại toàn bộ dữ kiện
với DB rồi `ProposalService.create_from_intent` tạo Proposal idempotent. Outer graph checkpoint Proposal payload rồi mới
gọi `interrupt()`. Cách này giữ đúng 1+3, một state writer và native LangGraph lifecycle.

## 4. Ownership và graph topology

### 4.1 Checkpointer ownership

- Chỉ outer `SalonGraph` compile với `MongoDBSaver`.
- Outer graph gắn trực tiếp Orchestrator `create_agent(checkpointer=None)` làm compiled subgraph. Agent loop kế
  thừa `MongoDBSaver` để checkpoint từng superstep và stream tool events qua `astream_events`. Middleware và
  fallback khi timeout vẫn dùng các checkpoint này. `TurnStartMiddleware` dùng `broken_message_ids` dọn tool call dở.
- `service`, `appointment`, `shop_info` được dựng với `checkpointer=False`.
- Không specialist nào đọc/ghi `SalonState`, gọi `interrupt()` hoặc giữ continuation memory.

### 4.2 Ordinary turn

```text
HumanMessage
    -> turn_entry: reset turn fields, reconcile Mongo, apply semantic TTL
    -> Orchestrator create_agent loop
         sees: full messages + neutral booking_intent + pending Proposal projection
         tools:
           service_task(request)
           appointment_task(request)
           shop_info_task(request)
           decide_pending(...)       # deterministic control tool, không phải subagent
         -> final TurnOutcome
    -> TurnCommitMiddleware / BookingIntentController
    -> ProposalValidator (read-only DB checks)
    -> ProposalService.create_from_intent (idempotent Mongo write)
    -> FactualReplyGuard
    -> pending Proposal?
         no  -> END
         yes -> prepare_approval -> approval_gate -> interrupt()
```

### 4.3 Resume turn

```text
Command(resume={interrupt_id: {action: "message", ...}})
    -> approval_gate returns validated resume payload
    -> turn_entry: reset turn fields, reconcile Mongo, apply semantic TTL
    -> append exactly one trusted HumanMessage
    -> Orchestrator agent loop and normal reply path
    -> pending Proposal? (no -> END, yes -> prepare_approval -> new interrupt())

Command(resume={interrupt_id: {action: "approve|reject|change_time", ...}})
    -> approval_gate returns validated resume payload
    -> turn_entry: reset turn fields, reconcile Mongo, apply semantic TTL
    -> expired/terminal Proposal? (yes -> stale -> END)
    -> deterministic decision node
    -> apply_decision + BookingIntentController.after_decision
    -> END, collect new time, or next Proposal interrupt
```

`turn_entry` dùng chung cho ordinary và resumed turn. Sau khi `interrupt()` trả resume payload, entry reset
`booking_committed_turn_id`, `booking_commit_result`, `booking_control_result`, `guard_rewrites` và các turn-scoped
keys khác, rồi reconcile Mongo và áp semantic TTL bằng trusted `asked_at` trước khi route theo action (§9.4).

`change_time` trong sơ đồ chỉ có trong allowlist của Proposal `book|move`; Proposal `cancel` chỉ nhận
`approve|reject`.

Orchestrator agent loop và outer workflow không phải hai supervisors. Orchestrator là reasoning/controller model;
outer graph chỉ điều khiển persistence, deterministic commit, guard và HITL lifecycle.

## 5. State và schemas

State và checkpoint chỉ chứa JSON thuần. Thời gian dùng `{"iso": ..., "spoken": ...}`.

### 5.1 `SalonState`

```python
class SalonState(AgentState[dict]):
    booking_intent: NotRequired[Optional[dict]]
    last_customer_at: NotRequired[Optional[str]]

    # turn-scoped
    booking_committed_turn_id: NotRequired[Optional[str]]
    booking_control_result: NotRequired[Optional[dict]]
    booking_commit_result: NotRequired[Optional[dict]]

    # derived UI projection; không phải source of truth
    proposal_interrupt_payload: NotRequired[Optional[dict]]
```

Proposal thật vẫn nằm ở Mongo. `proposal_interrupt_payload` chỉ phục vụ UI/interrupt; mọi resume re-read Proposal
theo `(user_id, thread_id, proposal_id)`.

### 5.2 `booking_intent`

```python
{
    "intent_id": str,
    "kind": "book" | "move" | "cancel",
    "service_ids": list[str],  # move: [] nghĩa là giữ dịch vụ/thời lượng lịch đích
    "service_wanted": bool,
    "day": {"iso": str, "spoken": str} | None,
    "held": {"iso": str, "spoken": str} | None,
    "target_id": str | None,
    "previous_at": {"iso": str, "spoken": str} | None,
    "next_requests": list[dict],
    "status": "collecting" | "proposal_pending",
    "blocked_by_proposal_id": str | None,
    "asks": list[
        "service" | "day" | "time" | "which_appointment" | "part_of_day" | "week"
    ],
    "opened_turn_id": str,
    "progress_turn_id": str,
    "expires_at": str,
}
```

`intent_id` derive deterministic từ `user_id + thread_id + origin_turn_id + mutation_ordinal`. Queue giữ nguyên
ID khi promote. Retry cùng turn không sinh ID mới.

Mỗi phần tử `next_requests` là một `QueuedBookingRequest`, không phải `BookingMutationDict` chưa xử lý:

```python
class QueuedBookingRequest(TypedDict):
    intent_id: str
    kind: Literal["book", "move", "cancel"]
    service_ids: list[str]
    service_wanted: bool
    day: Optional[dict]
    held: Optional[dict]
    target_id: Optional[str]
    previous_at: Optional[dict]
    asks: list[str]
    opened_turn_id: str
    progress_turn_id: str
    expires_at: str
```

Queue item là snapshot đã resolve evidence và validate đầy đủ, không chứa `transition`, refs, nested queue,
`status` hoặc `blocked_by_proposal_id`. Khi promote, controller thêm envelope active
`next_requests=<phần còn lại>`, `status="collecting"`, `blocked_by_proposal_id=None`; không resolve lại refs cũ.

`missing(intent)` là hàm thuần:

- `book`: cần `held`; nếu `service_wanted=True` cần ít nhất một service ID;
- `move`: cần target, previous time và held; service mới là tùy chọn. `service_ids=[]` giữ nguyên dịch vụ và thời
  lượng của lịch đích, kể cả khi intent được park hoặc promote từ queue;
- `cancel`: cần target và previous time; không cần held.

`asks` do code derive; model và specialist không ghi.

### 5.3 Orchestrator `TurnOutcome`

```python
EvidenceRef = Annotated[
    str,
    Field(pattern=r"^(svc|day|hold|tgt)_[a-z0-9]{4,8}_[1-9][0-9]*$"),
]


class BookingMutationDict(TypedDict):
    transition: Literal["open", "continue", "replace"]
    kind: Literal["book", "move", "cancel"]
    service_wanted: bool
    service_action: Literal["keep", "set", "add", "clear"]
    service_refs: list[EvidenceRef]
    appointment_refs: list[EvidenceRef]


class BookingDecisionDict(TypedDict):
    action: Literal["keep", "apply", "clear"]
    mutations: list[BookingMutationDict]
    clear_reason: Optional[Literal["customer_cancelled", "customer_paused"]]


class TurnOutcomeDict(TypedDict):
    reply: str
    booking: BookingDecisionDict
```

Cross-field rules:

- `keep`: `mutations=[]`, `clear_reason=None`;
- `clear`: `mutations=[]`, `clear_reason` bắt buộc;
- `apply`: có ít nhất một mutation, `clear_reason=None`;
- mutation đầu dùng `open|continue|replace` theo active intent;
- `continue`: chỉ mutation đầu, cần active intent cùng kind;
- `replace`: chỉ mutation đầu; bỏ current intent rồi mở intent mới;
- mọi mutation sau bắt buộc `transition="open"`; code dựng một request trắng độc lập rồi enqueue, không kế thừa
  current intent hay queue item trước;
- `book`: `service_wanted=False` khi và chỉ khi `service_action="clear"`. Nếu khách muốn dịch vụ nhưng
  `service_task` trả `need_info` và chưa có `svc_*`, `open|replace` dùng `keep` với refs rỗng, khởi tạo
  `service_ids=[]` và derive `asks` có `service`;
- `move`: `service_wanted=False`, nhận `keep|set|add` theo §7.1;
- `cancel`: `service_wanted=False`, `service_action="clear"`, `service_refs=[]`;
- mỗi mutation nhận tối đa một successful `hold_*`.

Orchestrator dùng `ToolStrategy(TurnOutcomeDict)`. Kết quả hợp lệ là plain dict; internal response-format
AIMessage/ToolMessage bị strip trước khi lưu conversation history.

### 5.4 Native resume schema

```python
class ProposalInterruptResume(TypedDict):
    action: Literal["approve", "reject", "change_time", "message"]
    client_message_id: str
    message: NotRequired[str]  # bắt buộc và non-empty khi action="message"
```

Resume schema không nhận Proposal ID thay thế, service ID, ISO, target ID hoặc price.

## 6. Specialist contract

### 6.1 Public tools

Orchestrator thấy đúng ba subagent tools:

```text
service_task(request)
appointment_task(request)
shop_info_task(request)
```

Public schema không có `purpose`, `mode`, `continue_session`, service ID, appointment ID hoặc ISO. Các deterministic
control tools như `decide_pending` không được tính là subagent.

Mỗi adapter:

1. dựng specialist mới với `checkpointer=False`;
2. gửi đúng một HumanMessage chứa short request + domain context cần thiết;
3. giữ model summary để Orchestrator đọc;
4. giữ raw successful domain ToolMessages trong plain-dict artifact;
5. dựng short evidence refs cho artifact;
6. không đọc/ghi `booking_intent`, không tạo Proposal và không phát parent state patch.

Model summary không phải hard evidence. Chỉ raw tool artifact/DB item được short ref trỏ tới mới có thể ghi state.

### 6.2 Service

Service specialist chỉ tra catalog, price và duration. `svc_*` chỉ được dựng từ successful catalog result. Inquiry
artifact vẫn ground reply nhưng không đổi booking state nếu `TurnOutcome.booking.action="keep"`.

### 6.3 Shop info

Shop specialist chỉ đọc opening hours, closed days và current shop status. Nó không có mutation tool và không bao
giờ thay đổi `booking_intent`.

### 6.4 Appointment

Appointment specialist có thể parse time, tìm slot, xem lịch khách, chọn target và gọi `hold_slot`. Nó không tạo
Proposal/Appointment và không gọi interrupt.

Contract phân biệt effect phải rõ trong `request`:

- booking/change với giờ cụ thể: request phải nói rõ **HOLD exact requested slot**;
- inquiry: request nói rõ **check availability only**;
- câu mơ hồ kiểu “check or hold” không được coi là hold evidence.

Đây không phải enum mới trong tool schema. Orchestrator vẫn truyền một `request` tự nhiên; specialist/domain artifact
quyết định kết quả thật. Nếu Orchestrator giao mơ hồ và specialist chỉ trả availability, committer không được nâng nó
thành `held`; lượt đó giữ intent và hỏi/điều phối lại an toàn.

`hold_slot` chỉ là successful availability validation tại một ISO cụ thể. Nó không phải reservation bền và không
được dùng để nói “đã giữ chỗ” với khách.

### 6.5 Xem và hủy lịch hiện có

`appointment_task` cũng sở hữu việc đọc lịch sắp tới và xác định target để dời/hủy. Nó chỉ đọc Appointment; việc
tạo cancel Proposal vẫn qua `ProposalValidator` và `ProposalService.create_from_intent`, việc hủy thật vẫn chỉ đi qua
`apply_decision`.

#### Chỉ xem lịch

Với câu như “Chị có lịch nào?” hoặc “Cho chị xem lịch đã đặt”:

1. Orchestrator gọi `appointment_task(request="List the customer's upcoming booked appointments; read only")`.
2. Specialist query theo trusted `user_id`, chỉ trả Appointment `status="booked"` có `start_at >= now`.
3. Successful raw artifact ground danh sách trả lời; `TurnOutcome.booking.action="keep"`.
4. Không mở `booking_intent`, không tạo Proposal và không thay đổi Proposal đang pending.

#### Yêu cầu hủy

Với câu có ý định hủy, specialist resolve target từ lịch `booked` của chính khách và current request:

- không có lịch phù hợp: trả read result rỗng/not-found; Orchestrator báo không tìm thấy, không mở intent;
- đúng một lịch phù hợp: tự chọn lịch đó, phát một `tgt_*` evidence và Orchestrator mở/continue cancel intent;
- từ hai lịch phù hợp trở lên: không tự chọn, không phát `tgt_*`; Orchestrator mở/giữ cancel intent với
  `asks=["which_appointment"]` và hỏi bằng các lựa chọn grounded;
- lượt kế khách chọn một lựa chọn: gọi lại `appointment_task`; specialist re-read DB rồi mới phát `tgt_*`.

Quy tắc “đúng một lịch” áp dụng cả khi khách chỉ nói “Hủy lịch giúp chị”: nếu toàn bộ tập lịch sắp tới chỉ có một
Appointment thì tự chọn; nếu có nhiều hơn một thì luôn hỏi. Model không được chọn ngầm lịch gần nhất.

`tgt_*` chỉ được code dựng từ successful own-appointment lookup và chứa snapshot tối thiểu:

```python
{
    "appointment_id": str,
    "previous_at": {"iso": str, "spoken": str},
    "status": "booked",
    "service_ids": list[str],
}
```

Ownership không nằm trong model payload: adapter gắn ref chỉ vì repository query đã scope bằng trusted `user_id`.
ID do model gõ, lịch của user khác, lịch quá khứ hoặc lịch không còn `booked` không tạo `tgt_*`.

Cancel mutation dùng `kind="cancel"`, `service_wanted=False` và `service_action="clear"`. Khi chờ khách chọn
giữa nhiều lịch, `appointment_refs=[]` hợp lệ để mở hoặc giữ intent ở `status="collecting"`. `target_id` và
`previous_at` đều rỗng, `asks=["which_appointment"]`. Controller dừng trước `ProposalValidator`.

Khi xác định được lịch, mutation dùng `appointment_refs=[tgt_ref]`. Controller lấy cả `target_id` và `previous_at`
từ đúng một `tgt_*` đã xác minh trước khi chuyển intent cho `ProposalValidator`. Cancel không nhận `hold_*` và
không gọi `hold_slot`. Validator đọc lại target. `ProposalService.create_from_intent` chỉ tạo cancel Proposal nếu
ownership, status và `start_at == previous_at` vẫn đúng. Nếu target mất hiệu lực, controller clear cả hai field.

## 7. Deterministic commit

`BookingIntentController` là nơi duy nhất chứa state transition logic. `TurnCommitMiddleware.aafter_model` commit
final `TurnOutcome` khi không còn domain/control tool call chờ chạy. Chỉ ghi `booking_committed_turn_id` khi
`booking_commit_result.status` là `committed|cleared|noop_keep`. Nếu marker đã bằng current `turn_id`, rewrite chỉ
sửa `reply`. Kết quả `rejected` để marker trống, cho phép outcome sửa ref hoặc outcome sau `decide_pending` commit
trong cùng lượt.

Commit algorithm:

1. Expire/reconcile intent hiện tại.
2. Validate `TurnOutcome` schema và cross-field rules.
3. Resolve every short ref chỉ trong current-turn artifacts.
4. Validate toàn bộ mutations trên working copy.
5. Multi-mutation là all-or-nothing: một mutation/ref sai thì intent cũ giữ nguyên, queue không đổi và
   `ProposalValidator`/`ProposalService.create_from_intent` không chạy.
6. Apply mutation đầu vào current intent. Với mỗi mutation sau, bắt buộc `transition="open"`, dựng một
   `QueuedBookingRequest` độc lập từ blank state và current-turn evidence rồi append theo thứ tự.
7. Derive `asks`, `progress_turn_id`, `expires_at`.
8. Ghi một state patch.
9. Nếu đủ dữ kiện, chạy `ProposalValidator`; hợp lệ mới gọi `ProposalService.create_from_intent`.
10. Ghi `booking_commit_result`/`booking_control_result` plain dict để guard ground reply. Giữ decision outcome
    và Proposal kế tiếp do `after_decision` ghi, kể cả khi final outcome có `booking.action="keep"`.

Evidence ref thiếu, sai domain, stale, error hoặc từ turn cũ gây `invalid_booking_evidence`; model không được dùng
partial facts còn lại của cùng outcome để commit.

Cùng một `svc_*` có thể được tham chiếu rõ ràng ở nhiều mutation trong một lượt, ví dụ “đặt sơn gel lúc 3 giờ và
5 giờ”. Mỗi `hold_*` chỉ được tham chiếu ở tối đa một mutation. Reuse `hold_*` làm reject toàn bộ outcome.

### 7.1 Field transition matrix

| Change | Required result |
|---|---|
| `open` ở mutation đầu | Chỉ khi không có active intent; dựng intent trắng theo kind. |
| `open` ở mutation sau | Dựng queue request trắng, độc lập; không kế thừa field nào. |
| `continue` | Cần active intent cùng kind; field không nhắc tới giữ nguyên. |
| `replace` | Chỉ ở mutation đầu; clear current envelope rồi áp như `open`; không kế thừa ngầm. |
| day mới | Clear `held`; giữ service/target. |
| held mới | Ghi day từ time evidence và thay held cũ. |
| target mới | Ghi `target_id` + `previous_at` từ cùng `tgt_*`; refresh baseline từ dịch vụ của target đã xác minh. |
| service `keep` | Refs rỗng. `continue` giữ lựa chọn hiện tại. `open/replace book` khi `need_info` và `service_wanted=True` bắt đầu với `service_ids=[]`, derive `asks` có `service`. `open/replace move` giữ dịch vụ/thời lượng lịch đích. |
| service `set` | `book` hoặc `move` cần ít nhất một `svc_*`; thay toàn bộ service IDs bằng tập đã xác minh từ refs. |
| service `add` | `book` hoặc `move` cần ít nhất một `svc_*`. Stable union với set đã resolve của intent khi `continue`; `book` mới dùng set rỗng, `move` mới hoặc đang giữ dịch vụ lịch cũ dùng `target.service_ids` đã xác minh làm baseline. |
| service `clear` | Refs rỗng. `book` xóa service IDs và đặt `service_wanted=False`; `cancel` luôn dùng `clear`. `move` reject `clear`. |

Với `move` giữ nguyên dịch vụ, `ProposalValidator` dùng dịch vụ và `duration_minutes` của lịch đích để
recheck, rồi `ProposalService.create_from_intent` truyền `service_ids=None` khi tạo Proposal. Khi intent đã có
service IDs từ `set|add`, truyền toàn bộ set đó và validate thời lượng tương ứng.

`ProposalValidator` chỉ đọc DB (không ghi dữ liệu); khi validation thất bại, controller chỉ clear các field mất hiệu lực:

- slot invalid/conflict/quá khứ/ngoài giờ: clear `held`, giữ `day`, hỏi lại time;
- service inactive/sai salon: bỏ đúng IDs hỏng, hỏi service nếu cần;
- target mất/foreign/terminal hoặc previous time đã đổi: clear target + previous time;
- nhiều lỗi: union các phép clear rồi derive lại `asks`.

### 7.2 Parallel and mixed calls

Service/appointment/shop tools có thể chạy song song vì chúng chỉ trả ToolMessages. Chỉ committer ghi intent.

Nếu model phát domain/control tool call và response-format `TurnOutcome` trong cùng AIMessage, middleware defer
response-format trước tool edge. Lọc entry của response-format tool khỏi cả `AIMessage.tool_calls` lẫn
`AIMessage.invalid_tool_calls` để `_patch_invalid_tool_calls` không sinh ToolMessage lỗi cho call đã defer.
Giữ các domain/control calls để chúng chạy, rồi yêu cầu model phát final outcome mới sau khi có tool results.

## 8. `ProposalValidator`, tạo Proposal và recovery

Tách rõ hai thành phần độc lập sau commit, trước factual guard:

- **`ProposalValidator`** (class riêng, chỉ đọc DB — không ghi Mongo): nhận active intent đã đủ dữ kiện và recheck toàn
  bộ dịch vụ, lịch đích, khung giờ, quyền sở hữu, quy tắc giờ mở cửa và xung đột slot bằng DB; trả kết quả có cấu trúc
  (`valid` kèm dữ kiện DB đã xác minh, hoặc `invalid` kèm danh sách field hỏng và 3 mốc trống gần nhất khi lỗi slot).
- **`ProposalService.create_from_intent(...)`** (writer duy nhất trên collection `proposals`): chỉ được gọi khi
  `ProposalValidator` trả `valid`, thực hiện tạo hoặc lấy lại Proposal theo `assembly_key` idempotent.

Trình tự thực thi:

1. đọc active intent đã commit;
2. nếu thiếu field thì giữ collecting;
3. nếu thread đã có Proposal pending chưa quyết thì không tạo Proposal khác;
4. chạy `ProposalValidator.validate(...)` đối chiếu service, target, time, ownership, shop rules và slot conflict bằng DB;
   nếu không hợp lệ thì controller clear field hỏng theo §7.1 và dừng;
5. gọi `ProposalService.create_from_intent(...)` để create/get Proposal idempotent;
6. chỉ khi Proposal tồn tại chắc chắn mới consume current request;
7. queue rỗng thì clear intent; queue còn thì park immutable snapshot ở
   `status="proposal_pending"`, ghi `blocked_by_proposal_id`, chưa promote.

```text
assembly_key = user_id + thread_id + intent_id
             + canonical(kind, held, service_ids, target_id, previous_at)
```

Proposal lưu `thread_id`, `intent_id`, `assembly_key`. Partial unique index trên `assembly_key` xử lý retry/race;
duplicate-key path đọc lại đúng document.

Queue chỉ promote sau Proposal trước được `approved|rejected`. Proposal expired clear queue vì không có quyết định
rõ ràng.

### 8.1 Crash recovery

Entry node của ordinary turn và interrupt resume normalize/reconcile Proposal Mongo trước khi render context.

- Crash sau Proposal insert nhưng trước checkpoint: cùng stable `intent_id`/`assembly_key` recover Proposal rồi
  clear/park intent như bước 7 ở §8.
- Crash sau `apply_decision` transaction nhưng trước `after_decision` checkpoint: nếu blocked Proposal trong DB đã
  terminal, replay idempotent `after_decision` từ DB outcome; không gọi `apply_decision` lại.
- Nếu Proposal kế tiếp đã insert với `intent_id == next_requests[0].intent_id`, acknowledge nó thay vì insert lại.
- Pending Proposal có unrelated/mismatched `intent_id` không được tự ghép; trả invariant conflict/stale.

Mọi DB write/recover gọi `holder.mark_stale()` trước khi guard hoặc model đọc snapshot mới.

## 9. Native Orchestrator interrupt

### 9.1 Placement

`ProposalValidator` và `ProposalService.create_from_intent` không gọi `interrupt()` trong node đã ghi Mongo.

1. Orchestrator/commit/`ProposalValidator`/`ProposalService.create_from_intent`/guard hoàn tất.
2. Outer graph thấy Proposal pending và route `prepare_approval`.
3. `prepare_approval` re-read Proposal, dựng payload JSON và checkpoint.
4. Node `approval_gate` gọi `interrupt(payload, response_schema=ProposalInterruptResume)` **trước mọi side effect**.

`approval_gate` chạy lại từ đầu khi resume; vì `interrupt()` là effect đầu tiên, replay không insert Proposal hoặc
ghi ledger trùng.

### 9.2 Payload

```python
{
    "type": "booking_proposal",
    "proposal_id": str,
    "kind": "book" | "move" | "cancel",
    "summary": str,       # dựng từ Proposal/DB facts
    "expires_at": str,
    "actions": list[dict],  # derive theo kind, xem dưới
}
```

Action set là allowlist theo Proposal kind:

- `book|move`: `approve` (“Đồng ý”), `change_time` (“Chọn giờ khác”), `reject` (“Không đặt”/“Không đổi”);
- `cancel`: `approve` (“Hủy lịch”), `reject` (“Không hủy”); tuyệt đối không render hoặc chấp nhận
  `change_time`.

Payload chỉ để render/correlation. Authority là current interrupt ID + trusted user/thread context + live Proposal
DB state.

### 9.3 Transport

Khi thread có pending interrupt, transport không gửi plain graph input. Nút và text đều dùng:

```python
Command(resume={interrupt_id: resume_value})
```

Transport đọc `Interrupt(id, value, response_schema)` từ graph stream/result. `client_message_id` bắt buộc và ổn
định cho logical action. Dedupe key:

```text
(user_id, thread_id, interrupt_id, client_message_id)
```

Server derive stable `turn_id` từ key này và reuse trusted `asked_at` đã ghi trong `salon_turns`. Retry không append
HumanMessage, ledger event hoặc decision lần hai.

`run_turn` kiểm tra dedupe trong `salon_turns` trước khi kiểm tra interrupt còn current và trước khi gọi
`Command(resume=...)`. Cùng key và cùng payload trả kết quả đã ghi, gồm interrupt mới nếu lượt trước đã phát.
Cùng key nhưng khác payload trả conflict. Retry cùng payload khi lượt đầu còn chạy chờ kết quả của lượt đó,
không supersede hoặc gửi thêm `Command`. Chỉ action mới qua `_supersede` rồi đọc interrupt hiện tại theo §11.4.

### 9.4 Resume behavior

Sau khi xác thực interrupt ID và trusted user/thread, `approval_gate` trả resume payload cho `turn_entry`.
Entry re-read Proposal tương ứng, áp expiry và reconcile theo §8.1 trước khi xử lý action. Nếu Proposal
`pending` đã quá `expires_at`, normalize thành `expired` và clear queue bị block bởi Proposal đó. Proposal đã
terminal giữ outcome đã ghi để recovery có thể áp `after_decision`. Clear `proposal_interrupt_payload` cũ khi
đã consume interrupt. Nếu Proposal đã expired/terminal, button trả `stale` và `END` mà không gọi
`apply_decision`; `action="message"` vẫn tiếp tục theo nhánh bên dưới.

#### `approve`

- gọi `apply_decision` + `after_decision` theo outcome; nhánh button chạy deterministic;
- `approved`: trả câu xác nhận dựa trên DB. Nếu queue tạo Proposal kế tiếp, chạy `prepare_approval` rồi
  interrupt; nếu không, `END`;
- `failed` do slot conflict: `after_decision` khôi phục intent từ Proposal/parked snapshot thành
  `status="collecting"`. Giữ `service_ids`, `target_id`, `previous_at`, `day` và `next_requests`. Clear `held` và
  `blocked_by_proposal_id`, đặt `asks=["time"]`. Trả câu báo giờ vừa kín kèm tối đa 3 giờ trống gần nhất từ DB
  rồi `END`. Queue chờ xử lý tiếp sau khi khách chọn giờ mới.

#### `reject`

Gọi `apply_decision` để chuyển Proposal sang `rejected`, rồi chạy `after_decision`. Queue promote qua
`ProposalValidator` và `ProposalService.create_from_intent`. Trả câu xác nhận từ chối, rồi interrupt Proposal
kế tiếp nếu đã tạo được hoặc `END`.

#### `change_time`

- chỉ hợp lệ với Proposal `book|move`; direct resume cho `cancel` bị reject `invalid_action_for_proposal` và
  không có side effect;
- apply `change=time`;
- seed collecting intent từ Proposal bằng controller;
- clear `held`, preserve services/queue;
- supersede/close Proposal;
- trả code reply “Chị muốn chọn khung giờ nào?”;
- không interrupt lại tới khi giờ mới được parse, `hold_slot` thành công và `ProposalValidator` +
  `ProposalService.create_from_intent` tạo Proposal mới.

#### `message`

- `message` phải non-empty;
- append đúng một HumanMessage với trusted turn metadata;
- route vào Orchestrator agent loop cả khi Proposal gắn với interrupt vừa hết hạn hoặc đã terminal. Model
  nhận pending projection đã reconcile, vì vậy khách vẫn có thể bắt đầu yêu cầu mới;
- model có thể gọi service, appointment, shop_info, `decide_pending` hoặc nhiều tool trong cùng turn;
- nếu sau reply có Proposal pending, outer graph phát interrupt mới với interrupt ID mới.

Wrong interrupt hoặc wrong thread trả `stale` và không append message hay áp decision. Retry đã ghi được xử lý
tại transport theo §9.3. Hai concurrent resumes chỉ có một decision thắng; Mongo transaction + Proposal status
là hàng rào cuối.

## 10. Câu hỏi chen và typed decisions

Proposal pending chỉ khóa booking mutation chưa resolve; nó không khóa inquiry.

- Hỏi giá/dịch vụ: gọi `service_task`, `booking.action="keep"`.
- Hỏi giờ tiệm: gọi `shop_info_task`, `booking.action="keep"`.
- Hỏi giá + giờ tiệm: có thể gọi hai specialist song song.
- Hỏi availability/lịch hiện tại: vẫn gọi `appointment_task` theo read-only request.
- Sau inquiry, Proposal/intent giữ nguyên và graph phát interrupt mới.

Typed text như “đồng ý”, “không đặt”, “đổi sang 4 giờ” hoặc “đồng ý, tiệm mấy giờ đóng?” đi qua
`action="message"`. Orchestrator reasoning rồi gọi `decide_pending` và specialist cần thiết. `decide_pending` vẫn
qua veto + `apply_decision`; `after_decision` chạy trước model reply để model thấy Proposal/queue state mới.

Typed `decide_pending(change)` hỗ trợ `change=time|service|both` cho `book|move`. `time` clear `held` và giữ
dịch vụ; `service` giữ giờ của Proposal để recheck với dịch vụ mới; `both` cần dịch vụ và giờ mới. Câu “Đổi
sang sơn thường, vẫn giữ 3 giờ” dùng `change=service`, được miễn veto `same_time_as_pending`. Veto đó vẫn áp
dụng với `time|both`. Giờ giữ lại phải qua `ProposalValidator` với thời lượng mới trước khi tạo Proposal mới.

Booking mutation mới trong khi Proposal chưa resolve bị deterministic `must_decide_pending` reject. Inquiry không
cần gọi `decide_pending(none)` và không bị `pending_undecided` ép quyết định.
Trong lượt guard rewrite, `must_decide_pending` chỉ mở `decide_pending`. Sau khi tool chạy, model phát lại
`TurnOutcome` và có thể reuse refs hợp lệ từ chính lượt đó. Ba specialist tools vẫn đóng trong rewrite (§12.2).

## 11. TTL, isolation và cancellation

### 11.1 Booking intent TTL

- Semantic TTL là đúng 30 phút từ customer activity gần nhất trong cùng thread.
- Đầu ordinary/resumed turn dùng trusted `asked_at`.
- `asked_at >= expires_at` clear intent trước render context.
- Intent active được gia hạn tới `asked_at + 30 phút`, kể cả lượt inquiry.
- Hạ tầng checkpoint TTL vẫn là cleanup dài hạn; không đổi thành 30 phút.

### 11.2 Proposal expiry

Framework interrupt có thể chờ vô hạn nhưng Proposal có business expiry riêng. Mọi resume re-read `expires_at`.
UI disable button theo payload chỉ là UX, không phải authorization.

### 11.3 Thread isolation

Intent và Proposal pending scope `(user_id, thread_id)`. Hai thread cùng user không supersede Proposal của nhau.
Appointment đã approve và slot occupancy vẫn user-global; approval sau có thể conflict vì thread khác đã chiếm slot.

### 11.4 Cancellation

Graph đang dừng ở interrupt là paused persisted execution, không phải active run để “new turn cancels old turn”
hủy. New text phải resume current interrupt.

Cancellation áp dụng khi ordinary/resumed run đang chạy. Nếu bị hủy trước final `TurnOutcome`, tool artifacts
đơn lẻ không đổi intent. Tin khách đã append vẫn ở history để lượt sau xử lý lại.

Giữ `apply_decision` của button resume trong task được bảo vệ bằng `asyncio.shield`. Khi có tin mới,
`_supersede` phải đợi nhánh button ghi xong transaction và checkpoint kết quả, gồm interrupt kế tiếp nếu có.
Lượt mới đọc `aget_state(config).interrupts` sau khi `_supersede` hoàn tất rồi mới chọn plain input hay resume.
Nếu nhánh Orchestrator trước bị hủy sau khi consume interrupt nhưng Mongo vẫn có Proposal pending, reconcile
Proposal và chạy lại `prepare_approval -> approval_gate` để có interrupt hiện hành trước khi resume tin mới.

## 12. Factual reply guard và model failures

### 12.1 Grounding envelope

Guard được dựng sau commit/`ProposalValidator`/`ProposalService.create_from_intent` từ:

- successful current-turn artifacts của cả ba specialist;
- short refs được booking mutation tham chiếu;
- active intent;
- live Proposal/Appointment DB events;
- `booking_commit_result` và `booking_control_result`.

Mọi successful current-turn inquiry artifact vẫn ground reply khi `booking.action="keep"`; không cần booking ref.
Artifact lỗi, stale hoặc turn cũ bị loại.

### 12.2 Validators

Giữ nguyên golden behavior của:

- `unknown_time`
- `unknown_price`
- `wrong_service`
- `machine_time`
- `foreign_script`

Giữ `bad_tool_call`, `taken_mentioned`, `machine_price`, `missing_phone`, `phone_not_allowed`, `empty`. Thêm/giữ:

- `invalid_booking_evidence`: state mutation bị reject nhưng reply vẫn dựa vào nó;
- `ungrounded_booking_claim`: reply tự nhận đã đặt/đổi/hủy, tạo Proposal hoặc giữ chỗ khi event/DB không chứng minh.

Claim rules:

- “đã đặt/đổi/hủy” cần current-turn `decision_outcome="approved"` đúng kind;
- “đã tạo/gửi đề xuất” cần `ProposalService.create_from_intent` tạo/recover Proposal hoặc live matching Proposal;
- `hold_slot`/availability không cho phép “đã giữ lịch”, “đã giữ chỗ”, “đã chốt giờ”;
- khi Proposal vừa được tạo, guard/template dùng câu grounded: “đã tạo đề xuất ... để chị xác nhận”;
- commit/`ProposalValidator` rejected luôn kích hoạt một rewrite lần đầu, dù reply chưa trúng phrase matcher.

Seed grammar cho `ungrounded_booking_claim` bắt các mệnh đề khẳng định kết quả. Sau khi chuẩn hóa dấu/case,
nhận diện ba nhóm theo mệnh đề:

- Hành động lịch: “đã đặt/đổi/dời/hủy lịch”, “đặt/đổi/hủy lịch xong”, và dạng xác nhận với chủ ngữ “em”
  như “em đặt lịch cho chị rồi”.
- Đề xuất: “đã tạo/gửi đề xuất”, “em gửi đề xuất rồi”.
- Giữ chỗ: “đã giữ lịch/giữ chỗ/giữ giờ/chốt giờ”, “em giữ chỗ cho chị rồi”.

Loại mệnh đề có hành động nằm trong phạm vi điều kiện, tương lai, mục đích, phủ định hoặc câu hỏi. Seed ngoại
lệ gồm `nếu|khi|sau khi|sẽ|có thể|chờ|muốn|cần|chưa|không|để|để em` và dạng câu hỏi. Ví dụ, “Chị cho em giờ
cụ thể để em đặt lịch nhé” và “Chị muốn em đặt lịch lúc 3 giờ không?” là các ca golden được phép. Ngoại lệ
chỉ áp cho mệnh đề chứa hành động. “Em đã đặt lịch lúc 3 giờ. Chị cần gì thêm không?” vẫn cần DB grounding
cho mệnh đề đầu.

Guard rewrite mặc định chạy zero-tool, dùng grounding envelope và lỗi để sửa reply hoặc outcome bị reject.
Riêng `must_decide_pending` áp allowlist ở §10.

Không thêm wording enforcement hoặc ép phải hỏi phần booking còn thiếu trong inquiry reply.

### 12.3 Model/content-filter failures

API `content_filter` có thể false-positive với text salon bình thường; spike đã quan sát một lần với câu hỏi giá
“sơn gel”. Đây là model error, không phải booking evidence và không được làm đổi state.

- classify content-filter response thành non-transient model error;
- không tự rewrite customer text thành hard fact để né filter;
- trả fallback grounded từ committed state/DB hoặc xin khách thử lại;
- Proposal pending vẫn giữ nguyên và outer graph phát lại interrupt nếu phù hợp;
- telemetry chỉ ghi error category/model metadata, không log secret.

## 13. Migration

### 13.1 Xóa

- `waiting_sessions` model/repository/service/index và mọi rendering/cleanup;
- `BookingDraft`/booking facts chỉ phục vụ state transition;
- booking reducer, `booking_folded`, cursor và `fold()`;
- subagent public args `purpose`, `mode`, `continue_session`, IDs/ISO;
- `propose_appointment`, `propose_cancel`, `remember_next_request`;
- ReplyPlan enforcement/reminder counters;
- direct button handler gọi `apply_decision` ngoài graph.

### 13.2 Thêm

- `BookingIntentController`, `TurnCommitMiddleware`, `ProposalValidator`;
- `TurnOutcomeDict`, booking schemas, short refs và plain-dict artifacts;
- outer `SalonGraph`, `prepare_approval`, `approval_gate`;
- `ProposalInterruptResume` và interrupt-aware transport;
- Proposal `thread_id`, `intent_id`, `assembly_key` + indexes.

### 13.3 Cutover

- Không migrate `waiting_sessions` thành intent vì thiếu provenance. New code dừng đọc/ghi ngay tại cutover.
- Giữ collection read-only 30 phút làm rollback window rồi drop bằng RUNBOOK target chính xác.
- Checkpoint keys cũ (`turn_facts`, `booking_folded`, cursor) bị ignore; câu ngắn sau cutover phải lấy evidence mới.
- Legacy pending Proposal thiếu `thread_id`: tra đúng một `salon_turns` origin để backfill; ambiguous thì expire.
- New Proposal service/repository APIs bắt buộc `thread_id`; không có fallback user-global.
- Legacy button endpoint trong rolling cutover chỉ map sang `Command(resume={interrupt_id: ...})`, không gọi
  `apply_decision` trực tiếp.
- Pending Proposal tồn tại trước deploy nhưng chưa có interrupt: lần thread được mở/gửi tin, outer graph reconcile
  rồi route `prepare_approval -> approval_gate`.

## 14. Verification and release gates

### 14.1 Ownership

- Outer graph là graph duy nhất có `MongoDBSaver`.
- Orchestrator là compiled subgraph `checkpointer=None`, kế thừa saver và giữ tool events, fallback khi
  timeout và cleanup tool call dở.
- Ba specialist `checkpointer=False`, không đọc/ghi `SalonState`, không gọi interrupt.
- AST check chặn state writes/Proposal creation trong specialist modules.

### 14.2 Orchestrator and commit

- Service + appointment chạy song song, nhưng chỉ một all-or-nothing commit.
- `keep/open/continue/replace/clear`, service `keep/set/add/clear` và field invalidation matrix có unit tests,
  gồm book `need_info` và move giữ thời lượng cũ hoặc hợp nhất dịch vụ theo baseline lịch đích.
- Fake/missing/error/wrong-domain/stale refs không đổi state.
- Reuse `svc_*` giữa các mutation hợp lệ; reuse cùng `hold_*` reject toàn bộ outcome.
- Mixed domain-tool + TurnOutcome lọc entry khỏi `tool_calls` và `invalid_tool_calls`; không orphan ToolMessage.
- Rewrite sau `rejected` vẫn commit được. Rewrite sau `committed|cleared|noop_keep` chỉ sửa reply.
- Structured-output schema retry có quota; internal response-format messages không tích lũy history.
- Appointment request “check or hold” không tạo `held`; explicit hold + successful `hold_slot` mới tạo ref.

### 14.3 Proposal and recovery

- Book/move/cancel chỉ qua `ProposalValidator` (read-only, có unit tests độc lập không ghi DB) và tạo Proposal tại
  `ProposalService.create_from_intent`.
- Same `assembly_key` trả same Proposal qua retry/race/crash.
- Queue không promote khi Proposal được tạo; chỉ sau approved/rejected.
- Crash ở mọi điểm giữa decision transaction, next Proposal insert và checkpoint hội tụ về same state.
- Slot/target/service recheck, 60-minute `slot_keys`, transaction và Write Fence đều xanh.

### 14.4 Native interrupt

- Proposal insert/recover checkpoint trước approval gate.
- `approval_gate` gọi interrupt trước side effect.
- `Command(resume={interrupt_id: value})` tiếp tục được cùng thread sau process restart.
- Resume reset turn-scoped keys, reconcile Mongo và áp TTL trước khi route.
- Direct approve/reject/change_time không gọi model.
- Cancel Proposal không render `change_time`; forged direct `change_time` bị reject không side effect.
- Expired/terminal Proposal: button trả `stale`, còn free text append đúng một HumanMessage rồi vào Orchestrator.
- Approve slot conflict khôi phục collecting intent và queue, đề xuất tối đa 3 giờ trống, rồi `END`.
- Wrong/stale/concurrent resume không ghi side effect trùng.
- Retry cùng key và payload reuse `turn_id`/`asked_at` và nhận lại kết quả đã ghi sau khi interrupt cũ đã bị
  consume; đổi payload với cùng key trả conflict.
- Tin đến trong button transaction chờ `_supersede` và đọc interrupt mới sau checkpoint. Tin đến sau khi
  Orchestrator bị hủy giữa lượt recover interrupt nếu Proposal vẫn pending.
- Inquiry reply xong phát interrupt mới; UI thay interrupt ID cũ.

### 14.5 Conversation

- Active intent + hỏi giá dịch vụ khác: trả inquiry, intent không đổi.
- Active intent + hỏi giờ mở cửa: chỉ shop info, không ép booking.
- “Chị có lịch nào?”: appointment read-only, liệt kê lịch grounded, `booking.action="keep"`.
- “Hủy lịch giúp chị” + không có lịch sắp tới: báo không tìm thấy, không mở cancel intent.
- “Hủy lịch giúp chị” + đúng một lịch sắp tới: tự resolve `tgt_*`, tạo cancel Proposal, không hủy trước confirm.
- “Hủy lịch giúp chị” + nhiều lịch sắp tới: `appointment_refs=[]`, intent `collecting`, hỏi `which_appointment`.
  Chỉ chạy `ProposalValidator` sau khi khách chọn và specialist xác minh đúng một `tgt_*`.
- Khách chọn một lịch sau câu hỏi: appointment re-read DB rồi mới tạo `tgt_*`; stale/foreign/terminal target bị từ
  chối.
- Cancel Proposal chỉ render `Hủy lịch|Không hủy`; approve chạy transaction và chỉ DB success mới được báo đã hủy.
- Pending Proposal + service/shop inquiry: gọi một hoặc hai agents, giữ Proposal, re-interrupt.
- Pending Proposal + appointment inquiry: appointment read-only vẫn hoạt động.
- “Đồng ý, mấy giờ đóng?”: decision transaction + shop reply cùng resumed turn.
- Direct `Chọn giờ khác`: clear held, hỏi giờ, không re-interrupt sớm.
- Typed change `time|service|both`, gồm đổi dịch vụ và nhắc lại đúng giờ cũ.
- Rewrite `must_decide_pending` chỉ mở `decide_pending`, rồi có thể commit outcome đã sửa.
- Factual guard thay “đã giữ chỗ” bằng grounded Proposal reply và giữ các ngoại lệ grammar ở §12.2.
- Content-filter/model-error path không đổi state hoặc mất Proposal pending.

### 14.6 Release gates

- Full backend suite xanh.
- Golden validators xanh.
- Migration/index/runbook dry-run xanh.
- Live smoke trên đúng Azure deployment với ba subagent tools + `TurnOutcomeDict`:
  booking -> Proposal interrupt -> side inquiry -> new interrupt -> approve.
- Spike `scripts/native_interrupt_spike.py` là reference behavior, không được dùng thay production tests.

## 15. Tài liệu LangChain/LangGraph làm cơ sở

- [LangChain Subagents](https://docs.langchain.com/oss/python/langchain/multi-agent/subagents): main agent giữ
  conversation memory; specialist mặc định stateless; main agent kiểm soát input/output.
- [LangChain Context Engineering](https://docs.langchain.com/oss/python/langchain/context-engineering): phân biệt
  transient model context và persistent graph state.
- [LangGraph Persistence](https://docs.langchain.com/oss/python/langgraph/persistence): thread state sống qua
  checkpointer.
- [LangGraph Interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts): resume bằng `Command` cùng
  `thread_id`; node chứa interrupt chạy lại từ đầu; side effects cần idempotent.
- [LangGraph Fault Tolerance](https://docs.langchain.com/oss/python/langgraph/fault-tolerance): external side effects
  có at-least-once concerns; application phải dùng idempotency/reconcile.
- [LangChain Structured Output](https://docs.langchain.com/oss/python/langchain/structured-output): `ToolStrategy`
  validate schema và hỗ trợ retry.

`BookingIntentController`, `TurnOutcome`, short evidence refs, `ProposalValidator`, factual guard và transport dedupe
là application design; chúng không phải primitive có sẵn của LangChain/LangGraph.

## 16. Builder discretion

Builder được chọn tên file/helper nội bộ, cách chia module và formatting log/telemetry, miễn không đổi:

- ownership boundaries;
- public subagent schema chỉ có `request`;
- structured schemas và hard-fact provenance;
- single-writer/all-or-nothing semantics;
- native interrupt transport contract;
- Mongo transaction, slot and Write Fence invariants;
- required verification behavior ở §14.
