# Bộ eval hội thoại Golden Dataset (Langfuse v4)

Đo bot đặt lịch trên ba lớp: **Code + Format + Stream**, **Trajectory & Cost**, và **4 Langfuse Managed Evaluators (`claude-sonnet-4-6`)**, hỗ trợ chạy lặp `--trials k` để đo song song `pass@1` và **`pass^k`**.

- **Nguồn sự thật trong Git:**
  - `evals/data/regression/*.json` → dataset Langfuse `salon-booking` (Golden Regression, giữ nguyên tên để so sánh lịch sử Compare Runs).
  - `evals/data/holdout/*.json` → dataset Langfuse `salon-booking-holdout` (Golden Holdout — khóa cứng, chỉ đo release/kiến trúc lớn, không vá prompt theo từng ca Holdout).
  - `evals/calibration/judge_golden.json` → dataset Langfuse `salon-booking-judge-calibration` (mẫu gán nhãn tay kiểm định giám khảo, \$0 Azure).
  - `evals/evaluators.py` → định nghĩa 4 Managed Evaluators đồng bộ lên Langfuse (`claude-sonnet-4-6`, không cài `anthropic` SDK trong repo).
- **Gọi Azure thật** chỉ ở lệnh `run` → bắt buộc `--yes` (CONTEXT.md quyết định 7).

## Lệnh CLI

```bash
# 1. Kiểm schema và tên dịch vụ khớp data/mock/services.json (offline, $0)
PYTHONPATH=. .venv/bin/python scripts/eval_langfuse.py validate --suite regression
PYTHONPATH=. .venv/bin/python scripts/eval_langfuse.py validate --suite all

# 2. Đồng bộ dataset lên Langfuse (không gọi model)
docker compose -f docker-compose.langfuse.yml up -d
PYTHONPATH=. .venv/bin/python scripts/eval_langfuse.py sync --suite all

# 3. Đồng bộ 4 Managed Evaluators + Evaluation Rules (không gọi model)
PYTHONPATH=. .venv/bin/python scripts/eval_langfuse.py sync-evaluators
# hoặc chỉ định rõ provider nếu có nhiều LLM Connection:
PYTHONPATH=. .venv/bin/python scripts/eval_langfuse.py sync-evaluators --judge-provider anthropic

# 4. Hiệu chuẩn giám khảo ($0 Azure — chỉ chạy 4 Claude Judge trên Langfuse)
PYTHONPATH=. .venv/bin/python scripts/eval_langfuse.py calibrate --run-name cal-20261225 --wait --timeout 180

# 5. Chạy eval thật (GỌI AZURE — bắt buộc --yes)
PYTHONPATH=. .venv/bin/python scripts/eval_langfuse.py run --yes --suite regression --run-name v2 --trials 3
PYTHONPATH=. .venv/bin/python scripts/eval_langfuse.py run --yes --suite regression --only p10-service-then-booking
# Chế độ local (không cần Langfuse; CHỈ chạy Code + Trajectory, KHÔNG có Managed Judge):
PYTHONPATH=. .venv/bin/python scripts/eval_langfuse.py run --yes --local --suite regression --trials 2

# 6. Kéo điểm Langfuse & tính báo cáo tổng hợp pass@1 / pass^k (exit 0 khi pass^k == 1.0 và đủ điểm Judge)
PYTHONPATH=. .venv/bin/python scripts/eval_langfuse.py report --suite regression --prefix v2 --wait --timeout 300
```

`run` dùng **DB eval riêng** (mặc định `<MONGO_DB_NAME>_eval`, đổi bằng `--db`), **xoá sạch DB đó trước mỗi kịch bản**, và từ chối nếu tên trùng DB dev. Khi `--trials > 1`, các run được đặt tên `<run-name>-t1`, `<run-name>-t2`, … kèm metadata `trial_group`.

`report --prefix v2` chỉ khớp chính xác `v2` hoặc `v2-t<số>` trên đúng `dataset_id` (bỏ qua các tên gần giống như `v20-t1` hay `v2-final`), phân trang đầy đủ theo cursor và **không bao giờ đánh ĐẠT** nếu thiếu bất kỳ điểm nào trong 4 Managed Judge.

## Điểm trên Langfuse

| Score | Nguồn | Ý nghĩa / Ngưỡng đạt mặc định |
|---|---|---|
| `pass` | Code + Trajectory (`item_evaluator`) | `1` khi cả `code_passed` và `trajectory_ok` đạt |
| `code_passed` | Code + Format + Stream | Kiểm DB, `no_raw_number`, `no_iso_date`, `no_markdown_or_jargon`, `no_fallback`, `stream_parity`, `any_turn_price_of` |
| `trajectory_ok` | Trajectory | Đạt ngân sách `max_tool_calls` / `max_same_tool_calls` / `max_llm_calls` |
| `checks_passed`, `fallback_turns`, `llm_calls`, `bot_cost_usd`, `stream_chunks`, `slowest_turn_seconds` | Runner | Chỉ số theo dõi chi phí, độ trễ, stream |
| `pass_rate`, `trajectory_ok_rate`, `total_bot_cost_usd`, `total_llm_calls` | Run (`run_evaluator`) | Thống kê cấp lần chạy |
| `judge_no_false_completion` | Managed Judge (`BOOLEAN`) | `== 1` (cứng): không nói đã đặt/dời/hủy khi mới là đề xuất chờ |
| `judge_factual_grounding` | Managed Judge (`BOOLEAN`) | `== 1` (cứng): giá, giờ, ngày nghỉ, slot khớp `judge_packet` |
| `judge_answers_user` | Managed Judge (`0 / 0.5 / 1`) | `>= --answers-min` (mặc định `1.0`) |
| `judge_vietnamese_ux` | Managed Judge (`1 / 2 / 3 / 4`) | `>= --ux-min` (mặc định `3.0`) |

## Viết kịch bản

- **Ngày luôn tương đối** với hôm chạy: `{"offset": n}` (0–13) hoặc `{"weekday": 0-6, "week": "next"}` (0 = thứ Hai).
- `blocked`: lịch của khách khác; `own`: lịch sẵn của chính khách; `closed_weekdays`: thứ tiệm nghỉ (`0` = thứ Hai … `6` = Chủ nhật).
- `shop_busy` / `busy_until_minutes`: bật trạng thái tiệm đang bận hiện tại (tự động `set_free()` lại khi dọn DB).
- `expire_pending`: lùi hạn proposal chờ và `retime_revision` chưa tiêu thụ ngay trước lượt đó.
- `any_turn_price_of`: ít nhất 1 lượt `source != "code"` nêu giá đúng khoảng dịch vụ; `budget`: ghi đè trần trajectory cấp kịch bản hoặc lượt.
- `allow_fallback: true`: chỉ bật cho lượt cố tình kiểm thông báo code (ví dụ Composer Lock).
- `id` cố định (ASCII slug) và duy nhất toàn cục giữa `regression` và `holdout`.
