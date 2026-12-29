import secrets
from datetime import timedelta
from typing import Any, Optional

import jwt
from fastapi import HTTPException, status
from passlib.context import CryptContext
from passlib.exc import PasswordSizeError, PasswordValueError

from app.core.clock import now_utc
from app.core.config import settings

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

# Trần cho mật khẩu ĐẶT MỚI, để không bao giờ chạm mức passlib từ chối băm.
MAX_PASSWORD_LENGTH = 128


def create_access_token(data: dict[str, Any], expires_delta: Optional[timedelta] = None) -> str:
    """Create JWT access token."""
    to_encode = data.copy()
    if expires_delta:
        expire = now_utc() + expires_delta
    else:
        expire = now_utc() + timedelta(minutes=settings.jwt_expire_minutes)

    to_encode.update({"exp": expire})
    encoded_jwt = jwt.encode(
        to_encode,
        settings.jwt_secret.get_secret_value(),
        algorithm=settings.jwt_algorithm
    )
    return encoded_jwt


def create_access_token_for(user) -> str:
    """Token luôn mang `tv` — số phiên bản mật khẩu hiện tại của user.

    Dùng số đếm chứ không dùng mốc thời gian: `iat` của JWT chỉ có độ phân giải
    giây, nên đổi mật khẩu và phát token trong cùng một giây là không phân biệt
    được — hoặc token cũ sống sót, hoặc người vừa đổi mật khẩu bị đá ra ngay.
    So sánh số nguyên thì không có vùng mờ nào.
    """
    return create_access_token({"sub": str(user.id), "tv": user.token_version})


def verify_token(token: str) -> dict[str, Any]:
    """Verify and decode JWT token."""
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret.get_secret_value(),
            algorithms=[settings.jwt_algorithm]
        )
        return payload
    except jwt.PyJWTError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Could not validate credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a password against its hash.

    passlib ném lỗi với mật khẩu có ký tự NUL hoặc dài quá 4096 ký tự. Mật khẩu
    như vậy không bao giờ được đặt, nên nó chỉ là một mật khẩu sai.
    """
    try:
        return pwd_context.verify(plain_password, hashed_password)
    except (PasswordValueError, PasswordSizeError):
        return False


def get_password_hash(password: str) -> str:
    """Hash a password."""
    return pwd_context.hash(password)


# Dùng khi không có hash thật để so (SĐT không tồn tại, tài khoản bị khoá), để
# thời gian trả lời không lộ số nào có tài khoản. Phải là hash bcrypt thật cùng
# độ khó; chuỗi gốc là ngẫu nhiên nên không mật khẩu nào khớp.
DUMMY_PASSWORD_HASH: str = get_password_hash(secrets.token_urlsafe(32))
