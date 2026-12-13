# Vá bảo mật & chặn rủi ro production

Nhánh `henry/develop`, từ commit `accf1d4`. Ngày 2026-12-13.

## Vì sao làm

Trước khi lên prod còn bốn lỗ cho phép chiếm hoặc giữ quyền trái phép:

1. Ai biết SĐT chủ tiệm (dán trên biển hiệu) cũng đổi được mật khẩu admin qua `POST /auth/reset-password`.
2. Socket.IO không kiểm `token_version`, nên token cũ sau khi đổi mật khẩu vẫn chat và bấm xác nhận đặt lịch được; socket đang mở không bao giờ bị kiểm lại.
3. App chạy được ở `ENV=prod` với `JWT_SECRET` yếu, CORS `*`, cookie không `Secure`, và vẫn phơi `/openapi.json`, `/socket-info`, trang test Socket.IO (`/docs` và `/redoc` đã tắt sẵn ở prod).
4. Image Docker chứa thừa (`frontend/node_modules`, `evals/`…), uvicorn không đọc IP thật sau proxy, và script seed có thể đưa mật khẩu dev lên prod.

## Mục tiêu / không làm

**Làm:** đóng bốn lỗ trên, TDD offline, giữ xanh toàn bộ test và hàng rào kiến trúc hiện có.

**Không làm:**
- Không sửa `app/agents/salon/**`, `evals/**`.
- `frontend/**` chỉ sửa `frontend/src/lib/socket.ts`, `frontend/src/screens/LoginScreen.tsx` và file test của hai file này.
- Không thêm HTTP endpoint công khai nào **ngoài** endpoint khôi phục mật khẩu admin ở mục 1b (chủ dự án quyết).
- Không đổi luồng quên mật khẩu của khách (`role == "user"`): vẫn công khai, vẫn chỉ cần SĐT.
- Không bắt admin đổi mật khẩu tạm ở lần đăng nhập đầu (YAGNI, như spec 2026-08-15).

**Thất bại dù chạy được:** khách lớn tuổi mất đường quên mật khẩu; chat của khách đứng hẳn sau 30 phút; test gọi Azure thật; lộ SĐT nào là chủ tiệm qua thông báo lỗi.

## Cách tiếp cận đã cân nhắc

| Chỗ | Phương án | Chọn |
|---|---|---|
| Hết hạn token trên socket đang mở | (A) kiểm `exp` + sửa `socket.ts` tự nối lại · (B) kiểm `exp`, không sửa frontend → chat đứng sau 30 phút · (C) bỏ kiểm `exp` | **A** — chủ dự án chọn |
| Tin dải IP proxy | (A) nâng uvicorn lên bản hiểu CIDR · (B) giữ 0.24.0, cấu hình IP proxy chính xác qua env | **A** — chủ dự án chọn. `uvicorn==0.24.0` chỉ so khớp chuỗi, `10.0.0.0/8` không bao giờ khớp |
| Có báo `error` trước khi ngắt socket | (A) chỉ ngắt, frontend tự gửi lại tin · (B) emit `error` như yêu cầu gốc, khách phải nhắn lại mỗi 30 phút | **A** — chủ dự án chọn |
| Admin quên mật khẩu khi không có Telegram | (A) chỉ script qua SSH · (B) admin thứ hai cấp lại · (C) mã khôi phục 6 số trên endpoint riêng · (D) đóng hẳn `reset-password` công khai | **C** — chủ dự án chọn: khách giữ luồng công khai, admin có endpoint riêng với mã 6 số, sai tối đa 3 lần, DB chỉ lưu hash |
| Chỗ gọi kiểm cấu hình prod | (A) trong `Settings` (mọi tiến trình) · (B) chỉ trong lifespan của app | **A** — quyết định của tác giả: script chạy trên prod với cấu hình yếu cũng phải dừng |
| Test app ở prod | (A) tách `create_app(cfg)` · (B) `importlib.reload(main)` với settings bị patch | **A** — quyết định của tác giả: reload đăng ký lại logging và dễ rò trạng thái giữa các test |

## Thiết kế

### 1. Chặn reset admin công khai + khôi phục qua Telegram

**`AuthService.reset_password`** (`app/services/auth.py`): sau hai lần `check_and_hit` như cũ,

```python
if not user or user.role == "admin":
    raise NotFoundError("Không tìm thấy tài khoản với số này")
```

Một thông báo duy nhất cho cả hai nhánh. Rate limit vẫn tính trước khi tra SĐT (giữ nguyên thứ tự hiện tại).

