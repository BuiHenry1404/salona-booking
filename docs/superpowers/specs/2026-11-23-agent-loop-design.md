# Vòng hỏi – gọi agent: Orchestrator chọn agent, việc dở luôn được làm tiếp, code ghép đề xuất

Ngày 23/11/2026. Chủ dự án chốt qua brainstorming 23/11 (mục Quyết định). Review Fable vòng 1
(builder check, 7 điểm + 2 câu chủ dự án) và vòng 2 (6 điểm cao về bộ ghép, không còn câu cho chủ dự án) đã đưa
vào. **Thay cho** bản nháp
`2026-11-23-booking-state-design.md` và phần P10 / P11 của spec
`2026-11-21-booking-request-and-machine-price-design.md` (Đợt 1 dừng sau Task 2, giữ giá dạng nói và
`machine_price`).

## Vì sao

Việc khách đang làm dở chỉ nằm trong trí nhớ của Orchestrator, nên nó hay quên gọi lại agent: P10 (trả
lời câu hỏi dịch vụ xong thì quên đặt), P11 (đổi giờ khi có đề xuất chờ, báo "đã đổi" mà không có đề xuất
mới), "mai chị muốn sơn gel" chỉ được báo giá. Eval Langfuse 21/11: 14/20. Trước nay mỗi lỗi được vá bằng
một luật prompt hoặc một nhánh guard riêng (doc "Salona: Danh mục lỗi đã gặp").

## Cách hệ thống chạy (chủ dự án mô tả, 23/11)

1. Mỗi tin khách: Orchestrator đọc tin, context, suy nghĩ, **tự chọn agent cần gọi**.
2. **Agent nào còn việc dở** thì lượt này **chắc chắn được gọi lại**. Đây là luật cứng duy nhất, do guard
   ép.
3. Mỗi agent trả `ok`, `need_info`, `not_applicable` hoặc `failed`. Orchestrator **gom mọi thông tin còn
   thiếu thành một câu hỏi**.
4. Khách trả lời → quay lại bước 1. Đủ thông tin thì **code ghép thành đề xuất** để khách xác nhận.

## Quyết định chủ dự án 23/11

1. Giữ 1 Orchestrator + 3 agent (Dịch vụ, Thông tin tiệm, Đặt lịch); Orchestrator chọn agent.
2. Agent còn việc dở luôn được gọi lại; **guard chặn câu trả lời rồi ép ở lần viết lại** (không phải code
   tự gọi agent).
3. Trạng thái `not_applicable`; agent đang có việc dở **không** được trả `not_applicable`.
4. **Thời lượng dịch vụ chỉ là ước lượng:** mọi lịch chiếm một khung cố định `settings.booking_slot_minutes`
   (hiện 60). Lịch 12:00 chiếm 12:00–13:00; khách sau đặt 13:00 được dù dịch vụ dài hơn. **Sửa quyết định
   12.**
5. **Agent Đặt lịch không phụ thuộc agent Dịch vụ:** nó chỉ đọc giờ và giữ giờ; **code tạo đề xuất** khi
   đã có giờ giữ và dịch vụ đã rõ (hoặc khách không nhắc dịch vụ nào). Giữ quyết định 14 (dịch vụ khách
   nhắc mà chưa rõ thì chưa đề xuất).
6. Hạn **phiên chờ** và hạn **đề xuất** cùng là **30 phút** (đề xuất từ 10 → 30). Quá hạn thì việc đó hết;
   bot không tự nhắc lại.
7. Màn "Lịch của tôi" của khách và tin Telegram cho chủ tiệm hiện **"dự kiến khoảng X"** theo ước lượng
   dịch vụ; khung 60 phút chỉ dùng để chặn lịch. Dịch vụ dài vẫn đặt được vào giờ cuối ngày (chỉ kiểm khung
   60 phút với giờ đóng cửa).

## Mục tiêu

