# Prod Security Hardening Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Đóng sáu lỗ bảo mật chặn đường lên prod: đổi mật khẩu chỉ cần SĐT, người lạ khoá được đăng nhập của người khác, phiên sống sót qua lần đổi mật khẩu, socket không kiểm lại phiên, cấu hình prod không tự chặn, image Docker chứa thừa.

**Architecture:** Mọi luật nằm ở `AuthService` / `RateLimitService`; router chỉ đọc cookie và đặt cookie. "Máy quen" là một collection riêng (`known_devices`), dùng chung cho đăng nhập và mã khôi phục admin. `token_version` là nguồn sự thật duy nhất cho "phiên này còn sống": access token, refresh token và socket đều so với nó.

**Tech Stack:** FastAPI 0.116, Motor/MongoDB 7, python-socketio, pydantic-settings, React 18 + Vite + vitest, pytest-asyncio.

**Spec:** `docs/superpowers/specs/2026-12-13-prod-security-hardening-design.md` — đọc mục được ghi ở mỗi task trước khi làm.

## Global Constraints

- Làm trên `henry/develop`. Không commit lên `main`, không push khi chưa được yêu cầu.
- Commit message tiếng Anh. Chỉ `git add` đúng file của task; không stage `CONTEXT.md` trước Task 12, `docs/research/**`, `tools/`, `.genesis/`, spec/plan langfuse.
- Không sửa `app/agents/salon/**`, `evals/**`. `app/services/` không import `app.agents`.
- Frontend chỉ sửa: `lib/socket.ts`, `lib/api.ts` (chỉ thêm `interface`), `screens/LoginScreen.tsx`, `screens/CustomersScreen.tsx` + `.css`, và test của chúng.
- Không test nào gọi Azure hay mạng ngoài. Test backend cần Mongo ở `localhost:27017`.
- Không bao giờ log mật khẩu, mã khôi phục, token thô.
- Câu cho người dùng: tiếng Việt, "Dạ … ạ", gọi "anh chị" / "chủ tiệm".
- Mỗi task xong: `.venv/bin/ruff check --select F,E4,E7,E9,W,I <file đã sửa>` ra 0 lỗi (file cũ có lỗi sẵn thì sửa luôn trong file đó).
- Lệnh pytest dùng `.venv/bin/python -m pytest`.
- Các nhóm commit của spec được tách nhỏ hơn ở đây (1c → Task 1–2, 1d → Task 4–5, chặn seed prod → Task 7); đây là chủ ý, thứ tự không đổi.

## Review Focus

Năm tình huống spec ngầm đòi hỏi, dễ cắn người dùng thật nhất; mỗi dòng đã có test ở task ghi kèm.

1. Chủ tiệm gõ mã có dấu cách (`483 920`) vì được đọc theo nhóm → form tự bỏ dấu cách, vẫn đổi được (Task 8).
2. Chủ tiệm bấm đúp "Đồng ý cấp" → chỉ cấp một lần, mật khẩu trên màn hình là mật khẩu đang dùng được (Task 2).
3. Một socket chủ tiệm hỏng lúc bị ngắt → các socket chủ tiệm khác vẫn nhận thông báo lịch mới (Task 9).
4. Người đăng nhập từ trước bản này, refresh token chưa có `token_version` → không bị đăng xuất nếu chưa từng đổi mật khẩu (Task 3).
5. `ALLOWED_ORIGINS` prod có nhiều domain, cách nhau bằng phẩy và dấu cách → app khởi động bình thường (Task 11).

## File Structure

| File | Trách nhiệm |
|---|---|
| `app/services/auth.py` | Đăng nhập, máy quen, cấp / đặt lại mật khẩu, mã khôi phục, refresh token |
| `app/services/rate_limit.py` | Thêm `reserve` / `release` |
| `app/models/known_device.py`, `app/repositories/known_device.py` (mới) | Dữ liệu máy quen |
| `app/api/v1/routers/{auth,admin}.py` | HTTP và cookie, không chứa luật |
| `app/realtime/socketio_service.py` | Phiên socket |
| `scripts/create_admin.py` (mới) | Tạo admin, `--reset`, `--new-code` |
| `app/core/config.py`, `main.py` | Kiểm cấu hình prod, `create_app` |

---

### Task 0: Đổi `python-jose` sang `PyJWT` (thêm 2026-12-29)

Chủ dự án chốt 2026-12-29, **làm đầu tiên**. `python-jose` 3.3.0 dính CVE-2024-33663 và CVE-2024-33664; Salona chỉ dùng HS256 và cố định kiểu ký nên khó bị khai thác, nhưng đây là phần giữ cửa đăng nhập. Làm trước Task 9 vì mốc hết hạn thay đổi: jose từ chối khi `now > exp`, PyJWT từ chối khi `now >= exp`.

**Files:**
- Modify: `app/core/security.py`, `requirements.txt`, `pyproject.toml`, `uv.lock`
- Test: `tests/test_access_token.py` (mới)

**Interfaces:**
- Produces: `create_access_token`, `create_access_token_for`, `verify_token` giữ nguyên chữ ký; token sai mọi kiểu đều ném `HTTPException` 401.

- [x] **Step 1: Viết test đỏ:** token do jose 3.3.0 ký vẫn đọc được; `sub` là chuỗi; hết hạn đúng giây `exp`; token hỏng, sai chữ ký, không phải chuỗi, `alg` `HS512` hoặc `none` → 401; không file khai báo thư viện nào còn `jose`.
- [x] **Step 2: Cài đặt.** `PyJWT==2.15.1` ở `requirements.txt`, `>=2.15.1` ở `pyproject.toml`, `uv lock`. Không cần extra `crypto`: HS256 không dùng `cryptography`.
- [x] **Step 3: Chạy** test đăng nhập, rồi toàn bộ test backend.
- [x] **Step 4: Commit** `fix(auth): replace python-jose with PyJWT`

