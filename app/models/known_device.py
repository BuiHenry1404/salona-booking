from datetime import datetime

from app.models.base import BaseDocument


class KnownDevice(BaseDocument):
    """Một máy đã từng đăng nhập đúng vào tài khoản này.

    Máy quen có hạn mức thử riêng, nên người lạ spam SĐT không khoá được chủ
    của số đó. Nó chỉ cho quyền THỬ, không thay mật khẩu.

    Chỉ lưu hash của token, cùng lý do với `RefreshToken`.
    """

    user_id: str
    token_hash: str
    # Chỉ đếm số lần sai MÃ KHÔI PHỤC của chủ tiệm. Sai mật khẩu đếm ở
    # `rate_limits`, khoá `login:device:<token_hash>`.
    attempts: int = 0
    last_used_at: datetime
    expires_at: datetime