1. Việc dở của mỗi agent là **dữ kiện code giữ** (phiên chờ trong Mongo); Orchestrator thấy, guard kiểm.
2. Không lượt nào kết thúc mà bỏ qua việc dở (trừ khi khách thôi).
3. Mọi thông tin còn thiếu được hỏi **gộp trong một câu**.
4. **Đề xuất chỉ được tạo ở một chỗ, bằng code**, khi đủ giờ và dịch vụ.
5. Eval: `p10-service-then-booking`, `missing-time-asks`, `change-time-while-pending` đạt **cả 4 lần**;
   không kịch bản đang đạt nào bị trượt; các kịch bản mới (mục Kiểm chứng) đạt.

## Không làm (spec sau)

Thẻ đề xuất / xác nhận và nút chọn giờ; Redis gom tin + khoá; một chỗ cắt context, nén theo mục cố định,
chuyển khối bối cảnh ra sau lịch sử (bẫy 9); mở rộng đặt nhiều lịch một tin (giữ `next_requests`); gộp hai
lịch / dời lịch hỏi lại giờ (eval 21/11).

## Anti-goals

- Code đọc chữ khách để đoán ý (bẫy 21).
- Hỏi chuyện đặt lịch khi khách chỉ hỏi thông tin; hỏi một thông tin quá 2 lần khi khách lờ; hỏi tiếp khi
  khách đã nói thôi.
- Hai câu hỏi rời trong một tin.
- Đề xuất không có dịch vụ khi khách đã nhắc dịch vụ; biến đặt mới thành dời lịch cũ; đề xuất dời không nêu
  lịch cũ.
- Tạo đề xuất mới đè lên đề xuất đang chờ khách quyết.
- Ghi lịch không qua đề xuất + khách đồng ý (cổng ghi `apply_decision` giữ nguyên).

## Ràng buộc (CONTEXT.md)

0 regex trong `app/agents/salon`; không từ điển ý định; guard bằng code; prompt tiếng Anh không câu mẫu
tiếng Việt; cổng ghi duy nhất `apply_decision`; không `interrupt()`; checkpoint không phải nguồn sự thật;
không chạy Azure khi chưa hỏi; `veto` chỉ hạ nhãn (quyết định 17). **Đổi:** quyết định 1 (ngoại lệ ép tool,
mục 6), 12 (khung cố định), 14 (luật code), 19 / bảng Chốt cứng "Phiên chờ" (30 phút), "Ghi lịch" (đề xuất
do code tạo, mục 4).

## Approaches đã xét

| Phương án | Kết quả |
|---|---|
| Orchestrator tự chọn agent, vá từng lỗi (hiện nay + Đợt 1) | Rút: mỗi lỗi một bản vá, vẫn quên |
| Gọi cả ba agent mọi lượt | Rút: tốn; chủ dự án muốn Orchestrator chọn |
| Trạng thái `booking` tính lại từ sổ lượt (bản nháp G) | Rút: thêm một khái niệm khó hiểu; việc dở đã có chỗ ở phiên chờ |
| **Orchestrator chọn + việc dở luôn được làm tiếp (guard ép) + code ghép đề xuất** | **Chọn** |
| Agent Đặt lịch tự tạo đề xuất, chạy sau agent Dịch vụ | Rút: hai agent cùng vòng không thấy kết quả của nhau (bẫy 12) → đề xuất thiếu dịch vụ hoặc hỏi lại dịch vụ vừa trả lời |
| Đề xuất ra ngay, gắn dịch vụ sau | Rút: phải sửa đề xuất / lịch sau khi tạo, bỏ quyết định 14 |

## Thiết kế

Đường file viết tắt từ `app/agents/salon/`.

### 1. Việc dở = phiên chờ

- Một agent **có việc dở** khi phiên chờ của nó (`waiting_sessions`) đang `waiting`, còn hạn, và **không**
  thuộc hai ca loại trừ: phiên chỉ chờ `confirm` (yêu cầu kế của "hai lịch một tin",
  `subagents/dispatch.py:302-306`); phiên `appointment` khi còn đề xuất chờ khách quyết (`snapshot.pending`
  sau quyết định của lượt — `kept` / `clarify`).
- Hạn phiên **30 phút** (`salon_session_ttl_minutes`, `app/core/config.py:82`), tính lại mỗi lần hỏi câu
  mới; hạn đề xuất **30 phút** (`app/services/proposal.py:42`).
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
- **Gọi agent có việc dở với `continue_session=false` bị từ chối** (luật `ToolRulesMiddleware` mới
  `session_open`): chỉ được làm tiếp hoặc `close_task`. Sửa dòng prompt tương ứng
  (`orchestrator/prompt.py:123-127`).

