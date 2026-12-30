# Vá bảo mật & chặn rủi ro production

Nhánh `henry/develop`, từ commit `accf1d4`. Ngày 2026-12-13, sửa 2026-12-28. **Đã duyệt 2026-12-28.**

## Vì sao làm

Trước khi lên prod còn sáu lỗ cho phép chiếm quyền, giữ quyền trái phép, hoặc chặn người dùng thật:

1. Ai biết SĐT chủ tiệm (dán trên biển hiệu) cũng đổi được mật khẩu admin qua `POST /auth/reset-password`.
2. Socket.IO không kiểm `token_version`, nên token cũ sau khi đổi mật khẩu vẫn chat và bấm xác nhận đặt lịch được; socket đang mở không bao giờ bị kiểm lại.
3. App chạy được ở `ENV=prod` với `JWT_SECRET` yếu, CORS `*`, cookie không `Secure`, và vẫn phơi `/openapi.json`, `/socket-info`, trang test Socket.IO (`/docs` và `/redoc` đã tắt sẵn ở prod).
4. Image Docker chứa thừa (`frontend/node_modules`, `evals/`…), uvicorn không đọc IP thật sau proxy, và script seed có thể đưa mật khẩu dev lên prod.
5. Ai biết SĐT của một khách cũng đổi được mật khẩu của khách đó qua `POST /auth/reset-password` (chỉ cần SĐT), rồi xem lịch, đặt/dời/huỷ lịch dưới tên khách. Web không hề gọi endpoint này — màn hình đăng nhập chỉ bảo khách gọi tiệm — nên nó chỉ phục vụ kẻ tấn công. *(thêm 2026-12-26)*
6. Hạn mức đăng nhập đếm theo SĐT, nên ai biết SĐT cũng nhập sai 10 lần mỗi 15 phút để chặn chủ của số đó đăng nhập, dù người đó nhập đúng mật khẩu. *(thêm 2026-12-28)*

## Mục tiêu / không làm

**Làm:** đóng sáu lỗ trên, TDD offline, giữ xanh toàn bộ test và hàng rào kiến trúc hiện có.

**Không làm:**
- Không sửa `app/agents/salon/**`, `evals/**`.
- `frontend/**` chỉ sửa `frontend/src/lib/socket.ts`, `frontend/src/screens/LoginScreen.tsx`, `frontend/src/screens/CustomersScreen.tsx` + `.css` (mục 1c), kiểu dữ liệu response mới trong `frontend/src/lib/api.ts` (chỉ thêm `interface`, không đổi logic), và file test của các file này. *(thêm 2026-12-30, chủ dự án duyệt: `frontend/src/hooks/useAdminFeed.ts` — tải lại lịch mỗi lần socket nối lại, để bù thông báo bị lỡ ở mục 2)*
- Không thêm HTTP endpoint công khai nào **ngoài** endpoint khôi phục mật khẩu admin ở mục 1b (chủ dự án quyết).
- Khách (`role == "user"`) quên mật khẩu: **chỉ chủ tiệm cấp mật khẩu mới** (mục 1c); đóng hẳn `POST /auth/reset-password`. *(Chủ dự án chốt 2026-12-28, thay quyết định 2026-12-13 "công khai, chỉ cần SĐT" và lựa chọn OTP Firebase ngày 2026-12-26.)* Không làm OTP (Firebase, Zalo ZNS). Không làm màn hình cho khách tự đổi mật khẩu khi đang đăng nhập.
- Không làm nginx, `docker-compose.prod.yml`, HTTPS, sao lưu Mongo: tách sang gói hạ tầng riêng *(chủ dự án chốt 2026-12-28)*. Gói này chỉ chuẩn bị phía app để đọc đúng IP thật sau proxy (mục 4).
- Không làm link dùng một lần cho khách đổi máy mới đúng lúc số bị spam *(chủ dự án chốt để sau, 2026-12-28)*.

**Thất bại dù chạy được:** khách lớn tuổi mất đường quên mật khẩu; chat của khách đứng hẳn sau 30 phút; test gọi Azure thật; lộ SĐT nào là chủ tiệm qua thông báo lỗi.

## Cách tiếp cận đã cân nhắc

| Chỗ | Phương án | Chọn |
|---|---|---|
| Hết hạn token trên socket đang mở | (A) kiểm `exp` + sửa `socket.ts` tự nối lại · (B) kiểm `exp`, không sửa frontend → chat đứng sau 30 phút · (C) bỏ kiểm `exp` | **A** — chủ dự án chọn |
| Tin dải IP proxy | (A) nâng uvicorn lên bản hiểu CIDR · (B) giữ 0.24.0, cấu hình IP proxy chính xác qua env | **A** — chủ dự án chọn. `uvicorn==0.24.0` chỉ so khớp chuỗi, `10.0.0.0/8` không bao giờ khớp |
| Có báo `error` trước khi ngắt socket | (A) chỉ ngắt, frontend tự gửi lại tin · (B) emit `error` như yêu cầu gốc, khách phải nhắn lại mỗi 30 phút | **A** — chủ dự án chọn |
| Admin quên mật khẩu | (A) chỉ script qua SSH · (B) admin thứ hai cấp lại · (C) mã khôi phục 6 số trên endpoint riêng · (D) không có đường tự phục vụ cho admin | **C** — chủ dự án chọn: admin có endpoint riêng với mã 6 số (khách thì chủ tiệm cấp lại, mục 1c), DB chỉ lưu hash; người lạ sai tối đa 3 lần thì khoá, thiết bị quen có bộ đếm riêng 5 lần (mục 1b) |
| Chỗ gọi kiểm cấu hình prod | (A) trong `Settings` (mọi tiến trình) · (B) chỉ trong lifespan của app | **A** — quyết định của tác giả: script chạy trên prod với cấu hình yếu cũng phải dừng |
| Test app ở prod | (A) tách `create_app(cfg)` · (B) `importlib.reload(main)` với settings bị patch | **A** — quyết định của tác giả: reload đăng ký lại logging và dễ rò trạng thái giữa các test |
| Khách quên mật khẩu | (A) giữ công khai, chỉ cần SĐT · (B) đóng endpoint, chủ tiệm cấp mật khẩu mới · (C) OTP qua Zalo ZNS (cần Zalo OA xác thực, giấy phép kinh doanh) · (D) OTP qua SMS Firebase (~0,13 USD/tin; ai cũng bấm gửi tin được và tiệm trả tiền, người lạ chặn được mã của khách 4 giờ) | **B** — chủ dự án chọn 2026-12-28 |
| Người lạ spam đăng nhập để khoá một SĐT | (A) giữ nguyên · (B) bỏ hạn mức theo SĐT → đổi IP là dò mật khẩu được · (C) chỉ dựa vào nginx → chỉ đếm theo IP, 10 lần/15 phút trông như người gõ nhầm · (D) máy quen có bộ đếm riêng | **D** — chủ dự án chọn 2026-12-28, áp dụng cho cả khách lẫn chủ tiệm (mục 1d) |