---

### Task 1: Chủ tiệm cấp mật khẩu cho khách, xoá đường công khai (backend)

Spec: mục 1 (đoạn đầu), 1c phần Backend.

**Files:**
- Modify: `app/services/auth.py`, `app/api/v1/routers/auth.py`, `app/api/v1/routers/admin.py`, `app/api/v1/schemas.py`
- Test: `tests/test_customer_password_reset.py` (mới), `tests/test_auth_service.py`, `tests/test_deps.py`, `tests/test_refresh_token.py`

**Interfaces:**
- Produces: `AuthService.reset_customer_password(user_id: str, actor_id: str) -> str`; `POST /api/v1/admin/users/{user_id}/reset-password` → 200 `{"password": str}`; schema `ResetCustomerPasswordResponse(password: str)`.
- Removes: route `POST /auth/reset-password`, `ResetPasswordRequest`, `AuthService.reset_password`, `RESET_LIMIT`, `RESET_WINDOW_SECONDS`.

- [ ] **Step 1: Viết test đỏ** trong `tests/test_customer_password_reset.py` (fixture `admin_headers` / `user_headers` chép theo `tests/test_api_flow.py`, trả thêm user):

```python
async def test_owner_issues_a_new_password(async_client, test_db, admin, lan):
    resp = await async_client.post(
        f"/api/v1/admin/users/{lan.id}/reset-password", headers=admin.headers)
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-store"
    password = resp.json()["password"]
    assert re.fullmatch(r"[0-9]{8}", password)
    svc = AuthService(test_db)
    assert await svc.authenticate("0912345678", password, ip="1.1.1.1")
    assert await svc.authenticate("0912345678", "matkhau123", ip="1.1.1.1") is None

async def test_reset_kills_old_sessions(test_db, lan):
    # raw = issue_refresh_token trước; reset_customer_password;
    # token_version tăng đúng 1; consume_refresh_token(raw) ném InvalidRefreshTokenError

@pytest.mark.parametrize("target", ["000000000000000000000000", "khong-phai-id", "<admin id>"])
async def test_unknown_or_admin_target_is_404_and_changes_nothing(...): ...

async def test_customer_cannot_call_it(...):        # 403; không đăng nhập → 401
async def test_password_is_never_logged(monkeypatch, ...):
    # thay app.services.auth.logger bằng bộ ghi; password không nằm trong repr của lời gọi nào;
    # có đúng một sự kiện "customer_password_reset" mang user_id và actor_id
async def test_public_reset_route_is_gone(async_client, lan):   # POST /api/v1/auth/reset-password → 404
```

- [ ] **Step 2: Chạy, thấy đỏ:** `.venv/bin/python -m pytest tests/test_customer_password_reset.py -q`
- [ ] **Step 3: Cài đặt.** Mật khẩu: `f"{secrets.randbelow(10**8):08d}"`. Sai đích → `NotFoundError("Không tìm thấy khách")`. Gọi `set_password` rồi `revoke_all_refresh_tokens`. Router: `Depends(require_admin)`, không body, đặt header `Cache-Control: no-store`.
- [ ] **Step 4: Xoá đường công khai và chuyển test cũ.** `tests/test_auth_service.py`: xoá `test_reset_password_for_unknown_phone_raises`, `test_reset_password_is_rate_limited_per_phone`, `test_reset_password_is_rate_limited_per_ip`; các lời gọi còn lại ở ba file chuyển sang `reset_customer_password(str(user.id), actor_id="test")` và dùng mật khẩu hàm trả về.
- [ ] **Step 5: Chạy xanh:** `.venv/bin/python -m pytest tests/test_customer_password_reset.py tests/test_auth_service.py tests/test_deps.py tests/test_refresh_token.py tests/test_api_flow.py -q`; `grep -rn "RESET_LIMIT\|ResetPasswordRequest" app tests` không còn kết quả.
- [ ] **Step 6: Commit** `feat(auth): let only the owner reissue customer passwords and drop public reset`

### Task 2: Nút "Cấp mật khẩu mới" ở màn Khách hàng

Spec: mục 1c phần Frontend và Mô phỏng.

**Files:**
- Modify: `frontend/src/screens/CustomersScreen.tsx`, `CustomersScreen.css`, `frontend/src/lib/api.ts`
- Test: `frontend/src/screens/CustomersScreen.test.tsx`

**Interfaces:**
- Consumes: endpoint của Task 1.
- Produces: `interface ResetCustomerPasswordResponse { password: string }` trong `api.ts`.

- [ ] **Step 1: Viết test đỏ** (stub `fetch` như file hiện có; khoanh vùng bằng `within(card)`):
  - `asks before issuing`: bấm "Cấp mật khẩu mới" → thấy "Cấp mật khẩu mới cho Cô Lan (0912345678)? Mật khẩu cũ sẽ không dùng được nữa."; chưa có POST nào.
  - `cancel issues nothing`: "Không cấp nữa" → nút ban đầu trở lại, 0 POST.
  - `shows the password in that customer's card`: "Đồng ý cấp" → POST `/api/v1/admin/users/u1/reset-password` không body; thẻ Cô Lan có "Mật khẩu mới là 48291736 — anh chị đọc cho khách ghi nhớ ngay ạ."; thẻ Cô Hoa không có.
  - `double click issues once`: `userEvent.dblClick` nút đồng ý khi fetch còn treo → đúng 1 POST.
  - `hides the password`: bấm "Đã đọc cho khách" → số biến mất; mở thẻ khác cũng làm số biến mất.
  - `error stays in the card`: server 500 → câu lỗi nằm trong thẻ đó, `role="alert"`.
  - `nameless customer`: `full_name: null` → "Cấp mật khẩu mới cho khách số 0912345678? …".