### 2. Agent Đặt lịch chỉ giữ giờ

- Tool `propose_appointment` của agent được **thay** bằng `hold_slot(start_at: str,
  replaces_appointment_id: Optional[str] = None)`: kiểm như `_propose` hiện kiểm
  (`subagents/appointment/tools.py:207-244`: quá khứ, ngày nghỉ, giờ mở cửa với khung cố định, kín, lịch của
  chính khách), rồi **chỉ trả JSON** `{"held": {iso, spoken}, "kind", "target"}` hoặc mã lỗi giờ sẵn có.
  **Không tạo đề xuất, không ghi Mongo.** Còn đề xuất chờ chưa được quyết `superseded` → trả lỗi
  `pending_proposal` (model phải `decide_pending` trước; không để đề xuất cũ và giờ giữ mới cùng sống).
- `held` vào phiên theo đúng mẫu hiện có: `extract_appointment` trích `held` / `kind` / `target` từ
  ToolMessage `hold_slot`; `_write_session` (`subagents/dispatch.py:291-310`): `ok` + có `held` → **mở phiên**
  ở trạng thái `waiting_assembly` (không đóng như `ok` thường), memory có `held`, `held_turn_id`, `kind`,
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

**Tham số khai của Orchestrator.** `appointment_task` thêm tham số bắt buộc `service_wanted: bool` (cùng mẫu
`asks_price`, `orchestrator/tools.py:118`): `true` khi khách muốn làm một dịch vụ trong lịch này (đã chọn hay
chưa rõ loại). Code lưu vào memory phiên `appointment`. Code không đoán ý từ chữ khách (bẫy 21); nhánh "khách
không nhắc dịch vụ nào" chỉ đến từ tham số này.

**Dịch vụ sẵn sàng** (theo thứ tự ưu tiên):
1. Orchestrator truyền `service_ids` vào `appointment_task` → dùng, với luật (chủ dự án chốt 23/11, phương án
   b): id truyền **khác** id đang lưu trong phiên chỉ thắng khi **chính lượt này** agent Dịch vụ vừa chốt đúng
   id đó (`ServiceFact.identified`); không thì giữ id của phiên và ghi log cảnh báo. `null` = giữ nguyên. Lý do:
   lỗi live run 4 (model truyền nhầm dịch vụ khách chỉ hỏi giá; `_session_service_ids`,
   `subagents/dispatch.py:313-327`); khách đổi dịch vụ thật thì agent Dịch vụ sẽ chốt dịch vụ mới trong lượt.
2. Phiên `service` mở **cho việc đặt này** (`memory.for_booking = true`, code đặt khi phiên `service` mở / được
   ghi trong lúc phiên `appointment` đang `waiting_service`) được **làm tiếp** và chốt ≥ 1 dịch vụ
   (`ServiceFact.identified` của chính lần gọi đó) → gắn **tất cả** dịch vụ được chốt ở lần đó. `identified` từ
   lần gọi khác (khách hỏi xen giá) **không** được gắn.
3. `service_wanted = false` → sẵn sàng, đề xuất không gắn dịch vụ.
4. `kind == "move"` → luôn sẵn sàng (dời không bị chặn vì dịch vụ, `tool_rules.py:27-29`); chỉ gắn `service_ids`
   khi Orchestrator truyền.
Còn lại (`service_wanted = true` chưa có id) → **chưa sẵn sàng**: phiên `appointment` ở `waiting_service` (quyết
định 14).

**Bộ ghép** = một middleware riêng ở `abefore_model` (node riêng của `create_agent`: ghi Mongo được, trả
`turn_facts` / `proposals_created` qua reducer, commit trước khi `ContextMiddleware` dựng plan), đặt **trước**
`ModelCallLimitMiddleware` (`orchestrator/middleware/__init__.py:55-78`) để chạm trần vẫn ghép và `_fallback`
(`turn/run.py:352`) đọc được `ProposalFact`. Sau mỗi vòng tool luôn có một lần đi qua `before_model`
(`langchain/agents/factory.py:1726, 1748`), nên câu trả lời cuối luôn đã qua bộ ghép.

