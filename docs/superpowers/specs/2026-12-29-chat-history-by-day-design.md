# Lưu lịch sử chat theo ngày

Nhánh `henry/develop`, từ commit `72ad83f`. Ngày 2026-12-29. **Đã duyệt 2026-12-29.**

## Vì sao làm

Collection `conversations` giữ **mọi tin của một khách trong 1 document**. Càng chat, document càng to:

- Xem lại một ngày, hoặc mở danh sách ngày, app đọc toàn bộ tin của khách.
- Mỗi lượt chat đẩy 2 lần vào danh sách và sắp xếp lại cả danh sách.
- Chạm 16 MB thì MongoDB từ chối ghi. Tin hiển thị được ghi cùng transaction với câu trả lời (`TurnLedger.complete`), nên khách đó **không chat được nữa**.

Chưa gấp: ước tính khoảng 30.000 tin (500 byte mỗi tin). Nên làm trước khi có khách thật vì dữ liệu cần chuyển còn ít.

## Mục tiêu / không làm

**Làm**
- Mỗi khách, mỗi ngày Việt Nam: đúng 1 document trong collection mới `conversation_days`.
- Danh sách ngày không tải nội dung tin về app. Mở một ngày chỉ đọc document của ngày đó.
- Một lượt chat trong cùng ngày: 1 lần ghi lịch sử thay vì 2.
- Chuyển hết tin cũ, có kiểm đếm; collection cũ còn nguyên để dự phòng.

**Không làm**
- Không đổi API `/api/v1/conversations/*`, không sửa `frontend/**`.
- Không đổi thứ AI đọc (checkpoint LangGraph, trí nhớ dài hạn).
- Không tìm kiếm, sửa, xoá từng tin. Không tự xoá lịch sử cũ.
- Không dùng Redis: việc này độc lập với kế hoạch Redis.

**Thất bại dù chạy được:** khách mất tin hoặc thấy tin sai ngày; có câu trả lời mà không có lịch sử (hoặc ngược lại); app chạy khi chưa chuyển dữ liệu và khách thấy lịch sử trống.

## Cách tiếp cận đã cân nhắc

| Phương án | Được | Mất |
|---|---|---|
| **A. Mỗi khách mỗi ngày 1 document (bucket pattern)** | Khớp màn hình xem theo ngày; ít lần ghi nhất | Tìm, sửa, xoá từng tin khó hơn; ít phổ biến hơn B |
| B. Mỗi tin 1 document (xmainframe, LibreChat, Rocket.Chat) | Phổ biến, dễ thao tác từng tin | Danh sách ngày phải gom lại hoặc ghi thêm số đếm |
| C. Chỉ giữ N tin mới nhất (`$slice`, đề xuất cũ ở `PROD_CHECKLIST.md` REL-05) | Sửa ít nhất | Khách mất lịch sử cũ |

Chủ dự án chọn **A** ngày 2026-12-29.

## Ví dụ

Lan hỏi "Sơn gel bao nhiêu?" lúc 14:00 ngày 28/12, AI đáp, rồi Lan nhắn tiếp ngày 29/12:

```js
{ user_id: "665f…", day: "2026-12-28", message_count: 2, preview: "Sơn gel bao nhiêu?",
  messages: [ {role: "user", …}, {role: "assistant", …} ], created_at, updated_at }
{ user_id: "665f…", day: "2026-12-29", message_count: 2, preview: "Chị muốn đổi lịch", messages: [ … ], … }
```

Lan hỏi lúc 23:59:50, AI đáp lúc 00:00:05: câu hỏi vào document 28/12, câu đáp vào document 29/12, trong cùng một transaction. Màn hình hiện nay cũng chia như vậy.

## Thiết kế

### 1. Collection `conversation_days`

| Trường | Kiểu | Ý nghĩa |
|---|---|---|
| `user_id` | string | Khách |
| `day` | string `YYYY-MM-DD` | Ngày của `created_at` từng tin theo giờ Việt Nam (`to_local`), không phải ngày của cuộc trò chuyện. Cùng kiểu với `salon_turns.day` |
| `messages` | mảng | Đúng 4 trường hiện có của `ChatMessage`: `role`, `content`, `created_at`, `source` |
| `message_count` | int | Luôn bằng số phần tử `messages` |
| `preview` | string | 80 ký tự đầu của câu đầu tiên khách nói trong ngày; ngày không có tin của khách thì lấy tin đầu tiên |
| `created_at`, `updated_at` | datetime UTC | `created_at`: giờ tin đầu tiên của ngày. `updated_at`: giờ tin **mới nhất** đang có trong `messages` — không phải lúc ghi (lúc code chạy) |

