# Runbook — chạy và dùng dự án

Sổ tay thao tác cho người mới vào máy: dựng môi trường, chạy app, đăng nhập bằng
tài khoản test, xem trace. Phần *tại sao* nằm ở [`CONTEXT.md`](CONTEXT.md); file
này chỉ trả lời *gõ gì*.

## 1. Yêu cầu

- Python 3.12 (`.venv` trong repo dựng bằng [uv](https://docs.astral.sh/uv/))
- Docker + Docker Compose
- Một Azure OpenAI deployment (không có thì app vẫn chạy, chỉ phần chat AI hỏng)

## 2. Dựng lần đầu

```bash
uv venv                                  # nếu chưa có .venv
uv pip install -r requirements.txt
cp .env.example .env                     # rồi điền, xem mục 3
docker compose up -d mongo
PYTHONPATH=. .venv/bin/python scripts/seed_dev_users.py
PYTHONPATH=. .venv/bin/python scripts/seed_services.py
```

`requirements.txt` là nguồn phụ thuộc thật. `bcrypt` ghim ở **4.0.1**: passlib 1.7.4 hỏng với bcrypt 5.x,
đừng nâng.

`scripts/seed_services.py` nạp danh mục dịch vụ (collection `services`, mock —
file Excel thật chủ dự án gửi sau) cho agent **Dịch vụ & giá** và cho
`ProposalService` tính thời lượng lịch theo dịch vụ. Idempotent (upsert theo
`(category, name)`), chạy lại an toàn; dữ liệu sai (vd. `duration_minutes`
không phải bội số 15) thoát mã khác 0 và KHÔNG ghi gì.

**Muốn đổi giá, thời lượng hay alias của một dịch vụ: sửa
`data/mock/services.json` trước, rồi chạy lệnh dưới với `--overwrite`.**
`--overwrite` ghi đè **giá, thời lượng, alias và cả trạng thái `active`** từ
file JSON lên MongoDB — nếu bạn vừa sửa thẳng trong MongoDB mà không sửa file
JSON, lần chạy `--overwrite` kế tiếp sẽ **xoá mất chỗ sửa đó**, kể cả bật lại
một dịch vụ vừa ngừng.

Đổi **tên** thì chỉ sửa file JSON là không đủ: upsert khớp theo `(category,
name)`, nên tên mới tạo ra một dịch vụ thứ hai, dịch vụ tên cũ vẫn còn và vẫn
`active`. Muốn đổi tên: sửa tên ở **cả hai nơi**, trong MongoDB và trong
`data/mock/services.json`, rồi mới chạy script. Chỉ sửa trong MongoDB thì lần
chạy script kế tiếp (có hay không có `--overwrite`) sẽ chèn lại dịch vụ tên cũ.

```bash
docker compose exec app env PYTHONPATH=. python scripts/seed_services.py --overwrite
```

Nếu bạn đã sửa thẳng trong MongoDB (giá, thời lượng, alias, `active`, hoặc tên
đã đổi ở cả hai nơi như trên) thì chạy lệnh **không có** `--overwrite`. Lệnh
này không sửa dịch vụ đã có, chỉ chèn dịch vụ có trong file JSON mà MongoDB
chưa có, rồi làm mới bản nhớ Redis. Nhớ sửa file JSON cho khớp, nếu không lần
chạy `--overwrite` sau sẽ ghi đè mất chỗ sửa:

```bash
docker compose exec app env PYTHONPATH=. python scripts/seed_services.py
```

Chạy lệnh trên từ máy host (`PYTHONPATH=. .venv/bin/python scripts/seed_services.py`,
không qua `docker compose exec`) không tới được Redis trong mạng compose, nên
giá cũ còn hiển thị tối đa 10 phút dù Mongo đã có giá mới — `seed_services.py`
tự gọi `refresh_cache()` và in cảnh báo ra `stderr` khi việc đó thất bại
(`False`). Nếu bản thân app cũng đang chạy trên host mà không cấu hình
`REDIS_URL` thì vốn không có cache nào để làm mới — cảnh báo đó bỏ qua được.

## 3. Cấu hình

**Cấu hình chỉ đọc từ `.env`.** Biến môi trường của shell bị bỏ qua hoàn toàn
(`Settings.settings_customise_sources`). Export biến ở shell rồi tưởng nó có tác
dụng là hiểu nhầm phổ biến nhất ở đây.

`config.py` không có giá trị mặc định nào — thiếu một khoá bắt buộc thì app không
khởi động, kèm tên trường bị thiếu. Thêm thiết lập mới phải sửa cả `config.py`,
`.env.example` và `.env`.

### Mongo: replica set một node (bắt buộc)

`apply_decision` ghi lịch và `salon_turns` trong **một transaction Mongo**
(CONTEXT.md quyết định 4) — transaction chỉ chạy trên replica set, standalone
sẽ lỗi `Transaction numbers are only allowed on a replica set member or mongos`.
Compose chạy `mongod --replSet rs0`; healthcheck tự `rs.initiate` lần đầu (đã
khởi tạo thì bỏ qua) với thành viên `mongo:27017`, healthy = đã là PRIMARY.

Chuỗi kết nối **phải** kèm `directConnection=true` — máy host không phân giải
được tên `mongo`, thiếu tham số này thì driver đi khám phá thành viên rồi treo
tới `ServerSelectionTimeoutError` ("Could not reach any servers in [('mongo', 27017)]"):

| Nơi | `MONGO_URI` |
|---|---|
| `.env` (máy host: uvicorn dev, script) | `mongodb://localhost:27017/?directConnection=true` |
| `.env.docker` (container `app`) | `mongodb://mongo:27017/?directConnection=true` |
| `tests/conftest.py` | `TEST_MONGO_URI` đã kèm sẵn |

Máy đang có container Mongo standalone cũ: `docker compose up -d --wait mongo`
tạo lại container với cấu hình mới (volume `mongo_data` giữ nguyên dữ liệu),
rồi kiểm: `docker compose exec mongo mongosh --quiet --eval "rs.status().ok"` → `1`.

Bốn khoá Azure hay điền sai:

| Khoá | Điền gì | Sai thì |
|---|---|---|
| `AZURE_OPENAI_ENDPOINT` | URL gốc của resource, **không** kèm `/openai/v1` | 404 Resource not found |
| `AZURE_OPENAI_DEPLOYMENT` | Tên **deployment**, không phải tên model | 404 DeploymentNotFound |
| `AZURE_OPENAI_API_KEY` | Key của resource | mọi lượt chat trả sự kiện `error` |
| `AZURE_OPENAI_API_VERSION` | ví dụ `2025-04-01-preview` | 404 hoặc lỗi schema |

### Redis (tuỳ chọn)

`REDIS_URL` có mật khẩu thì phải percent-encode các ký tự đặc biệt (vd. `@` →
`%40`) — driver phân tách URL theo khuôn `redis://[:password@]host:port/db`,
`@`/`:` không mã hoá trong mật khẩu sẽ bị hiểu nhầm thành ranh giới host/port.
URL sai khuôn dạng **không làm app tắt**: Redis coi như không bật (giống bỏ
trống `REDIS_URL`), kèm một cảnh báo lúc khởi động; app vẫn chạy bằng Mongo.

### Provider khác: OpenAI-compatible

Không muốn dùng Azure thì đặt `LLM_PROVIDER=openai_compatible` và điền ba biến
`OPENAI_COMPATIBLE_BASE_URL` / `OPENAI_COMPATIBLE_API_KEY` / `OPENAI_COMPATIBLE_MODEL`.
Endpoint là bất kỳ dịch vụ nào nói giao thức OpenAI: gateway tự dựng, nhà cung
cấp khác, hoặc gateway chạy local. Chat, tool calling và streaming đều đi qua đó.
Thiếu biến nào thì log khởi động nêu đúng **tên biến** đó (không in giá trị).
URL/key/model chỉ nằm trong `.env`, không hardcode trong code.

Langfuse và Telegram: **comment cả dòng** thì tắt. Để `KEY=` trống *không* tắt —
chuỗi rỗng khác `None`.

## 4. Chạy app

```bash
docker compose up -d mongo
.venv/bin/python -m uvicorn main:app --reload
```

- Swagger: http://localhost:8000/docs
- Health: http://localhost:8000/api/v1/health/ — **nhớ dấu `/` cuối**, thiếu là 307
- Trang test chat: http://localhost:8000/static/socketio_test.html

Chạy cả trong Docker: `docker compose up -d`. Container đọc `.env` cộng thêm
`.env.docker` (mount vào `/run/config/env.docker`) để đổi host Mongo và bật
sẵn `REDIS_URL` trỏ vào service `redis` trong compose. Khối `environment:`
trong compose **không** có tác dụng — Settings không đọc biến môi trường.

**Production: đúng 1 worker.** Không `--workers`, không `gunicorn -w N`, không
scale nhiều replica — bot Telegram (Plan 3) dùng long polling và Telegram chỉ cho
một kết nối `getUpdates` mỗi token.

## 5. Tài khoản test

`scripts/seed_dev_users.py` tạo sẵn năm tài khoản (chạy lại nhiều lần được, đã có
thì bỏ qua). **Không có đăng ký tự do** — muốn thêm khách thì admin gọi
`POST /api/v1/auth/users`.

| Vai trò | SĐT | Mật khẩu | Tên | Dùng để |
|---|---|---|---|---|
| admin | `0901234567` | `chutiem123` | Chủ tiệm | bật/tắt bận rảnh, xem lịch mọi khách, tạo tài khoản |
| khách | `0912345678` | `matkhau123` | Cô Lan | chat đặt lịch, xem lịch của mình |
| khách | `0923456789` | `matkhau123` | Chú Hùng | " |
| khách | `0934567890` | `matkhau123` | Bác Ba | " |
| khách | `0945678901` | `matkhau123` | Cô Tám | " |

Bốn khách để thử những thứ cần nhiều người cùng lúc: giành slot (hai người đặt
trùng giờ → 409), hạn mức chat tính riêng từng người, và thông báo realtime chỉ
về đúng socket của chủ nhân.

Lấy token:

```bash
curl -s -X POST localhost:8000/api/v1/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"phone":"0912345678","password":"matkhau123"}'
```

Trả về `access_token` (30 phút). Refresh token **không** nằm trong body — nó đi
bằng cookie HttpOnly, nên muốn thử `/auth/refresh` phải dùng `curl -c/-b` hoặc
trình duyệt.

Sai mật khẩu 10 lần trong 15 phút là khoá tạm theo SĐT và IP — lúc đó mật khẩu
đúng cũng bị từ chối, đợi hết cửa sổ hoặc xoá collection `rate_limits`.

## 6. Thử chat

Chat của khách chạy qua gói `app/agents/salon/` (`run_turn` / `ButtonReply`,
`app/services/socketio_service.py`). Không còn sự kiện `token`: mọi câu tới
khách chỉ qua `complete`, sau khi qua guard bằng code.

Mở http://localhost:8000/static/socketio_test.html, dán `access_token`, rồi trong
console:

```js
say("mai 3h chiều làm tóc được không")   // hỏi lại xác nhận, CHƯA đặt lịch
say("ừ")                                 // giờ mới ghi lịch
say("chị bán bảo hiểm không")            // bị từ chối lịch sự
```

Lượt đầu có thể tra cứu hoặc tạo đề xuất. Khi có đề xuất, cùng một `complete`
chứa `thread_id`, `turn_id`, `client_message_id`, `answer`, `interrupt` và
`proposal` tương thích với client cũ. `proposals.status` vẫn là `pending`.
Nút trên client mới gửi `confirm_proposal` với `thread_id`, `interrupt_id`,
`action` và ID tin nhắn ổn định. Tin nhắn khi đang chờ cũng resume interrupt;
Orchestrator dùng `decide_pending` khi khách quyết định bằng chữ. Nút chạy
quyết định trong graph và ghi kết quả Mongo mà không gọi model.

## 7. Test

```bash
docker compose up -d mongo
.venv/bin/python -m pytest -q
```

Cần Mongo ở `localhost:27017`, chạy replica set (mục 3); test dùng database riêng
`chatbot_test_db` và tự dọn sau mỗi test.

Kiểm đầu-cuối trên server đang chạy — HTTP + Socket.IO thật, gọi Azure thật,
không mock gì (31 case: xác thực, phân quyền, bận/rảnh, đặt/huỷ lịch, hai lượt
chat, lịch sử trò chuyện):

```bash
docker compose up -d
PYTHONPATH=. .venv/bin/python scripts/live_e2e.py
```

Diễn lại tám cuộc trò chuyện thật của khách (đặt lịch suôn sẻ, nói mơ hồ, hỏi
bận/rảnh, trùng giờ, đổi ý, hủy lịch, câu ngoài chủ đề, giờ đóng cửa) — in ra
nguyên văn hội thoại kèm tool đã gọi:

```bash
PYTHONPATH=. .venv/bin/python scripts/chat_scenarios.py
```

Kịch bản 10 lượt riêng cho gói `app/agents/salon/` (Task 18–19 của đợt dựng lại
agent) — tự xoá sạch dữ liệu, seed user + danh mục dịch vụ, tạo sẵn một lịch
chặn 15:00 ngày mai rồi gọi thẳng `run_turn`/`ResumeAction` (không qua HTTP),
in câu bot, nguồn câu (llm/code, đọc từ `salon_turns`), thời gian chạy và
trạng thái Mongo sau mỗi lượt. Gọi Azure thật — **hỏi chủ dự án trước khi
chạy** (CONTEXT.md quyết định 7):

```bash
docker compose up -d mongo
PYTHONPATH=. .venv/bin/python scripts/test_live_10_turns.py
```

Nhóm test gọi Azure thật bị loại khỏi lần chạy mặc định (`-m "not llm"` trong
`pyproject.toml`). Chạy tay khi sửa prompt của parser thời gian:

```bash
.venv/bin/python -m pytest tests/test_timeparse_llm.py -m llm -v
```

## 7b. Chuyển lịch sử chat theo ngày

Chuyển `conversations` (một document mỗi khách) sang `conversation_days` (một
document mỗi khách mỗi ngày Việt Nam). Script chỉ gộp thêm, không xoá hay sửa
tin đã có ở `conversation_days`: chạy lại, chạy tiếp sau khi chết giữa chừng,
hay chạy sau khi khôi phục bản sao lưu đều an toàn. Thiết kế đầy đủ:
[`docs/superpowers/specs/2026-12-29-chat-history-by-day-design.md`](docs/superpowers/specs/2026-12-29-chat-history-by-day-design.md).

Script chỉ có trong bản app mới: build image mới (hoặc kéo code mới) trước khi
bắt đầu. Cần MongoDB 5.2 trở lên; compose đang dùng 7.0.

1. Tắt app (`docker compose stop app`). Xác nhận bằng tiến trình/container thật đã dừng hẳn, không chỉ
   bằng việc đã gõ lệnh tắt — một lượt chat còn đang ghi đúng lúc này sẽ bị
   bỏ sót. Docker: `docker compose ps` không còn thấy `app`.
2. Sao lưu Mongo (mục 1.3 `PROD_CHECKLIST.md`).
3. Chạy thử (không ghi gì), kiểm số khách/ngày/tin:

   ```bash
   # App chạy bằng Docker. Dùng `run`, không dùng `exec`: app đang tắt.
   docker compose run --rm app python scripts/migrate_conversation_days.py --db <tên DB>

   # App chạy thẳng trên máy, không Docker
   PYTHONPATH=. .venv/bin/python scripts/migrate_conversation_days.py --db <tên DB>
   ```

   Dòng đầu, in trước khi làm gì: `target db=<tên> host=<host:port>
   mode=dry-run|apply` — đối chiếu đúng DB và host trước khi đọc tiếp số
   liệu. Dòng cuối: `<tên> dry-run|apply users=N days=N messages=N added=N`.
   Script từ chối chạy (cả chạy thử lẫn `--apply`) nếu DB đó không có
   collection `conversations` — thường do gõ sai `--db`, nhưng cũng là điều
   sẽ xảy ra sau khi chủ dự án đã xoá `conversations` (xem cuối mục này). DB
   hoàn toàn mới (chưa từng có `conversations`) thì không có gì để chuyển,
   app khởi động thẳng mà không cần chạy script này.

   Tin thiếu `created_at`, document thiếu `user_id`, hoặc hai document cùng
   `user_id`: script dừng trước khi ghi bất cứ gì (kể cả dấu `completed`),
   chỉ in `_id` của document để xử lý tay, không in chữ khách. Chạy lại sau
   khi sửa luôn an toàn. Tin hỏng nằm sẵn trong `conversation_days` thì chỉ
   lộ ra giữa chừng, lúc vài khách đã chép xong; cũng chỉ cần sửa rồi chạy lại.
4. Chạy thật: đúng lệnh ở bước 3, thêm `--apply`.
5. Khởi động lại app (`docker compose up -d app`).
6. Xem lại lịch sử vài khách, đối chiếu với `conversations` cũ.

**Quay lại bản app cũ:** bản cũ chỉ đọc `conversations`, nên không thấy tin
nhắn ghi sau khi chuyển. Lên lại bản mới thì phải chạy lại script (bước 3–4)
trước khi mở cho khách, để gộp đủ tin. Khôi phục một bản sao lưu cũ hơn cũng
vậy: chạy lại script sau khi phục hồi. Bản sao lưu làm trước khi chuyển không
có `conversation_days`, nên các ngày đã có vẫn nằm lại sau khi phục hồi: lịch sử
chat có thể nhắc tới lịch hẹn không còn trong bản phục hồi.

**Xoá bản cũ:** khoảng 30 ngày sau khi chuyển và đã kiểm tra xong, khi chủ dự
án đồng ý. Chạy thử script lần cuối (bước 3), phải thấy `added=0`, nghĩa là mọi
tin cũ đã có ở chỗ mới. Rồi xoá, thay `salon_booking` bằng đúng tên DB:

```bash
docker compose exec -T mongo mongosh salon_booking --quiet --eval 'db.conversations.drop()'
```

## 8. Langfuse (tuỳ chọn)

```bash
docker compose -f docker-compose.langfuse.yml up -d
```

- UI: http://localhost:3100 — `dev@salon.local` / `langfuse123`
- Key project tạo sẵn: `pk-lf-salon-dev` / `sk-lf-salon-dev`, điền vào `.env`
- Xem tool đã gọi: **Tracing → Traces →** mở trace, các dòng nhãn `TOOL` là tool
  call, bấm vào xem input/output. Hoặc tab **Observations**, lọc `Type = TOOL`.
- Chi phí chỉ hiện khi có model definition khớp tên model. Dựng lại stack từ đầu
  thì seed lại đơn giá bằng lệnh `curl` ghi ở đầu `docker-compose.langfuse.yml`.

Tắt: `docker compose -f docker-compose.langfuse.yml down` (stack này nặng: Postgres
+ ClickHouse + Redis + MinIO + web + worker).

## 8b. Chuyển sang booking graph và kiểm tra vận hành

Chỉ rollout sau các release gate backend, frontend, migration và smoke Azure
trên DB kiểm thử riêng. Sao lưu DB nghiệp vụ và checkpoint cùng một mốc,
ghi nhận phiên bản backend/frontend đang chạy và tên DB từ cấu hình triển khai.

1. Drain toàn bộ worker cũ, cả worker nền và socket, chờ các lượt đang ghi hoàn tất.
   Tạm ngừng nhận yêu cầu trong bước migration. Xác nhận không còn tiến trình
   ghi session. Operator ghi giờ UTC từ lần ghi cuối.
2. Dùng shell trong môi trường triển khai và gán `BOOKING_DB` đúng tên DB nghiệp
   vụ vừa xác minh. Script yêu cầu tên DB rõ ràng và mặc định chỉ đọc. Từ host
   nối Mongo replica set một node của Compose, đặt
   `MONGO_URI=mongodb://localhost:27017/?directConnection=true` trong file `.env`
   của thư mục đang chạy script. Container đọc thêm `/run/config/env.docker`.
   Shell export không thay đổi URI. Môi trường có xác thực dùng URI được cấp.

   ```bash
   PYTHONPATH=. .venv/bin/python scripts/migrate_booking_proposals.py --db "${BOOKING_DB:?}"
   ```

   Kiểm từng namespace in ra, số backfill/expire/conflict/skip và định nghĩa
   index. Mỗi Proposal pending thiếu thread phải có đúng **một bản ghi** trong
   `salon_turns` cùng user và cùng phần tử `facts` mang `kind=proposal` và
   `proposal_id` khớp. Đối chiếu `thread_id` với ObjectId trong
   `conversation_threads` cùng user. Không có origin, nhiều origin, sai chủ,
   thread không tồn tại, hoặc đã quá hạn thì expire. Với Proposal legacy đã có
   thread, scope phải thuộc user. Nếu còn bằng chứng trong ledger, phải có đúng
   một bản ghi chỉ về chính thread đó. Nếu toàn bộ bằng chứng đã hết TTL, giữ
   nguyên scope đã kiểm chủ sở hữu.
   Nếu sai, dừng để operator đối chiếu và sửa dữ liệu trước khi chạy lại.
   Nếu nhiều legacy pending cùng đích, tất cả legacy trong nhóm expire cùng
   transaction. Khách có thể tạo yêu cầu mới. Khi nhóm có một Proposal native,
   giữ nguyên nó; nhiều native cạnh tranh thì dừng rollout để kiểm tra. Script
   không ghi Appointment hay quyết định của khách. Preflight kiểm mọi trạng thái
   (kể cả terminal) để tìm assembly key chuỗi bị trùng và commit receipt chuỗi
   bị trùng theo user/thread, kể cả trùng do backfill. Nếu trùng, dùng ID trong
   báo cáo để xác minh và xử lý thủ công trước rollout. Index cùng định nghĩa
   đang có tên vật lý khác cũng cần được xử lý trước khi chạy lại.
3. Khi dry-run đúng target, operator chạy lại với `--apply`. Script kiểm
   `_id`, chủ sở hữu, trạng thái, scope, hạn và assembly key còn khớp lúc ghi;
   nếu có thay đổi, dừng, xác nhận worker đã drain rồi chạy lại. Sau normalize,
   tạo và kiểm key order, uniqueness và partial filters của index Proposal
   (legacy thiếu `assembly_key` nằm ngoài unique assembly index). Chạy dry-run
   lần nữa, yêu cầu backfill/expire/conflict bằng 0 và các index Proposal khớp.
4. Bật backend mới với **cả** `complete.interrupt`, `complete.proposal` và
   adapter nút cũ. Trên client phiên bản cũ, tạo đề xuất, kiểm có nút và bấm
   Đồng ý. Đối chiếu đúng một Appointment và replay đúng kết quả. Với
   Proposal backfill chưa có interrupt, mở màn chat bằng client mới khi chưa gửi
   tin nhắn. Socket đã xác thực gửi `open_thread`, nhận `thread_id`, `thread_day`,
   `interrupt` và `proposal` qua ack. Kiểm thẻ hiện ngay và mở lại vẫn cùng
   interrupt. Mở chat không tiêu quota, tạo lượt, sửa giờ hoạt động hay ghi lựa chọn.
   Khi có tin nhắn hoặc nút cũ tới đồng thời, hai đường dùng chung khóa thread.
   Chỉ lượt thật của khách mới resume và ghi kết quả.
5. Phát frontend mới sau phép thử client cũ. Nếu rollback frontend, giữ
   backend phát cả hai projection. Giữ adapter và projection đến hết cửa sổ
   rollback **và** khi không còn client cũ được hỗ trợ. Nếu cần rollback
   backend, dừng writer mới và kiểm các quyết định đã ghi sau cutover trước
   khi mở lại phiên bản cũ; tránh phục hồi snapshot đè lên lịch mới đã xác nhận.
6. Giữ đúng **`<business-db>.waiting_sessions` read-only ít nhất 30 phút**
   sau khi worker cũ cuối cùng dừng ghi. Khi đã hết cửa sổ rollback backend,
   operator đối chiếu lại DB và collection rồi mới drop đúng collection bằng
   mongosh. Migration/test không drop collection. Với
   `<business-db>.message_inbox`, chỉ dọn index vật lý sau khi worker cũ dừng
   và hết cửa sổ rollback. Cho TTL `expires_at_1` chạy tới khi
   `countDocuments({}) == 0`, kiểm `getIndexes()` rồi mới bỏ index unique
   `user_id_1_message_id_1` và index TTL. Giữ toàn bộ index dedupe của
   `<business-db>.salon_turns`, đặc biệt `uniq_salon_turn_id` và
   `uniq_implicit_message`. Đối chiếu target trong mongosh trước cleanup:

   ```javascript
   const business = db.getSiblingDB("<business-db đã xác minh>");
   print(business.getName(), business.waiting_sessions.getFullName(), business.message_inbox.getFullName());
   printjson(business.message_inbox.getIndexes());
   print(business.message_inbox.countDocuments({}));
   ```

   Sau thời gian giữ và sau khi xác nhận tên collection/index ở trên, operator
   có thể chạy trong cùng phiên mongosh, với biến `business` vẫn trỏ đúng DB:

   ```javascript
   business.waiting_sessions.drop()
   if (business.message_inbox.countDocuments({}) === 0) {
     business.message_inbox.dropIndex("user_id_1_message_id_1")
     business.message_inbox.dropIndex("expires_at_1")
   }
   ```

Xem cuộc trò chuyện hiện tại (`conversation_threads`, một cuộc mỗi ngày VN —
mục Chốt cứng "Phiên hội thoại" ở `CONTEXT.md`):

```bash
docker compose exec -T mongo mongosh salon_booking --quiet --eval \
  'var u=db.users.findOne({phone:"<SĐT>"}); db.conversation_threads.find({user_id:String(u._id)}).sort({created_at:-1}).limit(3).forEach(printjson)'
```

Ledger một lượt (`salon_turns`, gói mới — khác `turn_ledger` của gói cũ đã
xoá): mỗi lượt một bản ghi, có `facts` agent con trích, `decision` (nếu lượt
có duyệt/từ chối đề xuất), `ended_by`, `answer_source` (`llm`/`code`):

```bash
docker compose exec -T mongo mongosh salon_booking --quiet --eval \
  'var u=db.users.findOne({phone:"<SĐT>"}); db.salon_turns.find({user_id:String(u._id)}).sort({asked_at:-1}).limit(5).forEach(printjson)'
```

Bộ nhớ dài hạn (`MongoDBStore`, namespace `("memories", user_id)`, 3 mục cố
định `preferences`/`notes`/`last_visit`, tổng tối đa
`salon_memory_max_chars` ký tự) nằm trong collection **`salon_memories`**
của chính DB `MONGO_DB_NAME` (`app/agents/salon/memory/store.py::
MEMORY_COLLECTION` — không phải collection mặc định `store` của thư viện);
gom lại ở lượt đầu của một cuộc trò chuyện mới, log `memory_consolidate_failed`
nếu lỗi/quá giờ (lượt vẫn chạy tiếp với bộ nhớ cũ).

```bash
docker compose exec -T mongo mongosh salon_booking --quiet --eval \
  'var u=db.users.findOne({phone:"<SĐT>"}); db.salon_memories.find({namespace_str:"memories/"+String(u._id)}).forEach(printjson)'
```

Log cần theo dõi (qua `structlog`, không ném lỗi ra khách):

- `turn_started` / `turn_finished` — mỗi lượt, kèm `user_id`/`turn_id`/
  `thread_id`/`kind` (`typed`/`button`), `ended_by`, `answer_source`.
- `turn_superseded` — khách nhắn lượt mới khi lượt cũ còn chạy (thường do
  Azure treo). Nút đang ghi quyết định hoàn tất trước khi lượt mới chạy.
- `memory_consolidate_failed` — bước gom bộ nhớ dài hạn lỗi/quá giờ
  (`salon_memory_timeout_seconds`); không chặn lượt chat.

## 8b'. Checkpointer (lịch sử model theo cuộc trò chuyện)

Lịch sử model nằm trong hai collection của chính DB `MONGO_DB_NAME`
(không phải DB `checkpointing_db` mặc định của thư viện):

- `checkpoints` — state graph lúc kết thúc mỗi lượt (không ghi sau từng bước), theo `thread_id = conversation_id`
  (id của bản ghi trong `conversation_threads` — một cuộc mỗi ngày VN).
- `checkpoint_writes` — phần ghi kèm khi lượt dừng chờ khách xác nhận hoặc kết thúc
  vì lỗi.

App sập giữa lượt: lượt đó chưa có checkpoint, khách gửi lại thì chạy lại từ đầu.
Lịch và đề xuất đã lưu thì không mất. Quay về ghi từng bước: đổi
`CHECKPOINT_DURABILITY` trong `orchestrator/graph.py` thành `"async"`; dữ liệu cũ
và mới đọc được lẫn nhau. Khi đó `test_inquiry_saves_one_checkpoint` và
`test_open_thread_after_crash_shows_the_card` đỏ là đúng, vì chúng canh `"exit"`.

Cả hai có index TTL trên `created_at`: tự xoá sau `CHECKPOINT_TTL_DAYS` ngày
(mặc định 7, đặt trong `.env`). Đổi TTL rồi khởi động lại là đủ: lúc khởi động
`make_checkpointer` sửa index TTL đang có bằng `collMod` (không xoá, không tạo
lại index; thư viện tự làm thì Mongo ném "equivalent index already exists with
different options" và app không lên). Checkpoint lưu booking intent, queue và
interrupt của thread. Giữ checkpoint qua cutover; lịch sử hiển thị vẫn nằm ở
`conversation_days`, kết quả đã phát ở `salon_turns.complete`.

Xem các cuộc trò chuyện gần đây của một khách:

```bash
docker compose exec -T mongo mongosh salon_booking --quiet --eval \
  'var u=db.users.findOne({phone:"<SĐT>"}); var ids=db.conversation_threads.find({user_id:String(u._id)}).sort({created_at:-1}).limit(3).toArray().map(t=>String(t._id)); db.checkpoints.find({thread_id:{$in:ids}},{thread_id:1,checkpoint_id:1}).sort({checkpoint_id:-1}).limit(5).forEach(printjson)'
```

## 8c. Kiểm câu trả lời của Orchestrator

`TurnCommitMiddleware` xử lý `TurnOutcomeDict`. `ReplyGuardMiddleware` đọc
artifact của đúng lượt, quyết định trong ledger và Proposal của thread để
kiểm khẳng định đặt lịch, giờ, dịch vụ và giá. Khi guard trả `guard_rejected`,
xem mã lỗi trong log cùng `turn_id`. Một lần viết lại được phép trong quota.
Nếu viết lại vẫn sai, hoặc model chạm trần, code dùng dữ kiện đã xác minh để
tạo câu trả lời. Với timeout hay lỗi model, xem `orchestrator_timeout`,
`orchestrator_limit` hoặc `orchestrator_failed` cùng ledger của lượt đó.

## 9. Trục trặc hay gặp

| Hiện tượng | Nguyên nhân |
|---|---|
| Sửa `.env` không thấy tác dụng | Đã đọc mục 3 chưa — hay bạn đang sửa nhầm `.env.docker`? |
| Chat trả `error`, app vẫn chạy bình thường | Thiếu/sai cấu hình Azure. Xem log lúc khởi động, nó chỉ *cảnh báo* rồi chạy tiếp |
| Trace không lên Langfuse dù key đúng | Thiếu gói `langchain` (khác `langchain-core`) — `pip install -r requirements.txt` lại |
| Mọi trace hiện 0đ | Chưa seed đơn giá model, xem mục 8. Đơn giá chỉ áp cho trace **mới** |
| Test đỏ hàng loạt với `ServerSelectionTimeoutError` | Mongo chưa chạy, hoặc mongod chết vì hết file descriptor (compose đã set `nofile` 64000) |
| `307` khi gọi health | Thiếu dấu `/` cuối |
| `ServerSelectionTimeoutError` nhắc tới `('mongo', 27017)` | `MONGO_URI` thiếu `?directConnection=true` (mục 3) |
| `Transaction numbers are only allowed on a replica set member` | Container Mongo còn là standalone cũ — `docker compose up -d --wait mongo` |

## 10. Ghi chú deploy

- **Giới hạn chấp nhận của cache Redis:** sửa tên/giá thẳng trong MongoDB
  (không qua `seed_services.py`) thì mọi đường hiển thị (chat, thẻ đề xuất,
  danh sách lịch, thông báo) có thể vẫn thấy bản cũ tối đa 10 phút; ghi lịch
  thật luôn kiểm Mongo nên không đặt nhầm dịch vụ đã ngừng.

  Khách yêu cầu xoá dữ liệu: xoá ở MongoDB **trước**, rồi mới xoá khoá Redis:

  ```bash
  docker compose exec redis redis-cli DEL 'memory:<tên database>:<user_id>'
  ```

  Phải xoá cả khoá Redis vì bot còn dùng trí nhớ cũ trong đó tới 30 phút. Xoá
  Mongo trước, vì nếu xoá Redis trước thì một lượt chat xen giữa sẽ đọc lại trí
  nhớ cũ từ Mongo và nhớ thêm 30 phút nữa.

- **Refresh token gắn `token_version` (vá 1e):** refresh token giờ chết ngay
  khi mật khẩu của user đổi, kể cả token đã phát trước bản vá. Lần deploy
  này, ai từng đổi mật khẩu trước đó sẽ phải đăng nhập lại một lần (access
  token hiện có vẫn sống tới khi hết hạn như cũ, chỉ `/auth/refresh` bị chặn).

- **Tạo admin ở prod:** qua SSH, không qua HTTP:

  ```bash
  .venv/bin/python scripts/create_admin.py --phone 0901234567 --name "Chủ tiệm"
  ```

  Lệnh trên chỉ chạy được khi có `.venv` ngoài Docker. Chạy bên trong
  container app thì dùng `docker exec` (image đã có `WORKDIR /app` và
  `PYTHONPATH=/app`, không cần set lại):

  ```bash
  docker exec -it <app> python scripts/create_admin.py --phone 0901234567 --name "Chủ tiệm"
  ```

  Không có cờ nào nhận mật khẩu trực tiếp — gõ bằng `getpass` hai lần, hoặc
  dùng `--password-stdin`. Tạo xong lệnh in ra **mã khôi phục 6 số**: đưa
  trực tiếp cho chủ tiệm, không gửi qua kênh có thể bị đọc lại (chat lưu
  lịch sử, email), vì đây là cách duy nhất mở khoá quên mật khẩu admin.

  - `--reset` (admin **đã có**, quên mật khẩu hoặc nghi lộ): đặt mật khẩu
    mới, thu hồi toàn bộ refresh token, xoá hết thiết bị quen, in mã khôi
    phục mới. Dùng khi phải coi phiên và máy quen cũ là không còn tin được.
  - `--new-code` (chỉ mã khôi phục bị dùng hết hoặc bị người lạ cố tình
    khoá — mục 1b/1d): cấp mã mới, **không** đổi mật khẩu, không đá phiên
    đang đăng nhập, không đụng thiết bị quen. Dùng khi chỉ cần mở khoá mã,
    không có dấu hiệu mật khẩu bị lộ.

  Nếu `--reset` dừng giữa chừng kèm lỗi (mất kết nối Mongo, Ctrl-C...), cứ
  chạy lại y nguyên lệnh: mã khôi phục **cũ** vẫn còn dùng được cho tới khi
  lệnh in ra mã **mới**, nên không có khoảng hở admin bị khoá hẳn.

  **Admin tạo trước đợt vá này** (và admin tạo qua `POST /auth/users`) chưa
  có mã khôi phục nào — phải chạy `--new-code` cho từng admin đó trước khi
  dựa vào tính năng quên mật khẩu, nếu không sẽ không có cách tự phục hồi.

- **Cấp mật khẩu mới cho khách quên mật khẩu:** màn hình Khách hàng (admin),
  nút "Cấp mật khẩu mới" trên thẻ đúng khách. Luật bắt buộc trước khi đọc
  mật khẩu: **gọi lại đúng số điện thoại đã đăng ký của khách đó rồi mới
  đọc** — không đọc qua tin nhắn, không đọc cho người gọi tới xưng tên mà
  chưa xác minh số. Mật khẩu mới chỉ hiện một lần trên màn hình lúc cấp.
