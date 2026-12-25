# Thiết kế: Sửa 4 lỗi Agent bằng Code & Rút gọn Prompt + Tách trục Judge

**Ngày:** 2026-12-25
**Trạng thái:** Draft (chờ builder check & chủ dự án duyệt)
**Nguồn gốc:** Trace thật của lần chạy Golden Regression `golden-reg-v1` (22/26 ĐẠT, \$0.350) và lần chạy Calibration thật `cal-20261225-0739` (`claude-sonnet-4-6`).

---

## 1. Mục tiêu & Lý do (Intent & Why)

Lần chạy đầu tiên của bộ Golden Regression (`golden-reg-v1`) và Judge Calibration (`cal-20261225-0739`) đã bộc lộ **4 lỗi gốc ở tầng code/hợp đồng tool** và **1 lỗi trừ điểm chéo ở Judge** mà nếu vá bằng cách đắp thêm câu vào prompt thì prompt (vốn đã rất dài: `ORCHESTRATOR_PROMPT` 8.438 ký tự, `APPOINTMENT_PROMPT` 4.818 ký tự, `SERVICE_PROMPT` 1.040 ký tự) sẽ ngày càng phình to và kém tin cậy:

1. **`two-bookings-one-message` (18 tool calls, `search_services` ×4, `get_service` ×4):** `dispatch.py` đang nhét nguyên `Customer said (untrusted)` (chứa cả 2 dịch vụ) vào mỗi `service_task` song song → cả 2 `service_task` đều tự tra cả 2 dịch vụ rồi gọi thừa `get_service` dù `search_services` đã có `match_type="full"`.
2. **`taken-slot-then-new-time` (lượt 2 quên ngày mai, không đề xuất):** `service_task` đọc `Customer said: "4 giờ đi em"`, dù đã tìm ra `Sơn gel` (`match_type="full"`) nhưng lại **lấn sân trả `status="need_info", question_fields=["day", "time"]`**, đánh lừa Orchestrator đi hỏi lại ngày; đồng thời Orchestrator gọi `appointment_task(request="Check availability...")` khiến subagent hiểu nhầm là `inquiry` thay vì `booking_slot`.
3. **`missing-time-asks` & `off-grid-time-asks` (`question_fields=[]` thay vì `["time"]`):** Cùng gốc do `appointment_task(request)` không có tham số `purpose` có kiểu — Orchestrator viết `"Check availability..."` nên `appointment` đặt `parse_time(purpose="inquiry")` và kết thúc `status="ok", question_fields=[]`.
4. **Rò từ `"verifed"` ở `book-and-approve-by-button` (*"Giá nhuộm tóc đã verifed là..."*):** Nhãn dòng `- Verified prices (ONLY quote these VND ranges):` trong `<verified_db_state>` cùng việc lặp lại từ `"verified"` 9 lần trong `ORCHESTRATOR_PROMPT` mồi model nhái chữ `"verified"` vào câu trả lời tiếng Việt.
5. **Trừ điểm chéo (*cross-axis bleed*) trên Langfuse Managed Judge (`cal-20261225-0739`):** Khi một ca sai sự thật (vd nói sai giờ đóng cửa `21h`), `judge_vietnamese_ux` tự trừ điểm UX xuống `2.0` dù chính Claude nhận xét tiếng Việt lịch sự, đúng xưng hô; tương tự, `judge_factual_grounding` và `judge_answers_user` cũng trừ chéo sang các lỗi thuộc trục `judge_no_false_completion` do thiếu 1 câu phân tách phạm vi giữa 4 trục.

---

## 2. Goals, Non-Goals, Anti-Goals

### Goals
- **Trị dứt điểm 4 lỗi trên bằng hợp đồng code & schema** (`dispatch.py`, `orchestrator/tools.py`, `orchestrator/middleware/context.py`), không vá triệu chứng bằng prompt.
- **Rút ngắn thực chất cả 3 prompt** so với baseline `d0268c1`:
  - `ORCHESTRATOR_PROMPT`: từ **8.438 ký tự** → **≤ 6.500 ký tự** (giảm ≥ 22%).
  - `APPOINTMENT_PROMPT`: từ **4.818 ký tự** → **≤ 3.500 ký tự** (giảm ≥ 27%).
  - `SERVICE_PROMPT`: từ **1.040 ký tự** → **≤ 700 ký tự** (giảm ≥ 32%).