**`UserRepository.list_active_admins()`**: trả các user `role == "admin"` và `is_active == True`.

**`AuthService.reset_admin_password(phone: Optional[str] = None, new_password: Optional[str] = None) -> tuple[User, str, str]`** — một hàm dùng chung cho lệnh Telegram (không truyền `new_password` → tự sinh mật khẩu tạm) và `create_admin.py --reset` (truyền mật khẩu người chạy nhập):

| Tình huống | Kết quả |
|---|---|
| Không có admin đang hoạt động | ném `NotFoundError` |
| Đúng 1 admin, không truyền `phone` | đặt lại cho admin đó |
| Nhiều admin, không truyền `phone` | ném lỗi riêng `AdminPhoneRequiredError` (lớp con `AppError`, thêm trong `app/core/errors.py`) |
| Có `phone` | phải khớp một admin đang hoạt động, không thì `NotFoundError`. Không bao giờ đặt lại cho `role == "user"` |

Đặt lại = `user_repo.set_password` (đã tự tăng `token_version`) + `revoke_all_refresh_tokens` + cấp mã khôi phục mới (mục 1b). Trả về `(user, mật_khẩu, mã_khôi_phục)`. Cả ba bước luôn đi cùng nhau: `set_password` một mình chỉ giết access token, refresh token cũ vẫn tự cấp token mới. Ghi log `admin_password_reset` kèm SĐT; **không bao giờ** log mật khẩu.

**Mật khẩu tạm**: sinh bằng `secrets.choice`, 3 nhóm 4 ký tự nối bằng `-` (14 ký tự, 12 ký tự ngẫu nhiên), bảng chữ thường + số đã bỏ ký tự dễ nhầm `0 o 1 l i`. Ví dụ `k7mp-x2qd-9fwh`. Khoảng 59 bit.

**Lệnh Telegram** (`app/telegram/handlers.py`, trong `_handle_message`, sau cổng `_authorised`):

- Khớp khi từ đầu tiên của tin là `/reset_password` (chấp nhận cả dạng `/reset_password@tenbot`); từ thứ hai nếu có là SĐT.
- Mô phỏng:
  - Chủ tiệm (chat 111, có trong `TELEGRAM_ADMIN_CHAT_IDS`) gõ `/reset_password` → bot: "Dạ mật khẩu tạm của số 0901234567 là: k7mp-x2qd-9fwh. Mã khôi phục mới: 483920. Chủ tiệm đăng nhập lại bằng mật khẩu này và ghi lại mã giúp em ạ." Token và refresh token cũ chết ngay, mã cũ hết hiệu lực.
  - Tiệm có 2 admin, gõ `/reset_password` → bot: "Dạ tiệm có nhiều tài khoản chủ tiệm. Chủ tiệm gõ /reset_password kèm số điện thoại giúp em ạ." Không đổi gì.
  - Gõ `/reset_password 0912345678` (số của khách) → bot: "Dạ em không tìm thấy tài khoản chủ tiệm với số này ạ." Không đổi gì.
  - Người lạ (chat 999) gõ `/reset_password` → không trả lời, không đổi gì.
- **Chỉ chạy trong chat riêng** (`chat_id > 0`; nhóm Telegram có id âm). Nhóm có trong `TELEGRAM_ADMIN_CHAT_IDS` gõ lệnh → bot: "Dạ lệnh này chỉ dùng trong chat riêng với em ạ." Không đổi gì — mật khẩu tạm không được hiện cho cả nhóm. *(quyết định của tác giả)*
- Gửi tin Telegram hỏng sau khi đã đổi mật khẩu: chấp nhận, chủ tiệm gõ lại lệnh.
- `handle_update` đang log `str(exc)` khi lỗi — không để mật khẩu tạm lọt vào thông điệp exception.

Cập nhật dòng trạng thái đầu spec `2026-08-15-admin-password-reset-telegram-design.md` thành "đã làm".

### 1b. Mã khôi phục 6 số cho admin (endpoint riêng)

Để chủ tiệm tự lấy lại mật khẩu khi không có Telegram. Luồng `reset-password` của khách không đổi và không nhận mã.

**Dữ liệu** (`app/models/user.py`): `recovery_code_hash: Optional[str] = None` (bcrypt qua `get_password_hash`), `recovery_code_attempts: int = 0`. Không bao giờ có mặt trong `UserResponse` hay log.

