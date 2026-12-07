# Bộ eval hội thoại (Langfuse)

Đo bot có làm **đúng việc** qua nhiều lượt không: đề xuất đúng giờ / dịch vụ, có lịch sau khi đồng ý,
không viết giá dạng số máy, giữ phiên chờ… So được trước / sau một lần sửa prompt hay code.

- **Nguồn sự thật:** `evals/data/*.json` (trong git). Langfuse Datasets giữ bản sao để chạy
  Experiment và xem trace từng lượt.
- **Chấm bằng code** (`evals/checks.py`) trên dữ kiện sau mỗi lượt: đề xuất / lịch / phiên chờ trong
  Mongo, số tiền đọc bằng `scan_money`, dấu `?`, dãy chữ số. Không LLM giám khảo (CONTEXT.md bẫy 20),
  không đọc ý nghĩa câu bot (bẫy 21). Giọng văn, lặp ý vẫn phải **đọc transcript** trên Langfuse.
- **Gọi Azure thật** ở mọi lượt gõ chữ → chỉ chạy khi chủ dự án đồng ý (quyết định 7).

## Lệnh

```bash
# kiểm file kịch bản (không mạng)
PYTHONPATH=. .venv/bin/python scripts/eval_langfuse.py validate

# đẩy kịch bản lên Langfuse (không gọi model) — cần LANGFUSE_* trong .env và stack đang chạy
docker compose -f docker-compose.langfuse.yml up -d
PYTHONPATH=. .venv/bin/python scripts/eval_langfuse.py sync

# chạy (GỌI AZURE) — tự sync trước, mỗi lần chạy là một Experiment trên dataset `salon-booking`
PYTHONPATH=. .venv/bin/python scripts/eval_langfuse.py run --yes --run-name "truoc-p10"
PYTHONPATH=. .venv/bin/python scripts/eval_langfuse.py run --yes --only p10-service-then-booking

# chạy không cần Langfuse, in kết quả ra màn hình
PYTHONPATH=. .venv/bin/python scripts/eval_langfuse.py run --yes --local
```

`run` dùng **DB eval riêng** (mặc định `<MONGO_DB_NAME>_eval`, đổi bằng `--db`), **xoá sạch DB đó
trước mỗi kịch bản**, và từ chối nếu tên trùng DB dev. Kịch bản chạy tuần tự. Không bật Telegram
(script không chạy lifespan của app nên không có kênh báo chủ tiệm).

## Điểm trên Langfuse

| Score | Mức | Ý nghĩa |
|---|---|---|
| `pass` | kịch bản | 1 khi mọi mục của mọi lượt đạt; `comment` liệt kê mục trượt |
| `checks_passed` | kịch bản | tỉ lệ mục đạt |
| `fallback_turns` | kịch bản | số lượt gõ chữ khách nhận **câu mẫu của code** (guard chặn hai lần, hết giờ…) |
| `slowest_turn_seconds` | kịch bản | lượt chậm nhất (không có tiêu chí độ trễ — chỉ để xem) |
| `pass_rate` | lần chạy | tỉ lệ kịch bản đạt |

So hai lần chạy: Langfuse → Datasets → `salon-booking` → chọn hai run → Compare. Mỗi item có trace;
các lượt `run_turn` nằm dưới trace đó.

## Viết kịch bản

Mỗi file là một danh sách. Ví dụ:

```json
{
  "id": "p10-service-then-booking",
  "title": "…", "source": "live 15/11 lỗi P10", "tags": ["p10"],
  "customer": {"full_name": "Cô Lan"},
  "blocked": [{"day": {"offset": 1}, "time": "15:00"}],
  "turns": [
    {"say": "cô muốn cắt tóc thứ 4 tuần sau lúc 2h chiều, giá bao nhiêu?",
     "expect": {"no_proposal": true, "asks": true, "booking_ask": "service"}},
    {"say": "cắt tóc nữ",
     "expect": {"proposal": {"day": {"weekday": 2, "week": "next"}, "time": "14:00",
                             "services": ["Cắt tóc nữ"]},
                "price_of": ["Cắt tóc nữ"]}},
    {"press": "yes", "expect": {"booked": {"day": {"weekday": 2, "week": "next"}, "time": "14:00"}}}
  ]
}
```

- **Ngày luôn tương đối** với hôm chạy: `{"offset": n}` (0–13) hoặc `{"weekday": 0-6, "week": "next"}`
  (0 = thứ Hai). Không có "tuần này" — thứ đó có thể đã qua tuỳ hôm chạy. Câu khách cũng nên nói rõ
  ("thứ 4 tuần sau"), không thì bot hỏi tuần và kịch bản trượt vì ngày chạy.
- `blocked`: lịch của **khách khác** (tiệm phục vụ từng khách một → giờ đó kín).
- `own`: lịch **đã đặt sẵn của chính khách** (`day`, `time`, `service` tuỳ chọn) — để dời / huỷ / xem.
- `closed_weekdays`: thứ tiệm nghỉ, cùng quy ước `weekday` (0 = thứ Hai … 6 = Chủ nhật). Đừng đặt
  `own` / `blocked` vào ngày nghỉ (tạo lịch sẽ lỗi).
- `press`: bấm nút trên đề xuất chờ mới nhất của khách.
- `expect` (mục nào có mới chấm):
  - `proposal`: đề xuất tạo **trong lượt** (`kind` book / move / cancel, `day`, `time`, `services` theo
    tên danh mục); `no_proposal`; `no_pending` (không còn đề xuất nào đang chờ);
  - `booked` / `not_booked`: khách có / không còn lịch ở mốc đó; `no_booking`;
  - `booking_ask`: trường cần hỏi trong booking intent (ví dụ `time` hoặc `service`);
  - `self_address`: `users.self_address` đã ghi (vd `"chú"`);
  - `price_of`: câu có một số tiền trong khoảng giá; `asks`: có / không có `?`.
  - Luôn chấm thêm: lượt không lỗi, không có dãy ≥ 5 chữ số ngoài SĐT tiệm.
- `id` cố định: đổi `id` là item mới trên Langfuse (item cũ bị ARCHIVED, lịch sử vẫn còn). Đổi lời
  thoại của một kịch bản thì điểm cũ của nó không còn so được — tạo `id` mới nếu cần so.
- Thêm kịch bản từ lỗi chạy thật: ghi `source` (ngày, lượt, log), và kỳ vọng chỉ ghi điều **dữ kiện**
  kiểm được.