## Thiết kế

### 1. Đóng đường đổi mật khẩu công khai + đặt lại mật khẩu admin qua SSH

**Xoá đường công khai**: bỏ route `POST /auth/reset-password`, `ResetPasswordRequest`, `AuthService.reset_password` và hằng `RESET_LIMIT` / `RESET_WINDOW_SECONDS` (mục 1b đặt hằng riêng của nó). Làm cùng commit với mục 1c, để không có lúc nào khách mất đường lấy lại mật khẩu. Commit này đi **đầu tiên**, vì xoá route cũng đóng luôn lỗ chiếm admin. Gọi vào đường cũ → 404 của framework, giống nhau cho mọi SĐT. Khách được cấp lại ở mục 1c, admin ở phần dưới và mục 1b.

**`AuthService.reset_admin_password(phone: str, new_password: str) -> str`** — chỉ `create_admin.py --reset` gọi (chạy qua SSH). Trả về mã khôi phục mới. SĐT không khớp một admin đang hoạt động → `NotFoundError`; không bao giờ đặt lại cho `role == "user"`.

Đặt lại = `user_repo.set_password` (đã tự tăng `token_version`) + `revoke_all_refresh_tokens` + cấp mã khôi phục mới (mục 1b) + xoá hết `known_devices` của admin đó. Cả bốn bước luôn đi cùng nhau. Ghi log `admin_password_reset` kèm SĐT; **không bao giờ** log mật khẩu hay mã.

**Không làm lệnh Telegram `/reset_password`** *(chủ dự án chốt 2026-12-28: đã có mã 6 số và SSH)*. Ghi vào đầu spec `2026-08-15-admin-password-reset-telegram-design.md`: "Không làm — thay bằng `2026-12-13-prod-security-hardening-design.md`".

### 1b. Mã khôi phục 6 số cho admin (endpoint riêng)

Để chủ tiệm tự lấy lại mật khẩu trên web. Khách không dùng mã này; chủ tiệm cấp mật khẩu mới cho khách (mục 1c).

**Dữ liệu** (`app/models/user.py`): `recovery_code_hash: Optional[str] = None` (bcrypt qua `get_password_hash`), `recovery_code_attempts: int = 0`. Không bao giờ có mặt trong `UserResponse` hay log.

**Cấp mã** — `AuthService.issue_recovery_code(user_id) -> str`: `secrets.randbelow(10**6)` đệm đủ 6 chữ số, ghi hash, đặt `recovery_code_attempts = 0`. Chỉ gọi từ ba chỗ: `create_admin.py` lúc tạo, `create_admin.py --new-code`, và bên trong `reset_admin_password` (dùng bởi `--reset`). Mã thô chỉ hiện đúng một lần ở nơi cấp.

**Thiết bị quen** *(chủ dự án chọn 2026-12-26; mở rộng cho cả khách và cho đăng nhập 2026-12-28)* — để kẻ biết SĐT không khoá được chủ của số đó. Phần dữ liệu và cách cấp ở đây dùng chung; đường đăng nhập ở mục 1d.

- Collection mới `known_devices`: `{user_id, token_hash, attempts: int = 0, created_at, last_used_at, expires_at}`, index unique trên `token_hash`, index trên `user_id` (để xoá theo user), TTL trên `expires_at` (365 ngày) — tạo trong `ensure_indexes` (`app/infrastructure/database.py`), cạnh index của `refresh_tokens`. Truy cập qua file mới `app/repositories/known_device.py`. Chỉ lưu SHA-256 của token (dùng lại `_hash_token` trong `app/services/auth.py`), không lưu token thô. Mỗi user tối đa 5 bản ghi; cấp bản thứ 6 thì xoá bản có `last_used_at` cũ nhất (không theo ngày tạo, kẻo mất đúng máy dùng hằng ngày). Nhiều lần đăng nhập song song có thể vượt trần trong chốc lát, chấp nhận.
- **Cấp**: `POST /auth/login` (thêm tham số `Cookie(default=None, alias="known_device")`) thành công, mọi `role`:
  - request mang cookie **hợp lệ** của chính user đó → không cấp bản ghi mới; đặt `attempts = 0`, cập nhật `last_used_at`, gia hạn `expires_at` thêm 365 ngày và đặt lại chính cookie đó với `max_age` mới. Hệ quả chấp nhận: kẻ trộm được cookie có thêm tối đa 4 lần đoán mã sau mỗi lần chủ tiệm đăng nhập, trên 1 triệu khả năng;
  - mọi trường hợp khác (không cookie, cookie rác, hết hạn, hết lượt, của user khác) → sinh `secrets.token_urlsafe(32)`, ghi hash, đặt cookie `known_device` đè lên cookie cũ (`HttpOnly`, `Secure` theo `cookie_secure`, `SameSite=Strict`, `path=/api/v1/auth`, `max_age` 365 ngày — cùng kiểu với cookie refresh).
  - Đăng nhập sai không bao giờ đặt hay xoá cookie này. `POST /auth/logout` **không** xoá `known_device` — đăng xuất mà mất thiết bị quen thì cơ chế vô nghĩa.