**Cấp mã** — `AuthService.issue_recovery_code(user_id) -> str`: `secrets.randbelow(10**6)` đệm đủ 6 chữ số, ghi hash, đặt `recovery_code_attempts = 0`. Chỉ gọi từ ba chỗ: `create_admin.py` lúc tạo, `create_admin.py --new-code`, và bên trong `reset_admin_password` (dùng bởi lệnh Telegram và `--reset`). Mã thô chỉ hiện đúng một lần ở nơi cấp.

**Endpoint** `POST /api/v1/auth/admin/reset-password`, `include_in_schema=False`, body `{phone, recovery_code, new_password}` (`recovery_code` là **chuỗi** khớp `^\d{6}$` từ đầu tới cuối — để số thì mất số 0 đứng đầu; `new_password` tối thiểu 12 ký tự, cùng mức với `create_admin.py`). Gọi `AuthService.reset_admin_password_with_code(phone, code, new_password, ip)`:

1. Hạn mức `adminreset:phone:<sđt>` và `adminreset:ip:<ip>`, 5 lần/giờ (`check_and_hit`, như luồng của khách).
2. Tra SĐT. Không tồn tại, không phải admin, không hoạt động, hoặc chưa có mã → `NotFoundError("Không tìm thấy tài khoản với số này")`.
3. **Trừ lượt trước khi so mã**, bằng một lệnh nguyên tử: `update_one({_id, recovery_code_attempts: {$lt: 3}}, {$inc: {recovery_code_attempts: 1}})`. Không khớp bản ghi nào = đã khoá → cùng `NotFoundError`.
4. So mã với hash. Sai → cùng `NotFoundError`. Đúng → `set_password` + `revoke_all_refresh_tokens` + đặt `recovery_code_attempts = 0`. Mã **dùng lại được**, không tự xoay *(quyết định của tác giả: giữ 204 không thân, web không cần màn hình hiện mã)*.

Mọi nhánh hỏng trả đúng một thông báo 404. Thành công trả 204.

**Thời gian trả lời không được lộ số nào là chủ tiệm:** mỗi request chạy **đúng một** lần `verify_password`, ở mọi nhánh — với hash thật khi tới bước 4, với một hash giả ở các nhánh hỏng của bước 2 và nhánh đã khoá của bước 3. Hash giả phải là hash bcrypt thật cùng độ khó (tính một lần bằng `get_password_hash` lúc import); passlib ném lỗi với chuỗi hash sai dạng.

Mô phỏng:
- Tạo admin → script in "Mã khôi phục: 483920. Ghi lại và cất kỹ."
- Chủ tiệm quên mật khẩu → nhập `0901234567` + `483920` + mật khẩu mới → 204, đăng nhập được, token cũ chết.
- Kẻ lạ thử `000000`, `111111`, `222222` → ba lần 404, mã bị khoá. Lần thứ tư nhập đúng `483920` → vẫn 404, mật khẩu không đổi.
- Chủ tiệm bị khoá mã → gõ `/reset_password` trên Telegram (hoặc nhờ chạy `create_admin.py --reset`) → nhận mật khẩu tạm và mã mới.
- Nhập SĐT của khách vào endpoint này → 404, không đổi gì.

**Hệ quả đã biết:** kẻ biết SĐT chủ tiệm có thể cố tình nhập sai 3 lần để khoá mã. Không chiếm được tài khoản; chủ tiệm lấy mã mới qua Telegram hoặc script.

**Form trên web** (`frontend/src/screens/LoginScreen.tsx`): thêm dòng "Chủ tiệm quên mật khẩu?"; bấm vào thì form khôi phục (SĐT + mã 6 số + mật khẩu mới) **thay chỗ** form đăng nhập — không render cả hai cùng lúc, vì test hiện có tìm ô theo nhãn "số điện thoại" / "mật khẩu" và sẽ vỡ khi có hai ô trùng nhãn. Form tự kiểm mã đủ 6 chữ số và mật khẩu từ 12 ký tự với câu báo riêng trước khi gửi (lỗi 422 của server tới `api.ts` chỉ thành một câu chung chung, mà `api.ts` ngoài phạm vi). Gọi endpoint trên. Thành công → báo "Đã đổi mật khẩu, anh chị đăng nhập lại ạ" và quay về form đăng nhập. Hỏng → hiện câu lỗi server trả. Dòng "Quên mật khẩu thì anh chị gọi cho tiệm…" của khách giữ nguyên.

