# Vòng hỏi – gọi agent: Orchestrator chọn agent, việc dở không bị mất, code ghép đề xuất

Ngày 23/11/2026. Chủ dự án chốt qua brainstorming 23/11 (mục Quyết định). Review Fable vòng 1
(builder check, 7 điểm + 2 câu chủ dự án) và vòng 2 (6 điểm cao về bộ ghép, không còn câu cho chủ dự án) đã đưa
vào. **Sửa vòng 3 (brainstorming lại 23/11):** chủ dự án thấy luật "việc dở luôn bị gọi lại, guard ép" không ổn khi
khách **hỏi chen chuyện khác** lúc agent đang hỏi dở → **bỏ ép gọi agent**; thay bằng **nhắc lại câu hỏi của việc
dở, tối đa 2 lần**, guard kiểm (mục 6, quyết định 2, 8, 9). **Sửa vòng 4:** `appointment_task` không nhận dịch vụ;
dịch vụ của lịch chỉ đến từ agent Dịch vụ (`service_task(for_booking)` (`"none"` / `"add"` / `"replace"`)), code gắn vào bản nháp (mục 3, quyết định
10). **Vòng 5:** `for_booking` ba giá trị; chỉ đổi dịch vụ khi có đề xuất chờ → đề xuất lại ở giờ cũ (quyết định
11, 12). Review Fable vòng 3 (spec 10 điểm, plan 9 điểm) đã đưa vào. **Thay cho** bản nháp
`2026-11-23-booking-state-design.md` và phần P10 / P11 của spec
`2026-11-21-booking-request-and-machine-price-design.md` (Đợt 1 dừng sau Task 2, giữ giá dạng nói và
`machine_price`).

## Vì sao

Việc khách đang làm dở chỉ nằm trong trí nhớ của Orchestrator, nên nó hay quên gọi lại agent: P10 (trả
lời câu hỏi dịch vụ xong thì quên đặt), P11 (đổi giờ khi có đề xuất chờ, báo "đã đổi" mà không có đề xuất
mới), "mai chị muốn sơn gel" chỉ được báo giá. Eval Langfuse 21/11: 14/20. Trước nay mỗi lỗi được vá bằng
một luật prompt hoặc một nhánh guard riêng (doc "Salona: Danh mục lỗi đã gặp").

## Cách hệ thống chạy (chủ dự án mô tả, 23/11)

1. Mỗi tin khách: Orchestrator đọc tin, context, suy nghĩ. **Context đã có câu trả lời thì tự trả lời; không có
   thì gọi agent phù hợp.** Tin khách trả lời câu hỏi của một việc dở → gọi agent đó làm tiếp.
2. **Việc dở không bị mất** khi khách hỏi chen: nó nằm yên (phiên chờ) tới khi xong, khách thôi, hoặc hết hạn
   30 phút **tính từ tin cuối của khách**. Không ai ép gọi lại agent.
3. Mỗi agent trả `ok`, `need_info`, `not_applicable` hoặc `failed`. Orchestrator **gom mọi thông tin còn
   thiếu thành một câu hỏi**.
4. Khách hỏi chen → bot trả lời câu chen **rồi nhắc lại câu hỏi của việc dở** trong cùng tin, **tối đa 2 lần**
   cho mỗi việc dở; sau đó thôi nhắc nhưng **vẫn giữ việc dở**. Guard kiểm có nhắc (luật cứng duy nhất về việc
   dở).
5. Khách trả lời → quay lại bước 1. Đủ thông tin thì **code ghép thành đề xuất** để khách xác nhận.

## Quyết định chủ dự án 23/11

1. Giữ 1 Orchestrator + 3 agent (Dịch vụ, Thông tin tiệm, Đặt lịch); Orchestrator chọn agent.
2. ~~Agent còn việc dở luôn được gọi lại; guard ép ở lần viết lại~~ — **bỏ (vòng 3)**. Orchestrator chọn agent
   theo context, kể cả agent có việc dở; **không ép tool**, quyết định 1 của CONTEXT giữ nguyên không ngoại lệ.
3. Trạng thái `not_applicable`; agent có việc dở **được** trả `not_applicable` khi tin không trả lời việc của nó
   (vòng 3) → việc dở và câu hỏi giữ nguyên.
4. **Thời lượng dịch vụ chỉ là ước lượng:** mọi lịch chiếm một khung cố định `settings.booking_slot_minutes`
   (hiện 60). Lịch 12:00 chiếm 12:00–13:00; khách sau đặt 13:00 được dù dịch vụ dài hơn. **Sửa quyết định
   12.**
5. **Agent Đặt lịch không phụ thuộc agent Dịch vụ:** nó chỉ đọc giờ và giữ giờ; **code tạo đề xuất** khi
   đã có giờ giữ và dịch vụ đã rõ (hoặc khách không nhắc dịch vụ nào). Giữ quyết định 14 (dịch vụ khách
   nhắc mà chưa rõ thì chưa đề xuất).
6. Hạn **phiên chờ** và hạn **đề xuất** cùng là **30 phút** (đề xuất từ 10 → 30). Quá hạn thì việc đó hết;
   bot không tự nhắc lại. **Vòng 3:** hạn phiên chờ tính **từ tin cuối của khách** (khách còn nói chuyện thì việc
   dở còn); hạn đề xuất giữ 30 phút từ lúc tạo.
7. Màn "Lịch của tôi" của khách và tin Telegram cho chủ tiệm hiện **"dự kiến khoảng X"** theo ước lượng
   dịch vụ; khung 60 phút chỉ dùng để chặn lịch. Dịch vụ dài vẫn đặt được vào giờ cuối ngày (chỉ kiểm khung
   60 phút với giờ đóng cửa).
8. **Nhắc lại (vòng 3):** khách hỏi chen khi có việc dở → bot trả lời rồi hỏi lại **đúng câu đang dở**, ghép
   cuối tin (không hỏi "có muốn tiếp tục không", vì tốn thêm một lượt). Tối đa **2 lần nhắc** mỗi việc dở.
9. **Hết lượt nhắc (vòng 3):** thôi nhắc nhưng **không đóng** việc dở; nó còn tới hết hạn (30 phút từ tin cuối của khách), khách quay
   lại trả lời thì đặt tiếp. (Thay luật "hỏi 2 lần khách lờ → đóng".)
10. **Đặt lịch không nhận dịch vụ (vòng 4):** bỏ tham số `service_ids` của `appointment_task`; dịch vụ của lịch chỉ
   đến từ agent Dịch vụ, Orchestrator khai `service_task(for_booking)` = `"replace"` / `"add"` khi đó là dịch vụ khách muốn làm (`"none"` khi
   chỉ hỏi); code gắn
   vào bản nháp đặt lịch (hoặc mở bản nháp nếu chưa có). Hai agent gọi song song ở vòng đầu là ghép được ngay, không
   cần gọi lại Đặt lịch.
11. **`for_booking` ba giá trị (vòng 5):** `"none"` / `"add"` / `"replace"` — Orchestrator nói thẳng khách thêm hay
    đổi dịch vụ; code làm đúng như vậy (không luật cố định "luôn thay" hay "luôn cộng").