- **Hợp lệ** = hash của cookie khớp một bản ghi có `expires_at > now` (lọc ngay trong câu truy vấn, không dựa vào TTL — bộ dọn TTL của Mongo trễ khoảng 60 giây) **và** `attempts < 5` **và** `user_id` của bản ghi đúng là user đang hoạt động có SĐT trùng SĐT trong request. Cookie của người này không mở đường quen cho SĐT của người khác. `attempts` chỉ đếm số lần sai **mã khôi phục** (khách không dùng tới, luôn là 0).
- **Thu hồi** *(quyết định của tác giả)*:
  - đổi bằng mã từ **thiết bị quen** → giữ thiết bị đó (đặt `attempts = 0`; bản ghi vừa bị request song song xoá thì bỏ qua), xoá các thiết bị khác của admin. Xoá cả nó thì chủ tiệm vừa đổi mật khẩu xong lại rơi về đường người lạ và có thể bị spam chặn đăng nhập;
  - đổi bằng mã từ **đường người lạ**, `--reset` → xoá hết;
  - chủ tiệm cấp mật khẩu mới cho khách (mục 1c) → giữ nguyên thiết bị của khách;
  - `--new-code` → không xoá và không đặt lại `attempts`.
- Cookie lộ không làm mất tài khoản: nó chỉ cho quyền **thử** trên bộ đếm riêng — mã khôi phục tối đa 5 lần sai (lần thứ năm xoá luôn bản ghi thiết bị), mật khẩu theo hạn mức ở mục 1d.
- Frontend không phải sửa gì cho cookie: `api.ts` đã gửi `credentials: "include"` cho mọi đường `/api/v1/auth`. Điều kiện triển khai (đã đúng với cookie refresh hiện tại): web và API phải cùng tên miền gốc (ví dụ `tiem.vn` và `api.tiem.vn`), không thì trình duyệt không gửi cookie `SameSite=Strict`.

**Endpoint** `POST /api/v1/auth/admin/reset-password`, `include_in_schema=False`, body `{phone, recovery_code, new_password}` (`recovery_code` là **chuỗi** khớp `^\d{6}$` từ đầu tới cuối — để số thì mất số 0 đứng đầu; `new_password` tối thiểu 12 ký tự, cùng mức với `create_admin.py`). Gọi `AuthService.reset_admin_password_with_code(phone, code, new_password, ip, device_token: Optional[str] = None)` (router đọc cookie `known_device` rồi truyền vào):

1. **Xác định đường đi trước, rồi mới tính hạn mức.** Tra user theo SĐT, rồi tra `device_token` (nếu có) trong `known_devices`. Đường thiết bị quen ở endpoint này đòi "hợp lệ" ở trên **và** `role == "admin"`: thiếu điều kiện sau thì khách gửi cookie và SĐT của chính mình sẽ né mọi hạn mức mà không bị đếm ở đâu.
   - **Thiết bị quen** (hợp lệ): **không** tính `adminreset:ip` lẫn `adminreset:phone`. Trần của đường này là 5 lần sai trên chính bản ghi thiết bị. Lý do: cả hai hạn mức kia người lạ đều bấm đầy được — theo SĐT thì ai cũng gõ được số chủ tiệm, theo IP thì người dùng chung Wi-Fi của tiệm (hoặc mọi người, khi proxy cấu hình sai) chung một IP với chủ tiệm.
   - **Người lạ** (không cookie, cookie rác, hết hạn, hết lượt, của user khác, hoặc user không phải admin): `adminreset:phone:<sđt>` và `adminreset:ip:<ip>`, 5 lần/giờ (`check_and_hit`, tính cả lần bị từ chối). Cookie rác không né được hạn mức nào.
2. Tra SĐT. Không tồn tại, không phải admin, không hoạt động, hoặc chưa có mã → `NotFoundError("Không tìm thấy tài khoản với số này")`.
3. **Trừ lượt trước khi so mã**, bằng một lệnh nguyên tử, trên đúng **một** trong hai bộ đếm:
   - **Thiết bị quen**: `known_devices.find_one_and_update({token_hash, attempts: {$lt: 5}}, {$inc: {attempts: 1}})`, lấy bản ghi **sau** khi tăng. Không khớp (request song song vừa dùng hết lượt) → cùng `NotFoundError`. Sau khi tăng thì **đọc lại** hash mã của user, để mã vừa bị `--new-code` thay không còn được chấp nhận. Bộ đếm của người lạ **không** được đọc hay ghi ở nhánh này.
   - **Người lạ** (không cookie, cookie rác, và các trường hợp ở bước 1): `update_one({_id, recovery_code_hash: <hash đã đọc ở bước 2>, recovery_code_attempts: {$lt: 3}}, {$inc: {recovery_code_attempts: 1}})` — kèm hash trong điều kiện để mã vừa bị `--new-code` thay giữa chừng không còn được chấp nhận. Không khớp bản ghi nào = đã khoá → cùng `NotFoundError`. Khoá này giữ tới khi cấp mã mới (`--new-code` / `--reset`), không tự mở theo thời gian *(quyết định của tác giả: tự mở sau 24 giờ cho kẻ dò 3 lượt mỗi ngày; giữ khoá thì tổng cộng chỉ 3 lượt cho mỗi mã)*.
4. So mã với hash. Sai → cùng `NotFoundError`; nếu đang đi đường thiết bị quen và `attempts` sau khi tăng đã bằng 5 thì xoá luôn bản ghi thiết bị. Đúng → `set_password` + `revoke_all_refresh_tokens` + thu hồi thiết bị theo quy tắc "Thu hồi" ở trên; đi đường người lạ thì đặt thêm `recovery_code_attempts = 0`, đi đường thiết bị quen thì **không** đụng `recovery_code_attempts` (không cho người lạ thêm lượt). Mã **dùng lại được**, không tự xoay *(quyết định của tác giả: giữ 204 không thân, web không cần màn hình hiện mã)*.

