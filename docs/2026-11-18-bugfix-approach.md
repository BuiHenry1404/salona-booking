# Approach xử lý các bug hiện tại — `salona-booking`

Tài liệu này tổng hợp nguyên nhân gốc (đối chiếu từ `CONTEXT.md`, `PROD_CHECKLIST.md`, `.superpowers/sdd/2026-11-14-guard-rebuild/progress.md` và mã nguồn thực tế trên nhánh `feat/llm-orchestrator`, nay đã merge vào `henry/develop` qua PR #8) cùng hướng xử lý đề xuất cho từng nhóm bug, đồng thời bảo toàn toàn bộ **chốt cứng kiến trúc** của dự án.

> **Sửa sau review 18/11:** các mục 1.1, 1.2, 2.2, 2.3, 2.4, 3.1, 3.2, 3.3, 4.2 và lộ trình (mục 5) đã được chỉnh theo kết quả đối chiếu với code. Chỗ đổi chính: P10 theo Cách A (tham số bắt buộc `for_booking`, dữ kiện `BookingRequestFact`, hành động và mã `booking_pending`, lần viết lại giữ `appointment_task`); `machine_price` sửa từ gốc (dữ kiện có chuỗi giá dạng nói); bỏ REL-01 (đã có cơ chế huỷ lượt cũ); bỏ phần lớn mục 2.3. Sửa thêm sau review Fable vòng 1.
>
> **Sửa sau review 21/11:** 1.1 (ghi rủi ro còn lại; cái giá của câu mẫu hỏi lại giờ), 2.1 (vá đồng hồ ở cả `shop_info/tools.py`), 2.2 (không dùng fixture async cấp session để xoá DB), 3.2 (refresh token không phải JWT — rủi ro thấp), 4.1 (bỏ mở rộng `"Dạ."`).

---

## 0. Ràng buộc kiến trúc bắt buộc tuân thủ

Khi sửa bất kỳ bug nào dưới đây, không được phá vỡ các quy tắc đã chốt trong `CONTEXT.md`:

1. **Gói `app/agents/salon/` dùng 0 regex** — không `import re` hay `re.compile` (được canh bởi `tests/test_regex_budget.py`). Mọi parser / validator mới phải viết bằng quét ký tự/token thuần Python.
2. **Không dùng `interrupt()`** — trạng thái chờ qua lượt nằm ở Mongo collection `waiting_sessions` (`WaitingSessionService`).
3. **Mọi câu trả lời đi qua `validator.py` → tối đa 1 lần rewrite → fallback `templates.py`** — không mở nhánh tự do ngoài guard.
4. **Cổng ghi duy nhất:** chỉ `app/agents/salon/orchestrator/decide.py::apply_decision` gọi `ProposalService.approve` (`tests/test_write_fence.py`).
5. **Vận hành đúng 1 worker** (do Telegram `getUpdates`), **Redis tắt mặc định / tuỳ chọn** (Mongo là nguồn sự thật).
6. **Không sửa/add các file riêng của chủ dự án:** `docs/superpowers/review.md`, `image.png`, `scripts/terminal_chat.py`.
7. **Chạy `pytest` từng lệnh một** vì dùng chung `chatbot_test_db` (trước khi tách DB ở Mục 2.2), và **không tự chạy Azure thật** khi chưa được chủ dự án cho phép.

---

## 1. Nhóm ưu tiên cao — Bug đang chặn từ lần thử live 15/11

### 1.1. Rơi ý định đặt lịch sau khi làm rõ dịch vụ (P10)

- **Hiện tượng:** Khách nhắn *"cô muốn cắt tóc thứ 4 lúc 2h chiều, giá bao nhiêu?"* → bot hỏi cắt tóc nữ hay nam (đúng) → khách đáp *"cắt tóc nữ"* → bot chỉ báo giá, **quên đặt lịch 2 giờ chiều thứ 4**.
- **Nguyên nhân gốc trong code:**
  - Luật prompt P10 (`ORCHESTRATOR_PROMPT`, dòng 106–110) đã có nhưng mô hình không tuân theo ổn định.
  - **Ở lượt 1, Orchestrator không gọi `appointment_task`** (lần thử live 15/11 chỉ gọi `service_task`), vì prompt dặn "chưa rõ dịch vụ thì đừng đặt". Nên mốc giờ khách xin **không được agent Đặt lịch đọc và không được lưu ở đâu**; chỉ còn trong chữ khách ở lịch sử.
  - Kể cả khi có gọi, `propose_appointment` trả `"service_unclear"` (`appointment/tools.py::_service_refusal`) và kết quả `failed` không mở `WaitingSession`, nên lượt sau `planner.py` không có dữ kiện nào về yêu cầu đặt lịch đang treo.
  - Lần viết lại của guard **ẩn mọi tool** (`orchestrator/middleware/context.py::offered_tools`, chỉ chừa `decide_pending` khi `pending_undecided`). Vì vậy validator chặn câu chỉ báo giá cũng **không** làm model gọi được `appointment_task`: nó chỉ dẫn tới câu mẫu.
- **Hướng xử lý — chủ dự án chọn Cách A (18/11): Orchestrator vẫn quyết, đánh dấu bằng tham số bắt buộc, code giữ, guard kiểm.** (Cách B "code tự gọi agent Đặt lịch khi dịch vụ vừa rõ" bị loại vì lệch quyết định 1 — router bằng code chỉ cho nút bấm; chỉ xét lại nếu chạy thật thấy A vẫn sót nhiều.) Đã sửa sau review Fable vòng 1–4; **Fable APPROVED (vòng 4, 18/11)**.
  1. **Đánh dấu bằng tham số bắt buộc (cùng mẫu `asks_price`):** `service_task` thêm tham số **bắt buộc, không mặc định** `for_booking: bool` — `true` khi khách hỏi/nêu dịch vụ để đặt lịch. Schema cố định, strict. Wrapper `service_task` (`orchestrator/tools.py`) truyền `for_booking`, `asks_price` và câu `request` xuống `run_subagent` qua tham số mới `extra_memory: dict`.
  2. **Code giữ yêu cầu qua lượt:** khi agent Dịch vụ trả `need_info` cho một lần gọi `for_booking=true`, `dispatch.py` ghi vào `memory` phiên chờ agent `service`: `for_booking: true`, `booking_request` (câu `request` tiếng Anh Orchestrator đã gửi — chỉ để Orchestrator đọc lại, **code không phân tích nó**) và `asked_price`. `dispatch.py` **gộp giữ** ba khoá này khi phiên hỏi lại `need_info` lần nữa (`extract_service` dựng lại `memory` chỉ với `candidates`/`service_ids`, `subagents/service/agent.py:103-106`). Phiên hết hạn như mọi phiên khác (10 phút); quá hạn thì quay về hành vi hiện nay.
  3. **Đưa yêu cầu thành dữ kiện của lượt trước khi phiên bị đóng:** khi agent Dịch vụ trả `ok` **và có ít nhất một `ServiceFact` `identified`** trong lần gọi `continue_session=true` của phiên có `for_booking`, **trước khi** `_write_session` đóng phiên (`dispatch.py:299-306`), dispatch thêm turn fact mới `BookingRequestFact(request, service_ids, asked_price)` (`shared/schemas.py`, thêm vào union `TurnFact`, và `_render_fact` ở `shared/context.py`). `asked_price` đã lưu được OR vào các `ServiceFact` `identified` của lần gọi đó (cạnh chỗ áp `asks_price` hiện nay, `orchestrator/tools.py:137-139`) — **không cần sửa planner** cho giá: `planner.py:383` đã ưu tiên `asked_price`.
     - Lượt 2 Orchestrator có đặt `for_booking=false` thì giá trị đã lưu **vẫn thắng** (OR) — khách thường chỉ trả lời "cắt tóc nữ"; ghi log `booking_request_kept` (không có chữ khách) để soi khi chạy thật.
     - `continue_session=false` (yêu cầu mới thay phiên): không dùng giá trị đã lưu; ghi log `booking_request_dropped`.
     - **Ca một lượt:** `service_task(for_booking=true)` trả `ok` với dịch vụ `identified` ngay cũng thêm `BookingRequestFact`. Lần trả bảng giá (không dịch vụ nào `identified`) thì không.
  4. **Cờ "bị từ chối vì dịch vụ" do code đặt (không tin chữ model):** `SubagentResult.status` / `error_code` là chữ model agent con tự khai (`dispatch.py:90-91`), nên **không** dùng chúng. Thay vào đó `extract_appointment` (`subagents/appointment/agent.py`, đã đọc ToolMessage) đặt `Extracted.service_refused = True` khi trong **cả lần gọi** có ToolMessage `propose_appointment` mang lỗi `service_unclear` / `service_required` **và** cuối lần gọi không tạo được đề xuất nào (`extract_appointment` đã theo dõi `created`; bị từ chối rồi thử lại thành công trong cùng lần gọi thì là `False`); dispatch chép cờ này vào trường mới `AgentStatusFact.service_refused: bool` (`shared/schemas.py:73-76`), bất kể agent con khai status gì.
  5. **Plan:** thêm `"booking_pending"` vào `ActKind` (`planner.py:47`) và `_BOOKING_ACTS`; đứng ngay trước `proposal`. `planner.py` dựng hành động `booking_pending` từ `BookingRequestFact` của lượt; `services` và `request` (câu đã lưu, lọc `<` `>`, cắt tối đa 200 ký tự) chỉ nằm trong `fields` (JSON cho model) — `PlanAct.clocks`, `prices` và **`service_names` để rỗng**, nên hành động này không bao giờ làm `plan_missing` đòi tên dịch vụ (`validator.py:101`). Không dựng khi:
     - sau fact đó trong lượt đã có `AgentStatusFact(agent="appointment")` với `service_refused = False` (agent Đặt lịch đã thật sự xử lý: đề xuất, mời giờ, hỏi giờ, hoặc `failed` vì `time_passed` / `closed_day` / `outside_hours` / `slot_unavailable`). Ca model gọi `service_task(continue)` và `appointment_task` **cùng vòng** — agent Đặt lịch chạy trên snapshot cũ còn phiên Dịch vụ nên tool từ chối `service_unclear` — có `service_refused = True` nên **không** gỡ hành động, dù agent con khai `need_info` / `ok` / `failed` hay mã sai; hoặc
     - `results.pending_undecided`.

     Chủ ý: nếu agent Đặt lịch chạy trên snapshot cũ nhưng **không gọi** `propose_appointment` (chỉ mời giờ trống hay hỏi giờ) thì `service_refused = False` và hành động được gỡ — chấp nhận được vì khi đó phiên chờ agent Đặt lịch đã mở và giữ yêu cầu.

     Khi plan có `booking_pending`, **bỏ luật hỏi lại phiên chờ của lượt trước** (`_earlier_session`, `planner.py:194-213`) để không ra hai câu hỏi; `asks_already` (`planner.py:361`) tính `booking_pending` như đã có câu hỏi.
  6. **Validator:** mã mới **`booking_pending`** (ngay sau `pending_undecided` trong `CODES`) khi plan cuối còn hành động `booking_pending` (không ảnh hưởng `plan_missing`, xem bước 5).
  7. **Lần viết lại giữ `appointment_task` — sửa đổi quyết định 18 (chủ dự án duyệt 18/11 khi chọn Cách A):** CONTEXT quyết định 18 và `docs/architech-agent.md` luật 5 ghi "lần viết lại không có tool"; ngoại lệ mới: lần viết lại giữ `decide_pending` khi có `pending_undecided` (đã có) **và** `appointment_task` khi có `booking_pending`. Giới hạn chặt:
     - `offered_tools` chỉ đưa `appointment_task` khi **plan tính lại tại lần gọi đó vẫn còn `booking_pending`** **và chưa có ToolMessage `appointment_task` nào sau lời nhắc viết lại** (lần gọi bị `ToolRulesMiddleware` từ chối cũng tính — không lặp tới trần 10 lần gọi).
     - Sau khi `appointment_task` chạy trong lần viết lại: **trả lại một lượt viết lại**, vì câu đầu tiên có đề xuất thật chưa từng được viết lại. Làm trong `ReplyGuardMiddleware.aafter_model` khi câu chữ thường kế tiếp tới (hàm này bỏ qua message có tool call, `reply_guard.py:124`): nếu sau lời nhắc đã có ToolMessage `appointment_task` và cờ state `booking_retry_used` còn `False` thì coi câu đó là lần thử đầu — xoá lời nhắc cũ, đặt `guard_rewrites = 0`, `booking_retry_used = True`. Cờ mới khai trong `orchestrator/state.py`, đặt lại `False` ở đầu lượt cạnh `guard_rewrites` (`turn_start.py:86`). Lần gọi model ngay sau tool đó vẫn `rewriting = True` trong `offered_tools` (`context.py:146`), nên không mở lại mọi tool. Lần sai tiếp theo thì câu mẫu như thường.
     - `pending_undecided` và `booking_pending` cùng lúc: lần viết lại dùng cho `decide_pending` trước; nếu sau đó vẫn còn `booking_pending` thì đi theo luật trên (chấp nhận có thể rơi về câu mẫu).
  8. **Sai lần hai — câu mẫu và phiên chờ (chỉ khi plan cuối vẫn còn `booking_pending`):** không in giờ (code không có giờ tiếng Việt đã được kiểm, và không được phân tích `booking_request`).
     - Chuyển hành động thành `PlanAsk(fields=["time"], options=[], agent="appointment")` để câu hỏi đứng **cuối** (sau câu giá) và `asked_session = "appointment"` (R12 giữ phiên mở); câu mẫu dùng `FIELD_QUESTION["time"]` sẵn có (`guard/templates.py:74`). `templates.body` không bao giờ gặp hành động lạ (`templates.py:223`).
     - Nếu plan cuối **đã có** `ask` của một phiên mở trong lượt bởi agent khác thì `ask` đó thắng: không chuyển, không mở phiên `appointment` (một câu hỏi mỗi tin).
     - Phiên chờ agent `appointment`: nếu **chưa có** thì mở mới (task = `booking_request`, `memory.service_ids` = dịch vụ vừa rõ, `fields = ["time"]`); nếu **đã có** thì **gộp** vào memory hiện có (giữ `task` gốc, `next_requests`, `offered`…, chỉ thêm/ghi `service_ids`, đổi câu hỏi sang `time`, và **cập nhật `opened_turn_id` = lượt hiện tại** để `_opened_session` / R12 và `close_opened_in_turn(keep="appointment")` coi nó là phiên của lượt này) — không ghi đè. `WaitingSessionRepository.upsert` `$set` cả document (`repositories/waiting_session.py:18-28`), nên phải đọc phiên đang có (đã có trong snapshot), dựng lại **đủ** document rồi mới gọi `open`; không thêm đường cập nhật từng phần bỏ qua lần thử lại `DuplicateKeyError`.
     - Lượt 3 khách trả lời giờ → Orchestrator tiếp phiên agent Đặt lịch như mọi phiên chờ.
     - **Cái giá (sửa sau review 21/11, chủ dự án quyết):** khách **đã nói giờ** ở lượt 1 ("2h chiều thứ 4") mà câu mẫu vẫn hỏi "muốn mấy giờ ạ?" — khách lớn tuổi dễ thấy bot không nghe. Đây là đường dự phòng (model sai hai lần), không phải đường chính; nhưng nếu chạy thật thấy rơi vào đây thường xuyên thì phải xét lưu giờ đã kiểm từ lượt 1 (cần gọi `parse_time` ở lượt 1, tức gần Cách B).
  9. **Prompt (lớp phụ):** mô tả `for_booking`; khi plan có `booking_pending` thì gọi `appointment_task` (sau khi agent Dịch vụ đã xong, không cùng vòng) với dịch vụ vừa rõ và yêu cầu trong `request` trước khi trả lời.
  10. **Khách bỏ yêu cầu:** không có từ điển ý định trong code; phiên hết hạn sau 10 phút. Muốn đóng sớm thì thêm tham số/tool đóng phiên cho Orchestrator (quyết riêng).
  11. **Rủi ro còn lại (chấp nhận, ghi rõ — sửa sau review 21/11):** cơ chế vẫn dựa vào Orchestrator ở hai chỗ, guard không bắt được:
      - **Lượt 1** model đặt `for_booking=false` cho câu có xin giờ: không lưu gì, lượt 2 như hiện nay. Tham số bắt buộc chỉ buộc model *chọn*, không buộc chọn đúng.
      - **Lượt 2** model không gọi `service_task(continue_session=true)` (trả lời giá từ khối bối cảnh): phiên không được tiếp nên không có `BookingRequestFact`, không có `booking_pending`.
      Cả hai đều thêm vào `cases.json` / test nhiều lượt bằng model giả như ca *phải* dẫn tới đề xuất, và đọc kỹ ở lần chạy thật; sót nhiều thì xét lại Cách B.
  12. **Thời gian:** lượt xấu nhất = agent Dịch vụ + agent Đặt lịch (mỗi agent tới ~40 s) + tối đa 4–5 lần gọi model, so với trần `orch_orchestrate_timeout_seconds = 110`. Đo khi chạy thật; vượt trần thì rơi về câu mẫu lỗi như hiện nay (không có tiêu chí độ trễ — quyết định 15).
  13. **Kiểm chứng:**
      - schema: `for_booking` trong `required`, bool, không mặc định; cập nhật mọi lần gọi `service_task` giả lập trong test;
      - dispatch: lưu / gộp giữ ba khoá; `BookingRequestFact` sinh trước khi phiên đóng, chỉ khi có dịch vụ `identified`; ca một lượt; `continue_session=false` bỏ giá trị cũ; `AgentStatusFact.service_refused` do code đặt — test tool từ chối `service_unclear` mà agent con khai `need_info`, khai mã sai, và bị từ chối rồi đề xuất thành công trong cùng lần gọi; log `booking_request_kept` / `_dropped`;
      - planner: `booking_pending` có / mất theo `AgentStatusFact(appointment)`; **giữ** khi `service_refused` — test cả hai thứ tự gọi cùng vòng; `service_names` của hành động rỗng; không có khi `pending_undecided`; không hỏi lại phiên chờ cũ khi có `booking_pending`;
      - validator + middleware: mã `booking_pending`; lần viết lại có `appointment_task` chỉ khi plan còn `booking_pending` và chưa có ToolMessage `appointment_task` sau lời nhắc; reset `guard_rewrites` đúng một lần; sai lần hai chuyển thành `PlanAsk` thời gian, mở hoặc gộp phiên `appointment`;
      - nhiều lượt bằng model giả: *"cắt tóc thứ 4 lúc 2h chiều, giá bao nhiêu?" → "cắt tóc nữ"* ra **đề xuất 2 giờ chiều thứ Tư kèm giá**; rồi xin chạy live.

### 1.2. Giá viết dạng số máy (`"100000-150000"`)

- **Hiện tượng:** Khi liệt kê nhiều dịch vụ/khoảng giá, model viết `"100000-150000"` (thiếu đơn vị). `scan_money` bỏ qua số không đơn vị nên `unknown_price` không bắt.
- **Nguyên nhân gốc (đã sửa sau review Fable):** Orchestrator chỉ thấy **số nguyên thô**: `ServiceFact.price_min/price_max` (`shared/schemas.py:60-61`) được đổ nguyên vào tóm tắt kết quả tool (`subagents/dispatch.py:355`). Chỉ khi plan có hành động `price` mới có dạng nói; lượt liệt kê ứng viên thì không, nên model chép "100000-150000". Validator chưa có mã nào bắt dạng này.
- **Hướng xử lý (0 regex, không từ điển ngữ pháp):**
  1. **Gốc — cho model thấy dạng nói, bỏ số thô:** `dispatch.py::_summary` (dòng 355) đang đổ dữ kiện chung cho cả ba agent; thêm cách đổ riêng cho `ServiceFact` (bỏ `price_min`/`price_max`, thêm chuỗi `price`; các test kiểm tóm tắt của agent Dịch vụ sẽ đổi theo; prompt agent Dịch vụ nói `price_min to price_max` là đầu ra tool của chính nó nên không đổi). Chuỗi `price` = `spoken_price(price_min, price_max)` (vd "100 đến 150 nghìn"); code vẫn đọc số từ `turn_facts`, không từ tóm tắt. `_render_fact` (`shared/context.py:407`, hiện không in giá) in thêm chuỗi `price` cho dòng `Facts this turn`.
  2. **Lưới an toàn — mã `machine_price`** trong `guard/validator.py` (`CODES`, ngay sau `machine_time`), hàm `_has_machine_price(text, shop_phone_digits)` quét ký tự thuần:
     - **Bị bắt:** một "số máy" = dãy ≥ 5 chữ số liền (`100000`), hoặc dãy có dấu nhóm nghìn — dấu `.` / `,` theo sau bởi **đúng 3 chữ số**, lặp được (`100.000`, `1.200.000`) — **không có đơn vị tiền theo sau**.
     - **Đơn vị tiền** = bộ `_MONEY_UNITS` sẵn có ở `shared/text_scan.py:43-51` (gồm cả `tr`, `k`, `đ`, `nghìn`/`ngàn`, `triệu`, `đồng`…); dùng lại, không lập danh sách mới.
     - **Khoảng giá:** số bên trái của một khoảng (`-`, `–`, `đến`, `tới`) **mượn đơn vị của số bên phải** — "350.000 - 700.000đ", "100.000 đến 150.000 đồng" không bị bắt (khớp cách `scan_money` đọc, `text_scan.py:428-439`).
     - **Không bị bắt:** mọi dãy chữ số nằm trong dãy số điện thoại tiệm (`results.shop_phone`, so theo chữ số, **không điều kiện** — kể cả dạng "0901.234.567"); năm 4 chữ số ("2026"); ngày ("14/11", "15.11.2026" — nhóm sau dấu chấm không phải đúng 3 chữ số); giờ (đã có `machine_time`).
  3. **Lời nhắc viết lại (tiếng Anh, không câu mẫu tiếng Việt — bẫy 18):** "Write prices exactly as the `price` strings in the facts or the reply plan say them; never as raw digits."
  4. **Prompt:** luật giá dẫn về chuỗi `price` của dữ kiện / plan, không đưa ví dụ tiếng Việt.
  5. **Kiểm chứng:** test `test_validator.py`: `"100000-150000"` và `"100.000-150.000"` → `machine_price`; `"350.000 - 700.000đ"`, `"100.000 đến 150.000 đồng"`, `"120 đến 150 nghìn"`, SĐT tiệm "0901.234.567" / "0901234567" (có và không có hành động `failed`), "15.11.2026", "2026" → không; test dispatch/context: dữ kiện dịch vụ có chuỗi `price`. Bộ đo `cases.json`: thêm `"100000-150000"` (bad) và dạng khoảng có khoảng trắng `"350.000 - 700.000đ"` (ok); kiểm 5 câu giá hiện có (đều mang "đ" liền) vẫn qua.

---


## 2. Nhóm Test hỏng, Parse dữ kiện & Tiện ích Dev

### 2.1. Test `test_parse_then_is_open_at_answers_a_relative_question` fail (`KeyError: 'iso'`)

- **Nguyên nhân gốc đã xác minh:**
  - Trong `tests/salon/subagents/test_shop_info.py` (dòng 108–110), test gọi `parse_time` với `weekday=3` (Thứ Năm), `next_week=False`, `hour=8`, `part_of_day="toi"` (20:00), rồi đọc ngay `parsed["iso"]`.
  - Trong `app/agents/salon/subagents/time_tool.py::resolve_day` (dòng 71–75), `next_week=False` luôn trả về ngày Thứ Năm của tuần hiện tại. Nếu ngày chạy test rơi vào sau 20:00 Thứ Năm (Thứ Sáu, Thứ Bảy, Chủ Nhật — đúng thời điểm tối CN 15/11 trong `CONTEXT.md`), `timeparse.py::_guard` đánh dấu mốc đã qua (`start <= now`) và trả `{"missing": ["time_passed"], "day": ...}`, **không có key `"iso"`**.
- **Hướng xử lý:**
  - Cố định đồng hồ bằng `monkeypatch` lên **cả hai** `app.agents.salon.subagents.time_tool.now_utc` (dòng 109) và `app.agents.salon.subagents.shop_info.tools.now_utc` (dòng 39, tự tính `today`) — cùng một mốc, không thì hai tool lệch ngày; rồi rà nơi `ctx.now`/`asked_at` được dựng trong test. Chọn mốc đầu tuần (ví dụ Thứ Hai `2026-11-16 09:00:00+07:00`). **Không dùng `freeze_time`**: nó vá cả đồng hồ monotonic mà Motor/asyncio dùng, dễ treo test DB.
  - Có thể thêm 1 test case riêng cho trường hợp chạy vào cuối tuần để xác nhận `next_week=False` trả đúng `missing: ["time_passed"]` thay vì đoán sai sang tuần sau.

### 2.2. Hai lệnh `pytest` không chạy song song được (chung `chatbot_test_db`)

- **Nguyên nhân gốc đã xác minh:** `tests/conftest.py` (dòng 18) gán cứng `TEST_DB_NAME = "chatbot_test_db"` và `clean_db` xoá sạch các collection trước mỗi test.
- **Hướng xử lý:**
  - Đổi `TEST_DB_NAME` thành `os.getenv("TEST_DB_NAME", "chatbot_test_db")`: người chạy song song tự đặt tên khác cho từng lệnh (vd `TEST_DB_NAME=chatbot_test_db_2 .venv/bin/python -m pytest -q …`). **Không** fallback theo PID (sinh DB rác khi test bị ngắt). `pytest-xdist` chưa có trong requirements — chỉ thêm nếu chủ dự án muốn; khi đó lấy `worker_id` làm hậu tố.
  - Dọn DB rác khi dùng tên khác: **không** dùng fixture async cấp `session` — `conftest.py` cố ý tạo kết nối Motor mới mỗi test để tránh lệch event loop với pytest-asyncio 0.23, fixture async cấp session đưa lỗi đó trở lại. Nếu cần, dùng `pymongo.MongoClient` đồng bộ trong `pytest_sessionfinish` và **chỉ** xoá khi tên DB khác mặc định; hoặc bỏ bước này (người chạy song song tự xoá).
  - **Giữ mặc định `chatbot_test_db`** khi không đặt biến môi trường / không chạy xdist (tránh sinh DB rác theo PID khi test bị ngắt giữa chừng); chỉ đổi tên khi thật sự chạy song song.
  - Rà mọi chỗ dựng app trong test (`tests/conftest.py`, các test gọi `main`/lifespan, Socket.IO test) để chắc chúng **đọc cùng tên DB test**, không ghi lén vào `chatbot_test_db` cũ hay DB dev.

### 2.3. Lỗi parse tiền tệ (`_decimal_value`, `"triệu Y"`) & `spoken_price`

- **Nguyên nhân gốc đã xác minh:**
  - `app/agents/salon/shared/text_scan.py::_decimal_value` (dòng 368–374) trả về `float` (`whole + int(frac_digits) / (10 ** len(frac_digits))`), có thể lệch số thực IEEE 754 trước khi nhân `1_000_000`.
  - Ở `scan_money` (dòng 420), nhánh `"X triệu Y"` không kèm `"nghìn"/"k"` chỉ xét `second < 10`, nên dạng nhiều chữ số sau `"triệu"` không đơn vị (vd `"1 triệu 250"`) bị rơi phần `250`.
  - `app/agents/salon/guard/results.py::spoken_price(low, high)` (dòng 106–113) chưa kiểm tra trường hợp `low > high`.
- **Hướng xử lý (sau review: phần lớn không cần làm):**
  1. ~~Đổi `_decimal_value` sang `Decimal`~~ — **không cần**: `int(round(...))` đã chặn lệch số thực với giá vài triệu (đã được review cả nhánh xác nhận).
  2. `Y` nhiều chữ số sau `"triệu"` không đơn vị (`"1 triệu 250"` = 1.250.000): **có thể làm, ưu tiên thấp**; vẫn phải chặn `"1 triệu 3 giờ"` và không nối qua dấu câu. `spoken_price` không bao giờ sinh dạng này.
  3. ~~Chặn `low > high` trong `spoken_price`~~ — **không cần**: model `Service` đã kiểm `price_min <= price_max` (`app/models/service.py:29`); dữ liệu giá chỉ đến từ danh mục.

### 2.4. Giờ `"15h30"` bị cắt về `15:00` (`g06`) & `slot_unavailable` gộp nguyên nhân

- **Hiện trạng đã xác minh trong code:**
  - **Với `"15h30"` (`g06`):** `app/agents/salon/shared/text_scan.py::scan_times` đã tách đúng `"15h30"` thành `(15, None, 30)` (đã có test ở `tests/salon/shared/test_text_scan.py:38`). Tuy nhiên, tại `app/agents/salon/subagents/time_tool.py::parse_time` (dòng 106–116), code hiện **chỉ tự bù `part_of_day`** từ `period_from_customer(question, hour)` khi model bỏ sót buổi, **chưa đối chiếu/bù `minute`** nếu model lỡ gọi `parse_time(hour=15, minute=None)` cho câu chứa `"15h30"`.
  - **Với `slot_unavailable`:** Trong `app/agents/salon/subagents/appointment/tools.py` (`_status_of` và `_propose`), agent Đặt lịch **đã tách riêng** `time_passed`, `closed_day`, `outside_hours`, `already_yours`, `slot_unavailable`. Phần còn chưa tách nằm ở tầng service dùng chung (`app/services/appointment.py::_validate_time`, dòng 174–179) — mới phân biệt `PastTimeError` và `OutsideShopHoursError` (chưa tách `ClosedDayError` riêng khi đi qua REST / `ProposalService.approve`).
- **Hướng xử lý:**
  1. **Tái hiện trước bằng test** (bộ ca `g06` cũ ở `git show 72c98fc:…` nếu còn): chưa có test đỏ thì chưa sửa. Khi đã tái hiện: trong `time_tool.py::parse_time`, nếu `minute is None` và `question` có đúng 1 mốc giờ khớp `hour` mang `minute != None` (vd `"15h30"`), bù `minute` từ `scan_times(question)`, cùng kiểu cơ chế `period_from_customer` (quét số/giờ của chữ khách — đã được phép, như `veto`).
  2. Tách `ClosedDayError` trong `app/services/appointment.py::_validate_time`: **trước đó kiểm frontend và Telegram có dựa vào mã lỗi / thông báo REST hiện tại không** (`CONTEXT.md` mục "Ràng buộc giao diện — không được phá"); nếu có, giữ mã cũ cho REST và chỉ tách ở tầng service.

### 2.5. Script `scripts/terminal_chat.py` đang hỏng

- **Hiện trạng:** File untracked của chủ dự án, vẫn import gói `booking_graph` đã xoá.
- **Hướng xử lý:** Theo `CONTEXT.md`, **không tự ý sửa thay** nếu chủ dự án không yêu cầu. Chỉ cung cấp patch gợi ý chuyển import sang `app.agents.salon.turn.run::run_turn` khi chủ dự án cần.

---

## 3. Nhóm Bảo mật & Độ tin cậy nền (Pre-prod / Prod)

### 3.1. `SEC-01` — Socket.IO bỏ qua `token_version` (`tv`)

- **Nguyên nhân gốc đã xác minh:**
  - `app/core/security.py::create_access_token_for` gắn `"tv": user.token_version`.
  - `app/api/deps.py::get_current_user` (dòng 38–39) đã kiểm tra `payload.get("tv", 0) != user.token_version`.
  - Tuy nhiên `app/services/socketio_service.py::_authenticate` (dòng 84–94) chỉ đọc `sub`, hoàn toàn không kiểm `tv`, và các socket đang kết nối sẵn cũng không bị đá khi user đổi mật khẩu (`AuthService.reset_password`).
- **Hướng xử lý:**
  1. **Kiểm tra `tv` khi handshake (`_authenticate`):** decode JWT, đọc `payload.get("tv", 0)` và đối chiếu với `user.token_version`; lệch thì trả `None` (từ chối kết nối).
  2. **Kiểm tra phiên bản trên socket đang sống & cắt kết nối khi đổi mật khẩu:**
     - Lưu `sid_to_tv: dict[str, int]` (hoặc lưu trong `self.sio.save_session(sid, {"user_id": ..., "tv": ...})`).
     - Trong `send_message` và `confirm_proposal` (vốn đã gọi `auth_service.get_user_by_id(user_id)`), nếu `user.token_version != session_tv`, emit sự kiện hết phiên và gọi `await self.sio.disconnect(sid)`.
     - Do hệ thống chạy **1 worker**, bổ sung `disconnect_user(user_id)` trên `SocketIOService` (quét `sid_to_user` hoặc dùng room `self._room(user_id)`) và nối vào sau `AuthService.reset_password` bằng **callback / sự kiện đăng ký lúc khởi động** — `AuthService` không import `SocketIOService` (giữ hướng phụ thuộc services → không biết tầng realtime).
  3. **Test hồi quy:** Thêm test trong `tests/test_socketio_chat.py` (connect với JWT có `tv` cũ bị từ chối; đổi mật khẩu xong gửi event hoặc nhận disconnect ngay).

### 3.2. `DEP-01` — Thay `python-jose` (đã ngừng bảo trì, có CVE) bằng `PyJWT`

- **Hiện trạng đã xác minh:** `pyproject.toml` dòng 18 đang khai báo `python-jose[cryptography]>=3.3.0`; `app/core/security.py` dòng 3 import `from jose import JWTError, jwt`.
- **Hướng xử lý:**
  1. Thay `python-jose[cryptography]` bằng `PyJWT[cryptography]` trong `pyproject.toml` và `requirements.txt` (cập nhật `uv.lock` nếu dùng `uv`).
  2. Trong `app/core/security.py`: đổi `from jose import JWTError, jwt` → `import jwt`; đổi `except JWTError:` → `except jwt.PyJWTError:`; giữ nguyên truyền tường minh `algorithms=[settings.jwt_algorithm]` trong `jwt.decode`.
  3. Rà lại `[tool.mypy.overrides]` trong `pyproject.toml` (bỏ `jose.*` nếu không còn dùng) và chạy `tests/test_auth_cookies.py`, `tests/test_auth_service.py`, `tests/test_deps.py`, `tests/test_requirements_pins.py`, `pip-audit`.
  4. **Hai điểm dễ vỡ cần test riêng:**
     - PyJWT bản mới bắt `sub` phải là chuỗi (lỗi `InvalidSubjectError`). Hiện `create_access_token_for` đã dùng `str(user.id)` (`app/core/security.py:37`) — thêm test khoá điều này.
     - **Access token cũ do `python-jose` ký phải vẫn decode được** bằng PyJWT (cùng HS256, cùng secret). Rủi ro thấp: refresh token là chuỗi ngẫu nhiên lưu hash SHA-256 (`app/services/auth.py:117`), không phải JWT, nên không bị ảnh hưởng; access token hỏng chỉ khiến client gọi refresh lấy token mới. Vẫn thêm test: ký bằng payload cũ, decode bằng code mới (sửa sau review 21/11).

### 3.3. `REL-01` — Hai lượt chat song song của cùng 1 khách giẫm nhau

- **Sau review: bỏ mục này.** Khẳng định "chưa khoá tuần tự" là sai: `app/agents/salon/turn/run.py::_supersede` (dòng 183) đã xử lý — tin mới của cùng khách **huỷ lượt cũ đang chạy** (chờ tối đa `SUPERSEDE_WAIT_SECONDS`), đóng phiên chờ của lượt cũ, log `turn_superseded`; ghi DB quan trọng chạy qua `_shielded` nên không bỏ dở.
- Thêm `asyncio.Lock` theo `user_id` sẽ đổi hành vi đã thiết kế ("tin mới thay tin cũ" → "xếp hàng chờ"), khách lớn tuổi phải đợi lượt cũ xong.
- **Việc còn nên kiểm (nhỏ):** lượt bấm nút (`handle_button` / `confirm_proposal`) có đi qua cùng cơ chế `_ACTIVE_TURNS` / `_supersede` không; nếu không, viết test hai sự kiện dồn (nút + chữ) trước khi quyết có cần sửa.

---

## 4. Nhóm Lỗi nhỏ đã hoãn trong Guard (`CONTEXT.md` + `progress.md`)

1. **Lặp `"Dạ … ạ. Dạ …"` ở `templates.py`:**
   - **Nguyên nhân đã xác minh:** `templates.py::compose()` (dòng 253–258) ghép thẳng `taken_sentence(plan, address)` và `body(plan, address)` mà không gọi `_without_lead(...)` như `with_taken()` (dòng 184–191).
   - **Cách sửa:** Trong `compose()`, khi `taken = taken_sentence(plan, address)` khác rỗng, truyền `body(plan, address)` qua `_without_lead(...)`. **Không** cần mở rộng `_without_lead` cho `"Dạ."`: câu mẫu không bao giờ sinh dạng đó (sửa sau review 21/11).
2. **Giờ kín trùng giờ mở cửa không trả lời được câu hỏi giờ mở cửa từ bối cảnh (`F3`):**
   - **Nguyên nhân:** Khi Orchestrator đọc giờ mở cửa từ `<context>` mà không gọi `shop_info_task`, `planner.py` không tạo act `hours`, nên giờ mở cửa (vd `8:00`) nếu đồng thời nằm trong `plan.taken_clocks` sẽ bị `validator.py` chặn lỗi `taken_mentioned`.
   - **Sau review: để nguyên.** Sửa bằng prompt ("luôn gọi `shop_info_task`…") không chắc ăn — P10 đã cho thấy model không ổn định theo luật prompt nối điều kiện. Luật planner ép `hours` act (F3) đã thử và bị gỡ (R3) vì ép câu giờ mở cửa ở mọi lượt giờ đầu ngày bị kín. Ca này hiếm (khách hỏi giờ mở cửa đúng lúc giờ mở cửa bị kín, và model không gọi `shop_info_task`); hậu quả chỉ là không trả lời được câu đó, không sai sự thật.
3. **Câu hỏi phiên chờ khách đã bỏ qua bị hỏi lại 1 lần trong 10 phút (`P8` vs `plan.ask`):**
   - Đã tạm xử lý bằng ưu tiên trong prompt (`b27d5a3`). Nếu muốn dứt điểm hoàn toàn: thêm cơ chế đóng `WaitingSession` khi khách chủ động từ chối / gạt bỏ rõ ràng ở lượt trước (nhưng phải cẩn thận tránh vi phạm nguyên tắc "không từ điển từ khoá ý định" trong code — nên cân nhắc có đáng thêm tool/tham số đóng phiên cho Orchestrator hay giữ hiện trạng).
4. **Các mục nhỏ khác trong `progress.md`:**
   - `templates.py::_ask_sentence` (dòng 232–235): khi `ask.fields` có nhiều trường nhưng không có trường nào thuộc `_FIELD_CORE`, hiện mới hỏi `ask.fields[0]` — có thể ghép câu nếu xuất hiện cặp field mới.
   - Rà lại `scripts/seed_services.py` trên mọi môi trường DB dev/prod để đảm bảo đã có `"Cắt tóc nam"`.
   - Lưu ý **2/2 ca lọt chấp nhận** trong `cases.json` (nói *"đã đặt"* khi mới là `proposal`, xưng hô sai): đây là giới hạn chủ ý vì dự án chốt bỏ từ điển ngữ pháp (`claim`/`pronoun`), chỉ theo dõi qua prompt + `remember_address` + đọc transcript live.

---

## 5. Lộ trình thực hiện đề xuất

1. **Đã chốt (18/11):** P10 theo Cách A ở mục 1.1 (`service_task(for_booking)` bắt buộc; phiên chờ agent Dịch vụ giữ yêu cầu; plan `booking_pending`; mã `booking_pending` với lần viết lại giữ `appointment_task`).
2. **Đợt 1 — Lỗi khách gặp thật (P10 + giá dạng số):**
   - Triển khai P10 theo mục 1.1: `orchestrator/tools.py` (`for_booking`, `extra_memory`), `subagents/dispatch.py` (lưu / gộp memory, `BookingRequestFact`, `AgentStatusFact.service_refused`, tóm tắt giá dạng nói, log), `shared/schemas.py` (fact mới trong union `TurnFact`, `service_refused`), `shared/context.py` (`_render_fact`: fact mới, chuỗi `price`), `subagents/service/agent.py` (nếu cần cho memory), `subagents/appointment/agent.py` (`Extracted.service_refused`), `orchestrator/state.py` + `orchestrator/middleware/turn_start.py` (cờ `booking_retry_used`), `repositories/waiting_session.py` / `services/waiting_session.py` (gộp memory khi mở phiên `appointment` đã có), `guard/results.py`, `guard/planner.py`, `guard/validator.py`, `guard/templates.py`, `orchestrator/middleware/{context,reply_guard}.py` (ngoại lệ tool khi viết lại, lời nhắc, mở phiên `appointment` khi sai lần hai), `orchestrator/prompt.py`.
   - `machine_price`: chuỗi `price` dạng nói trong dữ kiện dịch vụ + mã `machine_price` + lời nhắc tiếng Anh.
   - Cập nhật `CONTEXT.md` (quyết định 18 sửa đổi) và `docs/architech-agent.md` luật 5; thêm ca mới vào `tests/salon/guard/accuracy/cases.json`.
3. **Đợt 2 — Sửa nhanh, test cục bộ:**
   - Cố định đồng hồ cho `test_shop_info.py` (`KeyError: 'iso'`); tách `TEST_DB_NAME` khi chạy song song (giữ mặc định cũ).
   - Sửa `compose()` / `_without_lead` trong `templates.py`.
   - **Tái hiện g06 ("15h30") bằng test**; đỏ thì bù `minute` trong `parse_time`.
   - Tách `ClosedDayError` sau khi kiểm frontend/Telegram.
4. **Đợt 3 — Bảo mật & Pre-prod:**
   - Fix `SEC-01` trên `SocketIOService` + callback sau `AuthService.reset_password`.
   - Thay `python-jose` → `PyJWT` (`DEP-01`), kèm test `sub` là chuỗi và test token cũ còn decode được.
   - ~~Per-user turn lock (`REL-01`)~~ — bỏ (đã có `_supersede`); chỉ kiểm lượt nút bấm.
5. **Đợt 4 — Kiểm chứng:**
   - Chạy toàn bộ backend suite: `.venv/bin/python -m pytest -q` (đảm bảo xanh `test_regex_budget.py`, `test_write_fence.py`, `test_prompts.py`, `tests/salon/guard/accuracy/`).
   - Xin phép chủ dự án trước khi chạy thử server thật (`uvicorn` + `scripts/test_live_10_turns.py`) để đọc transcript xác nhận P10 và `machine_price`.
