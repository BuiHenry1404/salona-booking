# CONTEXT — vì sao, và đừng phá

Viết lại 23/11/2026. Giữ phần **tại sao** và những gì **không được phá**; mục Trạng thái nói đang ở đâu.
Lịch sử chi tiết hơn: git log, sổ SDD trong `.superpowers/sdd/` (git-ignored), tài liệu cũ xem bằng
`git show <commit>:<đường dẫn>`.

| Cần gì | Đọc ở đâu |
|---|---|
| Đang làm gì, làm tiếp gì | Mục **Trạng thái** ngay dưới |
| Thiết kế mới đã chốt (chưa code) | Spec `docs/superpowers/specs/2026-11-23-agent-loop-design.md` + plan `docs/superpowers/plans/2026-11-23-agent-loop.md` — đã gộp vào `henry/develop` (thư mục này) |
| Sơ đồ thiết kế mới | `docs/agent-architecture-loop.html` (mở bằng trình duyệt) · artifact "Salona Agent Loop" https://claude.ai/artifact/VxN8kkXCTS1dSfg4Z8vLcQ |
| Kiến trúc đang chạy (code hiện tại) | [`docs/architech-agent.md`](docs/architech-agent.md) — thắng spec / plan khi lệch · artifact "Salona Subagents Architecture" https://claude.ai/artifact/CCinuSWJv3LybFPAeivH39 |
| Mọi lỗi đã gặp | Doc "Salona: Danh mục lỗi đã gặp" https://claude.ai/artifact/BY2ug9MqR8euzTb64J66xu |
| Thảo luận kiến trúc 23/11 | Doc "Salona: Tóm tắt phiên thảo luận kiến trúc subagents" https://claude.ai/artifact/BCW6NzsXqrCkYVJ29DPXoj |
| Bộ eval | `evals/README.md` (nhánh `feat/langfuse-evals`, worktree `../salona-booking-evals`) |
| Hướng sửa lỗi 18/11 (một phần đã thay) | `docs/2026-11-18-bugfix-approach.md` |
| Gõ lệnh gì · lên prod cần gì · rà bảo mật | [`RUNBOOK.md`](RUNBOOK.md) · [`PROD_CHECKLIST.md`](PROD_CHECKLIST.md) · [`docs/ARCH_SECURITY_REVIEW.md`](docs/ARCH_SECURITY_REVIEW.md) |
| Spec sản phẩm gốc | [`docs/superpowers/specs/2026-08-06-booking-nail-toc/`](docs/superpowers/specs/2026-08-06-booking-nail-toc/README.md) — phần agent đã cũ |

> **13/12/2026 — mục Trạng thái bên dưới dừng ở 24/11.** Từ đó `henry/develop` có thêm hơn 120 commit (spec
> v1.14, composer lock, BookingState chuyển sang Mongo, Service dùng ObjectId, tách `submit.py` / `run.py`…) chưa
> được ghi vào đây: phần agent tin `git log` và `docs/architech-agent.md`. Riêng **gói vá bảo mật prod** đã được ghi
> ở mục **Bảo mật**, và **lịch sử chat theo ngày** ở mục cùng tên (cập nhật 30/12).

## Sản phẩm

Đặt lịch cho **một tiệm nail–tóc nhỏ ở Việt Nam**. Khách phần lớn lớn tuổi, bấm điện thoại.

| Ai | Qua đâu |
|---|---|
| Khách | Web React — chat với AI đặt lịch, xem lịch của mình |
| Chủ tiệm | Cùng web, giao diện admin — bận/rảnh, xem lịch, quản khách, đặt hộ |
| Chủ tiệm | Bot Telegram — báo lịch mới, tra lịch, đổi bận/rảnh bằng 4 nút |

## Bắt đầu phiên mới (sau `/clear`) — đọc mục này trước

1. Đọc hết mục **Trạng thái** dưới đây, rồi spec + plan 23/11 (đường dẫn ở bảng trên; bản chuẩn nằm ở thư mục này,
   nhánh `henry/develop`).
2. Kiểm nhanh: `git log --oneline -6`, `git -C ../salona-booking-evals log --oneline -3`,
   `git status --short` ở thư mục này. So với bảng Nhánh và worktree; lệch thì tin git.
3. **Bước hiện tại:** spec vòng 3 đã duyệt; plan viết lại (`f7c2942`) chờ Fable review → chủ dự án duyệt plan.
4. **Chưa được** bắt đầu làm plan 23/11, chưa được chạy Azure / eval, chưa push nhánh nào — tới khi chủ dự án nói.
5. Cách chủ dự án muốn làm việc: trả lời ngắn, tiếng Việt, giải thích bằng ví dụ / mô phỏng từng lượt khi có
   khái niệm mới; spec và plan **luôn cho Fable review** trước khi đưa duyệt; làm trong worktree riêng.

## Trạng thái — 23/11/2026

### ĐANG Ở ĐÂY
- Thiết kế mới "vòng hỏi – gọi agent" **đã có spec và plan** (Fable review: spec 2 vòng, plan 1 vòng). Chủ dự án
  thấy chưa ổn ở chỗ **khách hỏi chen khi agent đang hỏi dở**. Brainstorming lại (23/11) chốt **phương án A**:
  Orchestrator trả lời từ context hoặc gọi agent phù hợp; **bỏ ép gọi agent có việc dở** (không `tool_choice`, quyết
  định 1 không ngoại lệ); việc dở nằm yên tới khi xong / khách thôi / hết 30 phút; câu trả lời **nhắc lại đúng câu
  hỏi đang dở, ghép cuối tin, tối đa 2 lần** (guard kiểm), hết lượt nhắc thì thôi nhắc nhưng **không đóng** việc dở;
  agent có việc dở được trả `not_applicable`. Phương án B (ép khi tin có giờ / ngày) để sau, chỉ thêm nếu eval
  thấy Orchestrator hay quên (eval P10 chấm chặt 4/4: khách phải nói lại là trượt). Hạn phiên chờ 30 phút **tính
  từ tin cuối của khách**. Spec vòng 3 (Fable review, sửa 8 điểm) commit `2aa1c43` — **chủ dự án đã duyệt**
  (23/11). Plan viết lại theo spec, commit `f7c2942` (worktree `dot1`), đang Fable review; xong thì đưa chủ dự án
  duyệt và chọn cách chạy (subagent-driven / native).
  Chưa dòng code nào của thiết kế mới.
