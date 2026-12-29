import hashlib
import secrets
from datetime import timedelta
from typing import Optional, Tuple

from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorDatabase

from app.core.clock import now_utc
from app.core.config import settings
from app.core.errors import (
    InvalidRefreshTokenError,
    NotFoundError,
    PhoneTakenError,
    RateLimitedError,
)
from app.core.logging import get_logger
from app.core.phone import InvalidPhoneError, normalize_phone
from app.core.security import DUMMY_PASSWORD_HASH, get_password_hash, verify_password
from app.models.known_device import KnownDevice
from app.models.user import Role, User
from app.repositories.known_device import DEVICE_MAX_ATTEMPTS, KnownDeviceRepository
from app.repositories.refresh_token import RefreshTokenRepository
from app.repositories.user import UserRepository
from app.services.rate_limit import RateLimitService

logger = get_logger(__name__)

# Token đã xoay vẫn được chấp nhận thêm chừng này giây.
#
# Không có cửa sổ này thì xoay vòng tự tạo ra lỗi: điện thoại mạng chập chờn bắn
# hai request song song đúng lúc access token hết hạn, cả hai cùng trình một
# refresh token. Cái thứ hai trông y hệt một vụ phát lại token bị đánh cắp, và
# khách bị đăng xuất dù không ai tấn công.
#
# 30 giây là mặc định của Okta (chỉnh được 0-60); Auth0 gọi cùng thứ này là
# "rotation overlap period". Mạng 3G ở VN có thể chậm hơn 10 giây thật.
REFRESH_GRACE_SECONDS = 30

# Máy quen sống chừng này ngày kể từ lần đăng nhập đúng gần nhất.
DEVICE_DAYS = 365
# Mỗi tài khoản nhớ tối đa chừng này máy.
DEVICE_CAP = 5

# Máy lạ gửi mã khôi phục tối đa chừng này lần mỗi cửa sổ, tính theo SĐT và theo IP.
RECOVERY_LIMIT = 5
RECOVERY_WINDOW_SECONDS = 3600


def _hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