- [ ] **Step 2: Chạy, thấy đỏ:** `cd frontend && npx vitest run src/screens/CustomersScreen.test.tsx`
- [ ] **Step 3: Cài đặt.** Một state `reset: { userId; phase: "confirm" | "busy" | "done" | "error"; password?; message? } | null` ở màn hình — một thẻ mở mỗi lúc là hệ quả của việc chỉ có một state. Khoá bấm đúp bằng `phase === "busy"` **và** một `useRef`, vì state chưa kịp render lại giữa hai cú bấm. Dùng `api.postNoBody`.
- [ ] **Step 4: Chạy xanh** lệnh ở Step 2, rồi `npx tsc -b`.
- [ ] **Step 5: Commit** `feat(web): add owner button to reissue a customer password`

### Task 3: Refresh token gắn `token_version`

Spec: mục 1e.

**Files:**
- Modify: `app/models/refresh_token.py`, `app/repositories/refresh_token.py`, `app/services/auth.py`, `app/api/v1/routers/auth.py`
- Test: `tests/test_refresh_token.py`

**Interfaces:**
- Produces: `RefreshToken.token_version: int = 0`; `RefreshTokenRepository.create_token(user_id, family_id, token_hash, expires_at, token_version: int)`; `AuthService.issue_refresh_token(user_id: str, token_version: int, family_id: Optional[str] = None) -> str`.

- [ ] **Step 1: Viết test đỏ:**

```python
async def test_token_written_after_a_password_change_is_dead(test_db):
    svc = AuthService(test_db)
    user = await svc.create_user("0912345678", "matkhau123", "Cô Lan")
    await svc.reset_customer_password(str(user.id), actor_id="test")
    late = await svc.issue_refresh_token(str(user.id), user.token_version)  # phiên bản CŨ
    with pytest.raises(InvalidRefreshTokenError):
        await svc.consume_refresh_token(late)

async def test_rotation_copies_the_version_from_the_old_record(test_db):
    # xoay một lần; bản ghi mới có token_version bằng bản ghi cũ

async def test_legacy_record_without_version_still_works(test_db):
    # $unset token_version trên bản ghi; user.token_version == 0 → consume thành công

async def test_refresh_endpoint_rejects_a_stale_version(async_client, test_db):
    # cookie refresh mang token `late` như trên → POST /api/v1/auth/refresh trả 401
```

- [ ] **Step 2: Chạy, thấy đỏ:** `.venv/bin/python -m pytest tests/test_refresh_token.py -q`
- [ ] **Step 3: Cài đặt.** `consume_refresh_token` so `record.token_version != user.token_version` → `InvalidRefreshTokenError`, đặt sau bước tra user và trước `mark_used`. Xoay thì truyền `record.token_version`. Login truyền `user.token_version` của object vừa được `authenticate` trả về.
- [ ] **Step 4: Sửa các lời gọi cũ** trong `tests/` truyền `user.token_version`.
- [ ] **Step 5: Chạy xanh:** `.venv/bin/python -m pytest tests/test_refresh_token.py tests/test_auth_cookies.py tests/test_api_flow.py tests/test_deps.py -q`
- [ ] **Step 6: Commit** `fix(auth): bind refresh tokens to token_version`

### Task 4: Hạn mức đăng nhập giữ chỗ trước

Spec: mục 1d bước 4.

**Files:**
- Modify: `app/services/rate_limit.py`, `app/services/auth.py`, `app/core/security.py`
- Test: `tests/test_rate_limit.py`, `tests/test_auth_service.py`

**Interfaces:**
- Produces: `RateLimitService.reserve(key: str, limit: int, window_seconds: int) -> ObjectId` (ném `RateLimitedError`); `RateLimitService.release(mark_id: ObjectId) -> None`; `app.core.security.DUMMY_PASSWORD_HASH: str`.
- `check`, `hit`, `check_and_hit`, `refund` giữ nguyên chữ ký và hành vi (`budget.py` của agent đang dùng).

- [ ] **Step 1: Viết test đỏ:**

```python
async def test_reserve_rejects_past_the_limit_without_leaving_a_mark(test_db):
    svc = RateLimitService(test_db)
    for _ in range(3):
        await svc.reserve("k", 3, 900)
    with pytest.raises(RateLimitedError):
        await svc.reserve("k", 3, 900)
    assert await test_db["rate_limits"].count_documents({"key": "k"}) == 3

async def test_release_removes_only_its_own_mark(test_db): ...   # 2 dấu cùng khoá, release 1 → còn đúng dấu kia

async def test_parallel_guesses_cannot_exceed_the_limit(test_db, monkeypatch):
    # đếm số lần app.services.auth.verify_password được gọi;
    # asyncio.gather 30 authenticate sai, cùng SĐT, mỗi lần một IP
    assert calls <= 10

async def test_blocked_phone_does_not_keep_an_ip_mark(test_db): ...
    # login:phone đầy → authenticate ném RateLimitedError, login:ip:<ip mới> có 0 dấu

@pytest.mark.parametrize("phone", ["0999999999", "abc"])
async def test_unknown_phone_still_runs_one_bcrypt(test_db, monkeypatch, phone): ...  # calls == 1
# thêm một ca: user is_active=False, đúng mật khẩu → None, calls == 1
```