12. **Chỉ đổi dịch vụ khi có đề xuất chờ (vòng 5):** "à cho chị đổi sang nhuộm" → đề xuất lại **ngay ở giờ cũ** với
    dịch vụ mới; giờ cũ không còn trống → báo và mời 3 giờ gần nhất (mục 4).

## Mục tiêu

1. Việc dở của mỗi agent là **dữ kiện code giữ** (phiên chờ trong Mongo); Orchestrator thấy, guard kiểm.
2. Khách hỏi chen không làm mất việc dở; câu trả lời nhắc lại câu hỏi của việc dở (tối đa 2 lần); không agent
   nào bị ép đọc câu chen như câu trả lời.
3. Mọi thông tin còn thiếu được hỏi **gộp trong một câu**.
4. **Đề xuất chỉ được tạo ở một chỗ, bằng code**, khi đủ giờ và dịch vụ.
5. Eval: `p10-service-then-booking`, `missing-time-asks`, `change-time-while-pending` đạt **cả 4 lần**;
   không kịch bản đang đạt nào bị trượt; các kịch bản mới (mục Kiểm chứng) đạt. **Chấm chặt** (chủ dự án, vòng
   3): khách trả lời mà Orchestrator không gọi agent ngay lượt đó (bot nhắc lại, khách phải nói lại) là **trượt**,
   dù cuối cùng vẫn đặt được. Trượt → làm phương án B (Approaches), không hạ chuẩn.

## Không làm (spec sau)

Thẻ đề xuất / xác nhận và nút chọn giờ; Redis gom tin + khoá; một chỗ cắt context, nén theo mục cố định,
chuyển khối bối cảnh ra sau lịch sử (bẫy 9); mở rộng đặt nhiều lịch một tin (giữ `next_requests`); gộp hai
lịch / dời lịch hỏi lại giờ (eval 21/11); câu chen **không có dữ liệu** (chỗ để xe, địa chỉ, thanh toán, mô tả dịch
vụ, dịch vụ tiệm không làm) — đợt "ghi chú tiệm", CONTEXT mục Để sau.

## Anti-goals

- Code đọc chữ khách để đoán ý (bẫy 21).
- Hỏi chuyện đặt lịch khi khách chỉ hỏi thông tin (không có việc dở); nhắc một việc dở quá 2 lần; hỏi tiếp khi
  khách đã nói thôi.