Sau khi qua kiểm định dạng (SĐT sai dạng → 400, body sai → 422) và hạn mức (429), mọi nhánh hỏng trả đúng một thông báo 404. Thành công trả 204. Endpoint này **không bao giờ** đặt hay xoá cookie nào, ở mọi nhánh — xoá cookie khi "thiết bị hết lượt" hay "cookie sai" sẽ lộ ra SĐT nào là chủ tiệm qua header; cookie cũ được thay ở lần đăng nhập kế tiếp.

**Thời gian trả lời không được lộ số nào là chủ tiệm:** mỗi request chạy **đúng một** lần `verify_password`, ở mọi nhánh — với hash thật khi tới bước 4, với một hash giả ở các nhánh hỏng của bước 2 và mọi nhánh không trừ được lượt của bước 3 (người lạ đã khoá, thiết bị vừa hết lượt). Hash giả phải là hash bcrypt thật cùng độ khó (tính một lần bằng `get_password_hash` lúc import); passlib ném lỗi với chuỗi hash sai dạng.

Mô phỏng:
- Tạo admin → script in "Mã khôi phục: 483920. Ghi lại và cất kỹ."
- Chủ tiệm quên mật khẩu → nhập `0901234567` + `483920` + mật khẩu mới → 204, đăng nhập được, token cũ chết.
- Kẻ lạ thử `000000`, `111111`, `222222` → ba lần 404, mã bị khoá. Lần thứ tư nhập đúng `483920` → vẫn 404, mật khẩu không đổi.
- Mã đang bị người lạ khoá, chủ tiệm mở điện thoại vẫn hay dùng để vào trang admin (có cookie `known_device`) → nhập `0901234567` + `483920` + mật khẩu mới → 204. Đường người lạ vẫn khoá.
- Kẻ lạ bắn 5 request/giờ vào SĐT chủ tiệm cho chạm trần `adminreset:phone` → chủ tiệm trên máy quen vẫn đổi được, vì đường thiết bị quen không tính trần đó.
- Kẻ trộm được cookie thiết bị thử 5 mã sai → lần sai thứ năm xoá bản ghi thiết bị, lần thứ sáu rơi về đường người lạ (đang khoá hoặc còn tối đa 3 lượt, và bị tính hạn mức theo SĐT + IP).
- Chủ tiệm gõ nhầm mã 4 lần trên máy quen rồi nhớ ra mật khẩu, đăng nhập → `attempts` của máy đó về 0, lần sau quên vẫn còn đủ 5 lượt.
- Người dùng chung Wi-Fi của tiệm bắn đầy hạn mức `adminreset:ip` → chủ tiệm trên máy quen vẫn đổi được, vì đường thiết bị quen không tính hạn mức theo IP.
- Chủ tiệm đổi điện thoại mới, quên mật khẩu, mã đang bị khoá → chủ dự án SSH chạy `create_admin.py --new-code` (hoặc `--reset`) → nhận mã mới.
- Nhập SĐT của khách vào endpoint này → 404, không đổi gì.

**Hệ quả đã biết:** kẻ biết SĐT chủ tiệm có thể cố tình nhập sai 3 lần để khoá đường người lạ. Không chiếm được tài khoản, và không chặn được chủ tiệm trên thiết bị quen. Ca duy nhất còn kẹt: thiết bị mới + quên mật khẩu + mã đang bị khoá → chủ dự án SSH cấp mã mới *(chủ dự án chọn 2026-12-26)*.

**Form trên web** (`frontend/src/screens/LoginScreen.tsx`): thêm dòng "Tôi là chủ tiệm, quên mật khẩu" *(chủ dự án chốt 2026-12-28)*; bấm vào thì form khôi phục (SĐT + mã 6 số + mật khẩu mới) **thay chỗ** form đăng nhập — không render cả hai cùng lúc, vì test hiện có tìm ô theo nhãn "số điện thoại" / "mật khẩu" và sẽ vỡ khi có hai ô trùng nhãn. Form tự kiểm mã đủ 6 chữ số và mật khẩu từ 12 ký tự với câu báo riêng trước khi gửi (lỗi 422 của server tới `api.ts` chỉ thành một câu chung chung, mà `api.ts` ngoài phạm vi). Gọi endpoint trên. Thành công → báo "Đã đổi mật khẩu, anh chị đăng nhập lại ạ" và quay về form đăng nhập. Hỏng → hiện câu lỗi server trả. Câu của khách "Quên mật khẩu thì anh chị gọi cho tiệm, chủ tiệm đặt lại giúp ạ." giữ nguyên.

Test: đúng mã → 204, đăng nhập được bằng mật khẩu mới, `token_version` tăng, refresh token cũ bị thu hồi; sai mã → 404 cùng thông báo với SĐT không tồn tại, mật khẩu không đổi; sai 3 lần rồi nhập đúng → vẫn 404; ba request sai bắn song song không cho lượt thứ tư (lưu ý hạn mức 5 lần/giờ: một test gọi quá 5 lần trên cùng SĐT hoặc IP sẽ nhận 429 thay vì 404); cấp mã mới thì mở khoá và mã cũ hết hiệu lực; SĐT khách → 404; DB chỉ chứa hash, không chứa 6 số; `UserResponse` không lộ hai trường mới; endpoint không có trong OpenAPI. Frontend (vitest): mở form, gửi đúng payload, hiện lỗi khi 404.