- **23/11 tối:** nhánh `feat/booking-request-guard` (gồm nhánh eval, Đợt 1 Task 1–2, spec / plan agent-loop tới vòng 5
  `a4f50a6`: `for_booking` ba giá trị `none` / `add` / `replace`) **đã gộp vào `henry/develop`** ở thư mục này, chưa
  push. Spec / plan trong thư mục này giờ là bản chuẩn; worktree `../salona-booking-dot1` và nhánh `feat/booking-request-guard` **đã xoá** (24/11); sổ SDD Đợt 1 chuyển về `.superpowers/sdd/2026-11-21-booking-request-and-machine-price/` ở thư mục này. Ví dụ
  hỏi chen lượt 2 và kịch bản eval "chuyện tiệm" đổi từ "chỗ để xe" (không có dữ liệu) sang "Chủ nhật tiệm có nghỉ
  không?" (`455b91a`); câu chen không có dữ liệu để đợt "ghi chú tiệm" (mục Để sau).
- **24/11 — BƯỚC HIỆN TẠI:** chủ dự án chốt đổi chỗ lưu việc dở: **BookingState trong state của graph
  (checkpointer)** thay phiên chờ Mongo; code ghi, Orchestrator chỉ đọc (cách A); giữ nút Đồng ý / Không nhưng lần
  bấm cập nhật BookingState bằng cùng hàm với tin gõ chữ. Vòng hỏi – gọi agent và mọi hành vi của spec 23/11 giữ
  nguyên. Spec `docs/superpowers/specs/2026-11-24-booking-state-design.md` (chưa commit; Fable review vòng 1 đã đưa
  vào) **chủ dự án đã duyệt** (24/11, sau 3 vòng Fable; thêm: câu hỏi của việc chỉ hỏi thông tin cũng được nhớ và nhắc,
  từ chối lịch đầu vẫn đề xuất lịch kế, sửa `veto` cho ca chỉ đổi dịch vụ). Plan mới
  `docs/superpowers/plans/2026-11-24-booking-state.md` (14 task, thay plan `2026-11-23-agent-loop.md`) đang Fable
  review → chủ dự án duyệt và chọn cách chạy. Spec, plan, `CONTEXT.md` **chưa commit**; plan cần chúng được commit vào
  `henry/develop` trước khi tạo worktree `../salona-booking-state` (nhánh `feat/booking-state`). Quyết định 19 và hàng "Phiên chờ" của bảng Chốt cứng sẽ đổi theo spec này.
- Câu hỏi đang treo: duyệt plan; có đo **mốc nền eval** (Azure, mỗi kịch bản 4 lần) trên code hiện tại trước
  khi sửa không (quyết định 7: phải hỏi).

### Nhánh và worktree
| Thư mục | Nhánh | Có gì | Trạng thái |
|---|---|---|---|
| `salona-booking/` (thư mục này) | `henry/develop` (đã gộp `feat/booking-request-guard` 23/11) | PR #8 (dựng lại guard) đã merge 18/11 | **Dùng chung với phiên khác: không `stash` / `checkout` / `reset`.** Chưa commit ở đây: `CONTEXT.md`, `docker-compose.langfuse.yml` (v4, giống nhánh eval), các bản sao docs (spec, plan, `2026-11-18-bugfix-approach.md`, `agent-architecture*.html`). File của chủ dự án, đừng add: `docs/superpowers/review.md`, `image.png`, `scripts/terminal_chat.py` |
| `../salona-booking-evals/` | `feat/langfuse-evals` | `90e8b97` Langfuse v4 · `b766434` bộ eval 20 kịch bản | Chưa push |

Quy ước giữ nguyên: luồng nhánh việc → `henry/develop` → `main`, không commit thẳng `main`; commit message
tiếng Anh, ngắn; pytest **một lệnh một lần** (`.venv/bin/python -m pytest -q`, ~4–6 phút, DB test dùng chung);
test hỏng có sẵn duy nhất: `tests/salon/subagents/test_shop_info.py::test_parse_then_is_open_at_answers_a_relative_question`
(phụ thuộc ngày chạy). Làm việc mới trong worktree riêng.

### Đã xong từ 15/11
- **18/11** PR #8 (`feat/llm-orchestrator`: guard planner JSON → LLM → validator) merge vào `henry/develop`.
- **18/11** `docs/2026-11-18-bugfix-approach.md`: hướng sửa các lỗi còn lại (Fable duyệt). Phần P10 / giá đã
  thay bởi Đợt 1 rồi thiết kế 23/11; phần Đợt 2–3 (test đồng hồ, DB test, SEC-01, PyJWT, "Dạ" lặp, 15h30) vẫn
  dùng được.
- **21/11 Langfuse tự dựng nâng v4** (4.83): SDK `langfuse` 5.x cần server ≥ 4.59 (v3 trả 400 khi gửi điểm
  theo lô); MinIO dùng `cgr.dev/chainguard/minio` (Docker Hub đã gỡ `minio/minio`); ClickHouse 26.3. Stack
  **đang tắt**, ba dòng `LANGFUSE_*` trong `.env` **đang comment**. Bật: `docker compose -f
  docker-compose.langfuse.yml start` + bỏ comment.
- **21/11 Bộ eval** (`evals/`, `scripts/eval_langfuse.py`): 20 kịch bản hội thoại, chấm bằng code trên dữ kiện
  Mongo (không LLM giám khảo), dataset `salon-booking`, chạy thành Experiment; DB eval riêng `<db>_eval`. Mốc
  `toan-bo-v4-20261121-1412`: **14/20**. Lỗi tìm được: P10 (lúc đạt lúc trượt), "mai chị muốn sơn gel" chỉ báo
  giá, **P11** (đổi giờ khi có đề xuất chờ → "đã đổi" mà không có đề xuất mới), hai lịch một tin bị gộp, dời
  lịch hỏi lại giờ.
- **21–23/11 Đợt 1** (spec / plan `2026-11-21-booking-request-and-machine-price`): Task 1 (giá dạng nói trong
  dữ kiện dịch vụ) và Task 2 (mã `machine_price`) xong, review sạch. **Dừng sau Task 2** (chủ dự án 23/11): P10 /
  P11 làm lại theo thiết kế 23/11.
- **23/11** Danh mục 51 lỗi đã gặp (doc trên), sơ đồ thiết kế mới (artifact + html).

### Thiết kế 23/11 — vòng hỏi – gọi agent (đã chốt, CHƯA code)
1. Mỗi tin khách: Orchestrator đọc, suy nghĩ, **tự chọn agent**.
2. **Agent còn việc dở** (phiên chờ mở) **luôn được gọi lại** — luật cứng duy nhất, guard chặn câu rồi **ép**
   ở lần viết lại (`tool_choice="required"`, chỉ tool của agent dở + `close_task`).
3. Agent trả `ok` / `need_info` / `not_applicable` / `failed`; Orchestrator **hỏi gộp một câu**.
4. Đủ thông tin → **code ghép đề xuất**: Agent Đặt lịch chỉ `hold_slot` (giữ giờ), không biết dịch vụ; bộ ghép
   (middleware `before_model`) tạo đề xuất khi có giờ giữ + dịch vụ sẵn sàng.