Index duy nhất `(user_id, day)`, chỉ tạo trong `ensure_indexes` lúc khởi động (và đầu script chuyển dữ liệu), không tạo lười giữa lượt chat. Bỏ dòng tạo index cho `conversations` để server mới không sinh ra collection cũ rỗng.

### 2. Ghi

- `ConversationService` nhận các tin của một lượt cùng lúc, chia theo ngày Việt Nam, mỗi ngày một lệnh upsert. `TurnLedger.complete` gọi một lần, truyền `session`, vẫn trong transaction hiện có.
- Mỗi upsert là một update dạng pipeline: nối tin mới, sắp theo `{created_at: 1, role: -1}` (trùng giờ thì tin khách đứng trước tin AI; `$sortArray` không hứa giữ thứ tự khi bằng nhau), rồi **tính** `message_count` và `preview` từ chính `messages`. Nhờ vậy một lượt được khôi phục muộn vẫn vào đúng chỗ và số đếm không lệch. Document chưa có thì coi `messages` là mảng rỗng (`$ifNull`), `created_at` luôn là giờ tin sớm nhất trong ngày. `preview` cắt theo ký tự (`$substrCP`), không theo byte.
- Chữ khách phải đi qua `$literal`: tin bắt đầu bằng `$` không được hiểu thành lệnh của MongoDB.
- Hai lượt cùng lúc tạo document đầu tiên của ngày: cả hai đều phải được lưu. `with_transaction` không tự chạy lại khi gặp `DuplicateKeyError`, nên `TurnLedger.complete` bắt lỗi trùng `(user_id, day)` và chạy lại **cả transaction**, tối đa 3 lần.
- **Chặn trần:** trước khi ghi, ngày đã có từ 2.000 tin thì bỏ **cả lượt** khỏi lịch sử; chưa tới thì ghi cả lượt (có thể thành 2.001), không bao giờ lưu nửa lượt trong một ngày. Điều kiện nằm ngay trong pipeline, không đọc trước rồi ghi sau. Khi bị chặn, document giữ nguyên hoàn toàn (kể cả `updated_at`) để code nhận ra và ghi log cảnh báo, không kèm chữ khách. Câu trả lời vẫn tới khách. Lý do: tin bị từ chối khi thẻ Đồng ý đang mở được hoàn lượt (`RateLimitService.refund`), nên giới hạn 30 tin/giờ không chặn được mọi trường hợp. Người thật không chạm mức này.

### 3. Đọc

- `list_days`: chỉ lấy `day`, `message_count`, `preview`, không trả `messages` về app; ngày mới nhất trước. Bên trong, MongoDB vẫn mở các document ngày; chấp nhận được vì chúng nhỏ.
- `messages_on`: đọc 1 document theo `(user_id, day)`; không có thì trả danh sách rỗng.

### 4. Chuyển dữ liệu cũ

`scripts/migrate_conversation_days.py --db <tên> [--apply]`; không có `--apply` thì chỉ đếm. App phải tắt khi chạy, và sao lưu trước.

- Gọi `ensure_indexes` trước khi ghi; client `tz_aware=True` để không lệch múi giờ.
- Đọc từng document `conversations`, chia tin theo ngày, rồi **gộp** vào `conversation_days`: tin nào đã có (trùng `created_at`, `role`, `content`, `source`) thì không thêm lần nữa; hai tin giống hệt trong bản cũ vẫn giữ đủ hai. Không bao giờ thay hay xoá tin đang có ở collection mới. Nhờ vậy chạy lại, chạy tiếp sau khi chết giữa chừng, hay chạy sau khi khôi phục bản sao lưu đều an toàn.
- `message_count` và `preview` cho ra kết quả y hệt đường ghi. Tin cũ thiếu `source` thì là `llm`. Không cắt theo trần 2.000 tin. Document ngày mới tạo lấy `created_at` / `updated_at` theo tin đầu và tin cuối.
- Tin thiếu `created_at`, hoặc document thiếu `user_id`: dừng trước khi ghi, in `_id` để xử lý tay. Không đoán ngày. Chạy thử cũng kiểm hai điều này.
- Kiểm trước khi xong: **mọi tin** của từng khách ở `conversations` đều có ở `conversation_days`. Đạt thì ghi vào `migrations` dấu `completed` kèm `started_at` của lần chạy. In tổng số khách, ngày, tin; không in chữ khách.
- Script không xoá `conversations`. Chủ dự án kiểm tra rồi xoá tay; lệnh ghi trong `RUNBOOK.md`.