- Ép gọi agent có việc dở khi khách hỏi chuyện khác; agent lấy câu chen làm câu trả lời ("tiệm mở tới 8h tối
  không?" thành giữ 20:00).
- Đóng việc dở chỉ vì khách hỏi chen.
- Hai câu hỏi rời trong một tin.
- Đề xuất không có dịch vụ khi khách đã nhắc dịch vụ; biến đặt mới thành dời lịch cũ; đề xuất dời không nêu
  lịch cũ.
- Tạo đề xuất mới đè lên đề xuất đang chờ khách quyết.
- Ghi lịch không qua đề xuất + khách đồng ý (cổng ghi `apply_decision` giữ nguyên).

## Ràng buộc (CONTEXT.md)

0 regex trong `app/agents/salon`; không từ điển ý định; guard bằng code; prompt tiếng Anh không câu mẫu
tiếng Việt; cổng ghi duy nhất `apply_decision`; không `interrupt()`; checkpoint không phải nguồn sự thật;
không chạy Azure khi chưa hỏi; `veto` chỉ hạ nhãn (quyết định 17). Quyết định 1 **giữ nguyên** (vòng 3 bỏ ngoại
lệ ép tool). **Đổi:** 12 (khung cố định), 14 (luật code), 19 / bảng Chốt cứng "Phiên chờ" (30 phút), "Ghi lịch" (đề xuất
do code tạo, mục 4).

## Approaches đã xét

| Phương án | Kết quả |
|---|---|
| Orchestrator tự chọn agent, vá từng lỗi (hiện nay + Đợt 1) | Rút: mỗi lỗi một bản vá, vẫn quên |
| Gọi cả ba agent mọi lượt | Rút: tốn; chủ dự án muốn Orchestrator chọn |
| Trạng thái `booking` tính lại từ sổ lượt (bản nháp G) | Rút: thêm một khái niệm khó hiểu; việc dở đã có chỗ ở phiên chờ |
| Orchestrator chọn + việc dở luôn được làm tiếp (guard ép) + code ghép đề xuất (bản vòng 1–2) | Rút (vòng 3): khách hỏi chen thì bị hỏi dồn mỗi lượt, agent bị ép đọc câu chen như câu trả lời, hỏi chen 2 lần là mất việc dở |
| B: như A, cộng ép gọi Đặt lịch khi tin khách có giờ / ngày / thứ (code quét dữ kiện) mà lượt không gọi | Để sau: chỉ thêm khi eval cho thấy Orchestrator hay quên gọi agent lúc khách trả lời giờ. Không phủ được dịch vụ |
| **A: Orchestrator chọn theo context, việc dở nằm yên, guard đòi nhắc lại (tối đa 2 lần), code ghép đề xuất** | **Chọn (vòng 3)**. Rasa CALM (chồng việc, LLM phân biệt trả lời / hỏi chen), tutorial LangGraph (`CompleteOrEscalate`) đều để LLM phân biệt, code chỉ giữ việc dở; nghiên cứu "How Strongly Should Task State Influence an LLM Agent?" (arXiv 2609.25686): ép bằng code có lợi khi sai phạm nhìn trạng thái là biết, có hại khi phải phán đoán câu chữ tự do. Quên gọi agent chỉ tốn một câu nhắc, không ghi sai lịch |
| Agent Đặt lịch tự tạo đề xuất, chạy sau agent Dịch vụ | Rút: hai agent cùng vòng không thấy kết quả của nhau (bẫy 12) → đề xuất thiếu dịch vụ hoặc hỏi lại dịch vụ vừa trả lời |
| Đề xuất ra ngay, gắn dịch vụ sau | Rút: phải sửa đề xuất / lịch sau khi tạo, bỏ quyết định 14 |

## Thiết kế

Đường file viết tắt từ `app/agents/salon/`.

### 1. Việc dở = phiên chờ

- Một agent **có việc dở** khi phiên chờ của nó (`waiting_sessions`) đang `waiting`, còn hạn, và **không**
  thuộc hai ca loại trừ: phiên chỉ chờ `confirm` (yêu cầu kế của "hai lịch một tin",
  `subagents/dispatch.py:302-306`); phiên `appointment` khi còn đề xuất chờ khách quyết (`snapshot.pending`
  sau quyết định của lượt — `kept` / `clarify`).
- Hạn phiên **30 phút** (`salon_session_ttl_minutes`, `app/core/config.py:82`), **tính từ tin cuối của khách**
  (vòng 3, chủ dự án): đầu mỗi lượt chữ của khách (`TurnStart`, trước khi đọc snapshot), code gia hạn mọi phiên
  `waiting` **còn hạn** của khách đó tới `now + 30 phút` (phiên đã quá hạn thì không hồi sinh — kiểm lúc đọc, bẫy
  4). Vẫn tính lại khi agent hỏi câu mới như hiện nay. Lượt bấm nút cũng là tin của khách. Hạn đề xuất **30 phút**
  từ lúc tạo (`app/services/proposal.py:42`), không gia hạn.
- Phiên thêm trường: `opened_by: Literal["agent", "code"]`, `created_turn_id` (lượt tạo, không đổi khi cập
  nhật), `asks: int`, và các khoá code giữ trong `memory` (mục 2–4). **Ghi lại phiên không được làm mất
  chúng:** `_session()` (`subagents/dispatch.py:274-290`) chép `asks` và mọi khoá code giữ từ phiên cũ;
  `extract_appointment` (`subagents/appointment/agent.py:206-212`) không dựng lại memory từ đầu.
- **Chỉ đóng phiên tạo mới bởi agent trong lượt** khi lượt kết thúc bằng câu mẫu / lỗi / bị thay
  (`close_opened_in_turn`, `app/repositories/waiting_session.py:45-59`; chỗ gọi `turn/run.py:365, 522,
  587`, `orchestrator/middleware/reply_guard.py:165-167`): lọc theo `created_turn_id == turn` **và**
  `opened_by == "agent"`, **và** bỏ qua phiên có `memory.held` (phiên đang giữ giờ / chờ dịch vụ; nếu không, P10 quay
  lại khi lượt 1 rơi câu mẫu). Phiên do code mở và phiên cũ vừa được làm tiếp không bị đóng. `keep` thành danh
  sách (`$nin`), vì câu hỏi gộp giữ nhiều phiên.
- **Gọi agent có việc dở với `continue_session=false` = gọi rời** (vòng 3, thay luật `session_open` của vòng 1–2):
  agent không đọc phiên, kết quả **không** ghi phiên (không mở / đóng / đổi phiên đang dở), `ServiceFact.identified`
  của lần gọi rời không gắn vào việc đặt (mục 3 luật 2). Dùng cho câu chen hỏi cùng agent ("gội đầu bao nhiêu?"
  khi đang chờ "nữ hay nam"). Làm tiếp việc dở = `continue_session=true`; bỏ = `close_task`. Sửa dòng prompt
  tương ứng (`orchestrator/prompt.py:123-127`).
- **`asks`** = số lần câu hỏi của việc dở đã tới khách (câu hỏi đầu tính 1, mỗi lần nhắc +1). Còn nhắc khi
  `asks < 3` (hỏi đầu + 2 lần nhắc); `asks >= 3` → **thôi nhắc**, phiên vẫn `waiting` tới hết hạn. **Về 0** (rồi
  +1 khi câu được gửi) chỉ khi agent làm tiếp phiên và **câu hỏi đổi**: `question.fields` / `question.options` /
  giá trị agent trích (giờ khách xin, `held`) khác trước. So sánh cả memory thì sai, vì `_session()`
  (`subagents/dispatch.py:274-290`) ghi lại memory mỗi lần ghi.
- **Tên trạng thái:** status phiên chỉ có `waiting` (cộng các status đóng hiện có). "Chờ ghép" (mục 2,
  `waiting_assembly`) và "chờ dịch vụ" (mục 3, `waiting_service`) là **cùng một tình trạng** của phiên
  `appointment`: status `waiting`, `memory.held` có, dịch vụ chưa sẵn sàng; spec gọi chung là `waiting_service`.
- **Đóng dây chuyền hai chiều:** đóng phiên `service` → đóng phiên `appointment` đang `waiting_service` (mục 3);
  đóng phiên `appointment` (`close_task`, hết hạn, bộ ghép xong) → đóng phiên `service` có `for_booking`. Dây chuyền chỉ
  chạy khi thật sự đóng được một phiên.

### 2. Agent Đặt lịch chỉ giữ giờ

- Tool `propose_appointment` của agent được **thay** bằng `hold_slot(start_at: str,
  replaces_appointment_id: Optional[str] = None)`: kiểm như `_propose` hiện kiểm
  (`subagents/appointment/tools.py:207-244`: quá khứ, ngày nghỉ, giờ mở cửa với khung cố định, kín, lịch của
  chính khách), rồi **chỉ trả JSON** `{"held": {iso, spoken}, "kind", "target"}` hoặc mã lỗi giờ sẵn có.
  **Không tạo đề xuất, không ghi Mongo.** Còn đề xuất chờ chưa được quyết `superseded` → trả lỗi
  `pending_proposal` (model phải `decide_pending` trước; không để đề xuất cũ và giờ giữ mới cùng sống).
- `held` vào phiên theo đúng mẫu hiện có: `extract_appointment` trích `held` / `kind` / `target` từ
  ToolMessage `hold_slot`; `_write_session` (`subagents/dispatch.py:291-310`): `ok` + có `held` → **mở phiên**
  ở tình trạng `waiting_service` (mục 1 "Tên trạng thái"; không đóng như `ok` thường), memory có `held`, `held_turn_id`, `kind`,
  `target_appointment_id`; `reconcile_appointment` (`subagents/appointment/agent.py:227-242`) coi "có `held`"
  như "có đề xuất" hiện nay. Chỉ bộ ghép đóng phiên này.
- `propose_cancel` giữ nguyên trong agent (huỷ không cần dịch vụ).
- Agent không thấy dịch vụ của lịch đang đặt: bỏ `service_ids` khỏi chữ model đọc — `render_session`
  (`subagents/dispatch.py:182-183`), mô tả tool (`subagents/appointment/tools.py:362-363`), prompt agent
  (`subagents/appointment/prompt.py:37-42`); bỏ `_service_refusal` / `service_state` / `require_service`
  (`subagents/appointment/tools.py:129-138`, `subagents/dispatch.py:330-337`); bỏ tham số `note` (chữ dịch vụ do
  agent gõ, `subagents/appointment/tools.py:330-331`) — bộ ghép dựng `note` từ tên dịch vụ. Lịch sắp tới vẫn
  hiện tên dịch vụ (để "huỷ lịch nhuộm" chọn được lịch).
- Agent vẫn trả `need_info` khi thiếu ngày / giờ / buổi, hoặc giờ xin kín (mời giờ trống), như hiện nay.

### 3. Code ghép đề xuất (một chỗ duy nhất)

**Đặt lịch không nhận dịch vụ** (vòng 4, chủ dự án 23/11): `appointment_task` **bỏ** tham số `service_ids`; dịch
vụ của lịch **chỉ đến từ agent Dịch vụ**, code ghép. Mỗi agent chỉ biết thứ nó cần (quyết định 23).

**Tham số khai của Orchestrator** (cùng mẫu `asks_price`, `orchestrator/tools.py:118`; code không đoán ý từ chữ
khách, bẫy 21):
- `appointment_task(..., service_wanted: bool)` bắt buộc: `true` khi khách muốn làm một dịch vụ trong lịch này (đã
  chọn hay chưa rõ loại). Code lưu vào memory phiên `appointment`. Nhánh "khách không nhắc dịch vụ nào" chỉ đến từ
  tham số này.
- `service_task(..., for_booking: Literal["none", "add", "replace"])` bắt buộc (vòng 5, chủ dự án 23/11) — Orchestrator
  nói thẳng điều nó hiểu: `"none"` khách chỉ hỏi giá / thông tin; `"add"` khách muốn **làm thêm** dịch vụ này vào lịch
  ("dời sang thứ 5, làm thêm gội đầu" → cắt tóc + gội đầu); `"replace"` dịch vụ này **là** dịch vụ của lịch (lịch mới,
  "đổi sang nhuộm", dùng lại dịch vụ đã chọn ở lượt trước). Lịch chưa có dịch vụ thì `add` và `replace` như nhau.
  Lần gọi khác `"none"` cần hỏi thêm (`need_info`) → phiên `service` có `memory.for_booking` = chế độ đó.

**Dịch vụ cho việc đặt** = `BookingServiceFact(service_ids)`, code phát khi một lần gọi agent Dịch vụ **không rời**
(mục 1) chốt ≥ 1 dịch vụ (`ServiceFact.identified` của chính lần gọi đó) **và** (a) lần gọi có `for_booking` khác
`"none"` (fact mang chế độ của lần gọi), hoặc (b) lần gọi `"none"` làm tiếp phiên `service` có `memory.for_booking` và
các id chốt nằm trong `memory.candidates` của phiên (candidates rỗng → mọi id; fact mang chế độ lưu trong phiên). Gọi
rời, hoặc `"none"` không làm tiếp phiên đặt lịch, **không bao giờ** phát (khách hỏi xen giá).

**Gắn dịch vụ vào bản nháp đặt lịch** (bộ ghép, dưới): `BookingServiceFact` mới trong lượt →
- có phiên `appointment` (mọi stage) → ghi `memory.service_ids`: nền = `[]` nếu trong lần chạy có fact `replace`, ngược
  lại = dịch vụ đang có (`memory.service_ids`; phiên dời chưa có thì lấy dịch vụ của lịch đích trong "Lịch sắp tới");
  rồi cộng **hợp** id của mọi fact mới trong lần chạy, giữ thứ tự (hai lần gọi Dịch vụ cùng vòng đều được gắn);
- chưa có phiên `appointment` (khách nói dịch vụ trước, chưa nói ngày giờ) → code **mở** phiên `appointment`
  (`opened_by="code"`, `fields=["day", "time"]`, `question.text` tiếng Anh cố định, memory `service_wanted=true`,
  `service_ids`) — bản nháp chờ ngày giờ; khách nói giờ thì Orchestrator gọi `appointment_task(continue_session=true)`.

**Dịch vụ sẵn sàng:** còn phiên `service` `for_booking` đang chờ, hoặc lần gọi `for_booking` khác `"none"` cuối của lượt trả
`need_info` → **chưa sẵn sàng** trước mọi nhánh (khách đang chọn dịch vụ mới: không ghép với dịch vụ cũ, kể cả khi
dời / `service_wanted=false` / phiên code mang dịch vụ đề xuất cũ). Còn lại theo thứ tự: 1. `memory.service_ids` khác rỗng → chúng (gồm cả id code chép từ đề xuất cũ,
mục 4); 2. `service_wanted = false` → sẵn sàng, đề xuất không gắn dịch vụ; 3. `kind == "move"` → luôn sẵn sàng
(dời không bị chặn vì dịch vụ, `tool_rules.py:27-29`), giữ dịch vụ của lịch cũ trừ khi có `BookingServiceFact`.
Còn lại (`service_wanted = true`, chưa có id) → **chưa sẵn sàng**: phiên `appointment` ở `waiting_service`
(quyết định 14).

Bỏ (vòng 4): luật "id Orchestrator truyền khác id đang lưu chỉ thắng khi agent Dịch vụ vừa chốt"
(`_session_service_ids`, `subagents/dispatch.py:313-327`), luật nhận id trong `known_services`, và cách đánh dấu
`for_booking` "khi phiên `service` được ghi lúc `appointment` đang `waiting_service`" — thay bằng tham số
`for_booking`. Rủi ro live run 4 (model coi dịch vụ chỉ hỏi giá là dịch vụ muốn đặt) chuyển sang tham số
`for_booking`; đề xuất vẫn qua bước khách đồng ý.

**Bộ ghép** = một middleware riêng ở `abefore_model` (node riêng của `create_agent`: ghi Mongo được, trả
`turn_facts` / `proposals_created` qua reducer, commit trước khi `ContextMiddleware` dựng plan), đặt **trước**
`ModelCallLimitMiddleware` (`orchestrator/middleware/__init__.py:55-78`) để chạm trần vẫn ghép và `_fallback`
(`turn/run.py:352`) đọc được `ProposalFact`. Sau mỗi vòng tool luôn có một lần đi qua `before_model`
(`langchain/agents/factory.py:1726, 1748`), nên câu trả lời cuối luôn đã qua bộ ghép.

Bộ ghép **chỉ chạy khi trong lượt này** có `held` mới (`held_turn_id == turn_id`) hoặc `BookingServiceFact` mới.
`held` cũ từ lượt trước **không** tự ghép đầu lượt — nó là việc dở thường (mục 6). Khi chạy: trước hết **gắn dịch
vụ** (trên); rồi:
- đủ `held` + dịch vụ sẵn sàng + không có đề xuất chờ → **kiểm lại giờ** đủ như `hold_slot`; được → tạo đề xuất
  qua `ProposalService.create` (đặt mới / dời theo `kind` / `target`), gắn `service_ids`, `note` từ tên dịch vụ;
  ghi `ProposalFact`; **xoá `held` / `kind` / `target`**; đóng phiên `appointment` (hoặc chuyển `confirm` nếu có
  `next_requests`); `holder.mark_stale()`;
- giờ không còn được → `TimeFact(taken)` (hoặc lỗi giờ tương ứng), xoá `held`, phiên chờ `time` với
  `question.options` = 3 giờ trống gần nhất (`_nearest_free_moments`, `orchestrator/decide.py:191`);
- chưa sẵn sàng → giữ nguyên `waiting_service`.
- **Thay trong lượt:** đề xuất do bộ ghép tạo **trong chính lượt này** (khách chưa thấy) được thay đúng một lần nếu
  cùng lượt có `held` mới khác giờ ("cắt tóc nữ, mà 3 giờ nha"); `one_proposal_per_turn` tính theo đề xuất khách đã
  thấy.

**Phiên `waiting_service` không bị bỏ rơi:**
- Mỗi lần ghi phiên `service` có `for_booking` → gia hạn phiên `appointment` đang `waiting_service` (hai hạn đi
  cùng nhau).
- Phiên `service` đóng vì `close_task` (`customer_declined` / `customer_paused`) → đóng luôn phiên `appointment` `waiting_service`.
- `waiting_service` mà không có phiên `service` đang chờ → planner tự hỏi trường `service` (không để trạng thái
  không ai hỏi); câu này theo luật câu nhắc: tính `asks` của phiên `appointment`, dừng ở 3).