Test: đúng mã → 204, đăng nhập được bằng mật khẩu mới, `token_version` tăng, refresh token cũ bị thu hồi; sai mã → 404 cùng thông báo với SĐT không tồn tại, mật khẩu không đổi; sai 3 lần rồi nhập đúng → vẫn 404; ba request sai bắn song song không cho lượt thứ tư (lưu ý hạn mức 5 lần/giờ: một test gọi quá 5 lần trên cùng SĐT hoặc IP sẽ nhận 429 thay vì 404); cấp mã mới thì mở khoá và mã cũ hết hiệu lực; SĐT khách → 404; DB chỉ chứa hash, không chứa 6 số; `UserResponse` không lộ hai trường mới; endpoint không có trong OpenAPI. Frontend (vitest): mở form, gửi đúng payload, hiện lỗi khi 404.

### 2. Phiên Socket.IO (`app/realtime/socketio_service.py`)

Thay `sid_to_user: Dict[str, str]` bằng **một** dict `sid_to_session: Dict[str, SocketSession]`, với

```python
@dataclass(frozen=True)
class SocketSession:
    user_id: str
    token_version: int
    exp: int   # epoch giây, lấy từ claim `exp` của JWT
```

- **`_authenticate(auth)`** trả `(user, session)` hoặc `None`. Từ chối khi: thiếu token, token sai/hết hạn, thiếu `sub`, thiếu `exp`, user không tồn tại, `is_active` false, hoặc `payload.get("tv", 0) != user.token_version` (cùng luật với `app/api/deps.py::get_current_user`).
- **`connect`** lưu session theo `sid`; **`disconnect`** xoá.
- **`_get_session_user(sid) -> Optional[User]`**: không có session, đã quá `exp` (so cùng kiểu với python-jose: theo giây nguyên, hết hạn khi `now > exp` — lệch một giây so với jose thì socket bị ngắt rồi nối lại bằng chính token cũ trong giây đó), user không tồn tại, `is_active` false, hoặc `user.token_version != session.token_version` → trả `None`. Ngược lại trả `user`.
- Cả ba event gọi helper này trước mọi việc khác. Khi `None`:
  - `open_thread` trả `{"error": "unauthorized"}`
  - `send_message` / `confirm_proposal` **không emit gì**, chỉ ngắt. Lý do: `useAgentStream.ts` xoá tin đang chờ khi nhận `error`, còn nếu chỉ bị ngắt thì nó tự gửi lại đúng tin đó sau khi nối lại. (Khác yêu cầu gốc; chủ dự án đã đồng ý.)
  - sau đó xoá `sid` khỏi `sid_to_session` và `await self.sio.disconnect(sid)`; không gọi `run_turn`.
- Chỗ `_stream` đang dùng `sid not in self.sid_to_user` đổi sang dict mới.
- Test hiện có đang gán thẳng `service.sid_to_user["s1"] = ...` (`tests/test_socketio_chat.py`, `tests/salon/turn/test_run.py`): đổi sang một helper test dựng `SocketSession` hợp lệ. `Recorder` thêm `disconnect` ghi lại `sid`.

Lượt đang chạy dở không bị cắt giữa chừng: chỉ kiểm ở đầu mỗi event.

**Socket chỉ nghe, không gửi** *(quyết định của tác giả, sau review)*: màn hình admin nối một lần rồi chỉ nhận `appointment_created` (có tên, SĐT, ghi chú của khách) qua room `admins`, không bao giờ đi qua ba event trên. Nên `emit_to_admins` gọi `_drop_invalid_sessions()` trước khi phát: duyệt `sid_to_session`, sid nào không qua được cùng bộ kiểm của `_get_session_user` thì xoá và `sio.disconnect`. Không thêm task nền. `broadcast` (trạng thái bận/rảnh, thông tin công khai) không cần kiểm.

Mô phỏng: kẻ cầm token admin cũ mở socket và ngồi im. Chủ tiệm gõ `/reset_password`. Khách đặt lịch → trước khi phát `appointment_created`, socket của kẻ đó bị ngắt, không nhận được SĐT khách. Socket của chủ tiệm thật nếu quá `exp` cũng bị ngắt ở đây, rồi tự nối lại nhờ mục 2b (lỡ đúng một thông báo đó; danh sách lịch vẫn tải lại qua REST).

Lưu ý cho test: python-socketio gửi ack sau khi handler trả về, tức sau gói DISCONNECT, nên client không nhận được `{"error": "unauthorized"}` của `open_thread`. Test chỉ khẳng định giá trị trả về của handler.

