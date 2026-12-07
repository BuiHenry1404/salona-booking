# Trạng thái đặt lịch tính từ dữ kiện (`booking`) và luật làm tiếp việc đặt lịch

> **Bản nháp, đã bỏ (23/11):** thay bởi `2026-11-23-agent-loop-design.md`. Giữ lại để đối chiếu.

Ngày 23/11/2026. Chủ dự án chốt 23/11: giữ 1 Orchestrator + 3 agent; `booking` **tính lại từ Mongo mỗi
lượt** (cách G); "luật gọi tiếp" bằng **guard + ép ở lần viết lại** (cách iii); bốn câu builder check
"theo đề xuất", khung lịch cố định và agent Đặt lịch không biết dịch vụ (mục Quyết định 23/11). Review Fable (builder check 23/11, "sẵn sàng nếu sửa") đã đưa vào.
Nguồn: doc "Salona: Tóm tắt phiên thảo luận kiến trúc subagents" (23/11), engine Hachimi trong
`agentbox-eco-system` (`sessionstate`, `ledger`, khối `todos` bắt buộc). **Thay cho** P10 / P11 của spec
`2026-11-21-booking-request-and-machine-price-design.md` (Đợt 1 dừng sau Task 2, giữ `machine_price` và
giá dạng nói).

## Vì sao

1. **Việc đặt lịch chỉ sống trong trí nhớ của model.** P10 (hỏi giá rồi quên đặt), P11 (đổi giờ rồi báo
   "đã đổi" mà không có đề xuất), LLM-22 (rơi chữ "mai"), "hỏi xen giá dịch vụ khác làm mất yêu cầu" —
   cùng gốc. Eval Langfuse 21/11: 14/20.
2. **Đợt 1 vá từng lỗi** (`for_booking`, `BookingRequestFact`, `new_request`), mỗi lỗi mới thêm một nhánh
   guard, và ngày giờ đi qua chữ tiếng Anh do model chép lại.
3. **Một nơi code đọc được "khách đang đặt dở tới đâu"** thì một luật guard chung thay được các bản vá.
   Theo Hachimi: trạng thái **do code gộp từ log sự kiện**, không do model nhớ, không lưu thành trường có
   thể lệch, và là **khối bắt buộc** không bị cắt khỏi context.

## Mục tiêu

1. `booking` là kết quả của **hàm thuần** `derive_booking(...)` trên dữ liệu Mongo đã có (`salon_turns`,
   `proposals`); không lưu ở checkpoint, không collection mới.
2. Context của Orchestrator và đầu vào Agent Đặt lịch luôn có **checklist đặt lịch** khi `booking` mở.
3. **Một luật guard chung `booking_open`:** `booking` mở mà lượt không có tiến triển → chặn; lần viết lại
   ép gọi `appointment_task` **hoặc** `end_booking`; sai tiếp → câu mẫu hỏi ô còn thiếu.
4. Ngày giờ tới Agent Đặt lịch bằng dữ kiện có cấu trúc (giờ khách xin, giờ đã mời, giờ của đề xuất vừa
   nhả, lịch đích), không qua chữ do model chép lại.
5. Eval: `p10-service-then-booking`, `missing-time-asks`, `change-time-while-pending` đạt **cả 4 lần**;
   không kịch bản nào đang đạt bị trượt; các kịch bản mới ở mục Kiểm chứng đạt.

## Không làm (spec sau)

Thẻ đề xuất / xác nhận do code ghép và nút chọn giờ; Redis gom tin + khoá; `slots` có sức chứa; đóng hội
thoại sau 30 phút im lặng; một chỗ duy nhất cắt context, nén theo mục cố định, chuyển khối bối cảnh ra sau
lịch sử (bẫy 9); bỏ `waiting_sessions`; mở rộng đặt nhiều lịch một tin (giữ `next_requests` như cũ).

## Anti-goals

- Code đọc chữ khách để đoán khách muốn đặt / thôi (bẫy 21). Mở và đóng `booking` chỉ theo **dữ kiện
  tool** và **tool Orchestrator tự gọi**.
- Hỏi chuyện đặt lịch khi khách chỉ hỏi thông tin (giờ mở cửa, chỗ trống, giá).
- Hỏi một ô quá 2 lần khi khách lờ; hỏi tiếp khi khách đã nói thôi.
- Biến đặt mới thành dời lịch cũ, hay đề xuất dời mà không nêu lịch cũ.
- Ghi lịch dựa trên `booking` (cổng ghi vẫn chỉ đọc `proposals` theo id).
- `booking` lệch Mongo sau một lượt bị huỷ giữa chừng.