**Write fence** (`tests/test_write_fence.py`): giữ dòng cho `subagents/appointment/tools.py` (còn
`propose_cancel`), thêm dòng cho module bộ ghép, thêm test AST rằng `tools.py` chỉ gọi `create` với kind
`"cancel"`. Bảng Chốt cứng hàng "Ghi lịch": "agent giữ giờ / đề xuất huỷ; code tạo đề xuất đặt / dời; chỉ
`approve` ghi".

### 4. Ba nguồn code mở việc dở cho agent Đặt lịch

- **Đổi giờ đề xuất chờ (P11):** `apply_decision` trả `superseded` (kể cả `approve` bị `veto` hạ thành
  `change`) → code mở phiên `appointment` (`opened_by="code"`, `task` và `question.text` tiếng Anh cố định,
  `fields=["time"]`) với memory: `previous_at`, `service_ids` của đề xuất cũ, `kind` / `target_appointment_id`
  nếu là đề xuất dời (`PendingOutcome` thêm `target_appointment_id`, chép `pending.target_id`,
  `orchestrator/decide.py:175-188`). Khách nói "3 giờ" → Orchestrator thấy việc dở trong context, gọi agent →
  `hold_slot` → bộ ghép đề xuất (quên gọi thì câu trả lời phải nhắc lại câu hỏi giờ, mục 6).
  Phiên này mở **trong cùng transaction** của `apply_decision` (`orchestrator/decide.py:265-289`), để lượt bị huỷ
  giữa chừng không làm mất việc dở.