### 2b. Frontend tự nối lại (`frontend/src/lib/socket.ts`)

Khi server chủ động ngắt, socket.io-client phát `disconnect` với lý do `"io server disconnect"` và **không** tự nối lại. Thêm: nghe `disconnect`, nếu đúng lý do đó thì chạy cùng hàm phục hồi đang dùng cho `connect_error` (gọi `/api/v1/auth/me` → `api.ts` tự xoay token → `socket.connect()`). `releaseSocket` gỡ đúng handler này. Dùng chung cờ `recoveryInFlight`.

Mô phỏng:
- 9:00 cô Lan mở chat. 9:31 cô nhắn → server ngắt, không báo lỗi. Màn hình nháy "mất kết nối" chừng một giây; frontend gọi `/auth/me`, lấy token mới bằng cookie refresh, nối lại, và `useAgentStream` tự gửi lại đúng tin đó. Cô không phải làm gì.
- Kẻ cầm token cũ sau khi nạn nhân đổi mật khẩu: bị ngắt, `/auth/me` trả 401, refresh token đã bị thu hồi → `api.ts` xoá phiên, không nối lại.

**Giới hạn đã biết:** nếu việc nối lại hỏng vì lý do khác (mạng rớt đúng lúc đó), màn hình đứng ở "đang nghĩ" kèm báo mất kết nối cho tới khi có mạng lại.

Test (`socket.test.ts`, vitest): `disconnect` lý do `"io server disconnect"` → gọi `/auth/me` rồi `connect()`; lý do khác (`"transport close"`) → không can thiệp; `/auth/me` hỏng → không `connect()`; `releaseSocket` gỡ handler.

### 3. Kiểm cấu hình prod & tắt endpoint debug

**`validate_production_settings(cfg) -> None`** trong `app/core/config.py`, hàm thuần, gọi từ một `model_validator(mode="after")` của `Settings`. `env != "prod"` thì không làm gì. Ở prod, gom **mọi** vi phạm rồi ném một `ValueError` liệt kê hết:

- `jwt_secret` rỗng, dưới 32 ký tự, hoặc (so không phân biệt hoa thường, đã `strip`) nằm trong danh sách yếu: `change-me`, `changeme`, `secret`, `dev`, `test`, `your-secret-key`
- `cookie_secure` không phải `True`
- `debug` là `True`
- `allowed_origins` rỗng, chứa `"*"`, hoặc có origin không bắt đầu bằng `https://`
- `shop_phone` rỗng (sau `strip`)

Thông báo lỗi nêu tên biến, không in giá trị bí mật. Chỉ áp cho `prod`; `stg` giữ như `dev` *(quyết định của tác giả, đúng phạm vi yêu cầu)*.

**`main.py`**: tách `create_app(cfg: Settings = settings) -> FastAPI`; giữ `app = create_app()` ở cuối module để mọi import hiện có (`from main import app`, `uvicorn main:app`) không đổi. Khi `cfg.env == "prod"`:

- `docs_url=None`, `redoc_url=None`, `openapi_url=None`
- không mount `/static`, không đăng ký `/socket-info`
- `/` chỉ trả `message`, `version`, `health`

`env` khác prod: giữ y nguyên hành vi hiện tại.

Test: mỗi điều kiện fail-hard một ca (dựng `Settings(env="prod", ...)` với bộ giá trị hợp lệ rồi làm hỏng từng cái); bộ hợp lệ thì qua; `env="dev"` với đúng các giá trị yếu vẫn qua. App prod dựng bằng `create_app(settings.model_copy(update={"env": "prod"}))` (không vào lifespan) → `/docs`, `/redoc`, `/openapi.json`, `/socket-info`, `/static/socketio_test.html` đều 404, `/` không có `docs` và `test_client`; app dev vẫn trả 200 cho `/docs` và `/socket-info`.

### 4. Docker, proxy, seed, tạo admin