class AuthService:
    def __init__(self, db: AsyncIOMotorDatabase):
        self.user_repo = UserRepository(db)
        self.refresh_repo = RefreshTokenRepository(db)
        self.device_repo = KnownDeviceRepository(db)
        self.rate_limit = RateLimitService(db)

    async def authenticate(
        self, phone: str, password: str, ip: str, device_token: Optional[str] = None
    ) -> Optional[User]:
        """Trả về `None` nếu sai, ném `RateLimitedError` nếu đã bị khoá tạm.

        Giữ chỗ trong hạn mức TRƯỚC khi so mật khẩu, đúng mới trả lại. Nếu chỉ
        ghi dấu sau khi sai thì một loạt request bắn cùng lúc đều thấy bộ đếm
        còn trống và đều được đoán. Sai, hoặc lỗi giữa chừng, thì dấu ở lại.

        Máy quen chỉ tính hạn mức của chính nó: hạn mức theo SĐT và theo IP thì
        người lạ đều bấm đầy được, và sẽ khoá luôn chủ của số đó.
        """
        user = await self.user_repo.get_by_phone(phone)
        device = await self.find_known_device(user, device_token)
        if device:
            keys = [f"login:device:{device.token_hash}"]
        else:
            keys = self._stranger_login_keys(phone, ip)
        mark_ids = await self._reserve_login_attempt(keys)

        # Luôn chạy đúng một lần bcrypt, kể cả khi không có tài khoản để so.
        can_log_in = user is not None and user.is_active
        password_hash = user.hashed_password if can_log_in else DUMMY_PASSWORD_HASH
        if not verify_password(password, password_hash) or not can_log_in:
            return None

        for mark_id in mark_ids:
            await self.rate_limit.release(mark_id)
        return user

    @staticmethod
    def _stranger_login_keys(phone: str, ip: str) -> list[str]:
        """SĐT không đúng định dạng vẫn tính vào hạn mức theo IP, nếu không kẻ
        dò chỉ cần đổi SĐT mỗi lần là thoát giới hạn."""
        keys = [f"login:ip:{ip}"]
        try:
            keys.append(f"login:phone:{normalize_phone(phone)}")
        except InvalidPhoneError:
            pass
        return keys

    async def _reserve_login_attempt(self, keys: list[str]) -> list[ObjectId]:
        """Giữ chỗ trên mọi khoá; một khoá đã đầy thì trả lại các khoá đã giữ."""
        mark_ids: list[ObjectId] = []
        try:
            for key in keys:
                mark_ids.append(await self.rate_limit.reserve(
                    key, settings.login_max_attempts, settings.login_window_seconds
                ))
        except RateLimitedError:
            for mark_id in mark_ids:
                await self.rate_limit.release(mark_id)
            raise
        return mark_ids

    async def find_known_device(
        self, user: Optional[User], device_token: Optional[str]
    ) -> Optional[KnownDevice]:
        """`None` = máy lạ. Token của người này không mở đường quen cho SĐT của
        người khác.

        Có token thì luôn tra, kể cả khi không có tài khoản: bỏ qua một truy
        vấn là thời gian trả lời lộ ra số nào có tài khoản.
        """
        if not device_token:
            return None
        # Chuỗi rỗng không trùng `user_id` nào.
        user_id = str(user.id) if user is not None and user.is_active else ""
        return await self.device_repo.find_valid(user_id, _hash_token(device_token))

    async def remember_device(self, user: User, device_token: Optional[str]) -> Optional[str]:
        """Gọi sau khi đăng nhập đúng. Trả token phải đặt vào cookie.

        Máy quen thì gia hạn và trả lại token cũ, máy lạ thì cấp token mới.
        `None` = không đặt cookie. `user` phải là object vừa `authenticate`.
        """
        user_id = str(user.id)
        expires_at = now_utc() + timedelta(days=DEVICE_DAYS)

        device = await self.find_known_device(user, device_token)
        if device and await self.device_repo.touch(str(device.id), expires_at):
            return device_token

        raw = secrets.token_urlsafe(32)
        created = await self.device_repo.create_device(user_id, _hash_token(raw), expires_at)
        # Mật khẩu có thể vừa bị đổi sau lúc `authenticate` so. Không đọc lại
        # thì người đăng nhập bằng mật khẩu cũ vẫn giữ được một máy quen.
        current = await self.user_repo.get_by_id(user_id)
        if current is None or current.token_version != user.token_version:
            await self.device_repo.delete(str(created.id))
            return None

        await self.device_repo.trim(user_id, keep=DEVICE_CAP)
        return raw

    async def create_user(
        self, phone: str, password: str, full_name: Optional[str], role: Role = "user"
    ) -> User:
        """Chỉ admin gọi. Không có đăng ký tự do."""
        normalised = normalize_phone(phone)
        if await self.user_repo.get_by_phone(normalised):
            raise PhoneTakenError()
        return await self.user_repo.create_user(
            phone=normalised,
            hashed_password=get_password_hash(password),
            full_name=full_name,
            role=role,
        )

    async def reset_customer_password(self, user_id: str, actor_id: str) -> str:
        """Chủ tiệm cấp mật khẩu mới cho khách quên mật khẩu (mục 1c của spec).

        Không đụng `known_devices` của khách: khách vẫn đăng nhập được trên
        máy quen dù số đang bị spam.
        """
        user = await self.user_repo.get_by_id(user_id)
        if not user or user.role != "user":
            raise NotFoundError("Không tìm thấy khách")

        new_password = f"{secrets.randbelow(10**8):08d}"
        await self.user_repo.set_password(str(user.id), get_password_hash(new_password))
        # `token_version` chỉ giết access token. Không xoá refresh token thì kẻ
        # chiếm tài khoản vẫn tự cấp access token mới sau khi nạn nhân đổi mật
        # khẩu — thủng đúng lỗ vừa vá.
        await self.revoke_all_refresh_tokens(str(user.id))
        logger.info(
            "customer_password_reset", extra={"user_id": str(user.id), "actor_id": actor_id}
        )
        return new_password

    async def issue_recovery_code(self, user_id: str) -> str:
        """Cấp mã khôi phục mới cho chủ tiệm, mã cũ hết hiệu lực. Mã thô chỉ có
        ở giá trị trả về, DB chỉ giữ hash."""
        code = f"{secrets.randbelow(10**6):06d}"
        await self.user_repo.set_recovery_code(user_id, get_password_hash(code))
        return code

    async def get_active_admin(self, phone: str) -> User:
        """Chỉ cho `create_admin.py` (qua SSH): endpoint công khai không được
        dừng sớm thế này, thời gian trả lời sẽ lộ SĐT của chủ tiệm."""
        user = await self.user_repo.get_by_phone(phone)
        if user is None or user.role != "admin" or not user.is_active:
            raise NotFoundError("Không tìm thấy tài khoản với số này")
        return user

    async def reset_admin_password(self, phone: str, new_password: str) -> str:
        """Chỉ `create_admin.py --reset` gọi (qua SSH). Trả mã khôi phục mới."""
        user = await self.get_active_admin(phone)
        user_id = str(user.id)
        await self._change_admin_password(user, new_password)
        await self.device_repo.delete_for_user(user_id)
        return await self.issue_recovery_code(user_id)

    async def reset_admin_password_with_code(
        self, phone: str, code: str, new_password: str, ip: str,
        device_token: Optional[str] = None,
    ) -> None:
        """Chủ tiệm tự đổi mật khẩu bằng mã khôi phục (mục 1b của spec).

        Mọi nhánh hỏng ném cùng một lỗi và chạy đúng một lần bcrypt, để người
        lạ không biết SĐT nào là của chủ tiệm.
        """
        phone = normalize_phone(phone)
        user = await self.user_repo.get_by_phone(phone)
        device = await self.find_known_device(user, device_token)
        # Khách cũng có máy quen. Không loại ra thì khách gửi cookie và SĐT của
        # chính mình sẽ né được mọi hạn mức.
        if device and user.role != "admin":
            device = None
        if device is None:
            await self.rate_limit.check_and_hit(
                f"adminreset:ip:{ip}", RECOVERY_LIMIT, RECOVERY_WINDOW_SECONDS
            )
            await self.rate_limit.check_and_hit(
                f"adminreset:phone:{phone}", RECOVERY_LIMIT, RECOVERY_WINDOW_SECONDS
            )

        if user is not None and (user.role != "admin" or not user.is_active):
            user = None

        # Trừ lượt TRƯỚC khi so mã, nếu không một loạt request bắn cùng lúc đều
        # được đoán.
        if device:
            device, code_hash = await self._claim_device_attempt(user, device)
        else:
            code_hash = await self._claim_stranger_attempt(user)

        code_matches = verify_password(code, code_hash or DUMMY_PASSWORD_HASH)
        if not code_hash or not code_matches:
            if device and device.attempts >= DEVICE_MAX_ATTEMPTS:
                await self.device_repo.delete(str(device.id))
            raise NotFoundError("Không tìm thấy tài khoản với số này")

        user_id = str(user.id)
        await self._change_admin_password(user, new_password)
        if device:
            # Giữ máy vừa dùng, không thì chủ tiệm lại thành người lạ và có thể
            # bị spam chặn đăng nhập. Không đụng `recovery_code_attempts`, kẻo
            # người lạ có thêm lượt.
            await self.device_repo.delete_for_user(user_id, keep_token_hash=device.token_hash)
            await self.device_repo.touch(str(device.id), device.expires_at)
        else:
            await self.device_repo.delete_for_user(user_id)
            await self.user_repo.clear_recovery_attempts(user_id)

    async def _claim_device_attempt(
        self, user: User, device: KnownDevice
    ) -> Tuple[Optional[KnownDevice], Optional[str]]:
        """Trừ lượt trên chính máy quen. Trả (bản ghi sau khi trừ, hash mã để so).

        Hash là `None` khi không có gì để so: chưa có mã, hoặc máy vừa hết lượt.
        """
        if not user.recovery_code_hash:
            return None, None
        claimed = await self.device_repo.claim_attempt(device.token_hash)
        if claimed is None:
            return None, None
        # Đọc lại sau khi trừ: mã vừa bị `--new-code` thay thì không còn dùng được.
        current = await self.user_repo.get_by_id(str(user.id))
        return claimed, current.recovery_code_hash if current else None

    async def _claim_stranger_attempt(self, admin: Optional[User]) -> Optional[str]:
        """Trừ lượt của máy lạ. Trả hash mã để so, `None` là không có gì để so.

        Không có chủ tiệm khớp SĐT thì vẫn chạy đúng lệnh đó với id không tồn
        tại, để số truy vấn không lộ ra SĐT nào là của chủ tiệm.
        """
        user_id = str(admin.id) if admin else str(ObjectId())
        code_hash = (admin.recovery_code_hash if admin else None) or ""
        if await self.user_repo.claim_recovery_attempt(user_id, code_hash):
            return code_hash
        return None

    async def _change_admin_password(self, user: User, new_password: str) -> None:
        """Phải chạy TRƯỚC khi xoá `known_devices`: `remember_device` dựa vào
        `token_version` đã tăng để bỏ máy vừa ghi bằng mật khẩu cũ."""
        user_id = str(user.id)
        await self.user_repo.set_password(user_id, get_password_hash(new_password))
        await self.revoke_all_refresh_tokens(user_id)
        logger.info("admin_password_reset", phone=user.phone)

    async def issue_refresh_token(
        self, user_id: str, token_version: int, family_id: Optional[str] = None
    ) -> str:
        """Sinh token thô, lưu hash, trả token thô về cho client.

        Không truyền `family_id` = mở phiên mới (một lần đăng nhập). Truyền vào
        = xoay tiếp trong phiên đang có.

        `token_version` luôn chép từ object gọi hàm (user vừa `authenticate`,
        hoặc bản ghi cũ lúc xoay) — không bao giờ đọc lại từ DB ở đây.
        """
        raw = secrets.token_urlsafe(32)
        await self.refresh_repo.create_token(
            user_id=user_id,
            family_id=family_id or secrets.token_urlsafe(16),
            token_hash=_hash_token(raw),
            expires_at=now_utc() + timedelta(days=settings.refresh_token_days),
            token_version=token_version,
        )
        return raw

    async def consume_refresh_token(self, raw: str) -> Tuple[User, str]:
        """Đổi refresh token lấy một cái mới. Trả về (user, token mới).

        Mọi nguyên nhân hỏng đều ném cùng một lỗi: phân biệt "không tồn tại" với
        "đã bị thu hồi" là nói cho kẻ tấn công biết nó đoán trúng tới đâu.
        """
        record = await self.refresh_repo.get_by_hash(_hash_token(raw))
        if record is None or record.expires_at <= now_utc():
            raise InvalidRefreshTokenError()

        if record.used_at is not None:
            if (now_utc() - record.used_at).total_seconds() > REFRESH_GRACE_SECONDS:
                # Ngoài cửa sổ ân hạn thì đây là token bị đánh cắp đem phát lại.
                # Xoá cả family: kẻ cắp mất đường, khách đăng nhập lại.
                await self.refresh_repo.delete_family(record.family_id)
                logger.warning(
                    "refresh_token_reuse_detected", user_id=record.user_id,
                    family_id=record.family_id,
                )
                raise InvalidRefreshTokenError()

        user = await self.user_repo.get_by_id(record.user_id)
        if not user or not user.is_active:
            raise InvalidRefreshTokenError()

        if record.token_version != user.token_version:
            # Mật khẩu đã đổi sau khi token này được phát — chết cùng lúc với
            # mọi token khác của user, không cần chờ `revoke_all_refresh_tokens`
            # dọn dẹp.
            raise InvalidRefreshTokenError()

        await self.refresh_repo.mark_used(str(record.id))
        new_raw = await self.issue_refresh_token(
            record.user_id, record.token_version, family_id=record.family_id
        )
        return user, new_raw

    async def revoke_refresh_family(self, raw: str) -> None:
        """Đăng xuất một phiên. Token lạ thì im lặng bỏ qua — nút đăng xuất
        không bao giờ được báo lỗi cho khách."""
        record = await self.refresh_repo.get_by_hash(_hash_token(raw))
        if record:
            await self.refresh_repo.delete_family(record.family_id)

    async def revoke_all_refresh_tokens(self, user_id: str) -> None:
        await self.refresh_repo.delete_for_user(user_id)

    async def get_user_by_id(self, user_id: str) -> Optional[User]:
        return await self.user_repo.get_by_id(user_id)
