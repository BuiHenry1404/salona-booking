# Đợt 1: giữ yêu cầu đặt lịch qua câu hỏi dịch vụ (P10), đổi giờ khi có đề xuất chờ (P11) + giá dạng số máy

> **Đã thay một phần (23/11):** P10 / P11 và các task 3–12 thay bởi `docs/superpowers/specs/2026-11-23-agent-loop-design.md`. Còn hiệu lực: giá dạng nói và `machine_price` (Task 1–2, đã commit).

Ngày 21/11/2026. Nguồn: `docs/2026-11-18-bugfix-approach.md` mục 1.1, 1.2 và lộ trình mục 5. Chủ
dự án chọn Cách A cho P10 (18/11), Fable duyệt hướng xử lý (vòng 4, 18/11). Review 21/11 thêm phần
rủi ro còn lại và câu mẫu dự phòng có nhắc dịch vụ (chủ dự án chọn phương án (b), 21/11). Review
Fable spec 21/11 ("đạt nếu sửa"): đã sửa P10.1 (`booking_request` riêng), P10.2–P10.4 (các đường mất
yêu cầu; `booking_handled` thay `service_refused`), P10.7 (trần), P10.8 (hàm chung cho mọi `compose`;
thay phiên thay vì gộp), P10.9 (dòng prompt mâu thuẫn), M.2. Câu hỏi `tool_choice` đã chốt: ép (P10.7).
Bổ sung 21/11 (chủ dự án duyệt đưa vào Đợt 1): **P11** — lỗi tìm thấy bằng bộ eval Langfuse
(`feat/langfuse-evals`, kịch bản `change-time-while-pending`), cùng gốc với P10. Review Fable vòng 2
(21/11, "đạt nếu sửa"): viết lại P11; siết P10.4 (`booking_handled`), P10.7 (trả lại lượt viết lại),
P10.8 (`offer`), P10.3 (giữ phiên); luật chéo trường có mã riêng; `_service_choices`.

## Vì sao

Lần thử live cuối 15/11 (Azure thật, code `b27d5a3`) còn hai lỗi khách thấy:

1. **P10 — rơi ý định đặt lịch.** Khách: *"cô muốn cắt tóc thứ 4 lúc 2h chiều, giá bao nhiêu?"* →
   bot hỏi cắt tóc nữ hay nam (đúng) → khách: *"cắt tóc nữ"* → bot chỉ báo giá, **quên đặt 2 giờ
   chiều thứ Tư**. Luật prompt P10 đã thêm (`b27d5a3`) nhưng model không làm theo.
   Nguyên nhân trong code:
   - Lượt 1 Orchestrator chỉ gọi `service_task` (prompt dặn "chưa rõ dịch vụ thì đừng đặt"), nên giờ
     khách xin không được lưu ở đâu ngoài chữ khách trong lịch sử.
   - Có gọi `appointment_task` thì `propose_appointment` trả `service_unclear`, kết quả `failed`
     không mở phiên chờ; lượt sau planner không có dữ kiện gì về yêu cầu đang treo.
   - Lần viết lại của guard ẩn mọi tool (`orchestrator/middleware/context.py::offered_tools`), nên dù
     validator có chặn câu chỉ báo giá, model cũng không gọi được `appointment_task`.
2. **Giá viết kiểu số máy** ("100000-150000") khi bot liệt kê nhiều dịch vụ. Orchestrator chỉ thấy
   số nguyên thô `price_min`/`price_max` trong tóm tắt kết quả tool (`subagents/dispatch.py::_summary`);
   `scan_money` bỏ qua số không đơn vị nên validator cho qua.

3. **P11 — đổi giờ khi đang có đề xuất chờ** (bộ eval Langfuse 21/11, run `toan-bo-v4-20261121-1412`,
   kịch bản `change-time-while-pending`). Đề xuất chờ: Sơn thường 9 giờ sáng mai. Khách: *"à đổi sang
   10 giờ đi em"* → Orchestrator gọi `decide_pending(label="change")`, code nhả đề xuất cũ
   (`outcome: superseded`), rồi model **không gọi `appointment_task`** và trả lời *"đề nghị … lúc 9
   giờ sáng mai đã được đổi rồi ạ"* — khách tưởng đã đổi, thật ra không còn đề xuất nào. Guard cho
   qua vì plan chỉ có hành động `released`, không có gì đòi đề xuất mới. Cùng gốc với P10: một ý định
   đặt lịch mà chỉ model nhớ, code không giữ, guard không kiểm.

Các lỗi này chặn việc chạy thật A/B và mở PR tiếp theo. Bộ eval cùng ngày còn thấy hai lỗi khác
(`two-bookings-one-message`: gộp hai lịch thành một; `reschedule-own-appointment`: đã có giờ vẫn hỏi
lại giờ) — để đợt sau (mục Không làm).

## Mục tiêu

1. Ca P10 ở trên (hai lượt) ra **đề xuất 2 giờ chiều thứ Tư cho Cắt tóc nữ, kèm giá** — bằng model
   giả trong test, rồi bằng chạy thật (hỏi chủ dự án trước).
2. Yêu cầu đặt lịch bị treo vì phải hỏi dịch vụ được **code giữ** qua lượt và **guard kiểm được**: plan
   có hành động `booking_pending`, câu cuối thiếu đề xuất thì bị chặn.
3. Orchestrator thấy giá **dạng nói** ("100 đến 150 nghìn"); câu có giá dạng số máy bị chặn
   (`machine_price`) và viết lại.
4. Ca P11 ra **đề xuất mới đúng giờ mới** (10 giờ sáng mai, cùng dịch vụ), hoặc — nếu khách không nói
   giờ mới — câu hỏi giờ có phiên chờ agent Đặt lịch; **không bao giờ** kết thúc lượt chỉ với đề xuất
   cũ bị nhả.