- [ ] **Step 2: Chạy, thấy đỏ:** `.venv/bin/python -m pytest tests/test_rate_limit.py tests/test_auth_service.py -q`
- [ ] **Step 3: Cài đặt.** `reserve` ghi bản ghi cùng dạng với `hit` (`key`, `created_at`, `expires_at`; thiếu `expires_at` thì TTL không dọn được, test đầu tiên assert trường này): insert, rồi đếm; `> limit` thì `delete_one({"_id": mark_id})` và ném. `authenticate`: giữ chỗ lần lượt từng khoá; khoá sau bị chặn thì release các khoá đã giữ. Request qua được hạn mức luôn chạy đúng một `verify_password`, request bị 429 không chạy lần nào; dùng `DUMMY_PASSWORD_HASH` khi không có user hoặc user bị khoá. Đúng → release hết; sai hoặc lỗi → để nguyên dấu.
- [ ] **Step 4: Chạy xanh** lệnh Step 2 cùng `tests/test_api_flow.py`.
- [ ] **Step 5: Commit** `fix(auth): reserve login attempts before checking the password`

### Task 5: Máy quen khi đăng nhập

Spec: mục 1b phần "Thiết bị quen", mục 1d.

**Files:**
- Create: `app/models/known_device.py`, `app/repositories/known_device.py`
- Modify: `app/infrastructure/database.py` (`ensure_indexes`), `app/services/auth.py`, `app/api/v1/routers/auth.py`
- Test: `tests/test_known_device.py` (mới), `tests/test_api_flow.py`

**Interfaces:**
- Consumes: `reserve` / `release` (Task 4), `_hash_token` (có sẵn).
- Produces:
  - `KnownDevice(BaseDocument)`: `user_id: str`, `token_hash: str`, `attempts: int = 0`, `last_used_at: datetime`, `expires_at: datetime`. Collection `known_devices`.
  - `KnownDeviceRepository`: `create_device(user_id, token_hash, expires_at) -> KnownDevice`; `find_valid(user_id, token_hash) -> Optional[KnownDevice]` (lọc `expires_at > now` và `attempts < 5` trong truy vấn); `touch(device_id: str, expires_at) -> bool` (`attempts=0`, `last_used_at=now`); `trim(user_id, keep: int) -> None` (xoá theo `last_used_at` cũ nhất); `delete` dùng hàm có sẵn của `BaseRepository`; `delete_for_user(user_id, keep_token_hash: Optional[str] = None) -> None`.
  - Hằng trong `app/services/auth.py`: `DEVICE_DAYS = 365`, `DEVICE_CAP = 5`; trong repository: `DEVICE_MAX_ATTEMPTS = 5`.
  - `AuthService.find_known_device(user: Optional[User], device_token: Optional[str]) -> Optional[KnownDevice]`; user `None` hoặc `is_active=False` → `None` (máy lạ)
  - `AuthService.authenticate(phone, password, ip, device_token: Optional[str] = None) -> Optional[User]`
  - `AuthService.remember_device(user: User, device_token: Optional[str]) -> Optional[str]`: trả token router phải đặt vào cookie (token cũ khi gia hạn, token mới khi cấp); `None` = không đặt cookie, vì `token_version` đã đổi giữa chừng.
  - Router: `DEVICE_COOKIE = "known_device"`.

- [ ] **Step 1: Viết test đỏ** trong `tests/test_known_device.py`:

```python
async def test_spam_does_not_lock_a_known_device(async_client, test_db, lan):
    await login(async_client, "0912345678", "matkhau123")             # nhận cookie
    limiter = RateLimitService(test_db)
    for key in ("login:phone:0912345678", "login:ip:127.0.0.1"):
        for _ in range(10):
            await limiter.hit(key, 900)
    assert (await login(async_client, "0912345678", "matkhau123")).status_code == 200
    async_client.cookies.clear()
    assert (await login(async_client, "0912345678", "matkhau123")).status_code == 429
```

  Cùng file, mỗi dòng một test:
  - cookie có `HttpOnly`, `SameSite=strict`, `Path=/api/v1/auth`, `Max-Age=31536000`, và `Secure` khi `cookie_secure=True`; DB chỉ có SHA-256, không có token thô;
  - đăng nhập sai không có cookie `known_device`; logout không xoá nó;
  - cookie rác / của user khác / bản ghi `expires_at` đã qua / `attempts == 5` → đi đường máy lạ (429 khi `login:phone` đầy) và lần đăng nhập đúng kế tiếp cấp token mới;
  - sai trên máy quen chỉ ghi `login:device:<hash>`; sai trên máy lạ không ghi khoá đó;
  - máy quen sai 10 lần → 429 cả khi nhập đúng, bản ghi còn nguyên;
  - đăng nhập lại bằng cookie hợp lệ: vẫn 1 bản ghi, `attempts` về 0, `expires_at` được đẩy lên;
  - 6 lần đăng nhập không cookie → còn 5 bản ghi, bản bị xoá là bản có `last_used_at` cũ nhất dù không phải bản tạo sớm nhất;
  - `remember_device(user_cu, None)` sau khi `token_version` trong DB đã tăng → `None` và 0 bản ghi;
  - khách được cấp mật khẩu mới (Task 1) khi `login:phone` đang đầy → đăng nhập được bằng cookie cũ.