Bộ ghép **chỉ chạy khi trong lượt này** có `held` mới (`held_turn_id == turn_id`) hoặc có sự kiện làm dịch vụ sẵn
sàng (mục trên). `held` cũ từ lượt trước **không** tự ghép đầu lượt — nó là việc dở thường (mục 6). Khi chạy:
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
- Phiên `service` đóng vì `ignored` / `customer_declined` → đóng luôn phiên `appointment` `waiting_service`.
- `waiting_service` mà không có phiên `service` đang chờ → planner tự hỏi trường `service` (không để trạng thái
  không ai hỏi).

**Write fence** (`tests/test_write_fence.py`): giữ dòng cho `subagents/appointment/tools.py` (còn
`propose_cancel`), thêm dòng cho module bộ ghép, thêm test AST rằng `tools.py` chỉ gọi `create` với kind
`"cancel"`. Bảng Chốt cứng hàng "Ghi lịch": "agent giữ giờ / đề xuất huỷ; code tạo đề xuất đặt / dời; chỉ
`approve` ghi".

### 4. Ba nguồn code mở việc dở cho agent Đặt lịch

- **Đổi giờ đề xuất chờ (P11):** `apply_decision` trả `superseded` (kể cả `approve` bị `veto` hạ thành
  `change`) → code mở phiên `appointment` (`opened_by="code"`, `task` và `question.text` tiếng Anh cố định,
  `fields=["time"]`) với memory: `previous_at`, `service_ids` của đề xuất cũ, `kind` / `target_appointment_id`
  nếu là đề xuất dời (`PendingOutcome` thêm `target_appointment_id`, chép `pending.target_id`,
  `orchestrator/decide.py:175-188`). Khách nói "3 giờ" → guard ép gọi agent → `hold_slot` → bộ ghép đề xuất.
  Phiên này mở **trong cùng transaction** của `apply_decision` (`orchestrator/decide.py:265-289`), để lượt bị huỷ
  giữa chừng không làm mất việc dở.
- **Ghi lịch thất bại** (`approve` → `failed` vì giờ vừa bị người khác lấy, `not_approvable`): mở phiên
  tương tự với `previous_at`, **một lần** (memory `retry=true`; đề xuất tạo từ phiên này thất bại nữa thì
  không mở lại).
- Đề xuất **hết hạn** (30 phút): **không** mở lại (Quyết định 6).
- `render_session` in `previous_at`, `asked`, `held`, lịch đích cho agent Đặt lịch → ngày giờ tới agent bằng
  dữ kiện (LLM-22); `hold_slot` tự điền `replaces_appointment_id` **chỉ khi** phiên do code mở từ
  `superseded` của đề xuất dời; id khác → `wrong_target`.

### 5. Trạng thái và đối chiếu

- `SubagentResult.status` (`subagents/dispatch.py:84`) và `AgentStatusFact.status` (`shared/schemas.py:76`)
  thêm `"not_applicable"`: không mở / đóng phiên, không fact. Agent có việc dở trả `not_applicable` → code
  giữ phiên, báo `need_info` với câu hỏi cũ, **không** ghi đè memory.
- Đối chiếu thêm (hiện chỉ Đặt lịch có `reconcile`): agent Dịch vụ `ok` hạ thành `need_info(service)` khi
  không dịch vụ nào được chốt và không tool tra / liệt kê nào trả kết quả (`search_services` rỗng →
  `need_info`; bảng giá, nhiều dịch vụ → giữ `ok`); agent Thông tin tiệm `ok` hạ thành `failed` chỉ khi
  **mọi** ToolMessage đều lỗi (trả lời từ khối bối cảnh không gọi tool → giữ `ok`).

### 6. Guard

