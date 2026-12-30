# Lên prod — việc cần làm

Danh sách này gom từ `REPO_AUDIT.md` (mục P1–P3; file đã xoá 08/11, xem
`git show 72c98fc:REPO_AUDIT.md`) và mục "Chưa có" trong
`CONTEXT.md`. Cách chạy nằm ở [`RUNBOOK.md`](RUNBOOK.md).

Cập nhật: 2026-12-29

## Đã xong

- [x] REL-02 — validate giờ mở cửa (`22:99` không lưu được nữa)
- [x] SEC-02 — trần chat 30 tin/giờ mỗi khách, kèm "chờ bao lâu"
- [x] INFO-01 — dẹp manager LLM autogen chết
- [x] `HEALTHCHECK`, `restart: unless-stopped`, `.dockerignore`
- [x] SEC-01 — Socket.IO giờ kiểm `token_version` ở mọi event, `_get_session_user`
      và `emit_to_admins` (xem mục 1.5)
- [x] SEC-04 — `ALLOWED_ORIGINS` không cho `*` khi `ENV=prod` (`app/core/config.py`)
- [x] 1.6 — Dọn bề mặt thừa: `/static/socketio_test.html` và `/socket-info` đã
      gắn `settings.env != "prod"`

## Ràng buộc cứng — đọc trước khi thiết kế hạ tầng

- **Đúng 1 worker.** Không `--workers`, không `gunicorn -w N`, không nhiều
  replica. Bot Telegram dùng long polling và Telegram chỉ cho một kết nối
  `getUpdates` mỗi token. Hệ quả: **mỗi lần deploy đều có downtime.**
- **Cấu hình chỉ đọc từ file `.env`**, không đọc biến môi trường của shell.
  Khối `environment:` trong compose không có tác dụng với app.
- **Nút micro chỉ chạy trên HTTPS** (Web Speech API). Không HTTPS thì mất
  chức năng, không chỉ mất bảo mật.

---

Gói vá bảo mật ở tầng ứng dụng (mục "Đã xong" ở trên, chi tiết:
`docs/superpowers/specs/2026-12-13-prod-security-hardening-design.md`) đã
xong. **Việc kế tiếp là gói hạ tầng** — compose prod, nginx/Caddy + HTTPS, và
sao lưu Mongo: ba việc này nằm ở Bước 1 dưới đây (1.1–1.3) và chưa code.

## Bước 1 — Chặn đường, không làm không lên được

### 1.1 Tách compose prod khỏi dev

`docker-compose.yml` hiện tại **không được dùng cho prod**.

- [ ] Tạo `docker-compose.prod.yml`
- [ ] **Bỏ hẳn `mongo-express`** — cổng 8081, `admin`/`admin` hardcode, ai vào
      cũng đọc và sửa được dữ liệu khách
- [ ] **Bỏ `ports: 27017:27017`** của mongo — chỉ để app trong cùng network gọi
- [ ] **Bật auth cho Mongo** (`MONGO_INITDB_ROOT_USERNAME/PASSWORD`), cập nhật
      `MONGO_URI`
- [ ] Bỏ `volumes: .:/app` và `--reload` — prod chạy code trong image, không
      mount source
- [ ] Giữ `ulimits.nofile` 64000 (WiredTiger cần)
- [ ] **Không đè `command:` của image app** — `docker-compose.yml` hiện tại
      đè `command:` (nên chạy `--reload`), và ở dev nó cũng làm mất cờ
      `--proxy-headers`/`--forwarded-allow-ips` đã ghim trong `Dockerfile`.
      Compose prod phải dùng nguyên `CMD` của image.
- [ ] **Không publish cổng 8000 ra ngoài** (bỏ `ports:` của service app, hoặc
      chỉ bind `127.0.0.1:8000:8000`) — cổng 8000 mở thẳng ra internet thì
      lưu lượng đi qua gateway Docker (dải `172.x` nằm trong
      `--forwarded-allow-ips` tin cậy) có thể tự giả `X-Forwarded-For` để né
      hạn mức đăng nhập theo IP (mục 1d). Chỉ nginx/Caddy ở bước 1.2 mới
      được expose ra ngoài.