**App không khởi động** nếu `conversations` có document còn tin mà (a) chưa có dấu `completed`, hoặc (b) document đó có `updated_at` từ `started_at` trở đi, tức là bản app cũ vẫn ghi thêm sau khi chuyển. Lỗi nêu đúng lệnh cần chạy. Chỉ xét document có tin, không xét collection có tồn tại hay không: server mới và DB test có `conversations` rỗng vẫn khởi động bình thường. Cùng kiểu với `verify_service_schema_migrated`.

**Quay lại bản cũ:** bản cũ vẫn đọc `conversations`, nhưng các tin nhắn sau khi chuyển chỉ có ở collection mới. Lên lại bản mới thì app bắt chạy script lần nữa và tin được gộp đủ.

### 5. Chỗ khác cần sửa theo

- Danh sách collection cần dọn hoặc chụp trong `evals/runner.py`, `scripts/test_live_10_turns.py`, `scripts/smoke_native_booking.py`, `scripts/chat_scenarios.py`, `scripts/llm_scenarios.py`.
- `RUNBOOK.md`, `CONTEXT.md` (đang có sửa đổi chưa commit của chủ dự án: chỉ stage phần của gói này), `PROD_CHECKLIST.md` REL-05, tên collection trong hai ảnh kiến trúc.
- Lời ghi cũ: `app/core/config.py`, `app/models/conversation_thread.py`, `app/repositories/conversation_thread.py`, `docs/ARCH_SECURITY_REVIEW.md`.
- Test đọc thẳng `conversations`: `tests/salon/turn/test_run.py`, `tests/test_conversation.py`, `tests/test_api_flow.py`. Chú ý hai test trong `test_run.py` khẳng định `conversations` **rỗng**: không đổi tên thì chúng luôn xanh dù code sai.
- `tests/test_startup.py` khởi động app trên DB trong `.env`, nên DB dev phải chuyển dữ liệu trước khi chạy cả bộ test. DB dev không cần sao lưu *(chủ dự án chốt 2026-12-29)*; DB prod thì vẫn phải.
- `scripts/drop_legacy_agent_data.py` giữ nguyên, vì nó dọn collection cũ.

## Kiểm thử

Chỉ test case trên MongoDB test, không gọi Azure. **Việc đầu tiên khi làm:** hai test xác nhận MongoDB 7 xử lý đúng upsert dạng pipeline trong transaction và hai transaction cùng tạo một ngày; bản thiết kế mới dựa trên tài liệu, chưa chạy thử.

- Lượt cùng ngày: 1 document, đúng thứ tự, đúng số đếm và dòng xem trước.
- Lượt vắt qua nửa đêm: 2 document. Transaction bị huỷ: không document nào đổi, câu trả lời cũng không được lưu.
- Tin đến muộn có giờ sớm hơn: đúng chỗ, dòng xem trước cập nhật theo.
- Tin `"$messages"`, tin có emoji và dấu tiếng Việt dài hơn 80 ký tự: lưu và cắt đúng.
- Hai lượt đồng thời đầu ngày, xếp thứ tự cố định (A ghi chưa commit, B ghi, A commit): đủ 4 tin.
- Có 1.999 tin: lượt được lưu cả hai tin. Có 2.000 tin: câu trả lời vẫn tới, document không đổi, có log.
- `list_days` không lấy `messages`. Khách này không thấy tin của khách kia.
- Chuyển dữ liệu: chạy thử không ghi, chạy thật đủ tin, chạy lại không nhân đôi, chết giữa chừng chạy tiếp được, tin mới ở collection mới không bị mất, tin thiếu giờ thì dừng; app từ chối khởi động khi chưa chuyển hoặc bản cũ ghi thêm, và khởi động được khi `conversations` rỗng.
- Toàn bộ test backend hiện có vẫn xanh; các test đọc thẳng `conversations` được sửa sang collection mới.

## Quyết định của tác giả (chủ dự án đã duyệt)

1. Trần 2.000 tin mỗi ngày trong lịch sử hiển thị.
2. App không khởi động khi còn tin cũ chưa chuyển, kể cả tin do bản app cũ ghi thêm sau đó.
3. Làm sau gói bảo mật, trước khi mở cho khách thật; trước hay sau kế hoạch Redis đều được.
4. Xoá collection cũ khoảng 30 ngày sau khi chuyển và kiểm tra xong, vì đó là bản sao thứ hai của chữ khách. Xoá bằng tay, chủ dự án quyết lúc đó.

## Để người làm tự quyết

Tên hàm và chữ ký trong `ConversationService`, cách chia hàm trong script, cách viết pipeline miễn giữ đúng các luật trên.