- **Chỉ đổi dịch vụ khi có đề xuất chờ (vòng 5):** `service_task` với `for_booking` khác `"none"` khi còn đề xuất chờ
  chưa quyết → luật tool từ chối (`must_decide_pending`, như `appointment_task`) → Orchestrator `decide_pending(change)`
  → phiên code ở trên (giờ cũ `previous_at`). Bộ ghép: phiên do code mở từ `superseded`, **không** có `held`, lần
  chạy này vừa gắn `BookingServiceFact`, dịch vụ sẵn sàng → `check_hold(previous_at)`; được → đề xuất (giữ `kind` /
  `target` nếu là dời); không → `TimeFact(taken)` + phiên hỏi giờ với 3 giờ gần nhất. Cùng lượt agent Đặt lịch giữ giờ
  mới (khách đổi cả giờ lẫn dịch vụ) → giờ mới thắng.
- **Ghi lịch thất bại** (`approve` → `failed` vì giờ vừa bị người khác lấy, `not_approvable`): mở phiên
  tương tự với `previous_at`, **một lần** (memory `retry=true`; đề xuất tạo từ phiên này thất bại nữa thì
  không mở lại).
- Đề xuất **hết hạn** (30 phút): **không** mở lại (Quyết định 6).
- `render_session` in `previous_at`, `asked`, `held`, lịch đích cho agent Đặt lịch → ngày giờ tới agent bằng
  dữ kiện (LLM-22); `hold_slot` tự điền `replaces_appointment_id` **chỉ khi** phiên do code mở từ
  `superseded` của đề xuất dời; id khác → `wrong_target`.

### 5. Trạng thái và đối chiếu

- `SubagentResult.status` (`subagents/dispatch.py:84`) và `AgentStatusFact.status` (`shared/schemas.py:76`)
  thêm `"not_applicable"`: không mở / đóng phiên, không fact. Agent có việc dở **được** trả `not_applicable`
  (vòng 3) → code giữ phiên, báo `need_info` với câu hỏi cũ, **không** ghi đè memory, không đổi `asks`.
- Đối chiếu thêm (hiện chỉ Đặt lịch có `reconcile`): agent Dịch vụ `ok` hạ thành `need_info(service)` khi
  không dịch vụ nào được chốt và không tool tra / liệt kê nào trả kết quả (`search_services` rỗng →
  `need_info`; bảng giá, nhiều dịch vụ → giữ `ok`); agent Thông tin tiệm `ok` hạ thành `failed` chỉ khi
  **mọi** ToolMessage đều lỗi (trả lời từ khối bối cảnh không gọi tool → giữ `ok`).

### 6. Guard

- **Nhắc lại việc dở (vòng 3, thay `agent_pending` + ép tool của vòng 1–2):** cuối lượt (snapshot hiện tại),
  mọi việc dở (mục 1) còn `asks < 3`, không bị `close_task` trong lượt, đều góp câu hỏi của nó vào `PlanAsk`
  (dưới) — **dù agent của nó có chạy trong lượt hay không, dù agent khác có chạy hay không**. Không cần đọc chữ
  khách: chỉ cần biết "còn việc dở". Phiên `appointment` ở `waiting_service` (có `held`, chưa ghép) là việc dở
  nhưng **tự nó không góp câu hỏi**: câu hỏi dịch vụ đến từ phiên `service` `for_booking`, hoặc planner tự hỏi trường
  `service` khi không còn phiên `service` (mục 3). Không góp khi có đề xuất chờ (luật `decide_pending` / `clarify`
  quyết, như `_earlier_session` hiện nay). Giữ cổng hiện có `asks_already` (`guard/planner.py:361-364`): plan đã có
  `offer` / `done` / `failed` mời giờ gần nhất thì không thêm câu nhắc (không hai câu hỏi một tin), và lượt đó
  **không** tính vào `asks`. **Mở rộng** `_earlier_session` (`guard/planner.py:194-213, 358-375`) thành hàm này:
  bỏ điều kiện "có agent khác đã chạy" và "agent của phiên không chạy", bỏ giới hạn `_REASK_AGENTS`, thêm điều
  kiện `asks < 3`. **Không** ép tool, không `tool_choice`, không cờ `pending_retry_used`; lần viết lại giữ như
  hiện nay (không tool).
- **Chỉ ở plan lúc guard kiểm** (vòng 3, sửa theo review): `ContextMiddleware` dựng `ReplyPlan` cho **mọi** lần
  gọi model (`orchestrator/middleware/context.py:142-149`). Nếu câu nhắc nằm trong plan ngay lần gọi đầu, model
  thấy `ask: time` trước khi quyết gì và dễ hỏi lại thay vì gọi agent khi khách vừa trả lời "3h chiều nha" (đúng lỗi
  P10). Vì vậy: plan đưa vào **context** cho model ở các lần gọi **trước khi guard từ chối** (`guard_rewrites == 0`)
  **không** có câu nhắc (giữ điều kiện "có agent đã chạy" như
  `_earlier_session` hiện nay cho phần này); **validator**, câu mẫu và **lần viết lại** (`guard_rewrites >= 1`, không tool nên không còn rủi ro P10) dùng plan
  có câu nhắc. Model biết việc dở và "còn nhắc"
  qua dòng phiên chờ (mục 9), không qua `ask`.