5. Không câu đúng nào trong `tests/salon/guard/accuracy/cases.json` bị chặn nhầm sau thay đổi.
6. Bộ eval Langfuse (`scripts/eval_langfuse.py run`) so với mốc 21/11 (14/20): các kịch bản
   `p10-service-then-booking`, `missing-time-asks`, `change-time-while-pending`,
   `price-list-no-raw-digits` đạt; không kịch bản nào đang đạt bị trượt.

## Không làm

- Cách B (code tự gọi agent Đặt lịch khi dịch vụ vừa rõ) — lệch quyết định 1 (router bằng code chỉ
  cho nút bấm). Chỉ xét lại nếu chạy thật thấy Cách A vẫn sót nhiều.
- Lưu giờ đã kiểm từ lượt 1 (gọi `parse_time` ở lượt 1) — gần Cách B, để sau nếu cần.
- Tool / tham số đóng phiên sớm khi khách bỏ yêu cầu (quyết riêng; phiên hết hạn 10 phút).
- Mọi mục Đợt 2, Đợt 3 của tài liệu bugfix.
- Hai lỗi eval 21/11 ngoài P11: gộp hai lịch một tin thành một đề xuất (`two-bookings-one-message`),
  và dời lịch đã có giờ vẫn rơi về câu mẫu hỏi giờ (`reschedule-own-appointment`).

## Anti-goals (thành công về kỹ thuật nhưng vẫn là thất bại)

- Bot báo "đã đặt" khi mới đề xuất, hay tự ghi lịch không qua bước đồng ý của khách.
- Bot báo "đã đổi" khi chỉ mới nhả đề xuất cũ mà chưa có đề xuất mới (P11).
- Bot hỏi hai câu trong một tin (câu hỏi phiên cũ + câu hỏi giờ).
- Code đọc / phân tích chữ khách hay chữ `request` để đoán ý (bẫy 21).
- Câu đúng bị chặn nhầm vì `machine_price` (số điện thoại tiệm, ngày, năm).
- Lần viết lại lặp gọi `appointment_task` tới trần.

## Ràng buộc (từ CONTEXT.md, không phá)

- Gói `app/agents/salon/` **0 regex** (`tests/test_regex_budget.py`); validator chỉ kiểm dữ kiện,
  **không từ điển ngữ pháp / ý định**.
- Mọi câu qua guard; viết lại tối đa 1 lần rồi câu mẫu (có một ngoại lệ có giới hạn, mục P10.7).
- Cổng ghi duy nhất `orchestrator/decide.py::apply_decision` (`tests/test_write_fence.py`).
- Không `interrupt()`; phiên chờ ở `waiting_sessions`.
- Prompt và lời nhắc viết lại bằng **tiếng Anh, không câu mẫu tiếng Việt**. Câu mẫu tiếng Việt chỉ
  nằm trong `guard/templates.py`.
- Không tin chữ model agent con (`SubagentResult.status` / `error_code`): dữ kiện lấy từ ToolMessage
  và DB.
- Không chạy Azure thật khi chưa hỏi chủ dự án.

## Approaches

| Cách | Nội dung | Được / mất | Kết luận |
|---|---|---|---|
| Chỉ prompt | Luật P10 trong prompt Orchestrator | Rẻ; nhưng đã thử (`b27d5a3`), model không theo | Đã thất bại |
| **A** | Orchestrator đánh dấu `for_booking` (tham số bắt buộc), code giữ yêu cầu trong phiên chờ agent Dịch vụ, plan có `booking_pending`, guard kiểm, lần viết lại được gọi `appointment_task` | Đúng kiến trúc (Orchestrator quyết, code giữ và kiểm); nhưng vẫn dựa vào model đặt cờ đúng ở lượt 1 | **Chọn** (chủ dự án 18/11) |
| B | Dịch vụ vừa rõ thì code tự gọi agent Đặt lịch | Chắc nhất; nhưng code thành router, lệch quyết định 1 | Loại |

Giá: chỉ thêm mã validator thì model vẫn chép số thô rồi bị viết lại liên tục → sửa **gốc** (dữ kiện
có chuỗi giá dạng nói) **và** thêm mã làm lưới an toàn.

## Thiết kế — P10

Đường file viết tắt từ `app/agents/salon/`.

### P10.1 Tham số `for_booking` và `booking_request`

`service_task` (`orchestrator/tools.py`) thêm hai tham số **bắt buộc, không mặc định** (cùng mẫu
`asks_price`; "bắt buộc" do `ToolRulesMiddleware._bad_args` ép, `tool_rules.py:88-99` — **không**
bật strict của API vì strict không đi cùng gọi tool song song trên Azure):

- `for_booking: bool` — `true` khi khách nêu / hỏi dịch vụ để đặt lịch.
- `booking_request: Optional[str]` — **khác null khi `for_booking=true`** (`_bad_args` từ chối nếu
  thiếu): lịch khách xin, **ngày giờ đúng như lời khách, không tự tính** (review Fable 21/11 mục 1:
  `request` gửi agent Dịch vụ là việc tra dịch vụ, có thể không chứa giờ). Null khi `false`.

Wrapper truyền `for_booking`, `booking_request`, `asks_price` xuống `run_subagent` qua tham số mới
`extra_memory: dict` (ghép OR `asked_price` làm trong **dispatch**, không trong wrapper — wrapper không
thấy memory phiên). Mô tả tham số bằng tiếng Anh, không ví dụ tiếng Việt.

### P10.2 Code giữ yêu cầu qua lượt