- [ ] **Web và API cùng tên miền gốc** (ví dụ `app.example.com` phục vụ cả
      `dist/` lẫn `/api/`, `/socket.io/`) — khác domain gốc thì cookie
      HttpOnly của refresh token và máy quen (`SameSite`) không gửi kèm được.

### 1.2 HTTPS + reverse proxy

- [ ] nginx (hoặc Caddy) đứng trước app
- [ ] Chứng chỉ Let's Encrypt, tự gia hạn
- [ ] Proxy WebSocket cho `/socket.io/` (`Upgrade` + `Connection` header) —
      thiếu là chat chết, REST vẫn chạy nên rất dễ bỏ sót
- [ ] **Bắt buộc `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;`**
      — app đọc IP khách từ header này (qua `--forwarded-allow-ips` của
      uvicorn, mục 1.1); thiếu dòng này thì hạn mức đăng nhập theo IP tính sai
- [ ] Kiểm nút micro hoạt động sau khi có HTTPS

### 1.3 Sao lưu Mongo

Mất Mongo là fail-hard duy nhất của cả hệ.

- [ ] `mongodump` theo lịch (cron/systemd timer), đẩy ra ngoài máy chủ
- [ ] **Thử phục hồi thật một lần** — bản sao lưu chưa restore được là bản sao
      lưu chưa tồn tại
- [ ] Ghi lại chỗ để bản sao lưu và lệnh phục hồi vào `RUNBOOK.md`

### 1.4 `.env` của prod

- [ ] `ENV=prod` → tự tắt `/docs` và `/redoc`
- [ ] `DEBUG=false`
- [ ] **`JWT_SECRET` mới**, sinh ngẫu nhiên, khác hoàn toàn `.env` dev
- [ ] `COOKIE_SECURE=true` (cần HTTPS ở bước 1.2 trước)
- [ ] `ALLOWED_ORIGINS` = đúng domain thật, **không để `*`**
- [ ] `LOG_LEVEL=INFO`
- [ ] `MONGO_URI` trỏ Mongo có auth
- [ ] Khoá quyền file: `chmod 600`, không commit, không nằm trong image
- [ ] **Admin đang có sẵn phải chạy `--new-code`** (`scripts/create_admin.py`)
      — admin tạo trước gói vá này, và admin tạo qua `POST /auth/users`, chưa
      có mã khôi phục nào cho tới lúc đó; không chạy thì admin quên mật khẩu
      sẽ không tự phục hồi được (xem `RUNBOOK.md` mục 10)

### 1.5 SEC-01 — Socket.IO bỏ qua `token_version` — xong

Đổi mật khẩu thu hồi token trên HTTP, nhưng socket đang mở vẫn sống tới khi JWT
hết hạn.

- [x] Thêm kiểm `token_version` vào `_authenticate` / `_get_session_user` của
      `SocketIOService`, cả ba event và `emit_to_admins`
- [x] Test hồi quy: đổi mật khẩu → socket cũ bị đá

### 1.6 Dọn bề mặt thừa (INFO-02) — xong

- [x] Gỡ `/static/socketio_test.html` và endpoint `/socket-info` ở prod (gắn
      sau `settings.env != "prod"` như `/docs` đã làm)

### 1.7 Frontend

- [ ] `npm run build` → phục vụ `dist/` qua nginx
- [ ] `VITE_API_BASE` trỏ domain thật
- [ ] `VITE_SHOP_PHONE` đúng số của tiệm

---

## Bước 2 — Nên làm sớm sau khi lên

- [ ] **CI** — chưa có `.github/` nào. Chạy pytest + `npm test` + `npm run build`
      + `pip-audit` mỗi lần push
