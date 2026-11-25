# BookingState: bản nháp đặt lịch nằm trong state của cuộc chat, thay phiên chờ

Ngày 24/11/2026. Chủ dự án chốt qua brainstorming 24/11 (mục Quyết định). **Sửa** spec
`2026-11-23-agent-loop-design.md` (gọi tắt "spec 23/11"): giữ nguyên **hành vi** đã chốt ở đó, thay **chỗ lưu**
việc dở từ phiên chờ Mongo (`waiting_sessions`) sang một trường `booking` trong state của graph (checkpointer). Spec
23/11 vẫn là nguồn cho mọi phần spec này không nhắc tới; chỗ nào hai bên lệch thì **spec này thắng** (bảng Ánh xạ).
Plan `2026-11-23-agent-loop.md` phải viết lại sau khi spec này được duyệt. Review Fable vòng 1 (13 điểm), vòng 2 (8 điểm) và vòng 3 (4 điểm), đối
chiếu code và langchain 1.4.6 / langgraph 1.2.16, đã đưa vào.

Không nhầm với `2026-11-23-booking-state-design.md` (bản nháp đã bỏ: `booking` tính lại từ sổ lượt, guard ép tool).

## Vì sao

Chủ dự án thấy hệ thống cứng khi khách hỏi chen, và muốn **một thứ duy nhất** để Orchestrator nhìn vào là biết
lịch đang đặt có gì, còn thiếu gì, rồi tự hỏi khách hoặc gọi agent. Spec 23/11 chỉ cho Orchestrator các dòng rời
theo từng agent ("agent Đặt lịch chờ giờ", "agent Dịch vụ chờ nữ / nam"); nó phải tự ghép mới biết cả lịch thiếu gì.

## Quyết định chủ dự án 24/11