Kèm: khung lịch cố định 60 phút (thời lượng dịch vụ chỉ là ước lượng, hiện "dự kiến khoảng X"); phiên chờ và
đề xuất cùng hạn 30 phút; khách thôi → `close_task`; hỏi 2 lần khách lờ → thôi; dịch vụ Orchestrator truyền
khác dịch vụ đã lưu chỉ thắng khi agent Dịch vụ vừa chốt đúng nó trong lượt. Các quyết định chi tiết ghi ở mục
**Quyết định chủ dự án** (22–29).

Đã xét và rút (đừng đề xuất lại nếu không có lý do mới): gọi cả ba agent mọi lượt; trạng thái `booking` tính
lại từ sổ lượt (bản nháp G); code tự gọi agent (router); một agent duy nhất kiểu Hachimi (để thành thử nghiệm
riêng); bộ sinh lệnh / model thứ hai phân loại ý định.

### Cách chạy thử bằng server thật
- `PYTHONPATH=. .venv/bin/python scripts/seed_services.py` (nạp danh mục mới), rồi
  `.venv/bin/python -m uvicorn main:app --port 8000` (không `--reload`: sửa code thì khởi động lại).
- Chat qua Socket.IO: `static/socketio_test.html`, hoặc hàm `chat()` trong `scripts/live_e2e.py`
  (đăng nhập `POST /api/v1/auth/login`, emit `send_message`, đợi `complete`). Tài khoản: RUNBOOK mục 5.
- Log guard: tìm `guard_rejected` / `guard_violation` trong log server (có `codes`, câu bot bị loại).

### Để sau
- Đặt nhiều lịch một tin + giữ chỗ (đợt B, spec cũ `git show 2a26e28:docs/superpowers/specs/2026-11-08-multi-booking-holds-design.md`, phải viết lại); hai lịch một tin bị gộp, dời lịch hỏi lại giờ (eval 21/11).
- Đợt 2–3 của `docs/2026-11-18-bugfix-approach.md`: cố định đồng hồ cho test `test_shop_info`, câu mẫu "Dạ … ạ. Dạ …", "15h30" bị cắt. (`TEST_DB_NAME`, SEC-01, PyJWT: xong 29/12.)
- **Ghi chú tiệm cho câu hỏi chen không có dữ liệu** (chủ dự án chốt 23/11, làm **sau** plan 23/11; DB chủ dự án thiết kế sau, chưa có spec): bản đang chạy cứng khi khách hỏi chen chuyện tiệm ngoài giờ mở cửa (để xe, địa chỉ, thanh toán) hoặc hỏi về dịch vụ ngoài giá / số phút (mô tả, "có nối mi không"), vì `app/models/shop.py` chỉ có giờ / ngày nghỉ / bận-rảnh, `app/models/service.py` chỉ có tên / giá / phút, và validator loại mọi giờ / giá ngoài dữ kiện lượt. Chọn **phương án A**: chủ tiệm viết một ô "Thông tin tiệm" + mô tả ngắn từng dịch vụ ở trang admin; bot đọc mỗi lượt và trả lời từ đó; guard coi giờ / giá trong ghi chú là hợp lệ; ghi chú không có thì bot nói thật "em chưa rõ" kèm số tiệm rồi vẫn nhắc câu đang dở; dịch vụ không có trong danh mục thì nói "tiệm chưa có" thay vì hỏi lại "dịch vụ nào". Đã loại: danh sách hỏi–đáp có tìm kiếm (thừa với tiệm nhỏ), cho bot tự trả lời bằng hiểu biết chung (bịa chuyện tiệm, code không kiểm được). Spec / plan 23/11 đã đổi ví dụ và kịch bản eval "chỗ để xe" sang câu chen có dữ liệu (`455b91a`); "chỗ để xe" để dành cho đợt này.
- Ý tưởng chưa duyệt: khai intent chung + guard kiểm đủ intent; từ Hachimi (`agentbox-eco-system`): một chỗ duy nhất cắt context, nén theo mục cố định ở ngưỡng 80%, đặt khối bối cảnh sau lịch sử để giữ prompt cache (đụng bẫy 9); thử nghiệm một agent duy nhất; nâng `langchain` 1.4.6 → 1.5.x sau khi xong đợt lớn.
- Kịch bản eval "khách trả lời sau 15 phút" cần khoá đồng hồ trong `evals/scenarios.py`.
- Điểm nhỏ hoãn từ đợt guard 14/11: dòng `minor (deferred)` trong sổ `.superpowers/sdd/2026-11-14-guard-rebuild/progress.md`.

### Đã xây khác plan — đợt dựng lại subagents / guard 8–15/11 (chi tiết trong sổ)