Agent Dịch vụ trả `need_info` cho lần gọi `for_booking=true` → `dispatch.py` ghi `for_booking: true`,
`booking_request` (chuỗi ở P10.1 — chỉ để Orchestrator / agent Đặt lịch đọc, **code không phân
tích**), `asked_price` vào phiên chờ agent `service`.

- **Nơi lưu (quyết định của controller, theo review mục 5):** ba khoá nằm trong `memory` nhưng
  `render_session` (`dispatch.py:180-181`) **bỏ qua** chúng khi in cho agent con — agent Dịch vụ không
  được thấy yêu cầu đặt lịch. Dòng phiên của Orchestrator (`shared/context.py::_render_sessions`,
  `:374-384`) in thêm dấu "giữ yêu cầu đặt lịch" (dữ kiện code, không đoán ý) để model biết lượt này
  còn việc đặt lịch.
- `extract_service` dựng lại `memory` chỉ với `candidates`/`service_ids`
  (`subagents/service/agent.py:103-106`), nên khi phiên hỏi lại `need_info`, `dispatch.py` **gộp
  giữ** ba khoá trên.
- Lượt 1 agent Dịch vụ trả `failed`: không mở phiên, không lưu — chấp nhận, log
  `booking_request_lost` (không chữ khách).
- Phiên hết hạn 10 phút như mọi phiên.

### P10.3 Thành dữ kiện của lượt trước khi phiên đóng

Agent Dịch vụ trả `ok` **và có ít nhất một `ServiceFact` `identified`**:

- trong lần gọi `continue_session=true` của phiên có `for_booking`, hoặc
- trong lần gọi `for_booking=true` một lượt (dịch vụ rõ ngay),

→ **trước khi** `_write_session` đóng phiên (`dispatch.py:299-306`), dispatch thêm turn fact mới
`BookingRequestFact(booking_request, service_ids, asked_price)` (`shared/schemas.py`, thêm vào union
`TurnFact`; `shared/context.py::_render_fact` in nó). Lần trả bảng giá (không dịch vụ nào
`identified`) thì không.

- `asked_price` đã lưu được **OR** vào các `ServiceFact` `identified` của lần gọi đó, **trong
  dispatch**; planner đã ưu tiên `asked_price` nên không sửa planner cho giá.
- Lượt 2 Orchestrator đặt `for_booking=false` thì giá trị đã lưu **vẫn thắng** (khách thường chỉ đáp
  "cắt tóc nữ"); log `booking_request_kept` (không có chữ khách).
- `continue_session=false`: nếu phiên đang giữ yêu cầu **và** dịch vụ vừa `identified` nằm trong
  `memory.candidates` của phiên thì **vẫn giữ** (dữ kiện: khách đang trả lời đúng câu hỏi đó, chỉ là
  model đặt cờ sai — review mục 2a); không thì bỏ, log `booking_request_dropped`.
- Agent Dịch vụ trả `ok` mà **không** dịch vụ nào `identified` trong phiên giữ yêu cầu: **giữ phiên
  mở** cùng ba khoá — chỉ **bỏ bước `close`** (`dispatch.py:299-306`), không ghi lại phiên, hạn 10
  phút không gia hạn; log `booking_request_unresolved` (review mục 2b; vòng 2 câu hỏi 6).

### P10.4 Cờ "agent Đặt lịch đã thật sự xử lý" do code đặt

(Thay `service_refused` cũ — review Fable vòng 1 mục 2d; siết lại theo review vòng 2 mục 2, 3, 6.)

`Extracted` (`subagents/dispatch.py:100`) thêm `booking_handled: bool = False`. Code đặt `True` khi
lần gọi agent Đặt lịch để lại **dữ kiện khách sẽ được báo**, và chỉ khi đó:

- tạo được đề xuất **đúng loại**: có lịch đích (P11, đề xuất dời bị đổi) thì phải là đề xuất `move`
  đúng lịch đích đó (`ProposalFact` thêm trường id lịch đích); không có lịch đích thì đề xuất `book`;
- có `TimeFact` `taken` (giờ kín — code tự báo ở câu cuối);
- dispatch **mở phiên** `appointment` hỏi giờ / mời giờ (`_write_session`) — **trừ** khi ToolMessage
  của lần gọi có `service_unclear` / `service_required`, hay `question_fields` chỉ có `service`
  (agent hỏi lại dịch vụ vừa rõ — vòng 2 mục 6);
- lỗi **về giờ** (`time_passed`, `closed_day`, `outside_hours`, `slot_unavailable`, `already_yours`)
  trong một lượt **có `BookingRequestFact`**: dispatch **mở phiên** `appointment` hỏi giờ (`fields =
  ["time"]`, `task` như P10.8, mã lỗi giờ ghi vào `memory.time_error`) rồi mới đặt `True` — plan có
  `ask(time)` của phiên nên câu trả lời phải hỏi giờ mới (vòng 2 mục 2: trước đây cờ `True` gỡ
  `booking_pending` mà plan không còn gì bắt buộc, câu "đã đổi" / chỉ báo giá lọt guard).

`timeout`, `model_error`, `schema_invalid`, agent khai `failed` mà không có dữ kiện trên → `False`.
Dispatch chép vào trường mới `AgentStatusFact.booking_handled: bool` (`shared/schemas.py:73-76`), bất
kể agent con khai status gì.

### P10.5 Planner

- `ActKind` (`guard/planner.py:47`) và `_BOOKING_ACTS` thêm `"booking_pending"`, đứng ngay trước
  `proposal`.
- Dựng từ `BookingRequestFact` của lượt. `fields` (JSON cho model) chứa `services` (tên) và
  `booking_request` (lọc `<` `>`, cắt tối đa 200 ký tự). `PlanAct.clocks`, `prices`, **`service_names` rỗng** — hành
  động này không bao giờ làm `plan_missing` đòi tên dịch vụ (`validator.py:101`).