- **Hỏi gộp:** planner dựng **một** `PlanAsk` từ câu hỏi của **mọi** phiên mở / cập nhật trong lượt **và** mọi việc
  dở còn nhắc (trên) (hiện chỉ một phiên, `guard/planner.py:182-188`); `PlanAsk.agents: list[str]`;
  `asked_sessions` thành danh sách (R12). Thứ tự trường: dịch vụ → ngày → giờ → lựa chọn khác. Phiên `appointment` ở `waiting_service` không
  góp câu hỏi và **không dựng `offer`** (không mời giờ khi chỉ còn thiếu dịch vụ, `guard/planner.py:340-343`).
  `_ask_sentence` (`guard/templates.py:232-236`) ghép đủ các trường, không bỏ rơi `service`. Validator giữ
  `missing_question` (dấu `?`, `guard/validator.py:347-349`); "hai câu hỏi rời" và "dấu hỏi có đúng là câu nhắc
  không" không kiểm được bằng code (Rủi ro).
- **Thiếu câu nhắc:** câu không có câu hỏi (validator `missing_question`, dấu `?`) → viết lại một lần như hiện
  nay. Vẫn sai: nếu `plan.ask is not None` **và** `missing_question` là mã **duy nhất** (phần còn lại của câu đã
  qua mọi luật) → code **nối câu hỏi mẫu** (`_ask_sentence`) vào sau câu model, để câu trả lời cho câu chen không
  bị mất (*quyết định của tác giả*); khác đi (có mã khác, hoặc `missing_question` từ `proposal` / `offer` không có
  `ask`) → câu mẫu cả câu như hiện nay. Nhánh nối được đối xử **như câu đã qua guard**: không đóng phiên mở trong
  lượt (`reply_guard.py:165-167` chỉ chạy cho câu mẫu cả câu), đặt `announced_turn_ids` như thường, và các phiên
  trong `ask` vào `asked_sessions` (tính `asks`).
- **Câu mẫu** (sai lần hai, quá giờ, chạm trần — một hàm chung cho `reply_guard.py` và mọi `compose(plan)` ở
  `turn/run.py`): gồm câu hỏi gộp của mọi việc dở còn nhắc; không nói "đã đặt" / "đã đổi".
- **Đếm `asks`:** guard ghi vào state danh sách phiên mà câu được gửi đã hỏi (`asked_sessions`); sau `complete`,
  cạnh `_mark_announced` (`turn/run.py:658`), code tăng `asks` của các phiên đó. `asks >= 3` → không góp vào
  `PlanAsk` nữa; phiên **không** bị đóng vì lờ (bỏ `reason="ignored"`), chỉ hết hạn / `close_task` / xong.
- `_valid_clocks` / `_turn_service_ids` (`guard/results.py:152-174, 217-256`) thêm giờ và dịch vụ trong
  memory các phiên đang mở.