- [ ] **Step 2: Chạy, thấy đỏ:** `.venv/bin/python -m pytest tests/test_known_device.py -q`
- [ ] **Step 3: Model, repository, index:** unique `token_hash`; `user_id`; TTL `expires_at` (`expireAfterSeconds=0`).
- [ ] **Step 4: `authenticate` và `remember_device`.** Tra user trước, rồi thiết bị, rồi chọn khoá: máy quen chỉ `login:device:<token_hash>`, máy lạ như Task 4. `remember_device`: thiết bị còn hợp lệ và `touch` trả True → trả token cũ; ngược lại tạo mới, đọc lại user, `token_version` khác → `delete` bản vừa tạo và trả `None`; cuối cùng `trim(user_id, keep=DEVICE_CAP)`.
- [ ] **Step 5: Router login** đọc `Cookie(default=None, alias=DEVICE_COOKIE)`, đặt cookie khi hàm trả token.
- [ ] **Step 6: `tests/test_api_flow.py`:** thêm `async_client.cookies.clear()` đầu `test_repeated_wrong_passwords_end_in_429_not_401` và `test_lockout_also_refuses_the_correct_password`.
- [ ] **Step 7: Chạy xanh:** `.venv/bin/python -m pytest tests/test_known_device.py tests/test_api_flow.py tests/test_auth_cookies.py tests/test_auth_service.py -q`
- [ ] **Step 8: Commit** `feat(auth): give known devices their own login attempt budget`

### Task 6: Mã khôi phục 6 số cho admin

Spec: mục 1 (`reset_admin_password`), 1b.

**Files:**
- Modify: `app/models/user.py`, `app/repositories/user.py`, `app/repositories/known_device.py`, `app/services/auth.py`, `app/api/v1/schemas.py`, `app/api/v1/routers/auth.py`
- Test: `tests/test_admin_recovery.py` (mới)

**Interfaces:**
- Consumes: Task 4 (`DUMMY_PASSWORD_HASH`), Task 5 (repository, `find_known_device`).
- Produces:
  - `User.recovery_code_hash: Optional[str] = None`, `User.recovery_code_attempts: int = 0`.
  - `UserRepository.set_recovery_code(user_id, code_hash) -> None` (đặt attempts về 0); `claim_recovery_attempt(user_id, code_hash) -> bool` (nguyên tử, điều kiện `attempts < 3` và hash khớp); `clear_recovery_attempts(user_id) -> None`.
  - `KnownDeviceRepository.claim_attempt(token_hash) -> Optional[KnownDevice]` (nguyên tử, trả bản ghi **sau** khi tăng).
  - `AuthService.issue_recovery_code(user_id: str) -> str`
  - `AuthService.reset_admin_password(phone: str, new_password: str) -> str` (trả mã mới)
  - `AuthService.reset_admin_password_with_code(phone: str, code: str, new_password: str, ip: str, device_token: Optional[str] = None) -> None`
  - Hằng: `RECOVERY_LIMIT = 5`, `RECOVERY_WINDOW_SECONDS = 3600`, `RECOVERY_MAX_ATTEMPTS = 3`.
  - Schema `AdminResetPasswordRequest`: `phone: str`; `recovery_code: str` với `pattern=r"^[0-9]{6}$"` (`\d` của pydantic nhận cả chữ số ngoài ASCII); `new_password: str`, `min_length=12`.
  - `POST /api/v1/auth/admin/reset-password` → 204, `include_in_schema=False`.

- [ ] **Step 1: Viết test đỏ.** Ca chính:

```python
async def test_locked_stranger_lane_does_not_block_the_owner_device(async_client, test_db, owner):
    # owner: admin 0901234567 đã đăng nhập trên async_client, code = issue_recovery_code(...)
    async with stranger_client() as s:                       # không cookie
        for wrong in ("000000", "111111", "222222"):
            assert (await recover(s, wrong)).status_code == 404
        assert (await recover(s, owner.code)).status_code == 404     # đã khoá
    assert (await recover(async_client, owner.code)).status_code == 204
    fresh = await test_db["users"].find_one({"phone": "0901234567"})
    assert fresh["recovery_code_attempts"] == 3              # không mở lại cho người lạ
```

  Mọi client test đều là IP `127.0.0.1`, nên mỗi test gửi tối đa 5 request đường máy lạ; cần hơn thì parametrize hoặc xoá `rate_limits` giữa các ca.

  (Mã sai trong test phải khác mã thật; chọn bằng cách loại trừ.) Cùng file, mỗi dòng một test:
  - đúng mã từ máy lạ → 204; mật khẩu mới dùng được, cũ không; `token_version` tăng 1; refresh token cũ chết; `known_devices` của admin trống; attempts về 0; mã dùng lại được lần sau;
  - đúng mã từ máy quen → máy đó còn, `attempts == 0`, các máy khác bị xoá; đăng nhập được ngay khi `login:phone` đang đầy;
  - máy quen sai 5 lần → sau lần 5 bản ghi biến mất, `recovery_code_attempts` vẫn 0, không có dấu `adminreset:*` nào;
  - ba request sai song song từ máy lạ rồi một request đúng → 404;
  - `adminreset:phone` và `adminreset:ip` đầy: máy lạ 429, máy quen đúng mã 204;
  - SĐT khách, SĐT không tồn tại, admin bị khoá, admin chưa có mã, mã sai → cùng status và cùng `detail` "Không tìm thấy tài khoản với số này";
  - khách gửi cookie + SĐT của chính mình → ghi đủ hai dấu `adminreset:*`;
  - cookie của admin A với SĐT admin B, và cookie rác → đường máy lạ, ghi đủ hai dấu `adminreset:*`;
  - `issue_recovery_code` chạy lại: mã cũ hết hiệu lực, khoá được mở; `claim_recovery_attempt` với hash cũ trả False;
  - mã thay sau khi máy quen trừ lượt → mã cũ bị từ chối;
  - mọi nhánh trả 404 hoặc 204 gọi `verify_password` đúng một lần; mọi nhánh, kể cả 429, không có header `Set-Cookie`;
  - SĐT gõ `+84 901 234 567` vẫn đổi được; SĐT sai dạng → 400; mã 5 số hoặc mật khẩu 11 ký tự → 422;
  - `reset_admin_password`: xoá hết máy quen, mã cũ chết, SĐT khách → `NotFoundError`;
  - DB không chứa mã thô; `/auth/me` không có hai trường mới; `/openapi.json` không có đường này; log không chứa mã hay mật khẩu, có sự kiện `admin_password_reset` mang SĐT.