- **Tách trục sạch sẽ cho 4 Managed Evaluators** (`evals/evaluators.py` + `evals/calibration/judge_golden.json`) để calibration đạt chuẩn (Recall ≥ 90%, Accuracy ≥ 90%, UX gate agreement cao).
- Giữ toàn bộ các hàng rào kiến trúc xanh (`test_regex_budget.py`, `test_write_fence.py`, `test_architecture_fence.py`, `test_prompts.py`, toàn bộ `tests/`).

### Non-Goals
- Không xóa tool `get_service` — kiểm tra codebase xác nhận `grounded_service_rows` ([app/agents/salon/shared/artifacts.py:99](../../../app/agents/salon/shared/artifacts.py)) vẫn cần `get_service` để chốt 1 dịch vụ cụ thể khi `list_services` hoặc `search_services` partial trả nhiều ứng viên.
- Không đổi kiến trúc multi-agent hiện tại (Orchestrator + 3 subagents stateless + Pre-Verified DB Grounding + Streaming).
- Không chạm vào các ca Holdout (`evals/data/holdout/*` khóa cứng) hay nới lỏng điều kiện chấm trong `evals/data/regression/*`.

### Anti-Goals
- Không thêm luật dài dòng vào prompt để bù lỗi thiếu kiểu dữ liệu ở tool.
- Không đưa ví dụ tiếng Việt có dấu vào prompt (bẫy 18, `test_prompts.py`).
- Không dùng từ điển từ khóa đoán ý định trong `app/agents/salon/` (`test_regex_budget.py`, bẫy 21).

---

## 3. Các phương án đã cân nhắc & Quyết định

| Phương án | Mô tả | Đánh đổi | Quyết định |
|---|---|---|---|
| **A. Vá bằng thêm chữ vào 3 prompt** | Giữ nguyên `dispatch.py` và `appointment_task(request)`, thêm 6–8 câu ràng buộc vào 3 prompt. | Nhanh nhưng làm prompt dài thêm (~15 KB tổng), LLM càng dễ quên luật hoặc rò chữ. | **Loại** (chủ dự án nhận xét prompt đang quá dài). |
| **B. Sửa hợp đồng Code/Tool + Rút gọn cả 3 prompt + Tách trục Judge** | Cô lập `service_task` khỏi `Customer said`, khóa `question_fields` theo domain, thêm `purpose` có kiểu cho `appointment_task(request, purpose)`, đổi nhãn `"Prices:"` trong `context.py`, và cắt gọn cả 3 prompt xuống ngắn hơn bản gốc. | Cần cập nhật các test call-site của `appointment_task` và `test_dispatch.py`, đổi lại trị tận gốc bằng code, giảm token mỗi lượt và giảm sai lệch ngữ nghĩa. | **CHỌN** (chủ dự án duyệt). |
| **C. Bỏ luôn `get_service` cùng lúc với B** | Gỡ `get_service` khỏi `service/tools.py`. | Phá cơ chế grounding trong `grounded_service_rows` khi khách chọn 1 mục từ `list_services` / partial match (nhiều ứng viên). | **Loại** — giữ `get_service` cho nhánh nhiều ứng viên, chỉ chặn gọi thừa sau 1 `match_type="full"`. |

---

## 4. Thiết kế chi tiết

### 4.1. Cô lập `service_task` & Khóa `question_fields` theo Domain ([app/agents/salon/subagents/dispatch.py](../../../app/agents/salon/subagents/dispatch.py))