## Ràng buộc (CONTEXT.md)

0 regex trong `app/agents/salon`; không từ điển ý định; guard bằng code; prompt tiếng Anh không câu mẫu
tiếng Việt; cổng ghi duy nhất; không `interrupt()`; checkpoint không phải nguồn sự thật; không chạy Azure
khi chưa hỏi; `veto` chỉ hạ nhãn (quyết định 17, giữ nguyên); khách nhắc dịch vụ mà chưa rõ loại thì hỏi
rõ trước khi đề xuất (quyết định 14, giữ nguyên — nay là luật code, mục 4b). Quyết định 12 **đổi** (Quyết
định 23/11 số 5).

## Approaches đã xét

| Câu hỏi | Phương án | Chọn (chủ dự án 23/11) |
|---|---|---|
| `booking` nằm đâu | A đọc ToolMessage · B trường state LangGraph · C key Redis · D model tự ghi · F collection riêng · **G** code tính lại từ Mongo | **G** — không lệch khi lượt bị huỷ; giữ chốt cứng checkpoint; hàm thuần dễ test. Giá: sổ lượt phải ghi đủ, ghi ngay |
| Ai làm "luật gọi tiếp" | (i) code tự gọi agent · (ii) ép ở lần gọi đầu mỗi lượt · **(iii)** guard chặn, lần viết lại ép | **(iii)** — không tốn lần gọi thêm khi model làm đúng |
| Kiến trúc | Giữ 1 Orchestrator + 3 agent · một agent duy nhất | **Giữ** — một agent là thử nghiệm riêng |

## Quyết định 23/11 (builder check)

1. Hỏi chỗ trống ("giờ đó còn trống không") **không** mở `booking`; chỉ mở khi agent **thử tạo đề xuất**
   (kể cả bị từ chối) hoặc model gọi `start_booking`.
2. Lần viết lại vì `booking_open` đưa **cả** `appointment_task` **và** `end_booking`, `tool_choice =
   "required"` (phải gọi một trong hai) — nới ngoại lệ quyết định 1 thêm `end_booking`.