1. **Dùng BookingState lưu trong checkpointer** để Orchestrator biết còn thiếu gì (không dùng "bảng hiển thị dựng
   từ phiên chờ").
2. **Giữ nút Đồng ý / Không trên màn hình; bỏ đường tắt phía sau**: lần bấm nút cập nhật BookingState bằng cùng
   một hàm với tin gõ chữ. Nút vẫn không gọi model (quyết định 20 của CONTEXT giữ nguyên).
3. **Cách A: code ghi BookingState, Orchestrator chỉ đọc.** Model không gõ mã dịch vụ, ngày, giờ vào state; code
   chép từ kết quả tool của agent. Orchestrator chỉ **khai** ý nó hiểu qua tham số (dưới).
4. Câu chen không có dữ liệu (chỗ để xe, mô tả dịch vụ, dịch vụ tiệm không làm): **đợt "ghi chú tiệm"**, làm sau,
   không thuộc spec này (CONTEXT mục Để sau).
5. **Câu hỏi lại của việc chỉ hỏi thông tin cũng được nhớ và nhắc** (khách hỏi "cắt tóc bao nhiêu", bot hỏi "nữ hay
   nam"): như spec 23/11, tối đa 2 lần nhắc (mục 5).
6. **Hai lịch một tin, khách từ chối lịch đầu → lịch kế vẫn được đề xuất** (mục 3, bảng Sau quyết định).
7. **Sửa luôn lỗi "đổi sang nhuộm, vẫn 2 giờ nha" bị `veto` chặn** (mục 2, `decide_pending`).

## Mục tiêu

1. Mỗi lần gọi model, Orchestrator thấy **một khối "Booking draft"**: từng ô đã có / còn thiếu, đang chờ khách gì.
2. Khách hỏi chen không làm mất bản nháp; không agent nào bị ép đọc câu chen như câu trả lời (như spec 23/11).
3. Mọi phép đổi `booking` nằm trong **một module thuần** (mục 3); mọi đường (gõ chữ, nút bấm, đầu lượt, câu mẫu khi
   lỗi) gọi chung module đó. Tool không bao giờ ghi `booking`.
4. Xoá hẳn phiên chờ Mongo: collection, model, repository, service, mọi chỗ đọc `snapshot.sessions`.
5. Mục tiêu eval của spec 23/11 giữ nguyên (chấm chặt 4/4).

## Không làm

Như spec 23/11, cộng: ghi chú tiệm (quyết định 4).

## Anti-goals

- Hai nơi cùng giữ việc dở (state **và** phiên chờ).
- Model tự gõ id dịch vụ / ISO vào state (bẫy LLM-22, lý do bỏ `service_ids` ở vòng 4).
- `booking` trở thành nguồn sự thật cho lịch hay đề xuất: lịch và đề xuất **vẫn chỉ ở Mongo**.
- Code đọc chữ khách để đoán ý (bẫy 21).
- Các anti-goal của spec 23/11.

## Ràng buộc

Như spec 23/11. **Đổi** trong CONTEXT: quyết định 19 ("Phiên chờ ở Mongo") → bản nháp ở state của graph; bảng Chốt
cứng hàng "Checkpoint" thêm "bản nháp đặt lịch sống trong checkpoint; lịch và đề xuất vẫn đọc từ DB"; hàng "Phiên
chờ" bỏ. State chỉ mang JSON thuần (`app/agents/checkpoint.py` điều 3; `orchestrator/state.py:1-8`): `booking` là
`dict`, mọi mốc giờ là `{"iso", "spoken"}`. Agent con vẫn `checkpointer=False`.

## Approaches đã xét

| Phương án | Kết quả |
|---|---|
| Giữ phiên chờ Mongo, chỉ in gộp thành một bảng trong context | Tác giả đề xuất; chủ dự án không chọn (quyết định 1) |
| BookingState trong state, **Orchestrator tự ghi** bằng tool `update_booking` | Rút: model gõ id / ngày giờ, đúng loại lỗi đã gặp |
| Code ghi ngày giờ, Orchestrator ghi dịch vụ | Rút: hai người ghi một thứ |
| Mỗi tool tự vá `booking` qua reducer | Rút (tác giả): hai tool cùng vòng (Đặt lịch "new" + Dịch vụ "add") cho kết quả phụ thuộc thứ tự chạy |
| **A: tool chỉ phát dữ kiện; một hàm gộp của code ghi `booking`; Orchestrator đọc** | **Chọn** |
| Bỏ hẳn nút, khách gõ "đồng ý" | Rút (quyết định 2): khách lớn tuổi phải gõ; ghi lịch phụ thuộc model gắn nhãn |

## Thiết kế

Đường file viết tắt từ `app/agents/salon/`.

### 1. Trường `booking` trong state

`SalonState.booking: NotRequired[Optional[dict]]` (`orchestrator/state.py:63`), **không** reducer (các nơi ghi —
đầu lượt, bộ ghép, guard, `aupdate_state` — không bao giờ chung một bước của graph; tool không ghi), **không** đặt
lại đầu lượt. Khai cùng `open_questions: dict` (mục 5), `last_customer_at: str`, `booking_folded: int` và `decision_folded: bool` (khoá không khai trên `SalonState` bị bỏ). `None` = không có bản nháp. Mỗi khách một bản nháp.

| Khoá | Nghĩa |
|---|---|
| `task` | lời dặn tiếng Anh của lần gọi mở bản nháp (thay `session.task`, `subagents/dispatch.py:179`) |
| `kind` | `"book"` / `"move"` / `"cancel"` |
| `target_appointment_id` | lịch đích khi dời / huỷ, hoặc `None` |
| `service_wanted` | khách có muốn làm dịch vụ trong lịch này không (Orchestrator khai, mục 2) |
| `service_ids` | dịch vụ đã chốt cho lịch |
| `service_choice` | `{"candidates": [id], "use": "add"/"set"}` khi agent Dịch vụ đang chờ khách chọn (nữ / nam); không thì `None` |
| `day` | ngày đã đọc được khi chưa có giờ (chuỗi `YYYY-MM-DD`, như agent Đặt lịch hiện trả) |
| `requested_at` | giờ khách đã xin mà chưa giữ (bản nháp mở cho yêu cầu kế của "hai lịch một tin": giờ lấy từ `next_requests`) |
| `held`, `held_turn_id` | giờ agent Đặt lịch đang giữ (`hold_slot`), lượt giữ |
| `options`, `taken` | giờ code mời; giờ khách xin mà kín (`taken` chỉ để agent Đặt lịch đọc; **không** nạp vào `plan.taken` của lượt sau, `guard/planner.py:378`, kẻo code báo kín lại mỗi lần nhắc; xoá khi có `held`) |
| `ask_fields`, `ask_text` | câu hỏi agent Đặt lịch để lại (`day` / `week` / `time` / `part_of_day` / `which_appointment`) |
| `previous_at`, `retry` | giờ của đề xuất vừa bị đổi / ghi hỏng; đã mở lại một lần (spec 23/11 mục 4) |
| `keep_time` | `true` khi bản nháp mở lại vì khách **chỉ đổi dịch vụ** (`changes="service"`): giờ `previous_at` được giữ |
| `next_requests` | yêu cầu kế của "hai lịch một tin" (hiện ở memory phiên, `subagents/appointment/agent.py:203-212`) |
| `proposal_id` | đề xuất của bản nháp này đang chờ khách quyết — lấy từ `ProposalFact` của lượt (bộ ghép tạo, hoặc `propose_cancel` của agent tạo) |
| `reminders` | số lần đã nhắc lại mà bản nháp không tiến triển |
| `opened_turn_id`, `progress_turn_id` | lượt mở; lượt gần nhất hàm gộp đổi một ô |

**Còn thiếu gì** là hàm thuần `missing(booking) -> list[QuestionField]`, không lưu:
`proposal_id` có → `[]` (đang chờ khách quyết); `service_choice` có, hoặc `kind == "book"` và `service_wanted` và
`service_ids` rỗng → thêm `service`; `ask_fields` khác rỗng → thêm chúng; ngược lại `kind` là `book` / `move` mà
chưa có `held` → `time` (kèm `day` nếu chưa có `day` / `requested_at`; bản nháp mở lại sau quyết định lấy `day` từ `previous_at`, nên
chỉ hỏi giờ; `keep_time` thì **không** hỏi giờ). Thứ tự: dịch vụ → ngày → giờ → còn lại.

**Hạn 30 phút tính từ tin cuối của khách** (quyết định 6 của spec 23/11): đầu mỗi lượt (gõ chữ và nút bấm), nếu
`now - last_customer_at >= salon_session_ttl_minutes` (đổi 10 → 30, `app/core/config.py:82`; cùng phép so `< 30` của
`conversation_thread.py:28`) → `booking = None` và `open_questions = {}`; rồi luôn đặt `last_customer_at = now`, với `now` =
`context.asked_at` của lượt (không gọi `now_utc()` mới). `last_customer_at` là khoá riêng của state (ISO của tin khách
gần nhất), dùng chung cho bản nháp và câu hỏi mở (mục 5). Không còn bước "gia hạn phiên". Qua nửa đêm: cuộc chat được dùng tiếp khi lượt cuối cách chưa
tới 30 phút (`CARRY_OVER_MINUTES`, `app/services/conversation_thread.py:21-31`), trùng đúng hạn bản nháp, nên bản
nháp còn hạn không bao giờ mất vì đổi ngày.

### 2. Orchestrator khai gì (code không đoán)

- `appointment_task(request, draft: Literal["continue", "new", "none"], service_wanted: bool)` — thay
  `continue_session` và `service_ids` (`orchestrator/tools.py:83-100`):
  `"continue"` tin khách trả lời / đổi bản nháp đang có; `"new"` khách bắt đầu một việc đặt / dời / huỷ khác;
  `"none"` chỉ tra cứu (lịch của tôi, giờ trống) — **gọi rời**, agent không thấy bản nháp, kết quả không đụng tới nó,
  và agent chỉ được dựng tool đọc (`parse_time`, `find_free_slots`, `list_my_appointments`; không `hold_slot` /
  `propose_cancel` / `remember_next_request`, `subagents/appointment/tools.py:351-407`).
- `service_task(request, booking_use: Literal["info_only", "add", "set"], asks_price: bool)` — là `for_booking`
  của spec 23/11 đổi tên cho dễ hiểu (*quyết định của tác giả*): `"info_only"` = `"none"` cũ (chỉ hỏi giá / thông
  tin), `"add"` giữ, `"set"` = `"replace"` cũ. Bỏ `continue_session`.
- `shop_info_task(request, answers_open_question: bool)`; `service_task` và `appointment_task` cũng thêm
  `answers_open_question: bool`, thay `continue_session` cho việc **chỉ hỏi thông tin**: `true` khi tin khách trả lời
  câu hỏi mở agent đó để lại (mục 5) → agent thấy lại lời dặn gốc và các lựa chọn. Với `appointment_task` chỉ
  hợp lệ khi `draft="none"`; với `service_task` chỉ khi `booking_use="info_only"`; khác đi → luật tool `bad_args`.
- `close_task(targets: list[Literal["booking", "appointment", "service", "shop_info"]], reason:
  Literal["customer_declined", "customer_paused"])` — như spec 23/11 mục 7: `"booking"` đóng bản nháp, ba tên còn lại
  đóng câu hỏi mở của agent đó. Tool **không** ghi state: nó phát `CloseFact(targets)`. Vào `CONTROL_TOOLS`
  (`shared/tool_names.py:13-15`).
- `decide_pending(label, aside, reason, changes: Optional[Literal["time", "service", "both"]])` — thêm `changes`,
  bắt buộc khác `null` khi `label="change"` (quyết định 7). `veto` luật 2 (`orchestrator/decide.py:161-162`: `change`
  mà khách chỉ nhắc lại đúng giờ đề xuất → `same_time_as_pending`) **không áp khi `changes="service"`**; `"time"` /
  `"both"` giữ như cũ. `label="change"` mà `changes` là `null` → luật tool `bad_args`; `approve` bị `veto` luật 1 hạ
  thành `change` (`decide.py:159-160`) tính là `changes="time"`. Khai sai `"service"` (khách thật ra chỉ đồng ý) → đề xuất bị thay, bản nháp mở lại thiếu giờ,
  bot hỏi lại giờ: tốn một câu, không ghi nhầm lịch (đúng nguyên tắc quyết định 17).

### 3. Một module đổi `booking`

Module mới `booking/state.py` (thuần, không I/O, không regex) giữ **mọi** phép đổi `booking`:
`start_turn(booking, open_questions, last_customer_at, pending, own_proposal, nearest, now)`, `fold(booking,
open_questions, facts, turn_id, upcoming)`, `after_decision(booking, outcome)`, `align(booking, pending,
own_proposal, nearest)`, `missing(booking)`. `own_proposal` = đề xuất mang `booking.proposal_id` đọc từ Mongo (để biết
trạng thái thật); `nearest` = giờ trống gần nhất, nơi gọi đọc sẵn khi cần mở lại sau `failed`. Bốn nơi gọi, không nơi nào chung
một bước của graph: đầu lượt, bộ ghép, guard (chỉ cộng `reminders`), và `aupdate_state` của `turn/run.py`.

**Tool chỉ phát dữ kiện** vào `turn_facts` (reducer sẵn có, `orchestrator/state.py:39-55`):

| Dữ kiện mới | Ai phát | Mang gì |
|---|---|---|
| `CloseFact` | `close_task` | `targets`, `reason` |
| `OpenQuestionFact` | `run_subagent` của lần gọi **chỉ hỏi thông tin** (`service_task` `info_only`, `shop_info_task`, `appointment_task` `draft="none"`) | `agent`, `status`, `answers_open_question`, và khi `need_info`: `task`, `fields`, `text`, `options` / `candidates` |
| `DraftTimeFact` | `run_subagent` của agent Đặt lịch, khi `draft != "none"` | `mode` (`continue` / `new`), `status`, `task`, `kind`, `target_appointment_id`, `service_wanted`, `day`, `held`, `options`, `taken`, `ask_fields`, `ask_text`, `next_requests` — code trích từ ToolMessage như `extract_appointment` hiện làm (`subagents/appointment/agent.py`) |
| `BookingServiceFact` | `run_subagent` của agent Dịch vụ, khi chốt ≥ 1 dịch vụ **và** (`booking_use != "info_only"`, hoặc `info_only` mà mọi id chốt nằm trong `booking.service_choice.candidates` — khi đó `use` lấy từ `service_choice`; luật (b) của spec 23/11) | `service_ids`, `use` |
| `ServiceChoiceFact` | agent Dịch vụ, `booking_use != "info_only"`, trả `need_info(service)` | `candidates`, `use` |

`not_applicable` và `failed` không phát dữ kiện bản nháp nào → `booking` giữ nguyên.

**Bất biến với Mongo** (`align`; thay hai luật đối chiếu của bản nháp đầu, theo review): mỗi khách tối đa một đề
xuất `pending` (`app/services/proposal.py:116`). Có đề xuất chờ P → `booking.proposal_id == P.id`; nếu không khớp
(lượt bị huỷ sau khi tạo đề xuất, agent quá giờ sau `propose_cancel`, …) thì **dựng lại** bản nháp từ P (`kind`,
`target_appointment_id`, `service_ids`, `proposal_id`; bỏ `held` / `ask_fields` / `options`). Không có đề xuất chờ
mà `booking.proposal_id` còn → `after_decision` theo trạng thái **thật** của đề xuất đó trong Mongo; trạng thái thật
là `pending` (đề xuất tạo trong chính lượt này, snapshot chưa tính là "chờ": `shared/context.py:213-222`) → giữ nguyên.

**Đầu lượt** — một helper `start_turn` cho cả lượt gõ chữ (`TurnStartMiddleware.abefore_agent`,
`orchestrator/middleware/turn_start.py:62-95`; middleware nhận thêm `db` / `holder`,
`orchestrator/middleware/__init__.py:56`) và lượt bấm nút (`_button_turn`, `turn/run.py:441-474`, **không** chạy
graph: đọc `aget_state` rồi gọi helper, kể cả nhánh nút cũ `:447-452`): hết hạn (mục 1) → `align` →
`last_customer_at = asked_at`, `booking_folded = 0`, `decision_folded = false` (trừ nhánh `_continue_next`, dưới).

**Bộ ghép** của spec 23/11 mục 3 (middleware `abefore_model`, đặt sau `SummarizationMiddleware`, trước
`ContextMiddleware` và `ModelCallLimitMiddleware`, `orchestrator/middleware/__init__.py:55-78`). Nó chạy trước
**mọi** lần gọi model, kể cả lần viết lại của guard (`jump_to: "model"` quay về `before_model` đầu tiên), nên mỗi
bước dưới đây phải **không làm gì khi không có gì mới**:

1. Quyết định của lượt (`pending_outcome`, từ `decide_pending` hoặc từ nút) **chỉ áp một lần**: `decision_folded`
   còn `false` → `after_decision`, đặt `true`.
2. `fold` các dữ kiện bản nháp **chưa gộp** (`turn_facts[booking_folded:]`), theo **thứ tự cố định, không theo thứ
   tự tool chạy**:
   a. `CloseFact` → `booking = None` nếu có `"booking"`; xoá câu hỏi mở của các agent được nêu.
      `OpenQuestionFact`: `need_info` → ghi / thay `open_questions[agent]`; `reminders` chỉ về 0 khi `fields` /
      `options` / `candidates` khác câu đang mở. `ok` → xoá **chỉ khi** lần gọi có `answers_open_question=true`
      (lần gọi rời trả lời câu chen khác không đóng câu đang mở). `failed` / `not_applicable` → giữ nguyên.
      Ngoài ra, bất kể `booking_use`: lần gọi agent Dịch vụ `ok` chốt id nằm trong
      `open_questions["service"].candidates` → đóng câu hỏi đó (khách trả lời "nữ" một lần là xong cả hai chỗ).
   b. `DraftTimeFact(mode="new")` có tạo ra bản nháp (`need_info`, có `held`, hoặc lượt có `ProposalFact` huỷ) →
      bỏ bản nháp cũ, mở bản nháp mới; đồng thời đóng `open_questions["appointment"]` (khách chọn một giờ được mời
      trong câu hỏi mở là `draft="new"`, không phải `answers_open_question`, vì `draft="none"` không giữ được giờ). `mode="new"` mà không tạo ra gì (`ok` không `held`) → bản nháp cũ giữ nguyên.
   c. `DraftTimeFact` còn lại → ghi các ô ngày giờ; có `held` thì xoá `ask_fields` / `options` / `taken`.
   d. `BookingServiceFact`: `use="set"` → `service_ids` = id mới; `use="add"` → hợp với `service_ids` đang có (bản
      nháp dời chưa có thì lấy dịch vụ của lịch đích từ `upcoming`; chưa chọn lịch đích thì coi như rỗng); xoá
      `service_choice`. Cùng lượt có (b) thì tính trên bản nháp **mới**.
   e. `ServiceChoiceFact` → ghi `service_choice`.
   f. (d) hoặc (e) mà chưa có bản nháp → code mở bản nháp `kind="book"`, `service_wanted=true`, thiếu ngày giờ
      (thay "phiên `appointment` do code mở" của spec 23/11 mục 3).
   **Tiến triển** = một ô **khác** `ask_text` / `taken` / `reminders` đổi giá trị → `progress_turn_id
   = turn_id`, `reminders = 0`.
3. **Ghép đề xuất theo trạng thái** (không theo "lượt này có gì mới"): bất cứ khi nào bản nháp **không có**
   `proposal_id`, Mongo không có đề xuất chờ, dịch vụ sẵn sàng (luật spec 23/11 mục 3), và có `held` — hoặc không
   `held` nhưng `keep_time` và có `BookingServiceFact` mới trong lượt (khách chỉ đổi dịch vụ; dùng `previous_at`.
   `changes` là `"time"` / `"both"` thì **không** đề xuất lại giờ cũ, chờ `held` mới) → kiểm lại giờ như
   `hold_slot`; được → `ProposalService.create`, `proposal_id` = id, xoá `held`; không → `taken` + `options` = 3
   giờ gần nhất, `ask_fields=["time"]`, xoá `held`. Chạy lại ở lần viết lại không làm gì, vì lần đầu đã đặt
   `proposal_id` hoặc xoá `held`. Nhờ vậy bản nháp còn `held` từ lượt trước (lượt bị lỗi / quá giờ) được ghép ngay
   lần gọi model đầu của lượt sau.
   **Không tính vào hạn mức lượt:** đề xuất ghép từ `held` của lượt trước (`held_turn_id != turn_id`) không cộng
   `proposals_created`, để khách vừa nhắn "thôi 4 giờ đi" vẫn được đề xuất mới trong lượt đó
   (`one_proposal_per_turn`, `orchestrator/middleware/tool_rules.py:167-168`).
   **Thay trong lượt** (spec 23/11, giữ, là ngoại lệ duy nhất của hai điều kiện trên): đề xuất có `ProposalFact`
   trong **chính lượt này** (khách chưa thấy) được thay **đúng một lần** khi cùng lượt có `held` mới khác giờ. Ba chỗ
   phải cùng cho phép: bước này (thay đề xuất đó thay vì bỏ qua), `hold_slot` (không trả `pending_proposal` cho đề
   xuất của chính lượt), và `one_proposal_per_turn` (lần thay không tính).
4. `align` với Mongo, rồi trả `{"booking", "open_questions", "booking_folded", "decision_folded", "turn_facts",
   "proposals_created"}`.

**Sau quyết định** (`after_decision(booking, outcome)`): chỉ tác động khi `booking.proposal_id ==
outcome.proposal_id`, hoặc `booking` là `None` và kết quả là `superseded` / `failed` (dựng lại từ đề xuất).
`PendingOutcome` (`orchestrator/decide.py:175-188`) thêm `proposal_id`, `service_ids`, `target_appointment_id` nếu
chưa có, và `changes` (từ `decide_pending`; nút bấm và `veto` hạ nhãn → `"time"`).

| Kết quả | `booking` sau đó |
|---|---|
| `kept` / `clarify` | không đổi |
| `approved` / `rejected` | `None`; còn `next_requests` → bản nháp mới cho yêu cầu kế (giữ dịch vụ của lịch đầu, như hiện nay), **cả khi khách từ chối lịch đầu** (quyết định 6) |
| hết hạn | `None` (không mở lại, quyết định 6 spec 23/11) |
| `superseded` vì khách đổi giờ / dịch vụ, `kind` là `book` / `move` | mở lại: `service_ids`, `kind`, `target_appointment_id` của đề xuất cũ, `previous_at`, `day` từ `previous_at`, `proposal_id=None`, `keep_time = (changes == "service")`; thiếu giờ trừ khi `keep_time` |
| `failed` thật (giờ vừa bị người khác lấy), `kind` là `book` / `move` | mở lại như trên, `options` = giờ gần nhất, `retry=true`; đã `retry` rồi thì `None` |
| `superseded` / `failed` của đề xuất **huỷ** | `None` |
| `not_approvable` | theo trạng thái thật của đề xuất (`app/services/proposal.py:265`, `orchestrator/decide.py:226, 277`): còn `pending` → không đổi; mọi trạng thái khác (hết hạn, đã từ chối, đã bị thay, hỏng, không tìm thấy, lịch đích đã đổi) → `None` |

**Lượt bấm nút** (`_button_turn`, `turn/run.py:441-474`), hai nhánh:

- **Không chạy graph** (nút cũ; hoặc không còn yêu cầu kế): `aget_state` → `start_turn` → `apply_decision` →
  `after_decision` → `_write_button_thread` (`turn/run.py:389-394`) ghi `booking`, `open_questions`,
  `last_customer_at` trong cùng `aupdate_state`.
- **Chạy graph** (`_continue_next`, `turn/run.py:402-419, 465`): chạy khi kết quả là `approved` **hoặc `rejected`**
  (quyết định 6) mà `booking.next_requests` khác rỗng — đọc **trước** khi `after_decision` dùng nó. Ở nhánh này code
  nút **không ghi gì**: `TurnStartMiddleware` gọi `start_turn`, bước `align` áp quyết định (đề xuất không còn
  `pending`) và mở bản nháp cho yêu cầu kế (`requested_at`); TurnStart đặt `decision_folded = (preset is not None)`
  để bộ ghép không áp `pending_outcome` của nút lần hai.

`_has_next_request` (`turn/run.py:397-399`) và `protected_moments` (`orchestrator/tools.py:56-63`) đọc
`booking.next_requests`; `button_note` (`turn/run.py:243-245`) nói `draft="continue"`. Câu báo "đã bỏ" của nút Không
có sẵn (`guard/templates.py:272-273`).

**Câu mẫu khi lỗi / chạm trần / quá giờ** (`_fallback`, `turn/run.py:352-368`; nhánh lỗi của `_continue_next`,
`:435`): `aget_state` thấy cả dữ kiện của tool đã chạy xong mà bộ ghép chưa gộp, nhưng `aupdate_state` không giữ
chúng. Vì vậy hai chỗ này tự gọi `fold` (thuần, không tạo đề xuất) trên `turn_facts[booking_folded:]` và ghi
`booking` — cùng `reminders` nếu câu mẫu có câu nhắc — trong **một** `aupdate_state` sẵn có. Bản nháp có `held` mà
chưa ghép sẽ được ghép ở lượt sau nhờ bước 3 (theo trạng thái).

**Tin khách chưa được trả lời** (*quyết định của tác giả*, theo review): agent con hiện chỉ nhận tin của lượt đang
chạy (`subagents/dispatch.py:196, 396`), và lời dặn không được mang ngày giờ (`orchestrator/tools.py:46-49`). Khi
lượt trước bị huỷ giữa chừng, agent nhận thêm các tin khách **sau câu trả lời cuối của bot** (theo thứ tự, cùng
dưới nhãn untrusted; bỏ qua ghi chú nút bấm `BUTTON_MARK`), để "3h chiều mai" của tin bị huỷ không mất. Chỉ chuyển tin còn trong thread (`conversations` chỉ ghi lượt đã
xong nên không làm nguồn dự phòng).

### 4. Orchestrator và agent thấy gì

- **Context Orchestrator** (`shared/context.py:375-384`): dòng `Waiting sessions:` thay bằng khối `Booking draft:`
  (tiếng Anh, không câu mẫu tiếng Việt), in mỗi ô **đã có / MISSING** kèm lựa chọn, giờ đang giữ, giờ đề xuất cũ,
  đang chờ khách gì, còn nhắc mấy lần hay đã thôi nhắc; `Booking draft: none` khi không có. Khối này có mặt ở
  **mọi** lần gọi model. Luật "câu nhắc chỉ vào `ask` của plan lúc guard kiểm" (spec 23/11 mục 6) giữ nguyên.
- **Agent Đặt lịch** (`render_session`, `subagents/dispatch.py:174-184`): `draft="continue"` → khối bản nháp
  **không có dịch vụ** (`task`, ngày, `requested_at`, `held`, `options`, `taken`, `previous_at`, `next_requests`,
  lịch đích). `"new"` / `"none"` →
  không có khối.
- **Agent Dịch vụ**: `booking_use != "info_only"` và có `service_choice` → danh sách ứng viên của bản nháp;
  `answers_open_question=true` → lời dặn gốc và ứng viên của câu hỏi mở. Agent Thông tin tiệm và agent Đặt lịch
  (`draft="none"`) cũng vậy với câu hỏi mở của mình. Còn lại không có gì.
- Context Orchestrator thêm khối `Open questions:` (agent, đang hỏi gì, lựa chọn, còn nhắc mấy lần).
- `RunContext.session` (`subagents/dispatch.py:118`) thành `draft: Optional[dict]`.

### 5. Câu hỏi mở của việc chỉ hỏi thông tin

Việc đặt / dời / huỷ sống trong `booking`. Lần gọi **chỉ hỏi thông tin** mà agent phải hỏi lại (`service_task`
`info_only` hỏi "nữ hay nam" để báo giá; `shop_info_task` hỏi "ngày nào"; `appointment_task` `draft="none"`) được
nhớ ở `open_questions` (quyết định 5), mỗi agent tối đa một:

`open_questions[agent] = {"task", "fields", "text", "options" hoặc "candidates", "reminders", "opened_turn_id"}`

- Mở / thay / đóng chỉ qua `OpenQuestionFact` và `CloseFact` trong `fold` (mục 3, bước a). Khách trả lời → Orchestrator
  gọi lại agent với `answers_open_question=true`; agent `ok` → câu hỏi đóng.
- Nhắc lại và hạn: cùng luật với bản nháp (mục 6; 30 phút từ `last_customer_at`). Bản nháp và câu hỏi mở cùng
  thiếu → **một câu hỏi gộp** (nguyên tắc "gom mọi thông tin còn thiếu" của spec 23/11); trường trùng nhau (cùng hỏi
  dịch vụ với cùng ứng viên) chỉ hỏi một lần.
- Agent Dịch vụ có thể cùng lúc có `booking.service_choice` (dịch vụ của lịch) và một câu hỏi mở (chỉ hỏi giá); hai
  thứ tách nhau bằng `booking_use`.

### 6. Guard và câu nhắc

Như spec 23/11 mục 6, nguồn đổi sang `booking`:

- **Một** `PlanAsk` gộp `missing(booking)` + `options` / ứng viên dịch vụ **và** câu hỏi của mọi `open_questions` còn
  nhắc (hỏi gộp một câu, thứ tự trường như spec 23/11; `fields` bỏ trùng; `PlanAsk.options` hiện là một danh sách,
  `guard/planner.py:73-76`, đổi thành lựa chọn **theo từng trường**), thay `_opened_session` / `_earlier_session`
  (`guard/planner.py:182-213, 340-375`). `PlanAsk.agent`, `asked_session` và luật R12 bỏ.
- Lượt bản nháp **có tiến triển** (`progress_turn_id == turn_id`) → câu hỏi ô còn thiếu luôn được hỏi, không tính là
  nhắc. Lượt **không** tiến triển, còn thiếu, `reminders < 2` → plan lúc guard kiểm có câu nhắc; câu được gửi có
  câu nhắc → guard cộng `reminders` trong cùng lần ghi state, ở nhánh **nhận câu** và nhánh **câu mẫu**, không ở
  nhánh `jump_to: "model"` (thay `asks` / `asked_sessions` và bước tăng sau `complete`). `reminders >= 2` → thôi nhắc, bản nháp **vẫn giữ**. Cổng `asks_already` giữ. Mỗi câu hỏi mở có `reminders`
  riêng, cùng luật: lượt nó được mở / thay thì hỏi, lượt sau không được trả lời thì nhắc, tối đa 2 lần.
- Kết thúc bằng câu mẫu / lỗi / bị huỷ: **không đóng gì** (`close_opened_in_turn` và mọi chỗ gọi bỏ,
  `turn/run.py:365, 522, 587`, `reply_guard.py:165-167`); tiến triển đã gộp được giữ (như luật "phiên có `held`
  không bị đóng" của spec 23/11).
- `_valid_clocks` / `_turn_service_ids` (`guard/results.py`) thêm giờ và dịch vụ của bản nháp. Act `held` giữ.

### 7. Luật tool

`no_session` → `no_draft` (`draft="continue"` khi không có bản nháp) và `no_open_question`
(`answers_open_question=true` khi agent đó không có câu hỏi mở); `close_task` mà không mục nào trong `targets` đang
mở → `no_draft`. `must_decide_pending` áp
cho `appointment_task` với `draft != "none"`, `service_task` với `booking_use != "info_only"` và `close_task` có `"booking"`, khi
còn đề xuất chờ chưa quyết. Đã quyết mà đề xuất **vẫn chờ** (`kept` / `clarify`): `appointment_task(draft="new")` và
`service_task` với `booking_use != "info_only"` bị từ chối `pending_proposal` (như `hold_slot` của spec 23/11 mục 2: không để đề xuất cũ và bản nháp mới cùng sống; muốn đổi dịch vụ của đề xuất
thì `decide_pending(change, changes="service")`). `ContextMiddleware` hiện ẩn hẳn `appointment_task` khi đề xuất chờ
chưa quyết (`orchestrator/middleware/context.py:109-110`) — giữ; luật trên là lưới sau nó. Từ chối `close_task` có `"booking"` cùng vòng với `appointment_task(draft="continue")`. `unknown_service` bỏ (không
còn tham số `service_ids`).

### 8. Xoá

`app/models/waiting_session.py`, `app/repositories/waiting_session.py`, `app/services/waiting_session.py`, index
trong `app/infrastructure/database.py`, `TurnSnapshot.sessions` (`shared/context.py:118`), `_write_session` /
`_session` / `_session_service_ids` / `_service_state` (`subagents/dispatch.py:274-340`), `_close_sessions`
(`turn/run.py`), docstring "Waiting sessions are NOT part of this state" (`orchestrator/state.py:10-14, 63-65`).
Collection `waiting_sessions` trên DB dev / prod: xoá bằng một lệnh trong RUNBOOK (dữ liệu sống tối đa 30 phút,
không cần chuyển). `evals/runner.py:38, 167-169` đọc bản nháp từ state của thread thay cho `waiting_sessions`
(`record.waiting` thành các ô còn thiếu); `scripts/test_live_10_turns.py` cũng đọc phiên, sửa cùng.

## Ánh xạ từ spec 23/11

| Spec 23/11 | Spec này |
|---|---|
| Mục 1 "Việc dở = phiên chờ", các trường `opened_by` / `created_turn_id` / `asks` | Mục 1 (bản nháp) và mục 5 (câu hỏi mở), đều trong state |
| Mục 2 `hold_slot` | Giữ; `held` vào `booking` qua `DraftTimeFact` |
| Mục 3 bộ ghép, "Dịch vụ sẵn sàng", `waiting_service` | Giữ luật; đọc / ghi `booking`. "Phiên `waiting_service` không bị bỏ rơi" bỏ (một bản nháp, một hạn) |
| Mục 3 `for_booking` `none` / `add` / `replace`, luật (b) "lần gọi `none` làm tiếp phiên" | `booking_use` `info_only` / `add` / `set`; luật (b) giữ (mục 3, bảng dữ kiện) |
| Mục 4 ba nguồn code mở việc dở, "cùng transaction" | `after_decision` + bất biến `align` |
| Mục 5 `not_applicable`, đối chiếu trạng thái agent | Giữ |
| Mục 6 guard | Mục 6 |
| Mục 7 `close_task` | `close_task(targets)`, phát `CloseFact` |
| Mục 8 khung 60 phút, hiển thị | Giữ nguyên |
| Mục 9 dòng phiên chờ | Khối `Booking draft` (mục 4); task giữ tool call lượt trước giữ nguyên |
| Mục 10 prompt | Giữ, đổi tên tham số; thêm: đọc khối `Booking draft`, ô MISSING mà khách vừa trả lời → gọi agent tương ứng |

## Mô phỏng (thứ Hai 23/11, tiệm mở tới 8 giờ tối)

| Lượt | Khách | Orchestrator thấy và nghĩ | Gọi | `booking` sau lượt | Bot |
|---|---|---|---|---|---|
| 1 | "Mai chị muốn sơn gel" | Không có bản nháp. Khách muốn đặt, có dịch vụ và ngày | Dịch vụ (`set`) + Đặt lịch (`new`, `service_wanted=true`) cùng vòng | Sơn gel · 24/11 · giờ thiếu | "Dạ sơn gel khoảng 150 đến 200 nghìn ạ. Mai chị muốn làm lúc mấy giờ ạ?" |
| 2 | "Gội đầu bao nhiêu em?" | Giờ thiếu. Khách hỏi giá dịch vụ khác, không trả lời câu hỏi giờ | Dịch vụ (`info_only`) | Không đổi; `reminders=1` | "Dạ gội đầu khoảng … ạ. Còn lịch sơn gel mai, chị muốn làm lúc mấy giờ ạ?" |
| 3 | "Tiệm mở tới mấy giờ, 7h tối còn làm không em?" | Khách hỏi, chưa chốt giờ; giờ mở cửa có trong context | Không gọi (lỡ gọi Đặt lịch → `not_applicable`) | Không đổi; `reminders=2` | "Dạ tiệm mở tới 8 giờ tối, 7 giờ tối vẫn kịp ạ. Chị muốn đặt 7 giờ tối mai hay giờ khác ạ?" |
| 4 | "Vậy 7h tối nha, làm thêm gội đầu luôn" | Khách trả lời ô giờ và thêm dịch vụ | Đặt lịch (`continue`) + Dịch vụ (`add`) | Bộ ghép: Sơn gel + Gội đầu, giữ 19:00 → đề xuất; `proposal_id` có | "Dạ em đề xuất sơn gel và gội đầu lúc 7 giờ tối thứ Ba 24/11. Chị đồng ý không ạ?" |
| 5 | Bấm Đồng ý | Orchestrator không chạy | — | `apply_decision` ghi lịch; `after_decision` → `None` | Câu báo của code |

Ca lỗi cũ P11: có đề xuất 14:00, khách "à đổi sang 3 giờ" → `decide_pending(change)` → `after_decision` mở lại bản
nháp (dịch vụ cũ, `previous_at` 14:00, giờ thiếu) → cùng lượt Orchestrator thấy ô giờ thiếu, gọi Đặt lịch
(`continue`) → giữ 15:00 → bộ ghép đề xuất.

## Rủi ro còn lại

1. **Lượt bị huỷ giữa vòng tool** (khách gửi tin thứ hai trong lúc agent đang chạy): kết quả agent chưa kịp gộp
   bị mất, vì state chỉ lưu ở cuối mỗi bước của graph; phiên chờ Mongo trước đây lưu ngay. Giảm bằng "tin khách chưa
   được trả lời" (mục 3): lượt sau agent thấy cả tin bị huỷ. Tốn thêm lời gọi agent; đo bằng kịch bản hai tin liền
   nhau.
2. Ghi Mongo (đề xuất) và ghi state không cùng transaction → dựa vào bất biến `align` (đầu lượt và cuối bộ ghép).
   `_supersede` chỉ chờ lượt cũ 2 giây (`turn/run.py:183-190`): checkpoint muộn của lượt bị huỷ có thể chen vào
   lượt mới (chưa kiểm chứng) → một test riêng.
3. Orchestrator khai sai `draft` (`new` thay vì `continue` làm mất `previous_at`; `none` thay vì `continue` làm
   khách phải nói lại) hoặc `booking_use` → prompt + eval; đề xuất vẫn qua bước khách đồng ý.
4. Orchestrator khai sai `changes="service"` → khách bị hỏi lại giờ (mục 2).
5. Một bản nháp mỗi khách: việc đặt mới đè bản nháp cũ. Khách gõ "thôi bỏ hết" khi còn yêu cầu kế: yêu cầu kế vẫn
   mở thành bản nháp (quyết định 6), Orchestrator phải `close_task` ở vòng sau.
6. Các rủi ro 1–5 của spec 23/11.

## Kiểm chứng

- Unit cho `booking/state.py`: `fold` theo từng dữ kiện và **cả hai thứ tự** của cặp cùng vòng (Đặt lịch `new` +
  Dịch vụ `add` / `set`; `close_task` + `new`); `missing` mọi nhánh; `after_decision` mọi hàng của bảng, sai
  `proposal_id` thì không đổi; `align` (dựng lại từ đề xuất chờ; `proposal_id` mồ côi); hết hạn đúng mốc 30 phút;
  tiến triển không tính `ask_text` / `taken`; `info_only` trả lời đúng ứng viên thì gắn dịch vụ.
- Test tầng lượt (`tests/salon/turn/test_run.py`): năm lượt của bảng Mô phỏng; P11; bấm nút cập nhật `booking`;
  bản nháp sống qua khởi động lại server (đọc lại từ checkpointer Mongo); lượt bị huỷ giữa chừng không để state
  hỏng; bản nháp hết hạn sau 30 phút im lặng và còn sống khi khách vẫn nhắn; P11 ba vòng tool (quyết định chỉ áp
  một lần, giờ 15:00 không bị xoá); nút Đồng ý có yêu cầu kế (`_continue_next`); câu mẫu khi chạm trần vẫn ghi
  `booking`; hai tin liền nhau (tin đầu bị huỷ giữa vòng tool) không bắt khách nói lại giờ; `draft="none"` không
  giữ được giờ; bấm nút khi bản nháp đã hết hạn; khách hỏi giá "cắt tóc", bot hỏi nữ / nam, khách hỏi chen → bot
  nhắc lại, khách trả lời → báo giá, câu hỏi mở đóng; "đặt 3h và 4h" rồi từ chối 3h (nút và gõ chữ) → đề xuất 4h.
- `veto` (`tests/salon/orchestrator/` cạnh test `veto` hiện có): `change` + `changes="service"` + câu nhắc đúng giờ
  đề xuất → qua; `changes="time"` cùng câu → vẫn `same_time_as_pending`; "đổi sang nhuộm, vẫn 2 giờ nha" đầu-cuối
  → đề xuất lại 14:00 với dịch vụ mới; "cho giờ khác, làm thêm gội đầu" (`changes="both"`) → **không** đề xuất lại 14:00.
- Câu hỏi mở: lần gọi rời `ok` không đóng câu đang mở; hỏi giá "cắt tóc" rồi đặt lịch cắt tóc, trả lời "nữ" một lần
  đóng cả câu hỏi mở lẫn `service_choice`; chọn giờ được mời trong câu hỏi mở của Đặt lịch → `draft="new"` giữ được giờ.
- Bản nháp còn `held` sau lượt quá giờ → lượt sau được ghép thành đề xuất mà không cần dữ kiện mới, và khách đổi giờ ngay
  lượt đó vẫn nhận đề xuất mới; "cắt tóc nữ, mà 3 giờ nha" trong một lượt → đề xuất được thay đúng một lần.
- Write fence và bộ đo câu `cases.json`: như spec 23/11.
- Test cũ về phiên chờ: xoá hoặc chuyển sang `booking` (18 file test có nhắc phiên).
- Eval Langfuse (hỏi chủ dự án trước khi chạy): các kịch bản của spec 23/11, `record.waiting` đọc từ state.

## Tài liệu cập nhật cùng đợt

`CONTEXT.md` (quyết định 19, bảng Chốt cứng, mục Trạng thái), `docs/architech-agent.md`, đầu spec 23/11 (ghi chú
"chỗ lưu thay bởi spec 24/11"), RUNBOOK (lệnh xoá collection).

## Để builder quyết

Tên hàm / tên khoá trong `booking`; cách in khối `Booking draft`; `DraftTimeFact` là một hay vài kiểu dữ kiện;
chi tiết bản nháp cho yêu cầu kế (`next_requests`), miễn hành vi "hai lịch một tin" hiện có không đổi; thứ tự task.