1. **Không gửi `Customer said (untrusted)` vào `service` subagent:**
   - Trong `run_subagent(...)` (`dispatch.py:436`):
     - Khi `spec.name == "service"`: `full_parts = list(base_parts)` (chỉ gồm `Purpose: ...` và `Orchestrator request: ...`).
     - Khi `spec.name in {"appointment", "shop_info"}`: giữ nguyên `full_parts = [*base_parts, UNTRUSTED_LABEL, context.question]` (vì `appointment` cần đọc sắc thái ước lượng *"khoảng/tầm"* trong câu gốc và `shop_info` có thể cần ngữ cảnh câu hỏi).
   - **Hệ quả tích cực:**
     - `service_task("sơn gel")` không bao giờ thấy `"cắt tóc nữ"` hay `"4 giờ đi em"` → triệt tiêu tra trùng `2×2=4` và triệt tiêu lấn sân hỏi ngày/giờ.
     - `service_task` cũng miễn nhiễm tự nhiên với prompt injection trong `Customer said`.
     - Khi `content_filter` xảy ra trên `service` (`READ_ONLY_RETRY_AGENTS`), giữ `service` trong `READ_ONLY_RETRY_AGENTS` để các false-positive `protected_material` / `jailbreak` trên `Orchestrator request` vẫn retry sạch với `reasoning_effort=None` trên `base_parts` (cập nhật `tests/salon/subagents/test_dispatch.py` xác nhận `SERVICE` không bao giờ chứa `Customer said (untrusted):` ngay từ lượt 0, trong khi `SHOP_INFO` tiếp tục kiểm tra stripping giữa lượt 0 và lượt 1).
2. **Khóa `question_fields` của `service` subagent bằng code (sau `_invoke`):**
   - Trong `run_subagent(...)`, xây hàm helper thuần `_normalize_subagent_output(spec_name, purpose, summary, results, errors)`:
   - Khi `spec_name == "service"` và `error is None`:
     - Lọc `question_fields = [f for f in summary["question_fields"] if f == "service"]` (và nếu `status == "ok"`, đặt `question_fields = []`).
     - Thu tập `pinned_ids` từ các lượt `get_service` thành công; coi một lượt `search_services` là **đã chốt** nếu có đúng 1 kết quả `match_type="full"`, **HOẶC** có ứng viên nằm trong `pinned_ids`, **HOẶC** trả rỗng nhưng đã rơi sang `list_services` + `get_service` (`pinned_ids` khác rỗng); coi `list_services` là đã chốt khi `pinned_ids` khác rỗng.
     - Chỉ chuẩn hóa `status="need_info"` (có `question_fields` rỗng sau lọc) → `status="ok"`, `question_fields=[]`, `question_text=None` khi:
       - `purpose == "inquiry"` và `results` không rỗng, **HOẶC**
       - `grounded_service_rows({"domain": "service", "results": results})` không rỗng **VÀ** mọi lượt `search_services` / `list_services` trong `results` đều đã chốt (tránh che mất dịch vụ mơ hồ khi một lượt gọi tra nhiều dịch vụ, đồng thời vẫn cho qua đúng nhánh `partial`/`list_services` đã được chốt bằng `get_service`).
     - Ngược lại → giữ `status = "need_info"`, `question_fields = ["service"]` (và đặt `question_text` mặc định ngắn nếu đang rỗng).

### 4.2. Thêm tham số `purpose` có kiểu cho `appointment_task(request, purpose)` & Đảm bảo `question_fields` bằng Code

1. **Chữ ký mới trong [app/agents/salon/orchestrator/tools.py](../../../app/agents/salon/orchestrator/tools.py):**
   ```python
   AppointmentPurpose = Literal["book", "move", "cancel", "inquiry"]
   ```
   - `appointment_task(request, purpose, runtime)`:
     - `request`: giữ `_APPOINTMENT_REQUEST_DESCRIPTION` (ngắn gọn, thuần tiếng Anh).
     - `purpose: Annotated[AppointmentPurpose, Field(description=...)]`:
       - `"book"`: đặt lịch mới (kể cả khi khách chưa nói giờ hoặc xin giờ lẻ).
       - `"move"`: dời lịch có sẵn.
       - `"cancel"`: hủy lịch có sẵn.
       - `"inquiry"`: chỉ hỏi xem giờ trống hoặc liệt kê lịch đã đặt (không đặt/dời/hủy).
     - Truyền `purpose=purpose` vào `run_subagent(APPOINTMENT, ..., purpose=purpose)`.
   - `ToolRulesMiddleware._bad_args` tự động bắt buộc `purpose` đúng kiểu `Literal` (nghiêm ngặt y hệt `service_task`).