- **`agent_pending`** (validator, ngay sau `pending_undecided`): cuối lượt (snapshot hiện tại) còn agent có
  việc dở (mục 1) mà **sau lần mở / cập nhật cuối** của phiên đó không có lần gọi agent với
  `continue_session=true` (`AgentStatusFact` thêm cờ `continued`; thứ tự trong `turn_facts` so với fact mở
  phiên / `DecisionFact`), không `close_task` cho nó, và phiên không ở `waiting_service`. Phiên có `held` từ
  lượt trước (chưa ghép) cũng là việc dở. Planner thêm act `agent_pending`. Không dựng khi `pending_undecided`;
  không dựng cho phiên có `asks >= 2`, cho agent đã `failed` 2 lần trong lượt, hay cho agent Đặt lịch khi lượt đã
  có đề xuất (khi đó lần ép không có tool nào chạy được). **Xoá**
  `_earlier_session` (`guard/planner.py:194-213, 358-375`), vai của nó do `agent_pending` làm.
- **Hỏi gộp:** planner dựng **một** `PlanAsk` từ câu hỏi của **mọi** phiên mở / cập nhật trong lượt (hiện chỉ
  một phiên, `guard/planner.py:182-188`); `PlanAsk.agents: list[str]`; `asked_sessions` thành danh sách
  (R12). Thứ tự trường: dịch vụ → ngày → giờ → lựa chọn khác. Phiên `appointment` ở `waiting_service` không
  góp câu hỏi và **không dựng `offer`** (không mời giờ khi chỉ còn thiếu dịch vụ, `guard/planner.py:340-343`).
  `_ask_sentence` (`guard/templates.py:232-236`) ghép đủ các trường, không bỏ rơi `service`. Validator giữ
  `missing_question` (dấu `?`); "hai câu hỏi rời" không kiểm được bằng code (Rủi ro).
- **Lần viết lại (cách iii, sửa quyết định 1):** plan tính lại còn `agent_pending` → `offered_tools` đưa đúng
  tool giao việc của các agent còn việc dở + `close_task`; `ContextMiddleware.awrap_model_call` đặt
  `request.override(tool_choice="required")` (langchain 1.4.6). Model gọi được nhiều tool song song trong
  lần đó. Một lần ép mỗi lượt (cờ `pending_retry_used`, đặt lại ở `TurnStart`). Sau tool: đặt
  `guard_rewrites = 0` và **xoá lời nhắc guard cũ** (để `hint_codes` không còn mã cũ) — trả lại một lượt viết lại,
  mọi tool trở lại như thường — nếu plan tính lại **hết**
  `agent_pending`; còn → lần sai kế đi câu mẫu. `pending_undecided` cùng lúc → `decide_pending` trước như hiện
  nay.
- **Câu mẫu** (sai lần hai, quá giờ, chạm trần — một hàm chung cho `reply_guard.py` và mọi `compose(plan)` ở
  `turn/run.py`): `agent_pending` thành câu hỏi gộp của các phiên đó; không nói "đã đặt" / "đã đổi".
- **Điểm dừng (`asks`):** guard ghi vào state danh sách phiên mà câu được gửi đã hỏi; sau `complete`, cạnh
  `_mark_announced` (`turn/run.py:658`), code tăng `asks` của các phiên đó. Agent trả dữ kiện mới (status khác
  `not_applicable` **và** `fields` / `options` / memory đổi) → `asks = 0`. `asks >= 2` → lượt kế không ép, không
  đòi hỏi lại; lượt đó xong mà vẫn không có dữ kiện mới → đóng phiên (`reason="ignored"`).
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
  (hoặc "chờ dịch vụ"), đã hỏi mấy lần, giữ những gì (giờ khách xin, giờ đang giữ, giờ đề xuất cũ).
- **Giữ tool call và kết quả agent của các lượt trước** trong `history_for_model`
  (`orchestrator/middleware/context.py:70`) là **task cuối, sau cờ bật / tắt, đo riêng** (rủi ro: model nhắc giờ
  / giá cũ ngoài `valid_clocks`). Dữ kiện việc dở đã có trong dòng phiên chờ, nên phần còn lại không phụ thuộc
  task này.

### 10. Prompt (lớp phụ)