- [ ] **DEP-01** — ~~thay `python-jose` bằng `PyJWT`~~ (xong 2026-12-29); còn lại: nâng
      FastAPI/uvicorn/httpx theo minor
- [ ] **Throttle toàn cục theo IP** — để nginx làm, tốt hơn tầng ứng dụng. Nếu
      làm ở app thì đọc kỹ 4 điều kiện trong `CONTEXT.md` (đặc biệt:
      `X-Forwarded-For` chỉ tin khi có proxy thật, và miễn trừ `/health`)
- [ ] **REL-01** — hai lượt chat song song của cùng một khách giẫm nhau
- [ ] **REL-03** — clamp `busy:N` của Telegram về 5–480 phút

## Bước 3 — Khi rảnh

- [x] REL-05 — lịch sử hiển thị giờ chia theo khách và theo ngày trong
      `conversation_days`, xem
      `docs/superpowers/specs/2026-12-29-chat-history-by-day-design.md`
- [ ] REL-04 — sanitize `VITE_SHOP_PHONE` trước khi đưa vào `tel:`
- [ ] REL-06 — log path thay vì full URL (query string đang vào log ở mức INFO)
- [ ] Avatar chatbot — mockup đang trỏ `ai-avatar.jpg` không có trong git

---

## Checklist ngày phát hành

- [ ] `pytest` xanh toàn bộ
- [ ] `cd frontend && npm test && npm run build` xanh
- [ ] **Build lại image app** — `docker compose -f docker-compose.prod.yml build`.
      Image cũ không có code mới, đây là chỗ dễ sập bẫy nhất
- [ ] Sao lưu Mongo **ngay trước** khi deploy
- [ ] Deploy (chấp nhận downtime — 1 worker)
- [ ] `GET /api/v1/health/` trả 200 — **nhớ dấu `/` cuối**, thiếu là 307
- [ ] `GET /api/v1/health/ready` trả 200
- [ ] Log khởi động **không có dòng ERROR nào**
- [ ] Đăng nhập bằng tài khoản thật trên domain thật
- [ ] Chat thử một lượt đặt lịch đầu-cuối, thấy lịch trong DB
- [ ] Bấm nút micro — chứng minh HTTPS đã đúng
- [ ] Mở `/docs` → phải 404 (chứng minh `ENV=prod` đã ăn)
- [ ] Mở cổng 8081 → phải không truy cập được (mongo-express đã bỏ)
- [ ] Thử `mongosh` từ ngoài vào 27017 → phải bị từ chối

## Sau khi lên

- [ ] Theo dõi chi phí LLM vài ngày đầu (Langfuse, nếu bật)
- [ ] Xem lại `CHAT_MAX_PER_HOUR=30` có chặn nhầm khách thật không
- [ ] Kiểm bản sao lưu đầu tiên chạy đúng lịch

---

## Cạm bẫy đã gặp thật

- `docker compose down -v` **xoá volume** — mất sạch lịch khách và trace. Tắt
  thì dùng `down` hoặc `stop`, không kèm `-v`.
- Dựng lại stack Langfuse từ đầu là **mất đơn giá model** → mọi trace hiện 0đ.
  Lệnh seed lại nằm ở đầu `docker-compose.langfuse.yml`.
- Langfuse nặng (Postgres + ClickHouse + Redis + MinIO + web + worker). Cân nhắc
  có đáng chạy chung máy với app không.
- **Fail-soft che lỗi.** Hai lỗi nặng nhất tới giờ đều không làm test nào đỏ:
  Socket.IO mount sai đường dẫn, và timeout parser 2 giây. Chỗ nào nuốt lỗi thì
  phải có kịch bản chạy thật soi vào — `scripts/live_e2e.py` và
  `scripts/chat_scenarios.py` sinh ra vì lý do đó. **Chạy cả hai sau mỗi lần
  deploy.**