- **uvicorn**: `requirements.txt` → `uvicorn[standard]==0.35.0`, trùng bản `uv.lock` đang khoá (CIDR trong `--forwarded-allow-ips` đã có ở 0.32.0 — đã kiểm mã nguồn 0.32.0 có `ip_network`). `pyproject.toml` nâng sàn lên `>=0.32.0`. Cài vào `.venv` và chạy lại toàn bộ test.
- **`Dockerfile`**: `CMD` thêm `--proxy-headers --forwarded-allow-ips 127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16`. Không `*`, không `--workers`, giữ nguyên khối chú thích single-worker.
- **`.dockerignore`**: thêm `frontend/`, `.agentbox/`, `.claude/`, `.gemini/`, `evals/`, `*.rar`, `*.tar.gz`, `*.gz`; và các thư mục công cụ đang có thật trong repo: `.playwright-mcp/`, `.superpowers/`, `.agents/`, `.codex/`, `tools/`.
- **`scripts/seed_dev_users.py`**: đầu `main()`, nếu `settings.env == "prod"` thì in lỗi ra stderr và `SystemExit(1)` **trước** khi mở kết nối Mongo.
- **`scripts/create_admin.py`** (mới): `--phone`, `--name`, `--password-stdin`, `--reset`. Tạo xong in mã khôi phục 6 số (mục 1b). `--reset` dành cho admin **đã có**: gọi `reset_admin_password(phone, new_password)` — đổi mật khẩu, thu hồi mọi refresh token, in mã khôi phục mới. `--new-code` chỉ cấp lại mã (mở khoá), không đổi mật khẩu, không đá phiên đang đăng nhập *(quyết định của tác giả: mã bị người lạ cố tình khoá thì không bắt chủ tiệm đổi mật khẩu mỗi lần)*. Cả hai từ chối SĐT không phải admin. Không có flag nhận mật khẩu. Không `--password-stdin` thì hỏi bằng `getpass` hai lần và so khớp. Mật khẩu dưới 12 ký tự → từ chối. Gọi `AuthService.create_user(..., role="admin")`. SĐT sai định dạng, hoặc đã có tài khoản mà không dùng `--reset` → in lỗi tiếng Việt, exit 1. Chạy được ở mọi `env`. Tách phần lõi thành hàm async nhận `db` để test không cần subprocess.
- **Tài liệu**: `RUNBOOK.md` và `PROD_CHECKLIST.md` thêm cách tạo admin prod, lệnh `/reset_password`, việc phải làm lúc lên prod: admin đang có sẵn (và admin tạo qua `POST /auth/users`) chưa có mã cho tới khi chạy `--new-code`, và một mục bắt buộc cho file compose prod (chưa tồn tại, ngoài phạm vi đợt này): không publish cổng 8000 ra ngoài (hoặc chỉ `127.0.0.1:8000`) và không đè `command:` của image. Lý do: `docker-compose.yml` hiện tại đè `command:` nên cờ proxy trong `Dockerfile` không có tác dụng ở dev; và nếu cổng 8000 mở thẳng ra internet thì lưu lượng đi qua gateway Docker (172.x, thuộc dải được tin) có thể giả `X-Forwarded-For` để né hạn mức theo IP.

Test: seed ở prod → exit ≠ 0 và không chạm DB; `create_admin` tạo được admin đăng nhập được, từ chối mật khẩu ngắn, từ chối SĐT trùng; `--reset` làm refresh token cũ và mã cũ chết, từ chối SĐT của khách; `--new-code` mở khoá mà mật khẩu và `token_version` không đổi; một test đọc `Dockerfile` khẳng định có `--proxy-headers`, không có `*` sau `--forwarded-allow-ips`, không có `--workers`.

## Ràng buộc nghiệm thu

- `tests/test_vi_format.py`, `tests/salon/test_architecture_fence.py`, `tests/test_write_fence.py`, `tests/test_regex_budget.py` giữ xanh. `app/services/` không import `app.agents`.
- `.venv/bin/ruff check --select F,E4,E7,E9,W,I` 0 lỗi trên file đã sửa/tạo.
- `.venv/bin/pytest -q` xanh 100% (1.067 test hiện có + test mới), không gọi Azure.
- Frontend: `npm test` xanh (ít nhất `socket.test.ts` và `LoginScreen.test.tsx`).
- Không stage file ngoài việc (`docs/research/**`, `tools/`, các spec/plan langfuse đang untracked).
- Commit message tiếng Anh, chia theo nhóm: (1) chặn reset admin + mã khôi phục + endpoint admin + lệnh Telegram (đi chung vì tin trả lời của bot cần hàm cấp mã), (2) form khôi phục trên màn hình đăng nhập, (3) Socket.IO, (4) frontend reconnect, (5) cấu hình prod + `create_app`, (6) Docker + uvicorn + scripts + tài liệu.

## Để người làm tự quyết

Tên helper test, cách chia file test, câu chữ chính xác của tin bot và thông báo lỗi (giữ giọng "Dạ … ạ", gọi "chủ tiệm" / "anh chị"), cách tổ chức nội bộ `create_app`.