Orchestrator: đọc các việc dở; **mỗi lượt gọi lại mọi agent có việc dở** (`continue_session=true`) cùng agent
tin mới cần; khách nói giờ muốn đặt → gọi `appointment_task` kể cả khi dịch vụ chưa rõ, khai `service_wanted`;
truyền vào `appointment_task` dịch vụ khách muốn **đặt** (không phải dịch vụ chỉ hỏi giá); còn đề xuất chờ mà
khách đổi giờ → `decide_pending(change)` trước; gom mọi câu hỏi thành một câu;
khách thôi → `close_task`; thời gian làm là ước lượng; không nói đã đổi / đã đặt khi chưa có đề xuất / lịch.
Bỏ `orchestrator/prompt.py:105-106` ("do not ask for a booking until the service is clear") và luật P10 cũ
(`:107-111`); sửa `:32` nếu task lịch sử bật. Agent Đặt lịch: `hold_slot` thay `propose_appointment`, không
luật dịch vụ. Agent con: mô tả `not_applicable`. Không ví dụ tiếng Việt.

## Ví dụ (thứ Hai 23/11)

| Lượt | Khách | Xảy ra | Việc dở sau lượt | Bot |
|---|---|---|---|---|
| 1 | "Cô muốn cắt tóc thứ 4 tuần sau lúc 2h chiều, giá bao nhiêu?" | Agent Dịch vụ: `need_info` (nữ / nam), phiên `for_booking`. Agent Đặt lịch (`service_wanted=true`): 14:00 thứ Tư trống → `hold_slot`. Bộ ghép: dịch vụ chưa sẵn sàng → chờ | Dịch vụ: chờ nữ / nam · Đặt lịch: giữ 14:00, chờ dịch vụ | Báo giá hai loại, "em giữ 2 giờ chiều thứ Tư", hỏi nữ hay nam (một câu, không mời giờ khác) |
| 2 | "cắt tóc nữ" | Agent Dịch vụ (việc dở; quên thì guard ép): `identified`. Bộ ghép: giữ 14:00 + Cắt tóc nữ → **đề xuất** | Không (đề xuất chờ) | "Em đề xuất cắt tóc nữ 2 giờ chiều thứ Tư 2/12, dự kiến khoảng 45 phút; cô đồng ý không ạ?" |
| 3 | "à đổi sang 3 giờ đi" | `decide_pending(change)` → code mở việc dở Đặt lịch (giờ cũ 14:00, Cắt tóc nữ) → agent Đặt lịch (quên thì guard ép): `hold_slot` 15:00 → bộ ghép: đề xuất | Không | Đề xuất 3 giờ chiều thứ Tư, cùng dịch vụ |
| 4 | Bấm Đồng ý | `apply_decision` ghi lịch 15:00–16:00 | Không | Đã đặt |

## Rủi ro còn lại

1. Lượt đầu Orchestrator không gọi agent Đặt lịch khi khách có xin giờ → chưa có việc dở để ép (prompt; đo
   bằng eval).
2. Có đề xuất chờ, khách đổi giờ, model gắn `none` / `reject` → "đã đổi" có thể lọt (đã chấp nhận).
3. Lần ép, model chọn `close_task` dù khách không thôi → bỏ việc dở (kịch bản eval riêng).
4. Validator không đọc nghĩa câu: câu "đã đặt" khi chưa có đề xuất, hay hai câu hỏi rời, vẫn có thể lọt
   (chỉ câu mẫu là chắc).
5. Khung cố định: dịch vụ dài hơn khung có thể chồng khách sau (đã chấp nhận).

## Kiểm chứng

- **Phiên:** loại trừ `confirm` và đề xuất chờ; 30 phút cho phiên và đề xuất; `opened_by` / `created_turn_id`;
  ghi lại phiên giữ `asks` và khoá code; câu mẫu / lỗi / bị thay chỉ đóng phiên agent mới tạo; `continue=false`
  khi có việc dở bị từ chối.
- **Giữ giờ & bộ ghép:** `hold_slot` không tạo đề xuất, từ chối khi còn đề xuất chờ; `held` vào phiên qua
  `extract`; bộ ghép chỉ chạy khi có `held` mới / sự kiện dịch vụ trong lượt, tạo đúng một lần, đặt mới / dời đúng
  loại, gắn dịch vụ và `note`, xoá `held`; bốn nhánh "sẵn sàng" theo thứ tự, hỏi xen giá **không** gắn dịch vụ,
  hai dịch vụ cùng chốt gắn cả hai; giờ giữ vừa bị lấy → `taken` + 3 giờ gần nhất; lịch của chính khách không bị
  báo kín; thay đề xuất cùng lượt một lần; chạm trần vẫn ghép; lượt `_continue_next` không ghép lại giờ đã đặt;
  `waiting_service` gia hạn cùng phiên `service`, đóng khi phiên `service` bị bỏ, tự hỏi khi không còn phiên
  `service`; write fence mới + test AST.