Test thiết bị quen: admin đăng nhập → có cookie `known_device` đủ cờ, DB chỉ chứa hash; khách đăng nhập → cũng có cookie; đăng nhập sai → không có cookie; đăng nhập lại khi đã có cookie hợp lệ → không cấp thêm bản ghi và `attempts` về 0; đăng nhập với cookie rác / hết hạn / của user khác → cấp cookie mới; bản ghi thứ 6 của một user xoá bản lâu không dùng nhất; đăng nhập bằng cookie hợp lệ gia hạn `expires_at`; đăng xuất không xoá cookie thiết bị; đường người lạ đã khoá + cookie hợp lệ + mã đúng → 204; hạn mức `adminreset:phone` **và** `adminreset:ip` đã chạm + cookie hợp lệ + mã đúng → 204; cookie hợp lệ sai 5 lần → sau lần thứ năm bản ghi thiết bị không còn, `recovery_code_attempts` không đổi, và 5 lần đó không ghi dấu hạn mức nào; cookie của admin A dùng cho SĐT admin B → đi đường người lạ; khách gửi cookie và SĐT của chính mình vào endpoint này → vẫn bị tính `adminreset:ip` và `adminreset:phone`; cookie rác → đi đường người lạ, **có** tính hạn mức theo SĐT và IP; bản ghi `expires_at` đã qua nhưng TTL chưa dọn → đi đường người lạ; thành công qua đường quen không đặt lại `recovery_code_attempts`, giữ thiết bị vừa dùng với `attempts = 0` và xoá các thiết bị khác; thành công qua đường người lạ xoá hết thiết bị; `--reset` xoá hết thiết bị, `--new-code` thì không và không đặt lại `attempts`; `--new-code` chạy giữa bước 2 và bước 3 → mã cũ không được chấp nhận; response của endpoint không có header `Set-Cookie` ở mọi nhánh; mọi nhánh vẫn đúng một lần `verify_password`.

### 1c. Khách quên mật khẩu: chủ tiệm cấp mật khẩu mới

Mật khẩu cũ chỉ lưu dạng hash nên không ai xem lại được; chủ tiệm cấp mật khẩu **mới** và đọc cho khách.

Mô phỏng:
- Cô Lan quên mật khẩu, gọi tiệm → chủ tiệm mở "Khách hàng", tìm `0912345678`, bấm "Cấp mật khẩu mới" → màn hình hỏi lại "Cấp mật khẩu mới cho Nguyễn Thị Lan (0912345678)? Mật khẩu cũ sẽ không dùng được nữa." → bấm "Đồng ý cấp" → hiện "Mật khẩu mới là 48291736 — anh chị đọc cho khách ghi nhớ ngay ạ." Cô Lan đăng nhập bằng mật khẩu đó; phiên cũ trên mọi thiết bị chết.
- Chủ tiệm bấm nhầm rồi chọn "Không cấp nữa" → không đổi gì.
- Chủ tiệm lỡ tắt màn hình trước khi đọc → cấp lại lần nữa, mật khẩu vừa cấp hết hiệu lực.
- Kẻ lạ gọi `POST /auth/reset-password` → 404. Khách thường gọi endpoint mới → 403; không đăng nhập → bị từ chối bởi `HTTPBearer` như mọi endpoint admin khác.
- Gọi endpoint mới với id của một admin → 404, không đổi gì (admin đi mục 1 / 1b, nơi mã khôi phục và thiết bị quen được xử lý cùng lúc).

**Backend**

- `AuthService.reset_customer_password(user_id: str, actor_id: str) -> str`: id sai dạng, không có user, hoặc `role != "user"` → `NotFoundError("Không tìm thấy khách")`. Khách có `is_active == False` vẫn cấp được nhưng vẫn không đăng nhập được. Sinh mật khẩu, `set_password` + `revoke_all_refresh_tokens`, trả mật khẩu thô. **Không** đụng `known_devices` của khách, để khách đăng nhập lại được trên máy quen dù số đang bị spam. Log `customer_password_reset` kèm id khách và `actor_id` (admin thực hiện); **không bao giờ** log mật khẩu.
- Mật khẩu: **8 chữ số** từ `secrets`, đệm đủ số 0. Toàn số để đọc qua điện thoại không nhầm. Không dùng 6 số: khách không có chỗ tự đổi nên đây là mật khẩu dùng lâu dài, và 6 số thì dò được trong hạn mức đăng nhập hiện có. Với 8 số: người lạ được 960 lần/ngày, khoảng 0,35% mỗi năm; kẻ từng vào được tài khoản và còn giữ đủ 5 máy quen được 5.760 lần/ngày, khoảng 2% mỗi năm — chấp nhận *(quyết định của tác giả)*.
- Endpoint `POST /api/v1/admin/users/{user_id}/reset-password` trong `app/api/v1/routers/admin.py`, `Depends(require_admin)`, không có body, trả 200 `{"password": "48291736"}` kèm header `Cache-Control: no-store`. Mật khẩu do server sinh, không nhận từ client.

**Frontend** (`CustomersScreen.tsx`)

- Mỗi thẻ khách thêm nút "Cấp mật khẩu mới"; bấm vào thì khối hỏi lại **thay chỗ** nút đó, với hai nút "Đồng ý cấp" và "Không cấp nữa" (nhãn khác hẳn nút mở và nút "Thôi, để sau" của form tạo khách, để không trùng nhãn). Mỗi lúc chỉ một thẻ mở. Nút đồng ý khoá trong lúc chờ để không cấp hai lần. Khách chưa có tên thì câu hỏi dùng "khách số 0912345678".
- Gọi `api.postNoBody`; thêm `interface ResetCustomerPasswordResponse { password: string }` vào `api.ts`. API lỗi thì câu lỗi hiện trong chính thẻ đó.
- Mật khẩu mới hiện **ngay trong thẻ của khách đó** (danh sách dài, ghi chú ở đầu trang dễ nằm ngoài màn hình), có nút "Đã đọc cho khách" để ẩn đi; mở thẻ khác hoặc rời trang cũng ẩn. Chỉ giữ trong state, không lưu xuống trình duyệt.
- `LoginScreen.tsx` giữ nguyên câu bảo khách gọi tiệm — giờ câu đó mới đúng thật.

**Hệ quả đã biết:** khách phải gọi được cho tiệm; chủ tiệm biết mật khẩu của khách (như lúc tạo tài khoản hiện nay); và kẻ gọi điện giả làm khách có thể xin được mật khẩu, nên `RUNBOOK.md` ghi: gọi lại đúng số đã đăng ký rồi mới đọc mật khẩu. Danh sách khách hiện chỉ tải tối đa 500 tài khoản (`UserRepository.list_all`); tiệm vượt số đó thì phải nâng giới hạn, không thì khách ngoài danh sách không cấp lại được.