- [ ] **Step 2: Chạy, thấy đỏ:** `.venv/bin/python -m pytest tests/test_admin_recovery.py -q`
- [ ] **Step 3: Cài đặt** theo đúng thứ tự 4 bước ở spec 1b "Endpoint". Hạn mức dùng `check_and_hit`. Máy quen: sau `claim_attempt` đọc lại user để lấy hash mã hiện tại; sai mà `attempts == 5` thì `delete`. Thành công: `set_password`, `revoke_all_refresh_tokens`, rồi `delete_for_user(user_id, keep_token_hash=…)` + `touch` (truyền lại `expires_at` hiện có của bản ghi) cho máy quen, hoặc `delete_for_user(user_id)` + `clear_recovery_attempts` cho máy lạ.
- [ ] **Step 4: Chạy xanh** lệnh Step 2 cùng `tests/test_regex_budget.py tests/test_known_device.py`.
- [ ] **Step 5: Commit** `feat(auth): add owner recovery code endpoint`

### Task 7: `scripts/create_admin.py` và chặn seed ở prod

Spec: mục 4 (hai gạch đầu dòng về script).

**Files:**
- Create: `scripts/create_admin.py`
- Modify: `scripts/seed_dev_users.py`
- Test: `tests/test_create_admin.py` (mới)

**Interfaces:**
- Consumes: `issue_recovery_code`, `reset_admin_password` (Task 6).
- Produces: `create_admin(db, phone, name, password) -> str`, `reset_admin(db, phone, password) -> str`, `new_code(db, phone) -> str` (đều trả mã 6 số); `main(argv: list[str] | None = None) -> int`.

- [ ] **Step 1: Viết test đỏ:** tạo admin rồi đăng nhập được và mã khớp hash trong DB; mật khẩu 11 ký tự bị từ chối ở `create_admin` và `reset_admin`; SĐT trùng, SĐT sai dạng bị từ chối; `reset_admin` / `new_code` từ chối SĐT khách; `new_code` mở khoá mà `hashed_password`, `token_version`, `known_devices` không đổi; `main` in "Mã khôi phục: NNNNNN. Ghi lại và cất kỹ." và trả 0, lỗi nghiệp vụ in câu tiếng Việt ra stderr và trả 1; `--reset` cùng `--new-code` → argparse báo lỗi; `seed_dev_users.main()` với `settings.env = "prod"` → `SystemExit(1)` và hàm mở kết nối không được gọi.
- [ ] **Step 2: Chạy, thấy đỏ:** `.venv/bin/python -m pytest tests/test_create_admin.py -q`
- [ ] **Step 3: Cài đặt.** Cờ: `--phone` (bắt buộc), `--name`, `--password-stdin`, `--reset` | `--new-code` (nhóm loại trừ). Không có cờ nhận mật khẩu. Không `--password-stdin` thì `getpass` hai lần và so khớp. `main` là hàm sync bọc `asyncio.run`, gọi `ensure_indexes` trước khi ghi. **Test của `main` là `def` thường và phải monkeypatch `settings.mongo_db_name` sang DB test**, nếu không sẽ tạo admin thật trong DB dev.
- [ ] **Step 4: Chạy xanh** lệnh Step 2.
- [ ] **Step 5: Commit** `feat(scripts): add create_admin and refuse dev seeding in prod`

### Task 8: Form khôi phục trên màn đăng nhập

Spec: mục 1b "Form trên web".

**Files:**
- Modify: `frontend/src/screens/LoginScreen.tsx`
- Test: `frontend/src/screens/LoginScreen.test.tsx`

**Interfaces:**
- Consumes: `POST /api/v1/auth/admin/reset-password` body `{phone, recovery_code, new_password}` → 204 (Task 6).

- [ ] **Step 1: Viết test đỏ:** nút "Tôi là chủ tiệm, quên mật khẩu" thay form đăng nhập bằng form có ba ô "Số điện thoại", "Mã khôi phục 6 số", "Mật khẩu mới" và nút "Đổi mật khẩu" (không còn nút "Đăng nhập"); gõ `483 920` → payload `recovery_code: "483920"`; mã 5 số → "Mã khôi phục gồm 6 chữ số ạ." và 0 request; mật khẩu 11 ký tự → "Mật khẩu mới cần ít nhất 12 ký tự ạ." và 0 request; 204 → quay về form đăng nhập kèm "Đã đổi mật khẩu, anh chị đăng nhập lại ạ"; 404 → hiện `detail` server trong `role="alert"`; "Quay lại đăng nhập" trở về; câu "Quên mật khẩu thì anh chị gọi cho tiệm…" vẫn còn ở form đăng nhập.
- [ ] **Step 2: Chạy, thấy đỏ:** `cd frontend && npx vitest run src/screens/LoginScreen.test.tsx`
- [ ] **Step 3: Cài đặt** component `OwnerRecoveryForm({ onDone, onBack })` trong cùng file. Ô mật khẩu `type="password"`, `autoComplete="new-password"`; ô mã `inputMode="numeric"`, `autoComplete="off"`.
- [ ] **Step 4: Chạy xanh** lệnh Step 2 và `npx tsc -b`.
- [ ] **Step 5: Commit** `feat(web): add owner password recovery form`

### Task 9: Socket kiểm lại phiên ở mỗi event (backend)

Spec: mục 2.

**Files:**
- Modify: `app/realtime/socketio_service.py`
- Create: `tests/socket_helpers.py`
- Test: `tests/test_socketio_session.py` (mới), `tests/test_socketio_chat.py`, `tests/salon/turn/test_run.py`