- **Không dựng** khi:
  - trong lượt có `AgentStatusFact(agent="appointment", booking_handled=True)` (P10.4). Không phụ
    thuộc thứ tự fact: ca gọi `service_task(continue)` và `appointment_task` **cùng vòng** (agent Đặt
    lịch chạy trên snapshot cũ, bị từ chối `service_unclear`) có `booking_handled = False` nên
    **giữ** hành động;
  - `results.pending_undecided`.
- Plan có `booking_pending` thì **bỏ** luật hỏi lại phiên chờ lượt trước (`_earlier_session`,
  `planner.py:194-213`); `asks_already` (`planner.py:361`) tính `booking_pending` như đã có câu hỏi.

### P10.6 Validator

Mã mới `booking_pending`, đứng ngay sau `pending_undecided` trong `CODES`: plan cuối còn hành động
`booking_pending`. Không ảnh hưởng `plan_missing`.

### P10.7 Lần viết lại được gọi `appointment_task` (sửa quyết định 18)

CONTEXT quyết định 18 và `docs/architech-agent.md` luật 5 ghi "lần viết lại không có tool". Ngoại lệ
mới (chủ dự án duyệt 18/11): lần viết lại giữ `decide_pending` khi có `pending_undecided` (đã có)
**và** `appointment_task` khi có `booking_pending`. Giới hạn:

- `offered_tools` chỉ đưa `appointment_task` khi **plan tính lại tại lần gọi đó vẫn còn
  `booking_pending`**, **chưa có ToolMessage `appointment_task` nào sau lời nhắc viết lại** (lần gọi
  bị `ToolRulesMiddleware` từ chối cũng tính) **và `booking_retry_used` còn `False`** (review mục 6:
  không có điều kiện này thì sau khi trả lại lượt viết lại, lời nhắc mới nằm sau ToolMessage và tool
  được mở lần hai). Cần đưa `codes` và trạng thái "đã gọi sau lời nhắc"
  vào `offered_tools` (hiện nhận `codes=hint_codes(messages)`).
- **Ép gọi `appointment_task` (`tool_choice`) — chủ dự án chốt 21/11, sửa quyết định 1:** đúng lần gọi
  model mà `offered_tools` đưa `appointment_task` theo luật trên, `ContextMiddleware.awrap_model_call`
  đặt `request.override(tool_choice=<appointment_task>)` (`ModelRequest.tool_choice`, langchain 1.4.6)
  — model **phải** gọi tool, không viết chữ; chỉ điền tham số. Giới hạn:
  - chỉ ở lần viết lại, chỉ khi plan tính lại còn `booking_pending`, **tối đa một lần mỗi lượt**
    (cùng điều kiện "chưa có ToolMessage `appointment_task` sau lời nhắc" và `booking_retry_used`);
  - mọi lần gọi model khác (kể cả lần ngay sau tool đó) **không** đặt `tool_choice` (tự chọn như cũ),
    không thì lặp;
  - lần bị ép chỉ có một tool trong danh sách đưa model, nên không có gọi song song (Azure không cho
    gọi song song khi ép một hàm) — không ảnh hưởng;
  - lần gọi bị ép vẫn qua `ToolRulesMiddleware`; tool bị từ chối hay agent thất bại thì đi tiếp như
    P10.7 / P10.8 (không trả lại lượt viết lại, sai tiếp thì câu mẫu).
  Lý do: lỗi P10 / P11 là "model đã tự đánh dấu phải đặt / đổi lịch nhưng lại viết chữ"; ép đóng nhánh
  đó ở lần viết lại. Code **không** đọc chữ khách để chọn agent — chỉ hoàn thành intent model đã khai
  (`for_booking` / `new_request` → `BookingRequestFact`). Không cứu được ca lượt đầu model quên đánh dấu
  (rủi ro còn lại 1).
- Sau khi `appointment_task` chạy trong lần viết lại **và plan tính lại không còn `booking_pending`**
  (vòng 2 mục 8: tool bị `ToolRulesMiddleware` từ chối hay agent `failed` thì không trả lại — chỉ thêm
  hai lần gọi model vô ích): **trả lại một lượt viết lại** (câu đầu có đề
  xuất thật chưa từng được viết lại). Làm trong `ReplyGuardMiddleware.aafter_model` khi câu chữ thường
  kế tiếp tới (hàm bỏ qua message có tool call, `reply_guard.py:124`): sau lời nhắc đã có ToolMessage
  `appointment_task` và cờ state `booking_retry_used` còn `False` → coi câu đó là lần thử đầu: xoá
  lời nhắc cũ, `guard_rewrites = 0`, `booking_retry_used = True`. Cờ khai trong
  `orchestrator/state.py`, đặt lại `False` đầu lượt cạnh `guard_rewrites` (`turn_start.py:86`).
  Lần gọi model ngay sau tool vẫn `rewriting = True` (`context.py:146`) nên không mở lại mọi tool.
  Lần sai tiếp theo → câu mẫu như thường.
- `pending_undecided` và `booking_pending` cùng lúc: lần viết lại dùng cho `decide_pending` trước;
  còn `booking_pending` thì theo luật trên (chấp nhận có thể rơi về câu mẫu).

### P10.8 Câu mẫu và phiên chờ (sai lần hai, hết giờ, chạm trần)

Chỉ khi plan cuối vẫn còn `booking_pending`. Không in giờ (code không có giờ đã kiểm, và không phân
tích `booking_request`).

- Plan đã có `offer` (agent trả `ok` kèm giờ trống, không đề xuất, không phiên): hàm chung **không**
  thêm câu hỏi giờ (đã có lời mời chọn giờ — một câu hỏi mỗi tin), vẫn mở phiên `appointment` với các
  giờ đó làm `options` (vòng 2 mục 8).