3. Chấp nhận đường lọt "có đề xuất chờ, khách đổi giờ, model gắn `none` / `reject`" (bot có thể nói "đã
   đổi" mà guard cho qua); đo bằng kịch bản eval riêng; không cho `veto` nâng nhãn.
4. Bỏ phần Task 3 Đợt 1 chưa commit khỏi worktree (đã cất `task-3-wip.patch` trong thư mục sổ SDD).
5. **Thời lượng dịch vụ chỉ là thông tin ước lượng** (chủ dự án chọn phương án B, 23/11): agent Dịch vụ
   vẫn báo thời gian làm để bot nói với khách ("khoảng 45 phút"), nhưng **mọi lịch chiếm một khung cố
   định** `settings.booking_slot_minutes` bất kể dịch vụ. **Sửa quyết định 12**: lịch nhuộm không còn chặn
   theo thời lượng dịch vụ; cái giá đã biết là hai khách có thể chồng nhau khi dịch vụ dài hơn khung (chủ
   tiệm tự điều phối).
6. **Mỗi agent chỉ biết thứ nó cần:** Agent Đặt lịch không nhận tên, id hay thời lượng dịch vụ; code ghép
   dịch vụ của `booking` vào đề xuất.

## Thiết kế

Đường file viết tắt từ `app/agents/salon/`.

### 1. Sổ lượt ghi ngay khi có dữ kiện

Hiện `turn_facts` chỉ ghi vào `salon_turns` ở cuối lượt (`turn/run.py:486`, `_record` ghi lại toàn bộ
`read_facts(state)`), nên lượt bị huỷ / quá giờ mất dữ kiện.

- Mỗi tool giao việc, `decide_pending`, `start_booking`, `end_booking` **ghi fact của mình vào
  `salon_turns` trước khi trả `Command`** (`TurnLedger.add_facts`, nối thêm; Hachimi "write before emit",
  `ledger.go:12-16`), trong vùng được che khỏi huỷ. `_shielded` chuyển từ `turn/run.py` sang một module
  `shared/` không phụ thuộc gì (asyncio thuần) để `dispatch.py` dùng được.
- Mỗi fact ghi kèm `seq` (đếm tăng trong lượt, cấp khi ghi) để `derive_booking` có thứ tự xác định khi hai
  tool cùng vòng ghi xen nhau.
- Cuối lượt `_record` **chỉ ghi phần chưa ghi**: fact code dựng sau cùng (`_fallback`) và `asked_slot`
  (mục 5). Không ghi lại fact đã ghi.
- `asks_price` hiện được áp **sau** `run_subagent` (`orchestrator/tools.py:145-147`): chuyển vào
  `run_subagent` (tham số `asks_price`) để bản ghi Mongo có cờ đúng.
- Lượt bị huỷ **trong khi** agent con đang chạy: `extract` không chạy, fact của lần gọi đó mất — chấp
  nhận; đề xuất đã tạo vẫn thấy qua `proposals`.
- Lượt bấm nút: quyết định nằm ở `TurnRecord.decision` (ghi trong transaction duyệt) — `derive_booking`
  đọc trường này cho **cả** nút và chữ, không dựa vào `DecisionFact`.
- `start_booking` / `end_booking` tự gọi `holder.mark_stale()` (ba tool giao việc và `decide_pending` đã
  có).

### 2. Dữ kiện mới

`shared/schemas.py`:

- `AgentStatusFact` thêm `job: Optional[Literal["book", "move", "cancel", "list", "info"]]` và
  `target_appointment_id: Optional[str]`, `service_ids: list[str] = []`. Code đặt từ **tool call của agent
  con** (không từ chữ): `propose_appointment` có `replaces_appointment_id` → `move`, không có → `book`;
  `propose_cancel` → `cancel`; chỉ `list_my_appointments` → `list`; chỉ `parse_time` / `find_free_slots`
  → `info`. `service_ids` = tham số `service_ids` Orchestrator truyền vào
  `appointment_task`, giải theo phiên chờ như `_session_service_ids` (`subagents/dispatch.py:313-327`) —
  code giữ, **không** chuyển cho agent con (mục 4b). Thêm `attempted_propose: bool` (agent đã gọi `propose_appointment`, kể
  cả bị từ chối).
- `ProposalFact` thêm `target_appointment_id` (đọc `proposal.appointment_id` trong DB ở `_proposal_fact`,
  `subagents/appointment/agent.py:68-76`).
- `PendingOutcome` thêm `target_appointment_id` (chép `pending.target_id` trong `_outcome`,
  `orchestrator/decide.py:175-188`).
- `TimeRole` thêm `"asked_day"`: `parse_time` trả `missing` kèm `day` (`subagents/appointment/agent.py:116-122`)
  thì ghi `TimeFact(asked_day, Moment ngày)` để không hỏi lại ngày khách đã nói.
- Fact mới (union `TurnFact`): `BookingOpenedFact(note: Optional[str])`, `BookingClosedFact(reason)`,
  `AskedSlotFact(slot)`.

### 3. `Booking` và `derive_booking`

`shared/booking.py` (chỉ import `shared/`):

```python
Slot = Literal["service", "day", "time", "choose_slot", "target"]

class Booking(BaseModel):
    status: Literal["none", "collecting", "awaiting", "booked", "closed"]
    kind: Literal["book", "move"] = "book"
    target_appointment_id: Optional[str] = None
    target_at: Optional[Moment] = None          # giờ lịch cũ, để câu dời nêu lịch cũ
    service_ids: list[str] = []
    asked: Optional[Moment] = None               # giờ khách xin còn hiệu lực
    asked_day: Optional[Moment] = None
    taken: list[Moment] = []
    offered: list[Moment] = []
    previous_at: Optional[Moment] = None         # giờ của đề xuất vừa nhả / hết hạn / thất bại
    pending_proposal_id: Optional[str] = None
    note: Optional[str] = None                   # từ start_booking, chữ model — untrusted
    missing: list[Slot] = []
    asks: dict[Slot, int] = {}
    last_event_at: Optional[datetime] = None

def derive_booking(turns: Sequence[TurnRecord], *, pending: Optional[PendingView],
                   upcoming: Sequence[AppointmentView], now: datetime) -> Booking
```

`turns`: các bản ghi `salon_turns` của **cuộc trò chuyện hiện tại**, theo `asked_at`, fact theo `seq`
(cùng truy vấn với `known_services`, `shared/context.py:269`; đọc lại sau mỗi tool vì mục 1 ghi ngay).
Hàm thuần: không đọc DB, không đọc đồng hồ.

**Đợt đặt.** Một đợt bắt đầu ở sự kiện mở khi trạng thái là `none` / `booked` / `closed`; mọi dữ kiện
trước sự kiện mở bị bỏ qua (giờ, giờ mời, dịch vụ của đợt trước không mang sang).

**Mở** (`collecting`), chỉ ba nguồn:
- `AgentStatusFact(agent="appointment", job in {"book","move"}, attempted_propose=True)`;
- `BookingOpenedFact`;
- `TurnRecord.decision.outcome == "superseded"` của đề xuất `book` / `move` (đổi giờ).

`job == "info"` (hỏi chỗ trống), `"list"`, `"cancel"` **không** mở và không giữ `booking` (Quyết định 1).

**Các trường:**
- `kind` / `target_appointment_id` / `target_at`: `move` chỉ khi (a) đợt mở từ `superseded` của đề xuất
  `move` (lịch đích từ `PendingOutcome.target_appointment_id`), hoặc (b) `AgentStatusFact.job == "move"`
  với lịch đích. `target_at` từ `upcoming`. Mọi ca khác `book`.
- `service_ids` theo thứ tự ưu tiên: dịch vụ của đề xuất (chờ hoặc vừa nhả) → `service_ids` mà
  **Orchestrator truyền** ở lần gọi `appointment_task` mới nhất trong đợt (ghi vào `AgentStatusFact`; agent
  con không thấy tham số này). `ServiceFact` của agent Dịch vụ **không** tự vào
  `booking` (khách hỏi xen giá dịch vụ khác không đổi lịch đang đặt); chúng chỉ là ứng viên để Orchestrator
  truyền vào `appointment_task`.
- `asked`: `TimeFact(asked)` mới nhất của agent Đặt lịch trong đợt, **sau** sự kiện `superseded` / `taken`
  gần nhất; `asked_day` tương tự.
- `offered` / `taken`: `TimeFact(free)` / `TimeFact(taken)` trong đợt.
- `previous_at`: giờ của đề xuất vừa `superseded`, hết hạn, hoặc quyết định `failed` / `not_approvable`.

**Trạng thái:**
- `awaiting`: có `pending` (Mongo) **hoặc** `ProposalFact` của lượt hiện tại chưa có quyết định
  (`_pending_view` loại đề xuất tạo trong lượt, `shared/context.py:223-225`).
- `booked`: quyết định `approved`; hiển thị `none` từ lượt kế.
- `collecting` lại: `superseded`; quyết định `failed` / `not_approvable`; đề xuất **hết hạn** chưa quyết
  (lần thứ nhất trong đợt — lần thứ hai → `closed`, tránh đề xuất lại mãi).
- `closed`: quyết định `rejected`; `BookingClosedFact`; quá **30 phút** từ `last_event_at`; điểm dừng
  (dưới). Hiển thị `none` từ lượt kế.
- `last_event_at` làm mới bởi: sự kiện mở, `AgentStatusFact(appointment)` trong đợt, quyết định,
  `ProposalFact`, `BookingClosedFact`. Fact của agent Dịch vụ / Thông tin tiệm không làm mới.

**`missing`** (chỉ khi `collecting`), theo thứ tự:
- `target` khi `kind == "move"` mà chưa có lịch đích;
- `service` khi dịch vụ khách nhắc **chưa rõ loại** (phiên `service` đang chờ, hoặc agent Dịch vụ trả
  `need_info` trong đợt) — quyết định 14. Khách không nhắc dịch vụ nào thì không thiếu ô này: lịch vẫn đặt
  được, đề xuất không gắn dịch vụ (như hiện nay);
- `day` khi chưa có `asked` lẫn `asked_day`; `time` khi chưa có `asked` hợp lệ;
- `choose_slot` khi có `offered` mà `asked` rơi vào `taken`.
- Rỗng mà vẫn `collecting` (đề xuất vừa nhả / hết hạn / thất bại có đủ dữ kiện): nghĩa là "đề xuất lại" —
  câu mẫu riêng ở mục 6.

**Điểm dừng (`asks`).** `AskedSlotFact(slot)` được ghi khi lượt **gửi** một câu hỏi về ô đó (mục 5).
`asks[X]` = số **lượt đã hoàn tất** (bản ghi có `ended_by`) liên tiếp có `AskedSlotFact(X)` kể từ lần cuối
X có dữ kiện mới. Khi `asks[X] >= 2`: lượt kế **không** dựng `booking_open` cho X (bot không bị ép hỏi
lần ba); nếu lượt đó cũng hoàn tất mà X không có dữ kiện mới → `closed`. Lượt đang chạy không tính, nên
câu trả lời của khách ở lượt hiện tại luôn được xét trước khi đóng.

**Ánh xạ trường hỏi → ô** (câu hỏi của phiên và `PlanAsk`): `service` → service; `day`, `week` → day;
`time`, `part_of_day` → time; `which_appointment` → target; câu mời giờ (`offer`) → choose_slot;
`confirm` → không ô (thuộc đề xuất chờ).

### 4. Checklist và đầu vào Agent Đặt lịch

- `TurnSnapshot` (`shared/context.py:108`) thêm `booking: Booking`; `load_snapshot` đọc `salon_turns` của
  thread và gọi `derive_booking`. `mark_stale()` sau mỗi tool → lần gọi model kế thấy `booking` mới.
- `render_context` (orchestrator) in khối `Booking in progress:` khi `collecting` / `awaiting`: từng ô ✓ /
  ✗ với nhãn nói, `missing`, số lần đã hỏi, lịch cũ khi dời; `note` dưới nhãn untrusted. Khối dựng lại mỗi
  lần gọi model nên không bao giờ bị cắt hay tóm tắt.
- `subagent_message` (`subagents/dispatch.py:187`) đính `booking` có cấu trúc **trước** `Task:` cho agent
  Đặt lịch; `RunContext` thêm `booking`.
- `propose_appointment` **tự điền** `replaces_appointment_id` chỉ khi `booking.kind == "move"` **và** đợt
  mở từ `superseded` của đề xuất dời; id khác → lỗi `wrong_target`. Mọi ca khác giữ như hiện nay (tham số
  chỉ có trong schema khi khách có lịch sắp tới, `subagents/appointment/tools.py:333-338`); lịch đích không
  còn trong `upcoming` → lỗi sẵn có của `own_booked`.
- **Câu đề xuất dời phải nêu lịch cũ:** act `proposal` với `kind == "move"` thêm giờ lịch cũ vào `clocks`
  (validator đòi), câu mẫu `PROPOSAL_REPLY` có bản dời nêu "từ … sang …" (`guard/templates.py:55,133-136`).

### 4b. Agent Đặt lịch không biết dịch vụ; khung lịch cố định

- **Khung cố định:** `ServiceCatalogService.duration_for` (`app/services/service_catalog.py:67`), chỗ duy
  nhất tính độ dài lịch cho chat, REST, Telegram và admin (`app/services/proposal.py:121`,
  `app/services/appointment.py:128, 237`), trả **luôn** `settings.booking_slot_minutes`. Đổi tên cho đúng
  nghĩa hoặc gỡ hàm và dùng thẳng setting — builder chọn, miễn không còn đường nào cộng thời lượng dịch vụ.
  `slot_keys` của lịch mới theo khung cố định; lịch đã có giữ nguyên. Dời lịch: khung cố định.
- **Thời lượng dịch vụ** (`Service.duration_minutes`) chỉ còn để agent Dịch vụ báo khách; guard không đòi
  nó. Trang admin / Telegram nếu đang hiển thị "xong lúc …" theo thời lượng dịch vụ thì đổi theo khung cố
  định (kiểm lúc làm).
- **Agent Đặt lịch** (`subagents/appointment/`): bỏ tham số `service_ids` khỏi tool và khỏi `RunContext`;
  bỏ `_service_refusal` / `service_state` / `require_service` (`subagents/appointment/tools.py:129-138`,
  `subagents/dispatch.py:330-337`); không đính dòng dịch vụ của `booking` vào đầu vào agent (mục 4). Agent
  chỉ còn: đọc giờ khách nói, tìm giờ trống, đề xuất / dời / huỷ / xem lịch.
- **Code ghép dịch vụ:** `propose_appointment` (đặt mới) gắn `booking.service_ids` vào đề xuất. Quyết định
  14 thành luật code: khi `service` thuộc `missing`, `propose_appointment` **ẩn** khỏi agent Đặt lịch (agent
  vẫn đọc giờ, tìm giờ trống, mời giờ); hiện lại khi dịch vụ đã rõ.
- `appointment_task` của Orchestrator **giữ** tham số `service_ids` (Orchestrator hiểu ý khách: dịch vụ nào
  là của lịch này, dịch vụ nào chỉ hỏi giá); code ghi vào `AgentStatusFact.service_ids`, không chuyển cho
  agent con.

### 5. Hai tool điều khiển mới

- `start_booking(note: str)`: khách muốn đặt / dời mà lượt này **không** gọi được agent Đặt lịch tới bước
  thử đề xuất (vd chưa nói giờ). Nếu khách đã nói giờ thì gọi `appointment_task` (fact `asked` được lưu dù
  `service_unclear`), không dùng `start_booking`. `note` qua `clip_request` (bỏ `<` `>`, `single_line`, 200
  ký tự) — đặt trong `shared/text_scan.py`. Luật `ToolRulesMiddleware`: `booking_already_open` khi đang mở;
  `must_decide_pending` khi có đề xuất chờ chưa quyết.
- `end_booking(reason: Literal["customer_declined", "customer_paused"])`: khách nói thôi / để sau. Luật:
  `no_booking` khi không mở.
- Cả hai trong `CONTROL_TOOLS` (`shared/tool_names.py`), mô tả tiếng Anh.

### 6. Guard: một luật chung

- **Tiến triển** trong lượt = có một trong: `ProposalFact` mới; phiên `appointment` mở / làm tiếp với câu
  hỏi (ô ánh xạ thuộc `missing`); `TimeFact(taken)` (code báo kín); `ask` của plan về một ô trong `missing`;
  phiên `service` vừa mở hỏi dịch vụ khi `service` thuộc `missing`; `BookingClosedFact`.
- Planner (`guard/planner.py`): `booking.status == "collecting"` sau lượt, không tiến triển, không
  `pending_undecided`, và ô đầu của `missing` có `asks < 2` → act `booking_open` (`fields`: `missing`, nhãn
  nói của checklist, lịch cũ khi dời; `clocks` / `prices` / `service_names` rỗng). Thứ tự: … `released` →
  `booking_open` → `proposal` …; `booking_open` thuộc `_BOOKING_ACTS` (`guard/planner.py:55`, nên giá chỉ
  báo khi khách hỏi); có `booking_open` thì bỏ luật hỏi lại phiên chờ lượt trước (`_earlier_session`).
- Validator: mã `booking_open` ngay sau `pending_undecided`; `HINTS["booking_open"]` tiếng Anh
  (`orchestrator/middleware/reply_guard.py:60`, giữ `set(HINTS) == set(CODES)`); JSON act nối vào
  `Verdict.missing` để lời nhắc có checklist.
- `_valid_clocks` / `_turn_service_ids` (`guard/results.py:152-174, 217-256`) **thêm giờ và dịch vụ của
  `booking` đang mở** (`asked`, `asked_day`, `offered`, `previous_at`, `target_at`, `service_ids`) để chính
  checklist không bị `unknown_time` / `wrong_service`. `offered` chỉ của đợt hiện tại.
- **Lần viết lại:** khi plan tính lại còn `booking_open` → `offered_tools` đưa đúng `appointment_task` +
  `end_booking` và `ContextMiddleware.awrap_model_call` đặt `request.override(tool_choice="required")`
  (`ModelRequest.tool_choice`, langchain 1.4.6; `langchain_openai` nhận `"required"`). Một lần mỗi lượt;
  chưa có ToolMessage của hai tool đó sau lời nhắc; cờ `booking_retry_used` (state, đặt lại ở `TurnStart`).
  Sau tool, plan tính lại **hết** `booking_open` → trả lại một lượt viết lại (`guard_rewrites` về 0, cờ
  bật); còn → không trả lại. Mọi lần gọi model khác không đặt `tool_choice`.
- `pending_undecided` và `booking_open` cùng lúc: lần viết lại mở `decide_pending` trước; sau
  `decide_pending(change)`, plan tính lại có `booking_open` → lần gọi kế được mở và ép như trên.
- **Câu mẫu** (sai lần hai; `_fallback` khi quá giờ / chạm trần; mọi `compose(plan)` ở `turn/run.py` và
  `reply_guard.py`, qua **một hàm chung**): chuyển `booking_open` thành `PlanAsk` về ô đầu của `missing`
  (có tên dịch vụ nếu có; bản "đổi lịch … từ …" khi dời; không nói "đã đặt" / "đã đổi"); `missing` rỗng →
  câu "đặt lại {dịch vụ} lúc {previous_at} không ạ?"; plan đã có `ask` của agent khác → gỡ act (một câu
  hỏi mỗi tin); plan có `offer` → không thêm câu hỏi giờ. Mở phiên `appointment` với `task` = chuỗi tiếng
  Anh cố định và memory mang `booking`. Thứ tự: settle → mở phiên → `close_opened_in_turn(keep=…)` →
  `compose`.
- **Ghi `AskedSlotFact`:** sau khi câu được gửi (model hoặc câu mẫu), `_record` ghi một fact cho mỗi ô mà
  `plan.ask` / câu hỏi phiên mở trong lượt / `offer` hỏi tới (theo bảng ánh xạ).

### 7. Lịch sử và status

- `history_for_model` (`orchestrator/middleware/context.py:70`) **giữ tool call và kết quả agent của các
  lượt trước**; phần đầu bị tóm tắt cắt ngang (`:77-79`) giữ tóm tắt + phần đuôi còn đủ cặp. Cặp tool call
  / ToolMessage phải đủ (bẫy 13; `SummarizationMiddleware` đã có `_find_safe_cutoff_point`). Sửa dòng
  prompt "Earlier turns appear only as…" (`orchestrator/prompt.py:32`).
- Đối chiếu status thêm cho hai agent (hiện chỉ Đặt lịch có `reconcile`): agent Dịch vụ `ok` hạ thành
  `need_info(service)` chỉ khi **không** có dịch vụ nào được chốt **và** không tool liệt kê / tra cứu nào
  chạy thành công (bảng giá, nhiều dịch vụ giữ `ok`); agent Thông tin tiệm `ok` hạ thành `failed` chỉ khi
  **không** có ToolMessage nào không lỗi (tiệm không bận vẫn `ok`, `subagents/shop_info/agent.py:77-80`).

### 8. Prompt (lớp phụ)

Orchestrator: đọc khối `Booking in progress`; khách đã nói giờ thì gọi `appointment_task` kể cả khi dịch vụ
chưa rõ (truyền `service_ids` của dịch vụ khách muốn **đặt**, không phải dịch vụ chỉ hỏi giá); khi báo thời
gian làm thì nói là ước lượng; khách muốn đặt mà chưa nói giờ thì `start_booking`; khách thôi thì `end_booking`; khối còn mở thì
làm tiếp việc đặt lịch trong lượt dù tin mới không nhắc tới (gọi `appointment_task` sau các agent khác);
không nói đã đổi / đã đặt khi chưa có đề xuất / lịch. Thay luật P10 cũ (`orchestrator/prompt.py:107-111`);
**giữ** luật `service_required` (`:112-115`). Agent Đặt lịch: không còn luật nào về dịch vụ; dùng `booking`
(`asked`, `previous_at`, lịch đích) thay vì đoán từ `request`. Không ví dụ tiếng Việt.

## Rủi ro còn lại

1. Lượt đầu model không gọi `appointment_task` lẫn `start_booking` → `booking` chưa mở (đo bằng eval).
2. Có đề xuất chờ, khách đổi giờ, model gắn `none` / `reject` → "đã đổi" có thể lọt (Quyết định 3; kịch bản
   eval riêng).
3. Validator không đọc nghĩa câu: lượt có tiến triển khác vẫn có thể kèm câu "đã đặt" (đã chốt từ 14/11).
4. Giữ kết quả tool làm tăng token mỗi lượt — đo token và p95, báo chủ dự án (không có tiêu chí độ trễ).
5. Model gọi `start_booking` khi khách không muốn đặt → hỏi thừa, giới hạn bởi điểm dừng và `end_booking`.

## Kiểm chứng

- **`derive_booking`** (bảng sự kiện → `Booking`): ba nguồn mở; `info` / `list` / `cancel` không mở; ranh
  giới đợt; `service_ids` theo ưu tiên, `ServiceFact` hỏi xen không vào; `move` chỉ trong hai ca; `asked`
  sau `superseded` / `taken`; `asked_day`; `awaiting` cho đề xuất trong lượt; hết hạn lần 1 → `collecting`,
  lần 2 → `closed`; `failed` / `not_approvable`; 30 phút; điểm dừng (lượt đang chạy không tính); `missing`
  từng ca kể cả rỗng; thứ tự `seq` cùng vòng; nút bấm qua `TurnRecord.decision`.
- **Ghi ngay:** lượt bị huỷ sau khi tool trả về vẫn còn fact; không ghi trùng cuối lượt; `asked_price` có
  trong bản Mongo.
- **Guard:** `booking_open` có / mất theo từng loại tiến triển; không dựng khi `asks >= 2`; giờ / dịch vụ
  checklist không bị chặn; ép đúng một lần với `tool_choice == "required"` và tools đúng
  `{appointment_task, end_booking}` (quan sát `bind_kwargs`, `tests/fakes.py:70-73`); câu mẫu từng nhánh;
  `AskedSlotFact` ghi đúng ô; câu dời nêu lịch cũ.
- **Nhiều lượt bằng model giả** (`tests/salon/turn/test_run.py`, ngày tính từ `now_utc()` thật, "thứ 4 tuần
  sau"): P10 hai lượt → đề xuất đúng giờ; P11 đổi giờ → đề xuất 10:00 cùng dịch vụ; đổi giờ đề xuất **dời**
  vẫn là dời và nêu lịch cũ; đặt mới khi đang có lịch không thành dời; hỏi xen giá dịch vụ khác → giá + hỏi
  tiếp ô thiếu, lịch giữ dịch vụ cũ; chỉ hỏi giờ mở cửa / chỗ trống → không `booking_open`; "thôi" →
  `end_booking`, kể cả khi lần viết lại bị ép; lờ câu hỏi hai lần → thôi hỏi; huỷ lịch không mở `booking`.
- **Khung cố định:** đề xuất / lịch mới mọi dịch vụ dài đúng `booking_slot_minutes`; `slot_keys` theo đó;
  agent Đặt lịch không có tham số hay dòng nào về dịch vụ; `propose_appointment` ẩn khi `service` thuộc
  `missing`, hiện khi đã rõ; đề xuất mang `booking.service_ids`; REST / admin tạo lịch cũng theo khung cố
  định.
- **Bộ đo câu** `cases.json`: 0/30 câu đúng bị chặn nhầm giữ nguyên; thêm ca `booking_open`.
- **Eval Langfuse** (hỏi chủ dự án — gọi Azure): mốc nền trên code hiện tại (henry/develop + Task 1–2 Đợt 1),
  mỗi kịch bản 4 lần, ghi pass^1, pass^4, token / lượt, p95. Thêm 7 kịch bản: hỏi xen giá khi đặt dở; trả
  lời sau 15 phút; chỉ hỏi giờ mở cửa; hỏi chỗ trống không đặt; "thôi khỏi em"; lờ câu hỏi hai lần; đổi giờ
  khi có đề xuất chờ mà model có thể gắn sai nhãn (Quyết định 3). Kịch bản `long-service-overlaps-taken`
  (nhuộm 1 giờ chiều khi 2 giờ kín) **đổi kỳ vọng** theo khung cố định: có đề xuất 13:00. Đích ở Mục tiêu 5.

## Tài liệu cập nhật cùng đợt

- `CONTEXT.md`: **quyết định 12** (khung lịch cố định, thời lượng dịch vụ chỉ là ước lượng) và dòng "Lịch
  dài theo dịch vụ" ở mục Kiến trúc; **quyết định 1** (ngoại lệ `tool_choice` đổi từ `booking_pending` / `for_booking` sang
  `booking_open`, `tool_choice = "required"` giữa `appointment_task` và `end_booking`, có cả ở lượt khách
  nói chuyện khác); quyết định 18 và bảng Chốt cứng hàng "Câu trả lời"; kiến trúc tóm tắt (sổ lượt ghi
  ngay, `booking` tính lại, hai tool mới); mục Trạng thái.
- `docs/architech-agent.md`: luật 5 và sơ đồ (hai tool điều khiển mới).
- Spec 21/11: dòng đầu "P10 / P11 thay bởi `2026-11-23-booking-state-design.md`".

## Để builder quyết

- Truy vấn đọc `salon_turns` của thread (gộp với `service_facts`) và giới hạn số lượt đọc.
- Tên module `shared/` cho `_shielded`; câu chữ câu mẫu (miễn đúng mục 6).
- Chia task: ghi ngay + fact mới → `derive_booking` → snapshot + checklist + đầu vào agent → tool điều khiển
  → guard + ép + câu mẫu → lịch sử + status → prompt → nhiều lượt → eval.