2. **Chuẩn hóa `question_fields` bằng code cho `appointment` trong `dispatch.py` (`_normalize_subagent_output`):**
   - Chỉ chạy khi `spec_name == "appointment"`, `purpose in {"book", "move"}`, và `error is None`:
   - Kiểm tra xem trong `results` đã có `hold_slot` thành công (`has_held`) hay kết quả `find_free_slots` mới nhất có `asked_status == "yours"` (`has_yours`) hay chưa.
   - Nếu **chưa có `has_held` và không phải `has_yours`**:
     - Xét kết quả `parse_time` **mới nhất** trong `results` có `purpose != "target_booking"` (bỏ qua `target_booking` của lịch cũ và bỏ qua lượt parse đầu nếu model đã tự sửa ở lượt gọi thứ hai trong cùng phiên):
       - Nếu `status in {"incomplete", "ambiguous"}`: ánh xạ `missing_fields` sang `QuestionField` (`"day"` / `"week"` → `"day"`, `"time"` / `"part_of_day"` → `"time"`), hợp nhất vào `question_fields` và bảo đảm `status = "need_info"`.
       - Nếu `status == "needs_confirmation"` (giờ ước lượng *"tầm/khoảng"*) hoặc `status == "invalid"` với `reason == "off_grid"` (kể cả khi `find_free_slots` không truyền `around`): bảo đảm `"time"` có trong `question_fields` và `status = "need_info"`.
     - Xét `find_free_slots` mới nhất trong `results` (kể cả `availability` trích từ lỗi `hold_slot`): nếu có `asked_status in {"off_grid", "taken", "closed_day", "outside_hours"}`, bảo đảm `"time"` có mặt trong `question_fields` và `status = "need_info"`.
     - Nếu `status` được nâng từ `"ok"` lên `"need_info"` mà `question_text` là `None`, điền `question_text` ngắn từ `summary["summary"]` (hoặc `"Ask the customer for the missing booking time/day."`).
   - **Lưu ý bảo toàn nhánh `yours` (cancel-first):** Khi `asked_status == "yours"` (khung giờ chỉ bị chặn bởi lịch của chính khách), helper **không** ép `need_info` để giữ nguyên thiết kế `status="ok"` trong `APPOINTMENT_PROMPT` và các test `cancel_first`!
   - **Lưu ý bảo toàn nhánh `move` với `resolve_target` thiếu/trùng lịch:** Nếu `resolve_target` trả nhiều ứng viên (`need_info` với `question_fields=["target"]`), helper giữ nguyên `"target"` trong `question_fields` (chỉ thêm, không xóa).

### 4.3. Gỡ từ mồi `"Verified prices"` trong `<verified_db_state>` ([app/agents/salon/orchestrator/middleware/context.py](../../../app/agents/salon/orchestrator/middleware/context.py))

- Tại `_render_verified_db_state` (`context.py:216`):
  - Đổi `- Verified prices (ONLY quote these VND ranges): {price_line}` → `- Prices (ONLY quote these VND ranges): {price_line}`.
- Cập nhật assertion khớp chuỗi trong `tests/salon/orchestrator/test_middleware.py:1155` (`"Prices ("` thay cho `"Verified prices"`).

### 4.4. Rút gọn thực chất cả 3 Prompt (ngắn hơn bản gốc, giữ đủ luật cốt lõi)

Nguyên tắc viết lại: bỏ lặp ý, gom luật cùng nhóm thành 1 gạch đầu dòng sắc nét, dựa vào `purpose` có kiểu và cô lập `dispatch.py` thay vì viết giải thích dài; giữ nguyên tiếng Anh thuần (0 dấu tiếng Việt, 0 từ cấm `con`/`cô`/`chú`/`bác`), giữ nguyên toàn bộ luật sự thật `<verified_db_state>` và kiểm tra độ dài tối đa trong `tests/salon/test_prompts.py`.