- **Một hàm chung** (vd `guard/booking_pending.py::settle_for_template(plan, results)`) chuyển hoặc
  gỡ hành động `booking_pending` và trả phiên cần mở; dùng ở **mọi** chỗ gọi `compose(plan)`:
  `reply_guard.py` (sai lần hai) **và** `turn/run.py` (`_fallback` khi quá giờ / chạm trần,
  `:354-371`, `:427-437`) — review mục 3. Plan đưa vào `compose` không bao giờ còn hành động
  `booking_pending` (không rơi xuống `GENERIC_FALLBACK` ở `templates.py:223`).

- Chuyển hành động thành `PlanAsk(fields=["time"], options=[], agent="appointment")` để câu hỏi đứng
  **cuối** (sau câu giá) và `asked_session = "appointment"` (R12 giữ phiên mở).
- **Câu mẫu có nhắc dịch vụ (chủ dự án chọn (b), 21/11):** khách đã nói giờ ở lượt 1, nên câu hỏi
  không được nghe như bot chưa nghe gì. Thêm câu mẫu riêng trong `guard/templates.py`, dùng khi `ask`
  sinh ra từ `booking_pending`, nêu tên dịch vụ vừa rõ (tên lấy từ danh mục, code đã kiểm), ví dụ:
  *"Dạ để em đặt lịch Cắt tóc nữ cho {address}, {address} nói lại giúp em giờ muốn đặt ạ?"*. Không
  nói "đã đặt" / "đã ghi" (anti-goal). Không có tên dịch vụ thì dùng `FIELD_QUESTION["time"]`.
  `PlanAsk` cần mang dấu hiệu nguồn (`booking_pending`) và tên dịch vụ — cách mang để builder chọn.
- Plan cuối **đã có** `ask` của một phiên mở trong lượt bởi agent khác → `ask` đó thắng: **gỡ** hành
  động `booking_pending` khỏi `acts`, không mở phiên `appointment` (một câu hỏi mỗi tin); yêu cầu vẫn
  nằm trong phiên agent Dịch vụ nếu phiên đó còn mở, không thì mất — log `booking_request_lost`.
- Phiên chờ agent `appointment`:
  - **chưa có** → mở mới: `task = booking_request`, `memory.service_ids` = dịch vụ vừa rõ,
    `fields = ["time"]`;
  - **đã có** → **thay** bằng phiên mới như một việc mới (`task = booking_request`, `service_ids` vừa
    rõ, `fields = ["time"]`, `opened_turn_id` = lượt hiện tại), **chỉ giữ `next_requests`** của phiên
    cũ. Không gộp vào `task` cũ: `_session_service_ids` cho dịch vụ của phiên thắng
    (`dispatch.py:311-325`), gộp sẽ gắn dịch vụ mới vào việc cũ — dạng lỗi live run 4 (review mục 8).
  - `WaitingSessionRepository.upsert` `$set` cả document (`repositories/waiting_session.py:18-28`):
    dựng **đủ** document rồi gọi `open`; không thêm đường cập nhật từng phần.
- Lượt 3 khách trả lời giờ → Orchestrator tiếp phiên agent Đặt lịch như mọi phiên chờ.

### P10.9 Prompt (lớp phụ)

Prompt Orchestrator (`orchestrator/prompt.py`, tiếng Anh): mô tả `for_booking` / `booking_request`;
khi plan có `booking_pending` thì gọi `appointment_task` (sau khi agent Dịch vụ đã xong, **không cùng
vòng**) với dịch vụ vừa rõ và `booking_request` chép vào `request`, rồi mới trả lời. Lời nhắc viết lại
cho mã `booking_pending` (tiếng Anh, JSON như các mã khác) bảo chép `booking_request` vào
`appointment_task.request`.

**Sửa / xoá các dòng prompt đang mâu thuẫn** (review mục 4):

- `prompt.py:104-105` ("do not ask for a booking until the service is clear") — giữ ý "không đề xuất
  khi dịch vụ chưa rõ", nhưng nói rõ phải đánh dấu `for_booking` + `booking_request`;
- `prompt.py:106-110` (luật P10 cũ, "in that same turn") — **thay** bằng luật `booking_pending` ở
  trên; bỏ chữ "same turn" để không dẫn tới gọi cùng vòng với `service_task`;
- `prompt.py:111-114` ("With service_unclear, ask the customer which service they mean") — thêm ngoại
  lệ: phiên Dịch vụ vừa xong trong lượt (dịch vụ đã rõ) thì gọi lại `appointment_task`, không hỏi lại;
- `_REQUEST_DESCRIPTION` (`orchestrator/tools.py:46-49`) — khớp với cách dùng mới.


## Thiết kế — P11 (đổi giờ khi có đề xuất chờ)

Dùng lại cơ chế P10: một `BookingRequestFact` do code sinh → plan có `booking_pending` → validator
chặn câu thiếu đề xuất → lần viết lại được gọi `appointment_task` → sai lần hai thì câu mẫu hỏi giờ
và mở phiên agent Đặt lịch. Khác ở **nguồn** của yêu cầu và ở **lịch đích** khi đề xuất cũ là đề
xuất dời. (Viết lại theo review Fable vòng 2, 21/11, mục 1–5, 9, 10.)

### P11.1 Tham số `new_request` của `decide_pending`

`decide_pending` (`orchestrator/tools.py:144-156`) thêm `new_request: Optional[str]`: **lịch đầy đủ
sau khi đổi** — phần khách đổi theo **lời khách**, phần khách không nhắc (ngày, buổi, dịch vụ) lấy
theo **nhãn nói của đề xuất chờ** trong khối bối cảnh; không tự tính ngày giờ (vòng 2 mục 4: khách chỉ
nói "10 giờ", ngày "mai" nằm ở đề xuất cũ; sau khi nhả, agent Đặt lịch không còn thấy đề xuất đó).
Mô tả tiếng Anh, không ví dụ tiếng Việt.