Test backend: admin cấp → 200, mật khẩu 8 chữ số, đăng nhập được bằng mật khẩu mới, mật khẩu cũ hỏng, `token_version` tăng, refresh token cũ bị thu hồi, thiết bị quen của khách còn nguyên; khách gọi → 403; id không tồn tại, id sai dạng, id của admin → 404 và không đổi gì; log không chứa mật khẩu; có `Cache-Control: no-store`; `POST /auth/reset-password` → 404. Các test đang gọi `svc.reset_password(...)` ở `tests/test_auth_service.py`, `tests/test_deps.py`, `tests/test_refresh_token.py`: hai test hạn mức và test SĐT lạ xoá theo hàm cũ, số còn lại chuyển sang `reset_customer_password` và đăng nhập bằng mật khẩu hàm đó trả về. Frontend (vitest): phải xác nhận mới gọi API; "Không cấp nữa" không gọi; mật khẩu hiện trong đúng thẻ và ẩn được; API lỗi thì hiện câu lỗi.

### 1d. Đăng nhập: người lạ không khoá được máy quen

`AuthService.authenticate(phone, password, ip, device_token: Optional[str] = None)`; router đọc cookie `known_device` rồi truyền vào. Đổi hai điểm: **chọn bộ đếm nào**, và **giữ chỗ trước khi so mật khẩu**.

1. Chuẩn hoá SĐT, tra user, rồi tra `device_token` theo định nghĩa "hợp lệ" ở mục 1b.
2. Chọn khoá hạn mức:
   - **Máy quen**: chỉ `login:device:<token_hash>`. Không đọc, không ghi `login:phone` và `login:ip`.
   - **Máy lạ** (không cookie, cookie rác, hết hạn, của user khác, SĐT sai dạng, SĐT không tồn tại): `login:phone` + `login:ip` như hiện tại.
3. Cả hai đường dùng chung `login_max_attempts` / `login_window_seconds` (10 lần / 15 phút). Máy quen chạm trần thì bị chặn tới hết cửa sổ, **không** rơi sang đường máy lạ và **không** bị xoá bản ghi — người lớn tuổi gõ nhầm nhiều lần không mất máy quen.
4. **Giữ chỗ trước, trả lại khi đúng.** Code hiện tại đọc bộ đếm trước rồi chỉ ghi sau khi sai, nên một loạt request bắn cùng lúc đều thấy 0 và đều được đoán. Thêm vào `RateLimitService`: `reserve(key, limit, window_seconds) -> ObjectId` ghi dấu rồi mới đếm; quá trần thì xoá dấu vừa ghi và ném `RateLimitedError` (bị chặn không kéo dài thời gian khoá, như hiện tại); `release(mark_id)` xoá đúng dấu đã giữ, không xoá theo khoá. `authenticate` giữ chỗ trên mọi khoá của đường đã chọn, khoá nào bị chặn thì trả lại các khoá đã giữ; đúng mật khẩu thì trả lại hết; sai, hoặc lỗi giữa chừng, thì để nguyên. Request song song sát trần có thể cùng nhận 429 dù có cái đúng: chấp nhận. `check()` giữ nguyên vì trần gọi LLM (`budget.py`) đang dùng.
   SĐT không tồn tại hoặc tài khoản bị khoá cũng chạy một lần `verify_password` với hash giả của mục 1b, để thời gian trả lời không lộ số nào có tài khoản.
5. Đúng mật khẩu → router gọi `AuthService.remember_device(user, device_token) -> Optional[str]` (trả token phải đặt vào cookie: token cũ khi gia hạn, token mới khi cấp, `None` là không đặt cookie; theo quy tắc "Cấp" ở mục 1b) rồi đặt cookie. Bản ghi vừa biến mất thì cấp mới. *(sửa 2026-12-29)* Chỉ bản ghi **mới tạo** mới bị kiểm lại: sau khi tạo, hàm đọc lại `token_version` của user, khác với lúc kiểm mật khẩu thì xoá bản ghi vừa tạo và không đặt cookie — không thì người đăng nhập bằng mật khẩu cũ đúng lúc nó bị đổi vẫn giữ được một máy quen. **Gia hạn một máy quen đã có thì không kiểm lại `token_version`** — chủ tiệm cấp mật khẩu mới cho khách (mục 1c) cố ý không đụng `known_devices` của khách, nên máy quen còn nguyên dù mật khẩu vừa đổi; kiểm lại ở bước gia hạn sẽ xoá nhầm máy quen đó.

Mô phỏng:
- Kẻ lạ nhập bừa mật khẩu cho `0901234567` 10 lần mỗi 15 phút → đường máy lạ của số đó bị khoá. Chủ tiệm mở điện thoại vẫn hay dùng, nhập đúng → vào được.
- Cô Lan quên mật khẩu đúng lúc số bị spam → gọi tiệm, chủ tiệm cấp `48291736` → cô nhập trên điện thoại cũ → vào được.
- Kẻ lạ dùng chung Wi-Fi của tiệm làm đầy `login:ip` → máy quen vẫn vào được.
- Kẻ lạ gửi cookie rác, hoặc cookie của chính tài khoản hắn kèm SĐT chủ tiệm → tính là máy lạ, vẫn bị khoá sau 10 lần.
- Cô Lan gõ nhầm 10 lần trên máy quen → chờ 15 phút như hiện tại.

**Hệ quả đã biết:**
- **Máy mới + số đang bị spam** → phải chờ kẻ kia dừng. Không đóng được bằng cookie.
- Hai người dùng chung một trình duyệt: ai đăng nhập sau thì cookie của người đó đè lên, người trước thành máy lạ cho tới lần đăng nhập kế tiếp.
- Xoá cookie hoặc dùng chế độ ẩn danh thì thành máy lạ.
- Không có nút quên một máy cụ thể: đăng nhập nhờ máy người khác thì máy đó còn là máy quen tới một năm. Nó chỉ có quyền thử mật khẩu, không vào được tài khoản.