- **Nguồn code mở:** `superseded` (kể cả `approve` bị hạ), dời giữ dời + nêu lịch cũ; thất bại mở một lần; hết
  hạn không mở.
- **Status:** `not_applicable` khi có việc dở → giữ `need_info`, memory không đổi; đối chiếu Dịch vụ / Thông tin
  tiệm theo mục 5.
- **Guard:** `agent_pending` có / mất (kể cả agent bị gọi `continue=false` → từ chối); ép đúng một lần,
  `tool_choice == "required"`, tools đúng (quan sát `bind_kwargs`, `tests/fakes.py:70-73`); hỏi gộp nhiều phiên
  một `PlanAsk`, không `offer` khi chỉ chờ dịch vụ; điểm dừng; câu mẫu không có "đã đặt / đã đổi".
- **Khung cố định & hiển thị:** lịch mới / dời dài `booking_slot_minutes`; kiểm giờ đóng cửa theo khung; thẻ lịch
  và Telegram hiện "dự kiến khoảng X".
- **Nhiều lượt bằng model giả** (`tests/salon/turn/test_run.py`, ngày từ `now_utc()` thật): bảng Ví dụ; model
  quên gọi agent Dịch vụ ở lượt 2 → guard ép → đề xuất; hỏi xen giá dịch vụ khác khi đang đặt dở → giá + lịch giữ
  dịch vụ cũ; chỉ hỏi giờ mở cửa → không hỏi chuyện đặt; "thôi khỏi em" khi hai việc dở → `close_task` một lần;
  lờ câu hỏi hai lần → thôi; khách nhắn hai tin liền khi đổi giờ → việc dở còn.
- **Bộ đo câu** `cases.json`: 0/30 câu đúng bị chặn nhầm giữ nguyên; thêm ca `agent_pending`.
- **Eval Langfuse** (hỏi chủ dự án — gọi Azure): mốc nền trên code hiện tại, mỗi kịch bản 4 lần (pass^1,
  pass^4, token / lượt, p95); thêm 8 kịch bản: hỏi xen giá khi đặt dở, trả lời sau 15 phút, chỉ hỏi giờ mở
  cửa, hỏi chỗ trống không đặt, "thôi khỏi em", lờ câu hỏi hai lần, đổi giờ khi model có thể gắn sai nhãn, lần
  ép có thể chọn nhầm `close_task`; `long-service-overlaps-taken` đổi kỳ vọng (có đề xuất 13:00).

## Tài liệu cập nhật cùng đợt

- `CONTEXT.md`: quyết định 1 (ngoại lệ ép: tool của agent còn việc dở + `close_task`, `tool_choice =
  "required"`), 12, 14, 18, 19; bảng Chốt cứng hàng "Ghi lịch" (code tạo đề xuất), "Câu trả lời" (lần viết lại có
  tool), "Phiên chờ" (30 phút); dòng "Lịch dài theo dịch vụ"; mục Trạng thái.
- `docs/architech-agent.md`: luật 5, các chỗ ghi 10 phút (`:59, 112-115, 120`), sơ đồ (`hold_slot`, bộ ghép,
  `close_task`).
- Spec 21/11 và bản nháp `2026-11-23-booking-state-design.md`: dòng đầu "thay bởi `2026-11-23-agent-loop-design.md`".

## Để builder quyết

- Câu chữ câu mẫu hỏi gộp, bản dời, và `task` / `question.text` của phiên do code mở.
- Chia task: phiên (30 phút, trường mới, giữ memory, đóng đúng phiên, `session_open`) → `hold_slot` + bộ ghép +
  write fence → nguồn code mở → status + đối chiếu → `close_task` → guard (`agent_pending`, hỏi gộp, ép, câu mẫu,
  điểm dừng) → khung cố định + hiển thị → prompt → nhiều lượt → lịch sử (sau cờ) → eval.