- **Bắt buộc khi `label="change"`**: luật chéo trường riêng trong `ToolRulesMiddleware._violation`
  với mã và gợi ý riêng `missing_new_request` (`_bad_args`, `tool_rules.py:88-99`, chỉ kiểm schema —
  vòng 2 mục 7). Cùng cách cho P10.1: `missing_booking_request` khi `for_booking=true`.
- Có thể null ở mọi nhãn khác — kể cả `approve` mà veto hạ thành `change` (P11.2).

### P11.2 Code sinh `BookingRequestFact` khi đề xuất bị nhả vì đổi

Trong wrapper `decide_pending`, khi `apply_decision` trả **`outcome == "superseded"`** — theo kết quả,
**không theo nhãn model gửi**: `approve` kèm giờ khác bị veto hạ thành `change`
(`orchestrator/decide.py:159-160`, `tools.py:164-174`) cũng ra `superseded` với `new_request = null`
(vòng 2 mục 1) — code thêm `BookingRequestFact` vào `turn_facts`, dữ kiện lấy **từ đề xuất vừa nhả
trong DB**:

- `booking_request` = `new_request` — **nullable**. Null thì `fields` của `booking_pending` ghi rằng
  giờ mới nằm trong câu khách lượt này (chữ tiếng Anh cố định), và `task` của phiên P10.8 là một chuỗi
  tiếng Anh cố định ("Rebook the released proposal at the new time the customer asked for");
- `service_ids` = dịch vụ của đề xuất cũ; `asked_price = False`;
- `previous_at` = `Moment` của đề xuất cũ (`PendingView.at`), in vào `fields` của `booking_pending`
  để lần gọi `appointment_task` và lần viết lại còn ngày / buổi gốc (vòng 2 mục 4);
- `source: Literal["service", "change"]` (P10 = `"service"`);
- đề xuất cũ là **dời** (`proposal_kind == "move"`): `target_appointment_id` = lịch đích của đề xuất
  cũ. Đề xuất **huỷ** bị "đổi" → không sinh fact.

`change` bị veto `same_time_as_pending`, hay `outcome` khác `superseded` → không sinh, như hiện nay.
`booking_request` / `new_request` là chữ model viết lại lời khách, nằm trong `salon_turns.facts` (TTL 7
ngày) như các fact khác: lọc `<` `>`, cắt 200 ký tự trước khi ghi (quyết định của controller).

### P11.3 Lịch đích tới được `propose_appointment` (bẫy 22)

`appointment_task` không có tham số lịch đích và `request` cấm chứa id (`orchestrator/tools.py:46-49`)
— nên lịch đích đi **bằng code** (vòng 2 mục 3):

- `dispatch.run_subagent` của agent Đặt lịch đọc `BookingRequestFact` nguồn `change` có
  `target_appointment_id` trong lượt (hoặc `memory.target_appointment_id` của phiên P10.8) và đặt vào
  `RunContext`;
- `propose_appointment` có lịch đích trong `RunContext` thì **tự điền** `replaces_appointment_id` khi
  model để null; model gửi một id khác → từ chối mã riêng `wrong_target`;
- `booking_handled` chỉ `True` khi đề xuất mới là `move` đúng lịch đích (P10.4) — đề xuất `book` không
  gỡ `booking_pending`.

### P11.4 Cùng lượt với P10, dịch vụ, câu mẫu

- **Một hành động duy nhất** khi lượt có cả fact `change` và fact `service` (khách đổi cả dịch vụ:
  "à đổi sang cắt tóc 10 giờ đi" — vòng 2 mục 5): dịch vụ lấy từ fact `service` mới nhất nếu có, lịch
  đích và `previous_at` lấy từ fact `change`. Lượt vừa **mở phiên Dịch vụ** (`need_info`) thì planner
  **không** dựng `booking_pending` — yêu cầu nằm trong phiên đó theo P10.2 (fact `change` ghi thêm
  `target_appointment_id` / `previous_at` vào memory phiên).
- `ToolRulesMiddleware._service_choices` (`tool_rules.py:102-113`) nhận thêm `service_ids` của mọi
  `BookingRequestFact` của lượt — sau khi nhả, `snapshot.pending` là None nên dịch vụ của đề xuất cũ
  có thể bị `unknown_service` và đốt lượt gọi tool duy nhất của lần viết lại (vòng 2 mục 9).