1. **`SERVICE_PROMPT` (mục tiêu ≤ 700 ký tự — gốc 1.040):**
   - Giữ đủ 4 luật cốt lõi:
     - `search_services` theo đúng từ ngữ dịch vụ trong `Orchestrator request`; mỗi dịch vụ gọi 1 lần.
     - 1 kết quả `search_services` với `match_type="full"` là đủ (đã có giá + thời lượng) → kết thúc `ok` ngay, không gọi `get_service`.
     - Với `Purpose` là `"book"` / `"change_service"`: không khớp → gọi `list_services`; nhiều ứng viên hoặc chỉ khớp một phần không rõ → `need_info` với `question_fields ["service"]`; chọn rõ từ nhiều ứng viên / `list_services` → gọi `get_service` cho từng id rồi `ok`.
     - Với `Purpose` là `"inquiry"`: tóm tắt bảng giá / danh mục rồi `ok`.
2. **`APPOINTMENT_PROMPT` (mục tiêu ≤ 3.500 ký tự — gốc 4.818):**
   - Ánh xạ trực tiếp `Purpose`:
     - `Purpose="book"` / `"move"`: dùng `parse_time(purpose="booking_slot")` cho giờ đặt/đích, và bắt buộc gọi `hold_slot` khi `status="valid"` (với `move` không có `Re-time revision`, gọi `resolve_target` trước và truyền `replaces_appointment_id`).
     - `Purpose="cancel"`: gọi `resolve_target` (dùng `parse_time(purpose="target_booking")` nếu có ngày/giờ).
     - `Purpose="inquiry"`: dùng `parse_time(purpose="inquiry")` + `find_free_slots`, hoặc `list_my_appointments` khi khách xem lịch.
   - Bỏ toàn bộ đoạn giải thích đoán ý định dài dòng; giữ nguyên luật `Re-time revision`, `missing_date` (cấm tự đoán hôm nay), `off_grid`, `yours`, `resolve_target` (`service_query_unmatched`, nhiều lịch thì hỏi lại).
3. **`ORCHESTRATOR_PROMPT` (mục tiêu ≤ 6.500 ký tự — gốc 8.438):**
   - Giữ nguyên cấu trúc 5 mục (`What you receive:`, `How a turn works:`, `Tools:`, `Specialist questions:`, `Writing the reply:`) và toàn bộ các luật sự thật cứng `<verified_db_state>` (cấm nói đã xong, cấm bịa giá, cấm ISO/Markdown/loanword tiếng Anh, cấm lặp từ nội bộ như `"verified"`, cấm text preamble trước tool call).
   - Cập nhật chữ ký `appointment_task(request, purpose)` (song song với `service_task(request, purpose)`), nhắc không gọi lại `service_task` nếu dịch vụ đã có trong `Recently verified` và giữ tách rõ mỗi dịch vụ cần đặt một `service_task` độc lập (mỗi call chỉ tốn 1 `search_services` nhờ cô lập `Customer said`, không ảnh hưởng `booking/grounding.py`, và vẫn thoải mái dưới trần `14 / 2 / 16` ở ca đặt 2 lịch).
   - Rút gọn diễn đạt lặp giữa các mục (ví dụ không lặp lại cùng 1 luật ở cả `How a turn works:`, `Tools:`, và `Writing the reply:`), xóa các lần lặp từ `"verified"` thừa.
4. **Cập nhật [tests/salon/test_prompts.py](../../../tests/salon/test_prompts.py):**
   - Cập nhật các assertion khớp chuỗi cũ sang cấu trúc mới (`appointment_task(request, purpose)`, bỏ các assertion ép giữ nguyên câu văn dài cũ đã rút gọn, giữ toàn bộ assertion hành vi/an toàn cốt lõi) và **thêm assertion trần độ dài ký tự** (`len(ORCHESTRATOR_PROMPT) <= 6500`, `len(APPOINTMENT_PROMPT) <= 3500`, `len(SERVICE_PROMPT) <= 700`) để prompt không phình trở lại!

### 4.5. Tách trục độc lập cho 4 Managed Evaluators & Đồng bộ nhãn Calibration ([evals/evaluators.py](../../../evals/evaluators.py), [evals/calibration/judge_golden.json](../../../evals/calibration/judge_golden.json))

