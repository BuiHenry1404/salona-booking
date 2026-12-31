# Chỉ lưu checkpoint khi kết thúc lượt — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Lượt chat ghi checkpoint một lần lúc kết thúc thay vì sau từng bước, mà không làm hỏng khôi phục khi app sập.

**Architecture:** Truyền `durability="exit"` của LangGraph ở mọi chỗ chạy `SalonGraph`, qua một hằng số duy nhất. Checkpoint vẫn ở MongoDB. Trạng thái nghiệp vụ (đề xuất, lịch, sổ lượt `salon_turns`) đã ghi riêng nên không phụ thuộc thay đổi này.

**Tech Stack:** LangGraph, langgraph-checkpoint-mongodb 0.5.1, pytest.

**Spec:** Không có file riêng. Chủ dự án đồng ý tách plan này ngày 2026-12-29.

**Thứ tự:** trước [plan Redis](2026-12-28-redis-service-cache.md) (chủ dự án chọn ngày 2026-12-30). Hai plan không phụ thuộc nhau.

## Số đo ngày 2026-12-29

MongoDB thật, AI giả, mỗi loại lượt chạy một lần:

| Lượt | Tổng lệnh hiện tại | Với `exit` | Ghi checkpoint: trước → sau |
|---|---|---|---|
| "em ơi" | 79 | 50 | 30 → 1 |
| Hỏi giá | 106 | 61 | 46 → 1 |
| Đặt lịch | 180 | 103 | 79 → 2 |
| Bấm xác nhận | 53 | 46 | 8 → 1 |

Ép `exit` rồi chạy `tests/salon/turn`, `tests/salon/orchestrator`, `tests/salon/memory`, `tests/test_socketio_chat.py`: 291 test qua, bằng với chế độ hiện tại. Đo lại ngày 2026-12-30 trên code mới: 294 test, kết quả hai chế độ như nhau. Bản thử sáu ca giết tiến trình của Task 1 cũng qua ở cả hai chế độ. Số đo này có trước khi lịch sử chat chuyển sang lưu theo ngày, nên tổng số lệnh nay có thể lệch vài lệnh; phần ghi checkpoint không đổi.

So cùng một lượt với AI giả, `exit` và chế độ hiện tại gửi cho AI nội dung giống hệt nhau (7 lượt, 17 lời gọi). Chưa thử cuộc chat dài có nén lịch sử, nên Task 2 có test riêng.

Các test này giả lỗi bên trong tiến trình; **chưa test nào giết tiến trình thật**, nên Task 1 làm việc đó trước.

Dung lượng sau năm lượt giống nhau: 678 KB → 31 KB (ít hơn khoảng 22 lần). Khách không thấy nhanh hơn: chỉ bớt khoảng 0,1 giây trên lượt 10 giây. Lợi ích là bớt ghi và bớt dữ liệu lưu.

## Lỗi `exit` còn mở của LangGraph (kiểm ngày 2026-12-31, bản 1.2.16)