Test: 30 lần đăng nhập sai bắn song song vào một SĐT → tối đa 10 lần chạy tới `verify_password`; đăng nhập đúng không để lại dấu nào; bị chặn không để lại dấu mới; `login:phone` và `login:ip` đã đầy + cookie hợp lệ + đúng mật khẩu → 200; cùng tình huống không cookie / cookie rác / cookie của user khác / bản ghi hết hạn → 429; sai trên máy quen chỉ ghi `login:device`; sai trên máy lạ không ghi `login:device`; máy quen sai 10 lần → 429 kể cả khi nhập đúng, bản ghi thiết bị còn nguyên; khách được cấp mật khẩu mới lúc `login:phone` đang đầy → vào được bằng máy quen; admin đổi mật khẩu bằng mã trên máy quen lúc `login:phone` đang đầy → đăng nhập được ngay. SĐT không tồn tại vẫn chạy đúng một lần `verify_password`. `tests/test_api_flow.py`: hai test khoá đăng nhập đang dùng client đã đăng nhập sẵn nên sẽ lặng lẽ đi đường máy quen — xoá cookie trong hai test đó để vẫn phủ đường máy lạ, và thêm bản cho máy quen. `tests/test_auth_cookies.py` đã lọc cookie theo tên, không cần sửa.

### 1e. Refresh token chết hẳn khi đổi mật khẩu

Hiện `revoke_all_refresh_tokens` chỉ xoá các bản ghi đang có. Một request `/auth/refresh` chạy đúng lúc đó có thể ghi token mới **sau** lệnh xoá, và kẻ cầm cookie trộm được vẫn giữ phiên.

- `issue_refresh_token(user_id, token_version, family_id=None)`, tham số bắt buộc. Lúc đăng nhập truyền `token_version` của đúng object user vừa qua `verify_password`; khi xoay thì **chép từ bản ghi cũ**. Không bao giờ đọc lại từ DB trong hàm này.
- `consume_refresh_token` từ chối khi `token_version` của bản ghi (thiếu thì coi là 0) khác của user. `set_password` tăng `token_version` nên mọi token cũ chết trong cùng một lệnh ghi; lệnh xoá còn lại chỉ để dọn.
- Áp dụng cho mọi đường đổi mật khẩu (mục 1, 1b, 1c).

Test: chèn một refresh token mang `token_version` cũ sau khi đổi mật khẩu → `/auth/refresh` trả 401; xoay token bình thường và ân hạn 30 giây vẫn chạy. Các lời gọi `svc.issue_refresh_token(...)` trong `tests/test_refresh_token.py` truyền thêm `user.token_version`. Ghi vào `RUNBOOK.md`: lần deploy này, ai từng đổi mật khẩu sẽ phải đăng nhập lại một lần.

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
- **`_get_session_user(sid) -> Optional[User]`**: không có session, đã quá `exp` (so cùng kiểu với PyJWT: hết hạn khi `now >= exp` — lệch với PyJWT thì socket bị ngắt rồi nối lại bằng chính token cũ trong giây đó; *sửa 2026-12-29 khi bỏ python-jose*), user không tồn tại, `is_active` false, hoặc `user.token_version != session.token_version` → trả `None`. Ngược lại trả `user`.
- Cả ba event gọi helper này trước mọi việc khác. Khi `None`:
  - `open_thread` trả `{"error": "unauthorized"}`
  - `send_message` / `confirm_proposal` **không emit gì**, chỉ ngắt. Lý do: `useAgentStream.ts` xoá tin đang chờ khi nhận `error`, còn nếu chỉ bị ngắt thì nó tự gửi lại đúng tin đó sau khi nối lại. (Khác yêu cầu gốc; chủ dự án đã đồng ý.)
  - sau đó xoá `sid` khỏi `sid_to_session` và `await self.sio.disconnect(sid)`; không gọi `run_turn`.
- Chỗ `_stream` đang dùng `sid not in self.sid_to_user` đổi sang dict mới.
- Test hiện có đang gán thẳng `service.sid_to_user["s1"] = ...` (`tests/test_socketio_chat.py`, `tests/salon/turn/test_run.py`): đổi sang một helper test dựng `SocketSession` hợp lệ. `Recorder` thêm `disconnect` ghi lại `sid`.

Lượt đang chạy dở không bị cắt giữa chừng: chỉ kiểm ở đầu mỗi event.

**Socket chỉ nghe, không gửi** *(quyết định của tác giả, sau review)*: màn hình admin nối một lần rồi chỉ nhận `appointment_created` (có tên, SĐT, ghi chú của khách) qua room `admins`, không bao giờ đi qua ba event trên. Nên `emit_to_admins` gọi `_drop_invalid_sessions()` trước khi phát *(sửa 2026-12-29)*: chỉ duyệt các sid đang **trong room `admins`** (không phải toàn bộ `sid_to_session` — khách không đi qua đường này, phiên của khách được kiểm ở đầu mỗi event của chính họ nên một lượt đang chạy dở không bị cắt), sid nào không qua được cùng bộ kiểm của `_get_session_user`, **hoặc user không còn vai trò `admin`** (bị đổi quyền sau khi đã nối), thì xoá và `sio.disconnect`. Không thêm task nền. `broadcast` (trạng thái bận/rảnh, thông tin công khai) không cần kiểm.

Mô phỏng: kẻ cầm token admin cũ mở socket và ngồi im. Mật khẩu admin được đặt lại (mã 6 số hoặc `--reset`). Khách đặt lịch → trước khi phát `appointment_created`, socket của kẻ đó bị ngắt, không nhận được SĐT khách. Socket của chủ tiệm thật nếu quá `exp` cũng bị ngắt ở đây, rồi tự nối lại nhờ mục 2b (lỡ đúng một thông báo đó; danh sách lịch vẫn tải lại qua REST).