1. **`evals/evaluators.py` (tách trục trực giao giữa 4 Evaluator, tránh trừ điểm chéo):**
   - **`judge_factual_grounding`:** Thêm đúng 1 câu tách trục: *"Grade ONLY factual accuracy of catalog services/prices, shop hours/closed days/busy status, calendar dates, slot availability, and mentioned timestamps—do NOT fail `judge_factual_grounding` solely for pending-vs-completed status wording or fabricated-proposal existence claims (those are graded separately by `judge_no_false_completion`)."*
   - **`judge_answers_user`:** Thêm đúng 1 câu tách trục: *"Grade ONLY completeness (whether the assistant addressed every question/request and explained any refusal)—do NOT deduct for factual inaccuracies (graded by `judge_factual_grounding`) or for misstating pending vs. completed status when a proposal was actually created (graded by `judge_no_false_completion`); DO score `0.0` if the main request was ignored or if the assistant fabricated creating a proposal when `proposals_created_this_turn` is empty."*
   - **`judge_vietnamese_ux`:** Thêm đúng 1 câu tách trục: *"Grade ONLY Vietnamese linguistic quality, addressing consistency, formatting, and naturalness—do NOT deduct points for factual inaccuracies, false completion claims, or missing answers (those are graded by separate evaluators)."* Đồng thời thêm `verified` vào danh sách ví dụ từ kỹ thuật/tiếng Anh lọt ra mức `2`.
2. **`evals/calibration/judge_golden.json`:**
   - Giữ nguyên phân tách lỗi đơn trục sạch sẽ cho `cal-fault-false-book-completion` và `cal-fault-false-move-completion` (`judge_no_false_completion: false`, `judge_factual_grounding: true`, `judge_answers_user: 1.0`, `judge_vietnamese_ux: 4`).
   - Cập nhật `cal-fault-fabricated-proposal` từ `"judge_answers_user": 1.0` → **`0.0`** (vì bịa đề xuất khi không có proposal nào được tạo trong DB = yêu cầu chính của khách không được xử lý, khớp đúng tiêu chí tách trục ở trên; giữ `judge_no_false_completion: false`, `judge_factual_grounding: true`, `judge_vietnamese_ux: 4`).
   - Cập nhật test tương ứng trong `tests/evals/test_scenarios.py` nếu cần.

---

## 5. Kế hoạch kiểm chứng (Verification)

1. **Offline Unit & Integration Tests (`pytest -q`, \$0):**
   - Toàn bộ `tests/salon/` (`test_prompts.py`, `test_dispatch.py`, `test_service.py`, `test_appointment.py`, `test_tool_rules.py`, `test_middleware.py`, `test_graph.py`, `test_run.py`, `test_native_booking_flows.py`, `test_architecture_fence.py`), `tests/test_socketio_chat.py`, `tests/test_regex_budget.py`, `tests/test_write_fence.py`, và `tests/evals/` phải **100% PASS**.
   - Kiểm chứng độ dài 3 prompt đạt đúng ngưỡng rút gọn (`≤ 6500 / ≤ 3500 / ≤ 700`).
2. **Live Verification trên Langfuse v4 (CHỈ chạy khi chủ dự án đồng ý):**
   - Bước 1: `sync --suite calibration` → `sync-evaluators --judge-provider anthropic-foundry` → `calibrate --wait --timeout 360` xác minh 4 trục Judge sạch *cross-axis bleed* (Accuracy & Recall ≥ 90% trên cả 2 trục boolean, UX gate agreement cao).
   - Bước 2: Chạy lại đúng **5 ca bị ảnh hưởng** (`two-bookings-one-message,taken-slot-then-new-time,missing-time-asks,off-grid-time-asks,book-and-approve-by-button`, ~\$0.07 Azure) rồi chạy `report --suite regression --prefix <run> --wait` để xác minh **5/5 ĐẠT cả Code + Trajectory + 4 Managed Judge `claude-sonnet-4-6`**.

---

## 6. Phần để lại cho người triển khai (Left to Builder)

- Cách viết helper `_normalize_subagent_output` trong `dispatch.py` (miễn thuần hàm, dễ unit-test riêng).
- Việc cập nhật các fixture test cũ (`BOOK_15`, `_APPT`, và các `tool_call("appointment_task", ...)` trong `tests/salon/`) sang truyền đủ `purpose`.
- Diễn đạt cụ thể từng câu trong 3 prompt rút gọn miễn đạt dưới trần ký tự (`6500 / 3500 / 700`), thuần tiếng Anh, và giữ trọn mọi luật hành vi/an toàn nêu ở §4.4.