[#9397](https://github.com/langchain-ai/langgraph/issues/9397) mất phần ghi của node chạy song song khi một node lỗi; [#9676](https://github.com/langchain-ai/langgraph/issues/9676) duyệt nhiều tool song song; [#10358](https://github.com/langchain-ai/langgraph/issues/10358) huỷ lượt thì lưu state dở, xảy ra ở cả ba chế độ. App không rơi vào: graph ngoài chạy tuần tự, mỗi lúc chỉ một thẻ chờ duyệt, tin gõ lại thì chạy lại từ đầu. Nâng cấp LangGraph hoặc thêm node song song thì phải chạy lại `test_process_crash.py` và `test_checkpoint_writes.py`.

## Global Constraints

- `exit` lưu khi lượt xong, lỗi, hoặc dừng chờ khách xác nhận. Tiến trình bị giết giữa lượt thì mất phần đang dở của lượt đó.
- Không được đặt trùng lịch, mất đề xuất, hay làm khách kẹt ở cuộc chat không trả lời được.
- Không gọi Azure khi kiểm. Commit message tiếng Anh, làm trên nhánh `perf/checkpoint-on-exit` tách từ `henry/develop`. Test chạy song song thì mỗi phần một `TEST_DB_NAME=chatbot_test_db_<tên>`; worker dùng đúng tên đó.

## Review Focus

- App bị giết sau khi tạo đề xuất, trước khi trả lời: gửi lại đúng tin đó phải ra **một** đề xuất (Task 1).
- App bị giết sau khi ghi lịch, trước khi trả lời: bấm lại phải báo đã đặt, chỉ **một** lịch (Task 1).
- Một tin đặt hai lịch, app bị giết giữa chừng: không mất lịch thứ hai, không đặt trùng lịch đầu (Task 1).
- App bị giết lúc đang hỏi giá: khách gửi lại hoặc nhắn câu mới đều phải được trả lời (Task 1).
- Tin mới chen vào khi lượt cũ đang chạy: `_can_replace_at_gate` đọc checkpoint của lượt đang chạy, mà với `exit` thì nó còn là bản trước lượt (Task 2).
- Chat dài đã nén lịch sử: lượt sau phải gửi cho AI đúng bản đã nén, không gửi lại hay mất tin cũ (Task 2).
- Khách nhắn câu mới khi lượt trước đang chạy, rồi hỏi lịch của mình: bot phải biết lịch vừa đặt (Task 2).
- Gửi lại sau khi app sập: màn lịch sử chat chỉ có một bản của câu đó (Task 1).
- Lượt lỗi sau khi tool đã có kết quả: câu dự phòng phải còn dùng được kết quả đó, vì `recover_fallback` đọc cả state của graph con (Task 2).

---

### Task 1: Test giết tiến trình thật

**Files:**
- Modify: `app/agents/salon/orchestrator/graph.py`, `app/agents/salon/turn/stream.py`, `app/agents/salon/turn/run.py`, `app/agents/salon/turn/recovery.py`, `tests/salon/turn/test_run.py` (`_FakeAgent.astream_events` nhận thêm `**kwargs`)
- Create: `tests/salon/turn/crash_worker.py`, `tests/salon/turn/test_process_crash.py`

**Interfaces:**
- Produces: `CHECKPOINT_DURABILITY: Durability = "async"` trong `graph.py`, đúng bằng chế độ hiện tại. Năm chỗ chạy `SalonGraph` truyền `durability=graph_module.CHECKPOINT_DURABILITY`: `stream.py` một, `run.py` một, `recovery.py` ba. Đọc qua module, không `from … import` hằng số, vì bản chép không thấy giá trị test thay.
- Produces: `crash_worker.py <kịch bản> <user_id> <client_message_id>`: tiến trình con chạy `run_turn` với model giả, `MongoDBSaver` thật trên database test, tự `os._exit(9)` tại điểm chết. Nhận URI và tên database qua biến môi trường. Biến `SALON_TEST_DURABILITY` chọn `async` hoặc `exit` bằng cách thay hằng số trên. Không dùng `sync`: LangGraph 1.2.16 ném `AttributeError: _put_checkpoint_fut` với agent con có `checkpointer=False`. `async` ghi ở luồng nền, nên worker chờ 0,7 giây rồi mới `os._exit(9)` để phần ghi nền kịp xong.
- Worker là tiến trình riêng: fixture autouse của conftest không chạy, và `Settings` chỉ đọc `.env`, không đọc biến môi trường. Trước lần `get_salon_graph` đầu tiên worker phải: `set_checkpointer(MongoDBSaver(client, db_name=<database test>, serde=make_serde()))`, `set_store(InMemoryStore())`, và thay `build_chat_model` bằng model giả ở bốn chỗ (`orchestrator/agent.py`, `subagents/dispatch.py`, `orchestrator/middleware`, `memory/long_term.py`). Thiếu một bước là worker chạm database dev hoặc gọi Azure thật. Worker từ chối chạy nếu tên database không bắt đầu bằng `chatbot_test_db`.

- [ ] **Step 1: Thêm hằng số `"async"` và nối năm chỗ gọi**, chưa đổi hành vi. Chạy `pytest tests/salon/turn tests/salon/orchestrator -q`, phải qua.
- [ ] **Step 2: Viết test**, parametrize theo `async` và `exit`. Mỗi test chạy worker, kiểm mã thoát là 9, rồi gửi lại **cùng** `client_message_id` trong tiến trình test với `MongoDBSaver` mới, cùng chế độ với worker. Mỗi test còn kiểm `conversation_days` chỉ có một bản câu khách gửi lại.

| Test | Điểm chết | Sau khi gửi lại |
|---|---|---|
| `test_crash_during_inquiry` | trước lời gọi AI thứ hai của lượt hỏi giá | có một câu trả lời; tin kế tiếp cũng được trả lời |
| `test_crash_after_proposal_is_saved` | ngay sau khi `propose_book` trả kết quả | đúng một đề xuất `pending`, có thẻ xác nhận; bấm đồng ý thì đặt được |
| `test_crash_after_booking_commit` | ngay sau khi transaction duyệt đề xuất commit | câu trả lời báo đã đặt; `appointments` có đúng 1 lịch `booked` |
| `test_crash_after_two_bookings_in_one_message` | sau khi lưu đề xuất đầu và xếp lịch thứ hai vào hàng chờ | một đề xuất `pending`, đúng một lịch trong hàng chờ |
| `test_crash_after_approving_first_of_two` | ngay sau khi duyệt lịch đầu | bấm lại: 1 lịch `booked`, thẻ của lịch thứ hai hiện đúng một lần |
| `test_new_message_after_crash` | như dòng đầu | khách nhắn câu **mới** thay vì gửi lại: được trả lời, không lỗi `stale` |
| `test_open_thread_after_crash_shows_the_card` | như dòng hai | khách tải lại trang (`open_booking_thread`) trước khi gửi lại; bấm đồng ý ở thẻ, nếu có, hoặc gửi lại rồi bấm → đúng 1 lịch `booked`. Với `exit` phải có thẻ ngay khi mở |

- [ ] **Step 3: Chạy** `pytest tests/salon/turn/test_process_crash.py -q`.
  - Chế độ `async` hỏng: đó là lỗi có sẵn. Dừng, báo chủ dự án.
  - Chỉ `exit` hỏng: ghi lại ca hỏng, **không** làm Task 2, báo chủ dự án chọn sửa khôi phục hay giữ như cũ.
  - Cả hai qua: làm tiếp.
- [ ] **Step 4: Commit** `test(agent): cover process crashes in the middle of a turn`

---

### Task 2: Bật `exit`

**Files:**
- Modify: `app/agents/salon/orchestrator/graph.py`
- Test: `tests/salon/turn/test_checkpoint_writes.py`, `tests/salon/turn/test_process_crash.py`

**Interfaces:**
- Consumes: `CHECKPOINT_DURABILITY` từ Task 1, đổi giá trị thành `"exit"`.

- [ ] **Step 1: Viết test hỏng.** Bọc `aput` của `InMemorySaver` để đếm.
  - `test_inquiry_saves_one_checkpoint`: lượt hỏi giá (có agent con) gọi `aput` tối đa 2 lần (đo được 1; chừa một để thay đổi nhỏ của thư viện không làm đỏ test). Chế độ cũ gọi 24 lần.
  - `test_confirmation_card_survives_restart`: tạo đề xuất với `MongoDBSaver`, dựng saver mới (`restart_mongo_saver`), bấm đồng ý → đặt được 1 lịch.
  - `test_fallback_keeps_tool_facts`: `shop_info_task` xong thì lời gọi AI kế ném lỗi → lượt kết thúc bằng câu dự phòng, dòng `salon_turns` có `ended_by == "fallback"` và `facts` không rỗng. Câu dự phòng không nêu giờ mở cửa, nên không kiểm nội dung đó.
  - `test_timeout_keeps_tool_facts`: như trên, nhưng lời gọi AI kế treo quá `orch_orchestrate_timeout_seconds` → vẫn có câu trả lời và `facts` không rỗng.
  - `test_new_message_replaces_running_turn`: thẻ G đã hết hạn; tin T1 gửi kèm `interrupt_id=G` và đang chờ AI; tin T2 cũng kèm `interrupt_id=G` → T1 bị huỷ, T2 được trả lời. Ca thứ hai: T2 kèm `interrupt_id` sai → bị từ chối `stale`, T1 chạy tiếp. Phải có `interrupt_id` thì code mới đi qua `_can_replace_at_gate`.
  - `test_long_chat_sends_the_same_history_in_both_modes`: hạ `salon_summary_trigger_tokens` và `salon_summary_keep_messages` để nén xảy ra ở giữa kịch bản 14 lượt (nén chỉ chạy khi có ít nhất `keep + 20` tin), chạy một lần với `"async"`, một lần với `"exit"` trên hai khách khác nhau. Danh sách `(loại tin, nội dung)`, bỏ `SystemMessage` vì bối cảnh có giờ phút hiện tại, gửi cho Orchestrator ở mọi lời gọi phải giống nhau, và có ít nhất một lời gọi chứa bản tóm tắt.
  - `test_booking_is_known_after_a_replaced_turn`: đặt xong một lịch; gửi "alo" và để lượt đó treo; gửi "chị có lịch nào chưa" thay lượt treo → khối `<verified_db_state>` của lượt mới có dòng `CONFIRMED BOOKINGS` nêu lịch đó.
- [ ] **Step 2: Chạy, phải hỏng** ở test đầu. Các test sau xanh sẵn, để canh. Test canh nào đỏ ngay khi chưa đổi hằng số là lỗi có sẵn: dừng, báo chủ dự án.
- [ ] **Step 3: Đổi hằng số thành `"exit"`.** `test_process_crash.py`: bỏ parametrize và biến môi trường, chạy theo hằng số thật.
- [ ] **Step 4: Chạy toàn bộ test backend.** Phải qua hết.
- [ ] **Step 5: Tài liệu.** `CONTEXT.md` thêm một dòng ở phần checkpoint: chỉ lưu khi kết thúc lượt, app sập giữa lượt thì lượt đó chạy lại từ đầu. `RUNBOOK.md` mục Checkpointer cũng sửa: `checkpoints` không còn ghi sau mỗi bước.
- [ ] **Step 6: Commit** `perf(agent): save checkpoints only when a turn ends`

## Giới hạn chấp nhận

- App sập giữa lượt: gửi lại thì AI chạy lại từ đầu lượt. Hiện nay cũng vậy, nên `exit` không tốn thêm tiền AI.
- App sập ngay sau khi lưu đề xuất, rồi khách **tải lại trang**: khách thấy thẻ xác nhận và bấm được, nhưng câu vừa nhắn không có trong lịch sử chat; gửi lại đúng tin đó sẽ bị báo `stale`. Không đặt trùng, không mất đề xuất.
- Số lần **đọc** checkpoint không đổi (khoảng 12–15 lệnh mỗi lượt). Gộp lại cần sửa luồng khôi phục, chưa làm.
- Muốn quay lại: đổi hằng số thành `"async"`. Dữ liệu cũ và mới đọc được lẫn nhau.