- **Act `held`:** phiên `appointment` có `held` chờ dịch vụ → planner thêm act `held` (giờ đang giữ, "chờ dịch
  vụ"), để model có câu đúng ("em giữ 2 giờ chiều thứ Tư, cô chọn nữ hay nam ạ?") thay vì tự nói "đã đặt".

### 7. Tool `close_task`

`close_task(agents: list[Literal["appointment", "service", "shop_info"]], reason: Literal["customer_declined",
"customer_paused"])`: khách nói thôi / để sau → code đóng phiên các agent đó. Trong `CONTROL_TOOLS`, mô tả
tiếng Anh; luật `ToolRulesMiddleware`: `no_session` khi không agent nào trong danh sách có việc dở; từ chối
`close_task` và `*_task(continue_session=true)` của cùng agent trong một vòng; gọi `holder.mark_stale()`. Có đề xuất chờ mà khách từ chối → vẫn `decide_pending(reject)`.

### 8. Khung lịch cố định và hiển thị

- `ServiceCatalogService.duration_for` (`app/services/service_catalog.py:67`) trả **luôn**
  `settings.booking_slot_minutes` (hoặc gỡ hàm, dùng thẳng setting); kể cả **dời lịch** (bỏ nhánh giữ thời
  lượng lịch cũ: `app/services/proposal.py:117-119`, `app/services/appointment.py:232-234`,
  `subagents/appointment/tools.py:140-144`) và `fits_before_closing` (`app/services/appointment.py:174-178`)
  — kiểm khung cố định với giờ đóng cửa (`fits_before_closing`, `app/services/shop.py:176`, gọi từ
  `_validate_time` `app/services/appointment.py:174-178`). Lịch đã có giữ `duration_minutes` / `slot_keys`.
- Hiển thị "dự kiến khoảng X" theo `Service.duration_minutes` (tổng nếu nhiều dịch vụ; không có dịch vụ thì
  không hiện): `frontend/src/components/AppointmentCard.tsx:60` (màn Lịch của tôi) và `app/telegram/notify.py:44`
  thay cho "xong lúc …".

### 9. Context và lịch sử

- Dòng phiên chờ trong context Orchestrator (`shared/context.py:374-384`) in từng việc dở: agent, đang chờ gì
  (hoặc "chờ dịch vụ"), câu hỏi đang chờ, đã hỏi mấy lần và **còn nhắc hay đã thôi nhắc** (`asks >= 3`), giữ những
  gì (giờ khách xin, giờ đang giữ, giờ đề xuất cũ).
- **Giữ tool call và kết quả agent của các lượt trước** trong `history_for_model`
  (`orchestrator/middleware/context.py:70`) là **task cuối, sau cờ bật / tắt, đo riêng** (rủi ro: model nhắc giờ
  / giá cũ ngoài `valid_clocks`). Dữ kiện việc dở đã có trong dòng phiên chờ, nên phần còn lại không phụ thuộc
  task này.

### 10. Prompt (lớp phụ)

Orchestrator: đọc các việc dở; trả lời từ context khi đủ, không thì gọi agent tin mới cần; tin khách trả lời /
đụng tới một việc dở → gọi lại agent đó (`continue_session=true`); khách hỏi chen → trả lời rồi hỏi lại câu của
việc dở còn nhắc, trong cùng tin, không gọi agent của việc dở; khách nói giờ muốn đặt → gọi `appointment_task` kể cả khi dịch vụ chưa rõ, khai `service_wanted`;
dịch vụ khách muốn **làm** → `service_task(for_booking="replace")` (lịch mới, đổi dịch vụ, dùng lại dịch vụ đã chọn)
hoặc `"add"` (làm thêm vào lịch); chỉ hỏi giá / thông tin → `"none"`; chỉ đổi dịch vụ khi có đề xuất chờ →
`decide_pending(change)` trước; hai việc trong một tin → gọi hai agent cùng vòng; còn đề xuất chờ mà
khách đổi giờ → `decide_pending(change)` trước; gom mọi câu hỏi thành một câu;
khách thôi → `close_task`; thời gian làm là ước lượng; không nói đã đổi / đã đặt khi chưa có đề xuất / lịch.
Bỏ `orchestrator/prompt.py:105-106` ("do not ask for a booking until the service is clear") và luật P10 cũ
(`:107-111`); sửa `:32` nếu task lịch sử bật. Agent Đặt lịch: `hold_slot` thay `propose_appointment`, không
luật dịch vụ. Agent con: mô tả `not_applicable` (kể cả khi đang có việc dở mà tin không trả lời việc đó). Không
ví dụ tiếng Việt; không bảo model "lặp lại câu hỏi" (bẫy 17) — câu hỏi lấy từ dòng phiên chờ.

## Ví dụ (thứ Hai 23/11)

| Lượt | Khách | Xảy ra | Việc dở sau lượt | Bot |
|---|---|---|---|---|
| 1 | "Cô muốn cắt tóc thứ 4 tuần sau lúc 2h chiều, giá bao nhiêu?" | Cùng vòng: agent Dịch vụ (`for_booking="replace"`): `need_info` (nữ / nam), phiên `for_booking`. Agent Đặt lịch (`service_wanted=true`): 14:00 thứ Tư trống → `hold_slot`. Bộ ghép: dịch vụ chưa sẵn sàng → chờ | Dịch vụ: chờ nữ / nam · Đặt lịch: giữ 14:00, chờ dịch vụ | Báo giá hai loại, "em giữ 2 giờ chiều thứ Tư", hỏi nữ hay nam (một câu, không mời giờ khác) |
| 2 | "cắt tóc nữ" | Orchestrator gọi agent Dịch vụ làm tiếp (việc dở; quên thì câu trả lời phải nhắc lại "nữ hay nam", khách nói lại): `identified` → `BookingServiceFact`. Bộ ghép: gắn Cắt tóc nữ vào bản nháp, giữ 14:00 → **đề xuất** (không gọi lại Đặt lịch) | Không (đề xuất chờ) | "Em đề xuất cắt tóc nữ 2 giờ chiều thứ Tư 2/12, dự kiến khoảng 45 phút; cô đồng ý không ạ?" |
| 3 | "à đổi sang 3 giờ đi" | `decide_pending(change)` → code mở việc dở Đặt lịch (giờ cũ 14:00, Cắt tóc nữ) → Orchestrator gọi agent Đặt lịch: `hold_slot` 15:00 → bộ ghép: đề xuất | Không | Đề xuất 3 giờ chiều thứ Tư, cùng dịch vụ |
| 4 | Bấm Đồng ý | `apply_decision` ghi lịch 15:00–16:00 | Không | Đã đặt |

**Khách hỏi chen (vòng 3):**

| Lượt | Khách | Xảy ra | Việc dở sau lượt | Bot |
|---|---|---|---|---|
| 1 | "Mai chị muốn sơn gel" | Gọi song song: agent Dịch vụ (`for_booking="replace"`) `ok`, chốt Sơn gel → `BookingServiceFact`; agent Đặt lịch (`service_wanted=true`) `need_info` (giờ). Bộ ghép gắn Sơn gel vào bản nháp `appointment` | Đặt lịch: chờ giờ, `asks = 1` | "Dạ sơn gel khoảng 150 đến 200 nghìn ạ. Chị muốn làm lúc mấy giờ mai ạ?" |
| 2 | "Chủ nhật tiệm có nghỉ không em?" | Orchestrator trả lời từ context (ngày nghỉ có sẵn) hoặc gọi Thông tin tiệm; **không** gọi Đặt lịch. Validator: còn việc dở → đòi câu hỏi | `asks = 2` | "Dạ Chủ nhật tiệm vẫn mở ạ. Còn lịch sơn gel mai, chị muốn làm lúc mấy giờ ạ?" |
| 3 | "Tiệm mở tới mấy giờ, 7h tối còn làm không em?" | Trả lời từ context, không gọi agent (khách hỏi, chưa chốt giờ); còn nhắc | `asks = 3` | "Dạ tiệm mở tới 8 giờ tối, 7 giờ tối vẫn kịp ạ. Chị muốn đặt 7 giờ tối mai hay giờ khác ạ?" |
| 4 | "Làm sơn gel mất bao lâu em?" | Gọi Dịch vụ (`for_booking="none"`, chỉ hỏi thông tin → không gắn gì); `asks = 3` → không nhắc | Vẫn chờ giờ | "Dạ sơn gel dự kiến khoảng 1 tiếng ạ." |
| 5 | "Vậy 7h tối mai nha em" (trong hạn) | Orchestrator gọi Đặt lịch làm tiếp → `hold_slot` 19:00 → bộ ghép: bản nháp đã có Sơn gel → đề xuất | Không (đề xuất chờ) | "Dạ em đề xuất sơn gel lúc 7 giờ tối thứ Ba 24/11, dự kiến khoảng 1 tiếng. Chị đồng ý không ạ?" |

Nếu ở lượt 2 khách hỏi "tiệm mở tới 8h tối không?" và Orchestrator lỡ gọi Đặt lịch → agent trả `not_applicable`,
việc dở giữ nguyên.

## Rủi ro còn lại

1. Lượt đầu Orchestrator không gọi agent Đặt lịch khi khách có xin giờ → chưa có việc dở (prompt; đo bằng eval).
2. Có đề xuất chờ, khách đổi giờ, model gắn `none` / `reject` → "đã đổi" có thể lọt (đã chấp nhận).
3. **Khách trả lời mà Orchestrator quên gọi agent** (P10 kiểu cũ) → không còn lưới ép; bot nhắc lại câu hỏi, khách
   phải nói lại (tối đa 2 lần, rồi việc dở nằm yên). Đo bằng eval; nếu hay xảy ra → phương án B (Approaches).
4. Model gọi `close_task` dù khách không thôi → bỏ việc dở (kịch bản eval riêng).
5. Validator chỉ kiểm có dấu `?`: câu như "chị cần gì thêm không ạ?" qua mà không thật sự nhắc, vẫn tốn một lần nhắc
   (đo bằng eval, đọc transcript).
4. Validator không đọc nghĩa câu: câu "đã đặt" khi chưa có đề xuất, hay hai câu hỏi rời, vẫn có thể lọt
   (chỉ câu mẫu là chắc).
5. Khung cố định: dịch vụ dài hơn khung có thể chồng khách sau (đã chấp nhận).

## Kiểm chứng

- **Phiên:** loại trừ `confirm` và đề xuất chờ; 30 phút cho phiên và đề xuất; phiên gia hạn mỗi tin khách (khách
  hỏi chen 40 phút liền vẫn đặt tiếp được), phiên đã quá hạn không hồi sinh, đề xuất không gia hạn; `opened_by` / `created_turn_id`;
  ghi lại phiên giữ `asks` và khoá code; câu mẫu / lỗi / bị thay chỉ đóng phiên agent mới tạo; `continue=false`
  khi có việc dở là gọi rời (phiên không đổi).
- **Giữ giờ & bộ ghép:** `hold_slot` không tạo đề xuất, từ chối khi còn đề xuất chờ; `held` vào phiên qua
  `extract`; bộ ghép chỉ chạy khi có `held` mới / sự kiện dịch vụ trong lượt, tạo đúng một lần, đặt mới / dời đúng
  loại, gắn dịch vụ và `note`, xoá `held`; bốn nhánh "sẵn sàng" theo thứ tự, hỏi xen giá **không** gắn dịch vụ,
  hai dịch vụ cùng chốt gắn cả hai; giờ giữ vừa bị lấy → `taken` + 3 giờ gần nhất; lịch của chính khách không bị
  báo kín; thay đề xuất cùng lượt một lần; chạm trần vẫn ghép; lượt `_continue_next` không ghép lại giờ đã đặt;
  `waiting_service` gia hạn cùng phiên `service`, đóng khi phiên `service` bị bỏ, tự hỏi khi không còn phiên
  `service`; write fence mới + test AST.
- **Nguồn code mở:** `superseded` (kể cả `approve` bị hạ), dời giữ dời + nêu lịch cũ; thất bại mở một lần; hết
  hạn không mở.
- **Status:** `not_applicable` khi có việc dở → giữ `need_info`, memory và `asks` không đổi; đối chiếu Dịch vụ /
  Thông tin tiệm theo mục 5.
- **Guard:** việc dở góp câu hỏi vào `PlanAsk` khi agent của nó không chạy, khi không agent nào chạy, khi agent
  khác chạy; không góp khi `asks >= 3`, khi có đề xuất chờ, khi vừa `close_task`; plan đưa vào context lần gọi đầu
  **không** có câu nhắc, plan của validator có; plan có `offer` / `done` / `failed.nearest` → không nhắc, không
  tính `asks`; `continue=false` với agent có việc dở = gọi rời, phiên không đổi, `identified` không gắn vào đặt;
  `asks` không về 0 khi chỉ memory ghi lại mà câu hỏi không đổi; đóng `appointment` → đóng `service`
  `for_booking`; `BookingServiceFact` chỉ từ lần gọi Dịch vụ không rời có `for_booking` khác `"none"` hoặc làm tiếp
  phiên `for_booking` (id trong candidates); `replace` thay, `add` cộng (dời: cộng vào dịch vụ của lịch đích); chỉ đổi
  dịch vụ khi có đề xuất chờ → `decide_pending(change)` rồi đề xuất lại ở giờ cũ (giờ cũ kín → `taken` + 3 giờ gần
  nhất); gắn vào phiên `appointment` có sẵn hoặc mở bản nháp
  `appointment` (code, chờ ngày giờ); hai agent cùng vòng → đề xuất ngay trong lượt; `appointment_task` không có
  tham số `service_ids`; **không** có `tool_choice` / ép tool nào (quan sát `bind_kwargs`, `tests/fakes.py:70-73`);
  hỏi gộp nhiều phiên một `PlanAsk`, không `offer` khi chỉ chờ dịch vụ; `asks` tăng đúng theo câu đã gửi, về 1 khi
  agent hỏi câu mới; phiên `asks >= 3` không bị đóng; thiếu câu nhắc lần hai chỉ với `missing_question` → nối câu
  hỏi mẫu sau câu model; câu mẫu không có "đã đặt / đã đổi".
- **Khung cố định & hiển thị:** lịch mới / dời dài `booking_slot_minutes`; kiểm giờ đóng cửa theo khung; thẻ lịch
  và Telegram hiện "dự kiến khoảng X".
- **Nhiều lượt bằng model giả** (`tests/salon/turn/test_run.py`, ngày từ `now_utc()` thật): hai bảng Ví dụ; model
  quên gọi agent Dịch vụ ở lượt 2 → câu nhắc lại "nữ hay nam", lượt 3 gọi → đề xuất; hỏi xen giá dịch vụ khác khi
  đang đặt dở → giá + nhắc giờ, lịch giữ dịch vụ cũ; chỉ hỏi giờ mở cửa (không việc dở) → không hỏi chuyện đặt;
  hỏi chen 3 lần → nhắc 2 lần, lần 3 không nhắc, việc dở còn, khách trả lời giờ → đề xuất; "thôi khỏi em" khi hai
  việc dở → `close_task` một lần; khách nhắn hai tin liền khi đổi giờ → việc dở còn.
- **Bộ đo câu** `cases.json`: 0/30 câu đúng bị chặn nhầm giữ nguyên; thêm ca nhắc việc dở (trả lời câu chen + câu
  hỏi → qua; thiếu câu hỏi → `missing_question`).
- **Eval Langfuse** (hỏi chủ dự án — gọi Azure): mốc nền trên code hiện tại, mỗi kịch bản 4 lần (pass^1,
  pass^4, token / lượt, p95); thêm 9 kịch bản: hỏi xen giá khi đặt dở, hỏi chen chuyện tiệm khi đặt dở
  (ngày nghỉ: "Chủ nhật tiệm có nghỉ không?"), hỏi chen có giờ ("tiệm mở tới 8h tối không?") khi đang chờ giờ, hỏi chen 3 lần rồi trả lời giờ,
  trả lời sau 15 phút, chỉ hỏi giờ mở cửa, hỏi chỗ trống không đặt, "thôi khỏi em", đổi giờ khi model có thể gắn sai
  nhãn; đếm riêng số lượt khách trả lời mà Orchestrator không gọi agent (thước đo cho phương án B); `long-service-overlaps-taken` đổi kỳ vọng (có đề xuất 13:00).

## Tài liệu cập nhật cùng đợt

- `CONTEXT.md`: quyết định 1 (**bỏ** ngoại lệ ép đã ghi 23/11), 12, 14, 18, 19, 22 (nhắc lại thay ép), 23 + 27 (Đặt
  lịch không nhận dịch vụ; `service_task(for_booking)` (`"none"` / `"add"` / `"replace"`); luật "id truyền khác id lưu" bỏ), 26 (bỏ
  "hỏi 2 lần lờ → đóng", thay bằng nhắc tối đa 2 lần, giữ việc dở); bảng Chốt cứng hàng "Ghi lịch" (code tạo đề
  xuất), "Phiên chờ" (30 phút); dòng "Lịch dài theo dịch vụ"; mục Trạng thái.
- `docs/architech-agent.md`: luật 5, các chỗ ghi 10 phút (`:59, 112-115, 120`), sơ đồ (`hold_slot`, bộ ghép,
  `close_task`).
- Spec 21/11 và bản nháp `2026-11-23-booking-state-design.md`: dòng đầu "thay bởi `2026-11-23-agent-loop-design.md`".

## Để builder quyết

- Câu chữ câu mẫu hỏi gộp, bản dời, và `task` / `question.text` của phiên do code mở.
- Chia task: phiên (30 phút, trường mới, giữ memory, đóng đúng phiên, gọi rời, đóng dây chuyền) → `hold_slot` + bộ ghép +
  write fence → nguồn code mở → status + đối chiếu → `close_task` → guard (nhắc việc dở, hỏi gộp, nối câu hỏi mẫu, câu mẫu,
  đếm `asks`) → khung cố định + hiển thị → prompt → nhiều lượt → lịch sử (sau cờ) → eval.
