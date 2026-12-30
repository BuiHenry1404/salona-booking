# Thiết kế: một lịch hai dịch vụ, và huỷ lịch không bị báo nhầm là thất bại

- **Trạng thái:** đã duyệt ngày 2026-12-30
- **Ngày:** 2026-12-30

## Mục đích

| Khách nhắn | Hiện tại | Sau khi sửa |
|---|---|---|
| "đặt nhuộm tóc với sơn gel 9 giờ sáng mai" | 9/10 lần bot bắt chọn một dịch vụ | Một thẻ xác nhận, đủ hai dịch vụ, thời lượng cộng lại (120 + 45 = 165 phút) |
| "hủy lịch nhuộm giúp chị" | 2/10 lần bot nói không huỷ được, lịch vẫn còn | Mục tiêu: tìm ra đúng một lịch thì hiện thẻ xác nhận huỷ |

Số đo bằng AI thật ngày 2026-12-30.

**Không đổi:** khách nêu hai giờ khác nhau thì vẫn là hai lịch, xác nhận từng thẻ một. Khách vẫn phải bấm nút thì lịch mới được đặt hay huỷ.

## Nguyên nhân

**Hai dịch vụ.** Orchestrator được dặn giao mỗi dịch vụ một việc, nhưng thường gộp thành một ("nhuộm tóc với sơn gel"). `SERVICE_PROMPT` lại dặn: nhiều kết quả thì báo `need_info`. Vì vậy agent Dịch vụ coi "cả hai" như "đang phân vân" (suy ra từ câu trả lời của bot; đổi câu dặn thì kết quả từ 1/10 thành 8/8). Phần đặt lịch đã nhận nhiều `service_ids` và cộng thời lượng, không phải sửa.

**Huỷ lịch.** Agent Đặt lịch chỉ được đọc; thẻ huỷ do Orchestrator tạo. Trong 12 lần đo riêng, agent luôn tìm đúng lịch, nhưng 1 lần báo `status="failed"`, `error_code="READ_ONLY"`, và 1 lần báo `ok` kèm câu "không có công cụ huỷ". Cả 12 lần Orchestrator vẫn tạo thẻ. Hai lần hỏng thật đều là yêu cầu thứ ba của một cuộc chat dài (đặt, dời, rồi huỷ) và không lưu lại kết quả của agent, nên đây là **nguyên nhân nhiều khả năng nhất, chưa bắt được trọn một ca hỏng**.

## Cách sửa

### 1. `SERVICE_PROMPT`: tách "làm cả hai" khỏi "đang chọn"

Thay câu `If partial, multiple, or list_services candidates stay ambiguous, …` bằng:

> When the request names several services to do together, search each one separately; if every search has one full hit, finish ok with all of them. If one wording gives partial, several, or list_services candidates, or the customer is choosing between services, finish need_info with question_fields ["service"] naming them (never ok).

Đã thử nguyên văn câu này với AI thật: "nhuộm tóc với sơn gel" đúng 8/8 (4 lần Orchestrator gộp chung, 4 lần tự tách); "nhuộm tóc hay sơn gel" hỏi lại đúng 4/4.

**Giới hạn đã biết:** agent Dịch vụ không thấy nguyên văn lời khách. Trong 4 lần "hay", có 1 lần Orchestrator viết lại thành "và", agent báo `ok` cả hai, và Orchestrator tự hỏi lại khách. Nếu Orchestrator không hỏi, khách sẽ thấy thẻ có hai dịch vụ và vẫn phải bấm mới đặt.

Prompt dài 658 → 852 ký tự, vượt trần 700 trong `test_prompts_stay_within_character_ceilings`. Nâng trần lên **900**.

### 2. `APPOINTMENT_PROMPT`: nói rõ phần việc khi huỷ

Thêm vào cuối dòng `- cancel:`:

> Once uniquely resolved, finish ok: the receptionist proposes the cancellation, so never report it as unsupported or failed.

3.338 → 3.462 ký tự, trong trần 3.500. Câu này chưa thử với AI thật.

### 3. `_normalize_subagent_output`: code sửa kết quả báo nhầm

Áp dụng cho agent Đặt lịch, `purpose="cancel"`, khi đủ các điều kiện:

- model báo `status="failed"` hoặc `status="ok"`;
- có ít nhất một kết quả `resolve_target`, **mọi** kết quả đó đều có `target` với cùng một `appointment_id`;
- **mọi** kết quả đó đều có `applied_filters` không rỗng, tức là lịch được tìm theo ngày, giờ hoặc dịch vụ khách nói.

Khi đó kết quả thành `status="ok"`, `question_fields=[]`, `question_text=None`, `error_code=None`, và `summary="Found the booking on <giờ đọc được>; only the receptionist can propose cancelling it. Specialist note: <lời gốc>"`. Áp dụng cả khi model đã báo `ok`, vì có lần nó báo `ok` nhưng kèm câu "không có công cụ huỷ". Giữ lời gốc vì nó có thể báo điều quan trọng: khách nói 9 giờ, agent chỉ tìm theo ngày, thấy lịch 15 giờ và ghi "không có lịch 9 giờ". Orchestrator vẫn nhận đủ `results`.

**Hai trường hợp giữ nguyên lời của agent:**

- `need_info`: agent muốn hỏi lại khách.
- Tìm không kèm điều kiện nào. Khách nói "hủy lịch ngày mai" mà chỉ có lịch ngày kia: `resolve_target({})` vẫn trả lịch duy nhất đó, và agent báo "không có lịch ngày mai" là đúng. Ép thành `ok` sẽ xoá mất lời giải thích này.

Lỗi hệ thống (hết giờ, bị lọc nội dung) đi qua nhánh `error` và vẫn là thất bại như cũ.

## Đã cân nhắc và bỏ

- **Chỉ sửa prompt Orchestrator để luôn tách từng dịch vụ:** câu dặn đó đã có mà AI vẫn gộp.
- **Code tự đổi `need_info` thành `ok` khi tìm ra hai dịch vụ khớp hẳn:** code không phân biệt được "với" và "hay", sẽ đặt cả hai khi khách đang chọn.
- **Cho agent Đặt lịch quyền huỷ:** phá quy tắc chỉ Orchestrator tạo đề xuất.

## Kiểm tra

**Test tự động (không tốn tiền):** luật code ở mục 3, gồm các ca không được đổi; hai câu prompt và trần ký tự; một lượt đặt hai dịch vụ ra một thẻ 165 phút; một lượt huỷ mà agent báo `READ_ONLY` thì Orchestrator nhận `ok`. Toàn bộ test backend phải qua.

**AI thật, hỏi chủ dự án trước, dừng khi chạm 0,4 USD:**

| Ca | Số lần | Đạt khi |
|---|---|---|
| "nhuộm tóc với sơn gel 9 giờ sáng mai" | 5 | Cả 5 ra một thẻ đủ hai dịch vụ |
| "nhuộm tóc hay sơn gel" | 3 | Cả 3 hỏi lại, không có thẻ |
| "làm móng" | 2 | Cả 2 hỏi lại, không có thẻ |
| Cuộc chat đặt, dời, rồi "hủy lịch nhuộm giúp chị" | 6 | Cả 6 ra thẻ huỷ đúng lịch |
| "hủy lịch ngày mai" khi chỉ có lịch ngày kia | 3 | Không có thẻ; bot nói ngày mai không có lịch |
| "hủy lịch 9 giờ sáng mai" khi ngày mai chỉ có lịch 15 giờ | 2 | Bot nói rõ không có lịch 9 giờ; không báo là đã tìm thấy lịch 9 giờ |
| Một tin hai lịch, hai giờ | 2 | Thẻ thứ hai hiện sau khi xác nhận thẻ thứ nhất, mỗi thẻ đúng dịch vụ của nó |

Mỗi lần ghi cả kết quả gốc của agent trước khi code sửa, để ca hỏng nào còn lại cũng truy được nguyên nhân.

Lỗi huỷ chỉ thỉnh thoảng xảy ra (2/10), nên 6/6 chưa chứng minh đã hết. Luật code bảo đảm Orchestrator không nhận lời báo nhầm khi đủ điều kiện ở mục 3; việc tạo thẻ vẫn do Orchestrator quyết.

## Không làm trong gói này

Dừng sớm agent con (`2026-12-30-subagent-early-finish-design.md`), Redis, checkpoint. Gói này làm **trước** phần dừng sớm; điều kiện "đã tìm đủ dịch vụ khách nói" ở thiết kế kia vẫn giữ nguyên.