- Hành động `released` vẫn đứng trước `booking_pending`. Câu mẫu: cần câu `released` **riêng** khi
  theo sau là `booking_pending` (không dùng `REJECTED_REPLY`, `templates.py:43`, vốn đã mời "muốn giờ
  khác thì nhắn em" — thành hai lời mời), và bản cho đề xuất **dời** ("đổi lịch …" chứ không "đặt lịch
  …") (vòng 2 mục 10).
- Phiên `appointment` mở ở P10.8 cho fact nguồn `change` mang `target_appointment_id` và
  `previous_at` trong `memory`, và **giữ `next_requests`** nếu phiên cũ có (hai lịch một tin).
- `offered_tools`: sau `decide_pending` thành công `pending_decided = True` nên `appointment_task` đã
  được mở ở vòng thường (`context.py:107-110`); không đổi.

### P11.5 Prompt (lớp phụ)

Mô tả `new_request`; luật: sau `decide_pending(change)` gọi `appointment_task` **trong cùng lượt** với
lịch mới đầy đủ, rồi mới trả lời; không được nói đã đổi khi chưa có đề xuất mới. Lời nhắc viết lại
của mã `booking_pending` dùng chung với P10, có `previous_at` khi nguồn là `change`.

## Thiết kế — giá dạng số máy

### M.1 Gốc: dữ kiện có giá dạng nói

`dispatch.py::_summary` đổ chung dữ kiện cho ba agent; thêm cách đổ riêng cho `ServiceFact`: bỏ
`price_min`/`price_max`, thêm chuỗi `price = spoken_price(price_min, price_max)`
(`guard/results.py:106`). Code vẫn đọc số từ `turn_facts`, không từ tóm tắt. `_render_fact`
(`shared/context.py:407`) in thêm chuỗi `price` cho dòng `Facts this turn`. Prompt agent Dịch vụ
không đổi (nó đọc đầu ra tool của chính nó). Test kiểm tóm tắt của agent Dịch vụ đổi theo.

### M.2 Lưới an toàn: mã `machine_price`

`guard/validator.py`, đứng ngay sau `machine_time` trong `CODES`. Hàm
`_has_machine_price(text, shop_phone_digits)` quét ký tự thuần (0 regex):

- **Bắt:** "số máy" = dãy ≥ 5 chữ số liền (`100000`), hoặc dãy có dấu nhóm nghìn — `.` / `,` theo
  sau bởi **đúng 3 chữ số**, lặp được (`100.000`, `1.200.000`) — **không có đơn vị tiền theo sau**.
- **Bộ quét riêng:** không dùng lại `_tokenize_money` — nó gộp nhóm chữ số và bỏ độ dài nhóm, nên
  không phân biệt được `100.000` với `1.5` (review mục 10).
- **Đơn vị tiền** = `_MONEY_UNITS` sẵn có (`shared/text_scan.py:43-51`); dùng lại, không lập danh
  sách mới.
- **Khoảng giá:** số bên trái của khoảng (`-`, `–`, `đến`, `tới`) mượn đơn vị của số bên phải
  ("350.000 - 700.000đ" không bị bắt). Lưu ý `scan_money` hiện chỉ coi `-` là gạch, không coi `–`:
  bộ quét mới nhận cả hai; `scan_money` không đổi trong đợt này (ghi ca `–` vào test để thấy lệch).
- **Không bắt:** mọi dãy chữ số nằm trong số điện thoại tiệm (`results.shop_phone`, so theo chữ số,
  không điều kiện, kể cả "0901.234.567"; dạng "+84 901…" so phần sau mã nước với số bỏ số 0 đầu);
  năm 4 chữ số; ngày ("14/11", "15.11.2026"); giờ (đã có `machine_time`).
- **Biết là sót (chấp nhận):** "100-150" không đơn vị, "100 000" cách bằng khoảng trắng, "100.000
  VND" (`_MONEY_UNITS` không có "vnd" — bị bắt là số máy; nên có test ghi rõ hành vi).

Lời nhắc viết lại (tiếng Anh): *"Write prices exactly as the `price` strings in the facts or the
reply plan say them; never as raw digits."* Prompt Orchestrator: luật giá dẫn về chuỗi `price`,
không ví dụ tiếng Việt.

## Rủi ro còn lại (chấp nhận)

Cơ chế A vẫn dựa vào Orchestrator ở hai chỗ, guard không bắt được:

1. **Lượt 1** model đặt `for_booking=false` cho câu có xin giờ → không lưu gì.
2. **Lượt 2** model không gọi `service_task(continue_session=true)` (trả lời giá từ khối bối cảnh) →
   không có `BookingRequestFact`.

Cả hai thành ca test nhiều lượt bằng model giả (ghi rõ hành vi hiện có, không phải hành vi mong muốn)
và là điểm đọc kỹ ở lần chạy thật. Sót nhiều → xét lại Cách B.

Thời gian: lượt xấu nhất = agent Dịch vụ + agent Đặt lịch (mỗi agent tới ~40 s) + 4–5 lần gọi model,
so với trần `orch_orchestrate_timeout_seconds = 110`. Không có tiêu chí độ trễ (quyết định 15); vượt
trần thì câu mẫu lỗi như hiện nay. Đo khi chạy thật.

## Kiểm chứng

- **Schema:** `for_booking` trong `required`, bool, không mặc định; `booking_request` thiếu khi
  `for_booking=true` thì `_bad_args` từ chối; mọi `service_task` giả lập trong test cập nhật theo.
- **Dispatch:** lưu / gộp giữ ba khoá; `BookingRequestFact` sinh trước khi phiên đóng, chỉ khi có
  dịch vụ `identified`; ca một lượt; `continue_session=false` giữ khi dịch vụ nằm trong
  `candidates`, bỏ khi không; `ok` không `identified` giữ phiên; ba khoá không in cho agent Dịch vụ,
  có dấu ở dòng phiên của Orchestrator; `booking_handled` do code đặt (đề xuất tạo được; lỗi về giờ;
  mở phiên hỏi giờ → `True`; `service_unclear`, `timeout`, `model_error`, tự khai `failed` không gọi
  tool → `False`); log `booking_request_kept` / `_dropped` / `_unresolved` / `_lost`.
- **Planner:** `booking_pending` có / mất theo `AgentStatusFact(appointment).booking_handled` — test
  cả hai thứ tự gọi cùng vòng và ca agent Đặt lịch `timeout`; `service_names` rỗng; không có khi
  `pending_undecided`; không hỏi lại phiên chờ cũ khi có `booking_pending`.
- **Validator + middleware:** mã `booking_pending`; lần viết lại có `appointment_task` chỉ khi plan
  còn `booking_pending`, chưa có ToolMessage `appointment_task` sau lời nhắc và `booking_retry_used`
  còn `False` (không mở lần hai); reset `guard_rewrites`
  đúng một lần; sai lần hai chuyển thành `PlanAsk` thời gian với câu mẫu nhắc dịch vụ, mở hoặc thay
  phiên `appointment`.
- **`machine_price`:** `"100000-150000"`, `"100.000-150.000"` → bắt; `"350.000 - 700.000đ"`,
  `"100.000 đến 150.000 đồng"`, `"120 đến 150 nghìn"`, SĐT tiệm "0901.234.567" / "0901234567" (có và
  không có hành động `failed`), "15.11.2026", "2026" → không. Dữ kiện dịch vụ có chuỗi `price`.
- **Bộ đo `cases.json`:** thêm `"100000-150000"` (bad), `"350.000 - 700.000đ"` (ok), ca P10 lượt 2
  chỉ báo giá (bad, `booking_pending`); 30 câu đúng hiện có vẫn qua.
- **Nhiều lượt bằng model giả:** *"cắt tóc thứ 4 lúc 2h chiều, giá bao nhiêu?" → "cắt tóc nữ"* ra
  đề xuất 2 giờ chiều thứ Tư kèm giá; hai ca rủi ro còn lại ở trên. **Cố định ngày** trong test (vá
  `now_utc` như mục 2.1 tài liệu bugfix): nói "thứ 4" vào thứ Hai–thứ Tư thì `resolve_day` hỏi tuần
  (`time_tool.py:55-78`).
- **Fallback hết giờ / chạm trần** (`run.py::_fallback`) với plan còn `booking_pending`: ra câu mẫu
  hỏi giờ có nhắc dịch vụ và mở phiên `appointment`, không có `GENERIC_FALLBACK` chen giữa.
- **Vòng 2:** `approve` bị veto hạ thành `change` → `superseded` → fact với `booking_request` null;
  lỗi giờ (`outside_hours`…) trong lượt có `BookingRequestFact` → mở phiên hỏi giờ, plan có
  `ask(time)`, câu "đã đổi" có giờ cũ bị chặn; đề xuất dời bị đổi mà agent tạo đề xuất `book` → không
  gỡ `booking_pending`, `propose_appointment` tự điền / từ chối `wrong_target`; lượt có cả fact
  `change` và `service` → một hành động, dịch vụ mới thắng; `need_info(["service"])` sau
  `service_unclear` không tính là đã xử lý; trả lại lượt viết lại chỉ khi plan hết `booking_pending`;
  plan có `offer` thì câu mẫu không thêm câu hỏi giờ; dịch vụ của đề xuất vừa nhả không bị
  `unknown_service`; mã `missing_new_request` / `missing_booking_request`.
- **P11:** `decide_pending(change)` thiếu `new_request` → `missing_new_request`; `superseded` sinh
  `BookingRequestFact(source="change")` với dịch vụ (và `replaces_appointment_id` nếu dời) **của đề
  xuất cũ trong DB**; `change` bị veto / huỷ bị đổi → không sinh; plan có `released` rồi
  `booking_pending`; câu "đã đổi" không kèm đề xuất mới bị chặn `booking_pending`; nhiều lượt bằng
  model giả: *"đặt sơn thường 9 giờ sáng mai" → "à đổi sang 10 giờ đi em"* ra đề xuất 10 giờ Sơn
  thường; ca đề xuất dời bị đổi tạo lại đề xuất **dời** (không phải đặt thêm).
- **Eval Langfuse** (`evals/`, nhánh `feat/langfuse-evals`): chạy toàn bộ trước / sau đợt này (xin
  phép chủ dự án vì gọi Azure), so với mốc 21/11 `toan-bo-v4-20261121-1412` (14/20). Đích ở Mục tiêu 6.
  Một lần chạy chưa đủ (P10 đạt ở lần 1, trượt ở lần 2 cùng code): chạy các kịch bản đích ít nhất 3
  lần.
- Toàn bộ suite backend chạy một lệnh một lần (`.venv/bin/python -m pytest -q`), chỉ hỏng test có
  sẵn. Sau đó **xin phép chủ dự án** chạy thật.

## Tài liệu cập nhật cùng đợt

- `CONTEXT.md`: quyết định 18 (ngoại lệ tool khi viết lại), trạng thái sau Đợt 1.
- `docs/architech-agent.md` luật 5: cùng ngoại lệ.
- `CONTEXT.md` quyết định 1: ngoại lệ ép `tool_choice` ở lần viết lại (đã ghi 21/11).
- `CONTEXT.md` bảng **Chốt cứng**, hàng "Câu trả lời" ("viết lại tối đa 1 lần"): ghi ngoại lệ trả
  lại một lượt viết lại sau `appointment_task` (P10.7).

## Quyết định đã chốt trong đợt

- **Ép `tool_choice` ở lần viết lại** (chủ dự án 21/11): **có**, theo giới hạn ở P10.7. Ghi vào
  CONTEXT.md quyết định 1 như một ngoại lệ hẹp của "router bằng code chỉ ở cửa vào".

## Để builder quyết

- Cách `PlanAsk` mang nguồn `booking_pending` và tên dịch vụ cho câu mẫu (trường mới hay suy từ plan).
- Câu chữ cụ thể của câu mẫu nhắc dịch vụ, miễn đúng ràng buộc ở P10.8 và xưng hô qua `{address}`.
- Cách đưa "đã có ToolMessage `appointment_task` sau lời nhắc" vào `offered_tools`.
- Chia task và thứ tự commit (đề xuất: M.1–M.2 trước vì độc lập và nhỏ, rồi P10 theo thứ tự
  schema → dispatch → planner → validator → middleware → câu mẫu → prompt, rồi P11 — nhỏ vì chỉ thêm
  một nguồn fact).
- Chỗ cụ thể đặt `replaces_appointment_id` trong `BookingRequestFact` / memory phiên, miễn lượt sau
  tạo lại đúng đề xuất dời.