Lưu ý cho test: python-socketio gửi ack sau khi handler trả về, tức sau gói DISCONNECT, nên client không nhận được `{"error": "unauthorized"}` của `open_thread`. Test chỉ khẳng định giá trị trả về của handler.

### 2b. Frontend tự nối lại (`frontend/src/lib/socket.ts`)

Khi server chủ động ngắt, socket.io-client phát `disconnect` với lý do `"io server disconnect"` và **không** tự nối lại. Thêm: nghe `disconnect`, nếu đúng lý do đó thì chạy cùng hàm phục hồi đang dùng cho `connect_error` (gọi `/api/v1/auth/me` → `api.ts` tự xoay token → `socket.connect()`). `releaseSocket` gỡ đúng handler này. Dùng chung cờ `recoveryInFlight`.

Mô phỏng:
- 9:00 cô Lan mở chat. 9:31 cô nhắn → server ngắt, không báo lỗi. Màn hình nháy "mất kết nối" chừng một giây; frontend gọi `/auth/me`, lấy token mới bằng cookie refresh, nối lại, và `useAgentStream` tự gửi lại đúng tin đó. Cô không phải làm gì.
- Kẻ cầm token cũ sau khi nạn nhân đã có mật khẩu mới: bị ngắt, `/auth/me` trả 401, refresh token đã bị thu hồi → `api.ts` xoá phiên, không nối lại.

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
- **`scripts/create_admin.py`** (mới): `--phone`, `--name`, `--password-stdin`, `--reset`. Tạo xong in mã khôi phục 6 số (mục 1b). `--reset` dành cho admin **đã có**: gọi `reset_admin_password(phone, new_password)` — đổi mật khẩu, thu hồi mọi refresh token, xoá hết thiết bị quen (`known_devices`), in mã khôi phục mới. `--new-code` chỉ cấp lại mã (mở khoá), không đổi mật khẩu, không đá phiên đang đăng nhập, không đụng thiết bị quen *(quyết định của tác giả: mã bị người lạ cố tình khoá thì không bắt chủ tiệm đổi mật khẩu mỗi lần)*. Cả hai từ chối SĐT không phải admin. Không có flag nhận mật khẩu. Không `--password-stdin` thì hỏi bằng `getpass` hai lần và so khớp. Mật khẩu dưới 12 ký tự → từ chối. Gọi `AuthService.create_user(..., role="admin")`. SĐT sai định dạng, hoặc đã có tài khoản mà không dùng `--reset` → in lỗi tiếng Việt, exit 1. Chạy được ở mọi `env`. Tách phần lõi thành hàm async nhận `db` để test không cần subprocess.
- **Tài liệu**: `CONTEXT.md` cập nhật mục đăng nhập (máy quen, `reserve`/`release`) và bỏ các dòng "chưa code"; `RUNBOOK.md` và `PROD_CHECKLIST.md` thêm cách tạo admin prod, `--reset` / `--new-code`, cách cấp mật khẩu mới cho khách (gọi lại đúng số đã đăng ký rồi mới đọc), việc phải làm lúc lên prod: admin đang có sẵn (và admin tạo qua `POST /auth/users`) chưa có mã cho tới khi chạy `--new-code`, và một mục bắt buộc cho file compose prod (chưa tồn tại, ngoài phạm vi đợt này): không publish cổng 8000 ra ngoài (hoặc chỉ `127.0.0.1:8000`) và không đè `command:` của image. Lý do: `docker-compose.yml` hiện tại đè `command:` nên cờ proxy trong `Dockerfile` không có tác dụng ở dev; và nếu cổng 8000 mở thẳng ra internet thì lưu lượng đi qua gateway Docker (172.x, thuộc dải được tin) có thể giả `X-Forwarded-For` để né hạn mức theo IP.

Test: seed ở prod → exit ≠ 0 và không chạm DB; `create_admin` tạo được admin đăng nhập được, từ chối mật khẩu ngắn, từ chối SĐT trùng; `--reset` làm refresh token cũ và mã cũ chết, xoá hết thiết bị quen, từ chối SĐT của khách; `--new-code` mở khoá mà mật khẩu, `token_version` và thiết bị quen không đổi; một test đọc `Dockerfile` khẳng định có `--proxy-headers`, không có `*` sau `--forwarded-allow-ips`, không có `--workers`.

## Ràng buộc nghiệm thu

- `tests/test_vi_format.py`, `tests/salon/test_architecture_fence.py`, `tests/test_write_fence.py`, `tests/test_regex_budget.py` giữ xanh. `app/services/` không import `app.agents`.
- `.venv/bin/ruff check --select F,E4,E7,E9,W,I` 0 lỗi trên file đã sửa/tạo.
- `.venv/bin/pytest -q` xanh 100% (test hiện có, trừ các test mục 1c nói xoá, cộng test mới), không gọi Azure.
- Frontend: `npm test` xanh (ít nhất `socket.test.ts`, `LoginScreen.test.tsx` và `CustomersScreen.test.tsx`).
- Không stage file ngoài việc (`docs/research/**`, `tools/`, các spec/plan langfuse đang untracked).
- Commit message tiếng Anh, chia theo nhóm và theo thứ tự: (1c) chủ tiệm cấp mật khẩu mới cho khách (endpoint + màn Khách hàng) và xoá `POST /auth/reset-password`, (1e) refresh token gắn `token_version`, (1d) máy quen (collection `known_devices`, `remember_device`, cookie ở login) + giữ chỗ hạn mức, (1) mã khôi phục + endpoint admin + `scripts/create_admin.py`, (2) form khôi phục trên màn hình đăng nhập, (3) Socket.IO, (4) frontend reconnect, (5) cấu hình prod + `create_app`, (6) Docker + uvicorn + chặn seed ở prod + tài liệu.

## Để người làm tự quyết

Tên helper test, cách chia file test, câu chữ chính xác của tin bot và thông báo lỗi (giữ giọng "Dạ … ạ", gọi "chủ tiệm" / "anh chị"), cách tổ chức nội bộ `create_app`.