**Interfaces:**
- Produces: `SocketSession(user_id: str, token_version: int, exp: int)` (frozen dataclass); `SocketIOService.sid_to_session: Dict[str, SocketSession]` thay `sid_to_user`; `_authenticate(auth) -> Optional[tuple[User, SocketSession]]`; `_get_session_user(sid) -> Optional[User]`; `_drop_invalid_sessions() -> None`; helper test `session_for(user, *, exp: int | None = None) -> SocketSession` (mặc định `exp` = giờ hiện tại + 3600).

- [ ] **Step 1: Viết test đỏ:** `_authenticate` từ chối `tv` cũ, token thiếu `exp`, user bị khoá; mỗi event trong `open_thread` / `send_message` / `confirm_proposal` × mỗi lý do trong {hết `exp`, `token_version` tăng, `is_active=False`} → `sio.disconnect(sid)` đúng một lần, sid biến khỏi `sid_to_session`, `run_turn` không chạy, không emit gì, `open_thread` trả `{"error": "unauthorized"}`; `now == exp - 1` vẫn hợp lệ, `now == exp` thì không (cùng mốc với PyJWT, Task 0); `emit_to_admins`: socket admin mang `token_version` cũ bị ngắt **trước** khi emit, socket hợp lệ không bị; `disconnect` ném lỗi cho một sid → các sid khác vẫn được kiểm và event vẫn được phát; `broadcast` không ngắt ai.
- [ ] **Step 2: Chạy, thấy đỏ:** `.venv/bin/python -m pytest tests/test_socketio_session.py -q`
- [ ] **Step 3: Cài đặt.** `_drop_invalid_sessions` duyệt bản chụp `list(self.sid_to_session)`; lỗi `disconnect` thì log và đi tiếp. Lỗi Mongo khi kiểm thì để nổi lên: không phát SĐT khách khi chưa kiểm được phiên.
- [ ] **Step 4: Chuyển test cũ** sang `session_for(user)`; `Recorder` thêm `async def disconnect(self, sid)` ghi vào `self.disconnected`.
- [ ] **Step 5: Chạy xanh:** `.venv/bin/python -m pytest tests/test_socketio_session.py tests/test_socketio_chat.py tests/test_socket_notifier.py tests/salon/turn/test_run.py -q`; `grep -rn sid_to_user app tests` không còn kết quả.
- [ ] **Step 6: Commit** `fix(realtime): revalidate the session on every socket event`

### Task 10: Frontend tự nối lại khi server ngắt

Spec: mục 2b. **Phải lên cùng Task 9**, không thì chat đứng khi token hết hạn.

**Files:**
- Modify: `frontend/src/lib/socket.ts`
- Test: `frontend/src/lib/socket.test.ts`

- [ ] **Step 1: Viết test đỏ:** `fire("disconnect", "io server disconnect")` (với `active = false`) → 1 lần `api.get("/api/v1/auth/me")` rồi `connect()`; `"transport close"` → 0 lần; `/auth/me` hỏng → không `connect()`; `disconnect` và `connect_error` bắn liền nhau → đúng 1 lần `/auth/me`; `releaseSocket` gỡ cả hai handler nội bộ và không gỡ handler `disconnect` của consumer khác.
- [ ] **Step 2: Chạy, thấy đỏ:** `cd frontend && npx vitest run src/lib/socket.test.ts`
- [ ] **Step 3: Cài đặt.** Tách `recover()` dùng chung `recoveryInFlight`; `installAuthRecovery` trả hàm gỡ `() => void` thay cho handler, `releaseSocket` gọi hàm đó.
- [ ] **Step 4: Chạy xanh** lệnh Step 2 và `npx vitest run src/hooks`.
- [ ] **Step 5: Commit** `fix(web): reconnect after the server drops an expired socket`

### Task 11: Kiểm cấu hình prod và tắt endpoint debug

Spec: mục 3.

**Files:**
- Modify: `app/core/config.py`, `main.py`
- Test: `tests/test_prod_config.py` (mới)

**Interfaces:**
- Produces: `validate_production_settings(cfg: Settings) -> None` (ném `ValueError`); `create_app(cfg: Settings = settings) -> FastAPI` trong `main.py`; `app = create_app()` giữ ở cuối module.

- [ ] **Step 1: Viết test đỏ:**

```python
GOOD = dict(env="prod", debug=False, cookie_secure=True, shop_phone="0287654321",
            jwt_secret="x9" * 20, allowed_origins="https://tiem.vn, https://www.tiem.vn")

def test_valid_prod_settings_pass():
    assert Settings(**GOOD).allowed_origins == ["https://tiem.vn", "https://www.tiem.vn"]

@pytest.mark.parametrize("bad, name", [
    ({"jwt_secret": ""}, "JWT_SECRET"), ({"jwt_secret": "a" * 31}, "JWT_SECRET"),
    ({"jwt_secret": " Change-Me "}, "JWT_SECRET"), ({"cookie_secure": False}, "COOKIE_SECURE"),
    ({"debug": True}, "DEBUG"), ({"allowed_origins": ""}, "ALLOWED_ORIGINS"),
    ({"allowed_origins": "*"}, "ALLOWED_ORIGINS"),
    ({"allowed_origins": "https://tiem.vn,http://tiem.vn"}, "ALLOWED_ORIGINS"),
    ({"shop_phone": "  "}, "SHOP_PHONE")])
def test_each_weak_value_is_refused_in_prod(bad, name):
    with pytest.raises(ValidationError, match=name):
        Settings(**{**GOOD, **bad})
    Settings(**{**GOOD, **bad, "env": "dev"})      # dev vẫn chạy
```

  Thêm: nhiều vi phạm cùng lúc → thông báo nêu đủ mọi tên biến và không chứa giá trị `jwt_secret`; `create_app(settings.model_copy(update={"env": "prod"}))` → `/docs`, `/redoc`, `/openapi.json`, `/socket-info`, `/static/socketio_test.html` đều 404 và `/` trả đúng ba khoá `message`, `version`, `health`; app dev trả 200 cho `/docs` và `/socket-info`.