- **R5** agent Đặt lịch có thêm tool `remember_next_request(iso)` để ghi rõ yêu cầu lịch kế ("3h và
  4h"), iso phải trùng kết quả `parse_time`; code không đoán "A hoặc B" thành hai lịch.
- ~~**R8/R9** guard "bảo lãnh" lịch sắp tới cho câu "đã đặt X"~~ — **đã xoá** cùng `claim` trong đợt
  dựng lại guard 14/11 (validator chỉ dùng dữ kiện, không đọc nghĩa câu).
- **R11** nén lịch sử: trigger AND `{tokens ≥ salon_summary_trigger_tokens, messages ≥ keep + 20}` để
  không tóm tắt lại ở mỗi lần gọi model; config kiểm `keep ≥ 2*tool + model + 2`.
- **R12** câu mẫu hỏi câu của phiên nào thì giữ phiên đó mở (không đóng như các phiên khác của lượt).
- ~~**R13** `run_turn` ghi `users.self_address` từ câu khách tự xưng~~ — **đã thay** (14/11): chỉ tool
  Orchestrator `remember_address` ghi `self_address`; code không quét chữ khách.
- **R14** lượt bấm nút có lịch kế bị cắt ngang thì bỏ đánh dấu "đã báo" để R0 báo lại.
- **R16** dịch vụ: chỉ dịch vụ khách **thật sự chọn** (`ServiceFact.identified`) mới là "đã biết"; luật
  `service_unclear` / `service_required` kiểm trong `propose_appointment` **chỉ cho lịch mới** — dời /
  huỷ / xem lịch không bị chặn, dời không kèm dịch vụ giữ thời lượng cũ.
- Khác: R1 `AppointmentDetail` (REST) tách tên khỏi `AppointmentView`; R4 `LedgerReader` Protocol ở
  `shared/`; R6/R7 câu mẫu khi từ chối đề xuất huỷ / `not_approvable`; R10 hàng rào prompt chỉ bắt
  "Address" ở prompt Orchestrator; R15 câu mẫu nút bấm kèm câu hỏi đề xuất mới khi Orchestrator lỗi.

### Kiến trúc đã dựng (tóm tắt spec — xem chi tiết ở `docs/architech-agent.md`)

> Mô tả **code đang chạy** (`henry/develop`). Thiết kế 23/11 (mục Trạng thái) sẽ đổi: phiên chờ 30 phút,
> `hold_slot` + bộ ghép thay `propose_appointment`, guard `agent_pending` + ép tool, khung lịch cố định.

- **4 agent**: Orchestrator (`create_agent` + checkpointer Mongo, thread `conversation_id`) gọi 3
  agent con như tool: Đặt lịch, Thông tin tiệm, **Dịch vụ & giá** (mới). Agent con không trạng thái,
  dựng lại mỗi lần gọi; Orchestrator gọi chúng nhiều lần trong một lượt (vòng lặp).
- **Phiên chờ**: agent con thiếu thông tin thì trả câu hỏi; phiên (việc đang dở + dữ kiện code trích
  từ tool) nằm trong collection Mongo `waiting_sessions` qua `WaitingSessionService`, không trong
  state graph; lượt sau làm tiếp. Hỏi chuyện khác → phiên vẫn chờ; đổi ý →
  phiên bị thay; hết hạn 10 phút (tính lại mỗi lần hỏi câu mới).
- **Không dùng `interrupt()`**, không stream. Câu trả lời = AIMessage cuối của Orchestrator, qua guard
  (code, `after_model`) rồi mới tới khách.
- **Lịch dài theo dịch vụ** (`service_ids` → thời lượng do `ProposalService` tự tính từ collection
  `services`; không có dịch vụ thì dùng `booking_slot_minutes`). Danh mục dịch vụ tạm là mock; file
  Excel thật chủ dự án gửi sau.
- **Gói mới `app/agents/salon/`**, chia theo vai trò: `turn/` (một lượt: `run_turn`, event, ledger),
  `orchestrator/` (agent, prompt, state, tool, `decide.py` = cổng ghi, `middleware/`), `subagents/`
  (`dispatch.py` + mỗi agent một thư mục `agent.py · tools.py · prompt.py`), `guard/`, `memory/`,
  `shared/` (không import thư mục nào khác); test xếp theo đúng cây `tests/salon/…`. Không import gì
  từ gói cũ. Mang sang duy nhất: `timeparse.py` (bỏ
  phụ thuộc `tokens`, `part_of_day` thành enum) và các hàm quét dữ kiện của `tokens.py` vào
  `text_scan.py` (`words`, `digits_in`, `split_sentences`, `scan_spoken_clocks`,
  `scan_times`, `scan_day_offsets`, `scan_weekdays`, cộng `scan_money` thêm sau) — chúng là code
  **kiểm lại** LLM (veto, guard, lọc memory), Orchestrator suy luận không thay được. Gói mới 0 regex.
  (`split_clauses` mang sang cùng đợt nhưng hết người gọi trong `app/` sau Task 8 của đợt guard
  14/11 nên đã xoá — quyết định 21 "không dùng thì xoá".)
- **Tool per agent** (`appointment_task`, `shop_info_task`, `service_task`, cộng `decide_pending`),
  ba tool giao việc dùng chung một hàm điều phối nội bộ. Không single dispatch, **không
  `create_deep_agent`** (kiến trúc = `create_agent` + mẫu Subagents + memory của LangGraph).
- **Bộ nhớ** theo LangGraph "Add memory": ngắn hạn = checkpointer theo thread (cắt khi gửi model,
  `RemoveMessage`, `SummarizationMiddleware` thay `digest`/`slots`); dài hạn = `MongoDBStore`
  namespace `("memories", user_id)`, 3 mục `preferences` / `notes` / `last_visit` (thay dòng "Lần
  trước" đã mất), do một **bước gom** ghi ở lượt đầu của cuộc trò chuyện mới (mỗi ngày VN một cuộc), in vào khối bối cảnh dưới nhãn dữ
  liệu. Không tìm kiếm ngữ nghĩa (Mongo không có `mongot`).
- **Guard câu cuối** (code, `after_model`): nhận vơ, giờ bịa, giá ngoài khoảng, thiếu điều bắt buộc,
  xưng hô, lặp câu, lọt tên tool. Sai → xoá câu khỏi state, viết lại 1 lần → câu mẫu code. Trần dùng
  `exit_behavior="error"` để câu tiếng Anh của thư viện không lọt ra khách.

### Quyết định chủ dự án — đừng mở lại

1. **Subagents** (một agent chính điều phối, agent con là tool), không Handoffs (agent con sẽ tự nói
   với khách), không Router làm lõi (không trạng thái, docs không khuyên cho hội thoại nhiều lượt).
   Router bằng code chỉ ở cửa vào: nút bấm đi thẳng `apply_decision`.
   **Không ngoại lệ (vòng 3, 23/11 — spec `2026-11-23-agent-loop-design.md` quyết định 2):** các ngoại lệ ép
   `tool_choice` từng đề ra (`booking_pending` của Đợt 1; ép gọi agent có việc dở của vòng 1–2) **đã bỏ**, chưa cái
   nào được code. Việc dở chỉ được nhắc lại trong câu trả lời (tối đa 2 lần).
2. Bám sát docs LangChain; chỉ tự viết phần docs không lo.
3. Thêm agent **Dịch vụ & giá**; Hồ sơ khách / Hỏi đáp chính sách / Chuyển cho chủ tiệm để sau, và
   nếu làm thì là tool của agent đã có, không phải agent mới.
4. Giữ **transaction Mongo** (replica set 1 node `rs0`); duyệt đề xuất và ghi `salon_turns` trong
   một transaction.
5. Guard sự thật **bằng code**, không LLM giám khảo.
6. Bỏ cơ chế "3 lượt không tiến triển → mời gọi tiệm"; câu "gọi tiệm" chỉ dùng khi ghi lịch thất bại.
7. **Không chạy Azure thật khi chưa hỏi** (benchmark, live run, probe). Kiểm bằng test case, model giả.
8. Gọi khách **"anh chị"** là chủ ý (mục Xưng hô).
9. **Đập đi xây lại** tầng agent, không dùng lại code agent sẵn có, xoá tuỳ ý (08/11). Giữ `app/services`,
   models, repositories, REST, Telegram, frontend, `app/core`.
10. **Tool per agent**, không single dispatch; **không `create_deep_agent`**.
11. Nén lịch sử bằng **`SummarizationMiddleware`**; bộ nhớ theo **LangGraph "Add memory"** (checkpointer
    + `MongoDBStore`), không theo Deep Agents memory.
12. Tiệm phục vụ **từng khách một** (lịch nhuộm 2 tiếng chặn cả khách làm móng). **Đổi 23/11 (chưa code):**
    mọi lịch chiếm khung cố định `booking_slot_minutes` (60); thời lượng dịch vụ chỉ là ước lượng báo khách —
    lịch 12:00 chiếm 12:00–13:00, khách sau đặt 13:00 được dù dịch vụ dài hơn (quyết định 22).
13. Bot **được nói một con số nằm trong khoảng giá** của danh mục.
14. Khách đã nhắc dịch vụ mà chưa rõ loại → **hỏi rõ, không đề xuất** (`service_unclear`). Từ thiết kế 23/11:
    luật này do **code** (bộ ghép) giữ, không còn trong tool của Agent Đặt lịch.
15. **Không có tiêu chí độ trễ**.
16. **Hiện các bước của agent con** cho khách, nhãn tiếng Việt, không tên tool kỹ thuật.
17. **Giữ `veto`** (4 luật code chỉ hạ nhãn `decide_pending`, quét giờ / ngày / thứ trong câu khách)
    dù Orchestrator có reasoning (08/11): reasoning không đúng 100% (chính lần chạy thật 08/11 còn sai),
    không chống được chữ khách cố tình lừa, và veto sai thì chỉ hỏi lại một câu, còn nhãn `approve`
    sai thì ghi nhầm lịch. Vẫn cho khách xác nhận bằng chữ, không chỉ bằng nút.
18. **`docs/architech-agent.md` là kiến trúc đích** (08/11); `AGENTS.md` đã xoá (09/11), đừng tạo lại.
    Theo đó: một đường `apply_decision` cho nút và chữ (chữ qua Decision Gate = `veto` + kiểm đề xuất);
    guard từ chối câu cuối khi đề xuất chờ chưa được quyết (`pending_undecided`); lần viết lại không có
    tool; tool huỷ tên `propose_cancel`; human-in-the-loop = xác nhận đề xuất qua hai lượt, không `interrupt()`.
19. **Phiên chờ ở Mongo, thread là cuộc trò chuyện** (09/11, sau spike `interrupt()`): phiên chờ là
    collection `waiting_sessions` cạnh `proposals`; agent con không bao giờ `checkpointer=True`.
    `thread_id = conversation_id` (collection `conversation_threads`), mỗi ngày VN một cuộc mới.
20. **Nút bấm là API bằng code** (09/11): bấm Đồng ý / Không thì code duyệt và trả câu báo, không gọi
    model. Chỉ khi khách nói hai lịch trong một tin, bấm Đồng ý lịch đầu thì Orchestrator đề xuất lịch kế
    và khách bấm nút lần nữa.
21. **Không dùng thì xoá** (10/11): code, setting, helper, test không còn ai gọi thì xoá, kể cả dữ liệu
    Mongo cũ. Đã xoá: `orch_turn_timeout_seconds` (gói mới không có trần cả lượt, chỉ trần Orchestrator
    `orch_orchestrate_timeout_seconds`), provider Anthropic/Gemini (luồng chat chưa từng hỗ trợ),
    `api_key` / `verify_api_key`, các helper không ai gọi.

22. **Thiết kế vòng hỏi – gọi agent** (23/11, chưa code): Orchestrator chọn agent; agent còn việc dở luôn được
    gọi lại (guard ép); hỏi gộp một câu; thêm `not_applicable` (agent có việc dở không được trả).
23. **Agent Đặt lịch không phụ thuộc agent Dịch vụ** (23/11): chỉ đọc giờ và `hold_slot`; **code tạo đề xuất**
    đặt / dời (bộ ghép), agent chỉ tạo đề xuất huỷ. Mỗi agent chỉ biết thứ nó cần.
24. **Khung lịch cố định** (23/11): xem quyết định 12. Thẻ lịch của khách và Telegram hiện "dự kiến khoảng X";
    dịch vụ dài vẫn đặt được vào giờ cuối ngày.
25. **Hạn 30 phút** cho cả phiên chờ và đề xuất (23/11). Quá hạn thì hết; bot không tự nhắc lại.
26. **Khách thôi** → tool `close_task`; **hỏi 2 lần khách lờ** → thôi ép, rồi đóng việc dở (23/11).
27. **Dịch vụ Orchestrator truyền khác dịch vụ đã lưu** chỉ thắng khi chính lượt đó agent Dịch vụ vừa chốt đúng
    nó; không thì giữ dịch vụ cũ + log (23/11; chặn lại lỗi live run 4).
28. Chấp nhận lọt: có đề xuất chờ, khách đổi giờ, model gắn `none` / `reject` → "đã đổi" có thể lọt; đo bằng
    eval, **không** cho `veto` nâng nhãn (quyết định 17 giữ).
29. Đề xuất hết hạn **không** mở lại việc dở; ghi lịch `failed` mở lại một lần, `not_approvable` thì không.

## Chốt cứng — đừng mở lại

| Chủ đề | Chốt | Vì sao |
|---|---|---|
| Khung agent | **LangChain v1 `create_agent` + LangGraph**, không AutoGen | Middleware, checkpointer, subagent tường minh |
| Ghi lịch | **Agent không có tool ghi, cũng không huỷ ngay** (kể cả bọc HITL). `propose_appointment` / `cancel_appointment` chỉ tạo **đề xuất** trong `proposals`. Chỉ `ProposalService.approve` ghi, và trong `app/agents/` chỉ `orchestrator/decide.py::apply_decision` gọi nó (nút bấm cũng qua đó). `approve` kiểm: đúng chủ, còn hạn 10 phút, tạo trước lượt duyệt, một lần duy nhất, lịch đích của dời/huỷ chưa đổi, dịch vụ của lịch đặt/dời chưa bị tắt (đọc thẳng Mongo; bị tắt thì từ chối và báo khách chọn dịch vụ khác). | Khách luôn có một bước đồng ý; giá trị lấy từ DB, không từ chữ model gõ lại. `tests/test_write_fence.py` canh |
| Câu trả lời | **Mọi câu qua guard code trước khi tới khách**; viết lại tối đa 1 lần; vẫn sai thì câu mẫu code | Prompt không chặn được nhận vơ / bịa giờ |
| Memory | **Theo LangGraph "Add memory"** (chủ dự án 08/11): ngắn hạn = checkpointer theo thread + `SummarizationMiddleware`; dài hạn = `MongoDBStore` namespace `("memories", user_id)`, 3 mục cố định, do bước gom (code + một lời gọi model nhỏ có schema) ghi ở lượt đầu của cuộc trò chuyện mới. **Không vector / embedding** | Mỗi khách chỉ vài mục nên đọc hết namespace; vector cần `mongot` / Atlas và tốn gọi embedding. Không Postgres, namespace theo khách nên không lộ chéo. Memory không chứa giờ / giá / id / mệnh lệnh; hồ sơ do code dựng (`self_address`, `staff_note`) vẫn nằm ngoài memory |
| Phiên hội thoại | **Một cuộc trò chuyện mỗi ngày VN** (chủ dự án 09/11). `thread_id = conversation_id`, bản ghi trong `conversation_threads` do `ConversationThreadService.current` chọn: tiếp cuộc cũ nếu cùng ngày VN hoặc lượt trước cách chưa tới 30 phút (đáp lúc 00:01 câu hỏi lúc 23:58), không thì mở cuộc mới trỏ `previous_id` về cuộc cũ. Nhật ký hiển thị nằm ở `conversation_days`, một document mỗi khách mỗi ngày (xem mục "Lịch sử chat theo ngày" dưới). | Id riêng cho mỗi cuộc: Langfuse nhóm trace theo cuộc, bước gom memory biết chắc cuộc trước là cuộc nào |
| Phiên chờ | **Collection Mongo `waiting_sessions`** qua `WaitingSessionService`, mỗi khách một phiên mỗi agent con, hết hạn 10 phút kiểm lúc đọc. **Không** `interrupt()`, không trong state graph | Spike 09/11: resume bằng câu chuyện khác làm sai câu trả lời và mất câu hỏi; tin thường lúc graph treo làm Azure trả 400 và hỏng thread; câu hỏi của `interrupt()` không qua guard |
| Checkpoint | **Không phải nguồn sự thật** cho lịch / đề xuất (TTL xoá được) | Lịch và đề xuất luôn đọc lại từ DB |
| Lúc ghi checkpoint | **Chỉ khi kết thúc lượt** (`CHECKPOINT_DURABILITY = "exit"`, chủ dự án 31/12): xong, lỗi hoặc dừng chờ khách xác nhận. App sập giữa lượt thì khách gửi lại, lượt chạy lại từ đầu | Lượt đặt lịch ghi 79 → 2 lần, dữ liệu checkpoint ít hơn khoảng 22 lần. Nâng cấp LangGraph phải chạy lại `test_process_crash.py` và `test_checkpoint_writes.py` |
| Kênh chủ tiệm | **Telegram**, không Zalo OA, không SMS | Bot API miễn phí, không khung 48h |
| Bot Telegram | **Không có AI**, 4 nút | Tất định, không tốn token |
| Số worker | **Đúng 1** | Telegram chỉ cho một `getUpdates` mỗi token |
| Cấu hình | **Chỉ đọc file `.env`** | Biến môi trường từ dự án khác âm thầm đè lên |
| Redis | **Bật sẵn trong Docker** (compose dev), không bao giờ fail-hard; Mongo là nguồn sự thật. Nhớ danh mục dịch vụ + giờ mở cửa 10 phút, bận/rảnh 30 giây (mỗi khoá theo tên database), trí nhớ dài hạn từng khách 30 phút, bộ đếm lời gọi AI theo cửa sổ cố định 1 giờ. Lỗi liên tiếp (≥3 lần, trải dài ≥2 giây) thì bỏ qua Redis 30 giây rồi thử lại; ping lúc khởi động lỗi cũng chỉ bắt đầu 30 giây đó, không tắt hẳn tới lúc restart. Một tiến trình mới không tin bất kỳ giá trị nào còn nằm trong Redis, kể cả trí nhớ khách — mỗi khoá tự nạp lại từ MongoDB ở lần đọc đầu tiên | Bớt số lệnh Mongo mỗi lượt chat mà vẫn không lỗi lượt khi Redis hỏng; ghi lịch luôn đọc thẳng Mongo |
| Quan sát | **Langfuse tự dựng**, compose riêng | Dữ liệu khách không ra khỏi máy |
| Tool | **Chỉ trả dữ kiện JSON, không viết câu, không ra lệnh** | Câu là việc của model; mốc giờ trả cả `iso` lẫn `spoken` |
| Ghi Mongo | **Không gộp** các `update_one` mỗi lượt bằng closure | Ghi qua state phải tường minh (giá trị trả về / `Command(update=...)`) |

## Xưng hô — chốt 2026-08-23, siết 2026-09-19

**Lễ tân xưng "em", gọi khách "anh"/"chị".** Cách gọi do **code** quyết, theo thứ tự:
`users.self_address` (khách tự xưng) → tiền tố tên admin gõ (`derive_address`, từ 15/11: tiền tố
anh/chị/cô/chú/bác/ông/bà giữ đúng cách gọi đó, "Cô Lan" → "cô Lan"; lúc khởi động seed các khách
chưa có `self_address` và một migration một lần đổi "anh"/"chị" cũ của tên "Cô …", "Chú …"… sang
đúng tiền tố) → **"anh chị"**. Không hỏi model, không đoán từ tên đầy đủ ("Nguyễn Thị Lan").
Từ 14/11, `users.self_address` được ghi bằng tool Orchestrator `remember_address(form)`, chỉ gọi khi
**khách tự nói** cách xưng của mình (`detect_self_address` quét regex cũ đã xoá) — mô hình vẫn không
được đoán, chỉ ghi lại lời khách tự xưng. Khách tự xưng khác dòng `Address` thì lời khách thắng
(prompt bảo gọi `remember_address`).

**Không viết sẵn "con", "cô", "chú", "bác" ở bất kỳ đâu khách thấy** — prompt, câu lỗi, câu hết
phiên, chuỗi frontend. "con" chỉ đi với cô/chú/bác; ghép với anh/chị là sai tiếng Việt. Cô/chú/bác/
ông/bà chỉ tới khách qua dòng `Address` (khách tự xưng hoặc tiền tố admin gõ), không bao giờ là chữ
cố định.

**Tên không cho biết giới tính thì nói đúng "anh chị" — cấm đoán.** Từng chạy thật: cùng một khách bị
gọi "Chị ơi" hai lượt đầu rồi "Anh chị ơi" từ lượt 3. Hàng rào: `tests/test_prompts.py`.

## Bẫy — đã trả giá, đừng "sửa cho gọn"

**Dữ liệu**

1. Unique index trên `slot_keys` phải **partial** (`{status: "booked"}`), không sparse — Mongo đánh
   mảng rỗng thành `undefined`, huỷ lịch thứ hai là `E11000`. Huỷ chỉ lật `status`.
2. `DuplicateKeyError` là **lớp con** của `PyMongoError` — repository đổi thành `SlotTakenError`
   trước, không thì khách trùng giờ thấy "máy đang hỏng".
3. Mongo chạy replica set 1 node (cần cho transaction); **mọi URI cần `?directConnection=true`**
   (`.env`, test, scripts), thiếu là treo ở chọn server.
4. TTL index của Mongo chạy mỗi 60 giây và có thể trễ hơn — **hết hạn phải kiểm bằng code lúc đọc**
   (đề xuất, phiên chờ); TTL chỉ để dọn rác.

**Langfuse**

5. v3+ đặt credential ở `Langfuse(...)`, **không** ở `CallbackHandler()` — truyền vào handler là
   `TypeError` bị nuốt, mất sạch trace.
6. Danh tính qua metadata `langfuse_user_id` / `langfuse_session_id`.
7. Cần gói `langchain` đầy đủ (không chỉ `langchain-core`) và model definition khớp tên model.

**Agent** — *nhiều lỗi dưới đây không làm test nào đỏ vì fail-soft nuốt bằng chứng.*

8. Khối bối cảnh **phải nói hôm nay là ngày nào, ở dòng đầu** — thiếu thì model đặt lệch cả năm mà
   chuỗi ISO vẫn hợp lệ.
9. Khối bối cảnh **không nằm trong system prompt** (đổi mỗi lượt, cache không bao giờ trúng); đặt
   ngay sau system prompt. Thứ tự này từng bị code làm ngược và có test khoá cái sai lại.
10. Gói cũ chỉ cho tag `respond` stream tới khách — lọt tag khác là JSON chạy ngang màn hình. Gói
    `salon/` **không stream gì cả**: Socket.IO không còn sự kiện `token`, câu tới khách chỉ đi qua
    `complete` sau khi guard duyệt.
11. Cạnh tools→END của `create_agent` xét theo **tên** tool, bỏ qua `ToolMessage.status` — một tool
    `return_direct` bị guard từ chối vẫn kết thúc lượt. Đừng dùng `return_direct` cho tool kết thúc.
12. Nhiều tool call cùng vòng chạy trong **cùng một superstep**, đọc cùng snapshot; khoá state nào
    nhiều call có thể ghi thì **phải có reducer**, không thì `InvalidUpdateError` hoặc đếm thiếu.
13. Mỗi tool call phải có **đúng một** ToolMessage đi sau trước lần gọi model kế tiếp, không thì API
    trả 400 (`INVALID_TOOL_RESULTS`). Cẩn thận khi tự dựng / gọi lại lịch sử.
14. Structured output của agent con: **schema hẹp theo việc** (`ToolStrategy`). Union rộng làm model
    chọn sai kiểu (đo Azure: sai 5/8 lần).
15. `interrupt()` khi resume **chạy lại cả node từ đầu**; agent `checkpointer=False` thì không có
    interrupt. Gọi agent con bên trong tool thì interrupt dừng cả lượt ngay tại agent con. Spike 09/11
    (Azure thật) thấy thêm: tin thường gửi lúc graph đang treo để lại tool call không có ToolMessage,
    Azure trả 400 và thread hỏng (`docs/architech-agent.md` luật 7).
16. Agent con báo `proposal_id` / giờ / giá thì **code đối chiếu với ToolMessage và DB**, không tin
    chữ model.

**Prompt**

17. **Prompt tự bảo model lặp thì model sẽ lặp.** Prompt viết bằng **tiếng Anh**.
18. **Không câu mẫu tiếng Việt trong prompt và docstring tool.** Luật *định dạng* (viết giờ thế nào)
    có lợi; ví dụ cho luật *phân loại* có hại — biến ranh giới ngữ nghĩa thành so khớp từ. Luật định
    dạng tham chiếu đầu ra của tool.
19. **Prompt chặt hơn khuếch đại cả luật viết ẩu** — "gọi tool NGAY" từng thành lỗ hổng quyền riêng
    tư khi model tuân thủ sát chữ.
20. **`pytest` không bắt được lỗi hội thoại.** Đổi prompt / luồng thì phải đọc transcript chạy thật
    (hỏi chủ dự án trước khi chạy Azure). Rubric chấm điểm bão hoà, đọc tay mới là bằng chứng.
21. **Không từ điển từ khoá ý định.** Từng có bộ từ phủ định khiến khách không bao giờ huỷ được ("ừ
    huỷ đi" là đồng ý). Code chỉ được quét *dữ kiện* (giờ, ngày, thứ), không quét ý định. Regex có
    ngân sách, `tests/test_regex_budget.py` canh.

**Nghiệp vụ**

22. **Dời lịch không phải đặt thêm.** `propose_appointment` nhận `replaces_appointment_id`; duyệt thì
    `AppointmentService.reschedule` **đặt mới trước, huỷ cũ sau** (đặt hụt thì khách vẫn còn lịch
    cũ). Ngoại lệ: giờ mới chồng lên chính lịch cũ thì nhả cũ trước, sau khi đã kiểm quá khứ / giờ mở
    cửa. Đề xuất dời / huỷ chụp lịch đích (`target_snapshot`); lúc duyệt mà lịch đã đổi qua REST /
    Telegram thì không duyệt.
23. **Id để dời / huỷ lấy từ khối bối cảnh** (dòng "Lịch sắp tới", dựng từ DB mỗi lượt), enum id dựng
    lại mỗi lượt — model không nhắm được lịch không phải của khách.
24. **Tóm tắt hội thoại chỉ ghi diễn biến, không ghi trạng thái lịch — khối bối cảnh thắng.** Slots do
    LLM sinh luôn thua khối bối cảnh; không đường code nào đặt / dời / huỷ dựa trên chúng.
25. Mọi chữ tự do của khách chảy vào khối bối cảnh (`full_name`, `note`) đi qua
    `app/core/text.py::single_line`, và câu khách luôn nằm **sau nhãn untrusted**.

**Telegram**

26. Trả `answerCallbackQuery` **trước** khi làm việc — callback hết hạn 10 giây, chậm là chủ tiệm
    bấm lại và đặt bận hai lần.
27. `get_updates` phải **ném lỗi ra ngoài** — nuốt thì mạng đứt trông y hệt "không có tin mới".

**Frontend**

28. Hết giờ bận **không có sự kiện nào từ server** — `useShopStatus` đặt `setTimeout` theo
    `minutes_left`. `socket.io-client` **gộp kết nối theo URL** — phải `acquireSocket()` /
    `releaseSocket()` đếm tham chiếu.

## Ràng buộc giao diện — không được phá

Khách bấm điện thoại ngoài đường hoặc trong tiệm ồn. Đây không phải thẩm mỹ.

- Cỡ chữ nền **19px**, nút cao tối thiểu **56px**, rộng hết chiều ngang.
- Tương phản tối thiểu **4.5:1**. Dùng `#0369A1`, `#047857`, `#B91C1C`. **Không** dùng `#0284C7`
  (4.10) hay `#059669` (3.77) cho chữ.
- Font **Be Vietnam Pro** (Atkinson Hyperlegible không có bộ ký tự tiếng Việt).
- Mọi trạng thái diễn đạt **bằng chữ**, không chỉ bằng màu.
- **Không hiện tên tool kỹ thuật** cho khách: `find_free_slots` → "Đang xem lịch trống…".
- Nút Đồng ý / Không: xếp dọc, rộng hết ngang, khoá khi mất mạng, chỉ hiện cho đề xuất đang chờ.
- Huỷ lịch phải qua một bước xác nhận **tại chỗ**, không modal.
- Thời gian hiển thị bằng **mốc**, không bằng khoảng: "xong lúc 3 giờ rưỡi chiều", không "còn 30
  phút" — kể cả câu của AI, vì câu đó nằm lại trong lịch sử chat.
- Access token giữ **trong bộ nhớ**, không `localStorage`. Gọi `/api/v1/auth/*` phải
  `credentials: "include"`.
- `complete.answer` **thay** chữ đang hiện (không append) — tầng gác dựa vào điều này.

## Bảo mật — đã rà 2026-08-15 và trong `docs/ARCH_SECURITY_REVIEW.md`

- **Kiểm hạn mức đăng nhập TRƯỚC khi so mật khẩu** — `RateLimitService` tách `check()` và `hit()`.
  Đăng nhập dùng `reserve()` / `release()`: giữ chỗ trước, quá trần thì xoá dấu vừa giữ và chặn, đúng mật khẩu thì trả
  lại. Đếm trước rồi mới ghi thì nhiều request song song đều thấy bộ đếm trống và đều được đoán.
- **`token_version` là số đếm, không phải mốc thời gian.** Đổi mật khẩu phải xoá **mọi** refresh
  token.
- **Refresh token đi bằng cookie `HttpOnly`**, chuỗi ngẫu nhiên (không JWT), chỉ lưu hash SHA-256, có
  **ân hạn 30 giây**.
- Quên mật khẩu: không còn đường công khai chỉ cần SĐT; xem mục "Gói vá bảo mật prod" ngay dưới.

### Gói vá bảo mật prod — chốt 13/12/2026 (spec duyệt 28/12/2026, code xong 29/12/2026)

Spec `docs/superpowers/specs/2026-12-13-prod-security-hardening-design.md` .
Các nhóm: chặn reset admin + khôi phục, phiên Socket.IO (SEC-01), kiểm cấu
hình prod + tắt endpoint debug, Docker / proxy / seed / `create_admin.py`.

Chủ dự án đã quyết — đừng mở lại:

- **Khách quên mật khẩu thì chỉ chủ tiệm cấp mật khẩu mới** (chốt 28/12/2026, thay quyết định 13/12 "giữ công khai"):
  nút ở màn Khách hàng, endpoint chỉ admin gọi được; đóng hẳn `POST /auth/reset-password`. Đã xét và loại: OTP qua
  Firebase, OTP qua Zalo ZNS.
- **Máy quen có bộ đếm đăng nhập riêng** (chốt 28/12/2026, cho cả khách lẫn chủ tiệm): cookie `known_device`,
  để kẻ biết SĐT không nhập sai liên tục mà khoá được chủ của số đó.
- **nginx tách sang gói hạ tầng riêng**, cùng `docker-compose.prod.yml`, HTTPS và sao lưu Mongo (chốt 28/12/2026).
- **Admin có endpoint riêng** (`POST /auth/admin/reset-password`, ẩn khỏi OpenAPI): SĐT + **mã khôi phục cố định 6
  số** + mật khẩu mới. **Sai tối đa 3 lần thì khoá mã**; DB **chỉ lưu hash** của mã. Mọi nhánh hỏng trả cùng một
  câu 404. Mã cấp lúc tạo admin, cấp lại bằng `scripts/create_admin.py` qua SSH; không làm lệnh Telegram. Đã xét và
  loại: mã từ app Authenticator (chủ tiệm lớn tuổi), mã gửi qua Telegram (Telegram phải là tuỳ chọn), admin thứ
  hai cấp lại, chỉ dùng script qua SSH.
- **Socket.IO kiểm lại phiên ở mỗi event**, kể cả hạn `exp` của token trên socket đang mở. Phiên không hợp lệ thì
  server **chỉ ngắt, KHÔNG emit `error`**: `useAgentStream.ts` xoá tin đang chờ khi nhận `error`, còn bị ngắt thì
  nó tự gửi lại đúng tin đó sau khi nối lại. `frontend/src/lib/socket.ts` được sửa để tự xoay token và nối lại khi
  server chủ động ngắt (không có bước này thì chat đứng sau `JWT_EXPIRE_MINUTES`).
- **Trước khi báo lịch cho chủ tiệm chỉ kiểm socket trong room `admins`**, không quét mọi socket: khách đang chat dở
  không bị ngắt. Socket chủ tiệm hết hạn bị ngắt trước khi phát nên lỡ thông báo đó; `useAdminFeed.ts` tải lại lịch mỗi
  lần nối lại để bù.
- **Nâng uvicorn**: bản 0.24.0 chỉ so khớp chuỗi IP nên dải CIDR trong `--forwarded-allow-ips` không có tác dụng.
  Không bao giờ dùng `*`.

Form "Tôi là chủ tiệm, quên mật khẩu" trên `LoginScreen.tsx`: chủ dự án đã chốt 28/12/2026. Lúc lên prod: admin có sẵn chưa có mã 6 số cho tới khi được cấp; cổng 8000 không được mở thẳng ra
internet vì dải IP private được tin làm proxy.
- Tiêm prompt qua tên / ghi chú: bán kính thiệt hại chỉ là câu trả lời cho **chính khách đó**; vẫn giữ
  `single_line` + nhãn untrusted.

## Lịch sử chat theo ngày — chốt 29/12/2026 (spec duyệt 29/12/2026, code xong 30/12/2026)

Spec `docs/superpowers/specs/2026-12-29-chat-history-by-day-design.md`. Nhật
ký hiển thị chuyển từ `conversations` (một document mỗi khách, có thể chạm
trần 16 MB và hỏng chat của khách đó) sang `conversation_days` (một document
mỗi khách mỗi ngày Việt Nam). Script `scripts/migrate_conversation_days.py`
chuyển dữ liệu cũ, cách chạy xem `RUNBOOK.md`. App từ chối khởi động nếu còn
tin ở `conversations` chưa chuyển, hoặc bản app cũ ghi thêm sau khi đã chuyển.
`conversations` giữ nguyên làm bản dự phòng, xoá bằng tay sau khoảng 30 ngày
khi chủ dự án đồng ý. **Chưa lên prod** — còn chờ gói hạ tầng ở
`PROD_CHECKLIST.md`.

## Việc còn dở ngoài spec dựng lại

- **Trước khi mở cho khách thật**: tách compose prod,
  sao lưu Mongo, HTTPS, CI — ở `PROD_CHECKLIST.md`.
- Lỗi giờ "15h30" bị cắt về 15:00 (g06) chưa có task.
- `slot_unavailable` vẫn gộp ba nguyên nhân (tiệm nghỉ, ngoài giờ, giờ quá khứ); `already_yours` đã
  tách riêng.
- Test DB không chịu được hai `pytest` song song (chung `chatbot_test_db`) — chạy một lần một.
- `scripts/terminal_chat.py` (untracked, của chủ dự án, không được sửa thay) — vẫn import gói
  `booking_graph` đã xoá nên đang hỏng; Task 16 (chuyển Socket.IO + xoá `app/agents/booking/`) đã
  xong, chủ dự án tự đổi sang `app.agents.salon` khi cần dùng lại script này.