- [ ] **Step 2: Chạy, thấy đỏ:** `.venv/bin/python -m pytest tests/test_prod_config.py -q`
- [ ] **Step 3: Cài đặt.** `ValidationError` của pydantic tự in `input_value`: đặt `"hide_input_in_errors": True` trong `model_config` để không lộ bí mật. `create_app` chuyển nguyên middleware, exception handler, router và route hiện có vào trong hàm; `lifespan` giữ nguyên ở module.
- [ ] **Step 4: Chạy xanh:** `.venv/bin/python -m pytest tests/test_prod_config.py tests/test_config.py tests/test_startup.py tests/test_api_flow.py -q`
- [ ] **Step 5: Commit** `feat(config): refuse weak production settings and hide debug routes`

### Task 12: Docker, uvicorn, tài liệu, chạy lại toàn bộ

Spec: mục 4 phần còn lại, "Ràng buộc nghiệm thu".

**Files:**
- Modify: `requirements.txt`, `pyproject.toml`, `uv.lock`, `Dockerfile`, `.dockerignore`, `RUNBOOK.md`, `PROD_CHECKLIST.md`, `CONTEXT.md`, `docs/superpowers/specs/2026-08-15-admin-password-reset-telegram-design.md`
- Test: `tests/test_docker_files.py` (mới)

- [ ] **Step 1: Viết test đỏ** đọc file dạng text: dòng bắt đầu bằng `CMD [` (không phải `CMD` của `HEALTHCHECK`) có `--proxy-headers` và `--forwarded-allow-ips` với đúng `127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16`, không có `*`, không có `--workers`; `.dockerignore` có đủ `frontend/`, `.agentbox/`, `.claude/`, `.gemini/`, `evals/`, `*.rar`, `*.tar.gz`, `*.gz`, `.playwright-mcp/`, `.superpowers/`, `.agents/`, `.codex/`, `tools/`; `uvicorn.__version__ == "0.35.0"`; `uvicorn.middleware.proxy_headers.ProxyHeadersMiddleware` với danh sách trên: client `172.18.0.5` gửi `X-Forwarded-For: 203.0.113.9` → app thấy `203.0.113.9`; client `203.0.113.7` gửi cùng header → app vẫn thấy `203.0.113.7`.
- [ ] **Step 2: Chạy, thấy đỏ:** `.venv/bin/python -m pytest tests/test_docker_files.py -q`
- [ ] **Step 3: Cài đặt.** `uvicorn[standard]==0.35.0` ở `requirements.txt`, `>=0.32.0` ở `pyproject.toml` và dòng `specifier` tương ứng trong `uv.lock`. Cài vào venv: `.venv/bin/python -m pip install "uvicorn[standard]==0.35.0"` (`.venv/bin/pip` đang hỏng shebang). `CMD` giữ nguyên khối chú thích một worker.
- [ ] **Step 4: Chạy xanh** lệnh Step 2.
- [ ] **Step 5: Tài liệu.**
  - `RUNBOOK.md`: tạo admin prod; `--reset` và `--new-code` (kèm khi nào dùng cái nào); cấp mật khẩu mới cho khách và luật "gọi lại đúng số đã đăng ký rồi mới đọc"; ai từng đổi mật khẩu sẽ phải đăng nhập lại một lần sau lần deploy này.
  - `PROD_CHECKLIST.md`: đánh dấu xong SEC-01, SEC-04, mục 1.6; bỏ dòng reset admin qua Telegram; thêm: admin có sẵn phải chạy `--new-code`, không publish cổng 8000 ra ngoài, compose prod không đè `command:`, web và API cùng tên miền gốc; ghi gói hạ tầng (nginx, compose prod, HTTPS, sao lưu) là việc kế tiếp.
  - `CONTEXT.md`: đổi mục "Gói vá bảo mật prod" từ "CHƯA code" sang đã làm; mục hạn mức nói thêm `reserve` / `release`. File này đang có sửa đổi chưa commit từ trước: xem `git diff CONTEXT.md` và hỏi chủ dự án trước khi stage.
  - Spec 2026-08-15: dòng trạng thái đổi thành "Không làm — thay bằng `2026-12-13-prod-security-hardening-design.md`".
- [ ] **Step 6: Kiểm image:** `docker build -t salona-hardening-check .` rồi `docker run --rm --entrypoint ls salona-hardening-check -A /app` → không có `.agentbox`, `frontend`, `evals`, `tools`, và không có file tên đúng `.env` (`.env.example` thì được). Không chạy được Docker thì báo rõ, không bỏ qua im lặng. Xoá image vừa build: `docker image rm salona-hardening-check`.
- [ ] **Step 7: Chạy toàn bộ:** `.venv/bin/python -m pytest -q` (khoảng 7 phút) và `cd frontend && npm test && npm run build` → xanh hết.
- [ ] **Step 8: Commit** `build: trust private proxies, trim the image and document prod admin setup`

---

## Ngoài phạm vi

nginx, `docker-compose.prod.yml`, HTTPS, sao lưu Mongo, CI, nâng `python-multipart`. Xong plan này **chưa đủ để lên prod**; gói hạ tầng là bước kế tiếp.

Nhớ danh mục dịch vụ trong Redis cũng làm sau plan này: [plan riêng](2026-12-28-redis-service-cache.md).
