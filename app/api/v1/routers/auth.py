from typing import Optional

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response, status
from motor.motor_asyncio import AsyncIOMotorDatabase

from app.api.deps import get_current_user, get_db, require_admin
from app.api.v1.schemas import (
    AdminResetPasswordRequest,
    CreateUserRequest,
    LoginRequest,
    TokenResponse,
    UserResponse,
)
from app.core.config import settings
from app.core.errors import InvalidRefreshTokenError
from app.core.security import create_access_token_for
from app.models.user import User
from app.repositories.user import UserRepository
from app.services.auth import DEVICE_DAYS, AuthService

router = APIRouter(prefix="/auth", tags=["auth"])

REFRESH_COOKIE = "refresh_token"
DEVICE_COOKIE = "known_device"
# Cookie chỉ được gửi kèm khi gọi đúng nhóm endpoint này, không đính vào mọi
# request tới API — bề mặt lộ ra càng hẹp càng tốt.
COOKIE_PATH = "/api/v1/auth"


def _set_refresh_cookie(response: Response, raw: str) -> None:
    """HttpOnly để JavaScript không đọc được — đó là toàn bộ lý do dùng cookie
    thay vì trả token trong body. SameSite=strict chặn gửi kèm từ site khác."""
    response.set_cookie(
        REFRESH_COOKIE,
        raw,
        max_age=settings.refresh_token_days * 24 * 3600,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="strict",
        path=COOKIE_PATH,
    )


def _set_device_cookie(response: Response, raw: str) -> None:
    """Cùng kiểu với cookie refresh. Đăng xuất KHÔNG xoá cookie này: đăng xuất
    mà thành máy lạ thì người khác lại spam khoá được."""
    response.set_cookie(
        DEVICE_COOKIE,
        raw,
        max_age=DEVICE_DAYS * 24 * 3600,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="strict",
        path=COOKIE_PATH,
    )


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _to_response(user: User) -> UserResponse:
    return UserResponse(
        id=str(user.id), phone=user.phone, full_name=user.full_name,
        role=user.role, is_active=user.is_active,
    )


@router.post("/login", response_model=TokenResponse)
async def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    known_device: Optional[str] = Cookie(default=None, alias=DEVICE_COOKIE),
    db: AsyncIOMotorDatabase = Depends(get_db),
):
    svc = AuthService(db)
    user = await svc.authenticate(
        payload.phone, payload.password, ip=_client_ip(request), device_token=known_device
    )
    if not user:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Số điện thoại hoặc mật khẩu không đúng")
    _set_refresh_cookie(response, await svc.issue_refresh_token(str(user.id), user.token_version))
    device_token = await svc.remember_device(user, known_device)
    if device_token:
        _set_device_cookie(response, device_token)
    return TokenResponse(access_token=create_access_token_for(user), role=user.role)


@router.post("/refresh", response_model=TokenResponse)
async def refresh(
    response: Response,
    refresh_token: Optional[str] = Cookie(default=None, alias=REFRESH_COOKIE),
    db: AsyncIOMotorDatabase = Depends(get_db),
):
    """Đổi refresh token lấy cặp mới. Không cần `Authorization` — chính cookie
    là bằng chứng, và nó chỉ được gửi tới đúng đường dẫn này."""
    if not refresh_token:
        raise InvalidRefreshTokenError()

    user, new_refresh = await AuthService(db).consume_refresh_token(refresh_token)
    _set_refresh_cookie(response, new_refresh)
    return TokenResponse(access_token=create_access_token_for(user), role=user.role)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    response: Response,
    refresh_token: Optional[str] = Cookie(default=None, alias=REFRESH_COOKIE),
    db: AsyncIOMotorDatabase = Depends(get_db),
):
    """Không có cookie cũng trả 204 — nút đăng xuất không bao giờ báo lỗi."""
    if refresh_token:
        await AuthService(db).revoke_refresh_family(refresh_token)
    response.delete_cookie(REFRESH_COOKIE, path=COOKIE_PATH)


@router.post(
    "/admin/reset-password", status_code=status.HTTP_204_NO_CONTENT, include_in_schema=False
)
async def reset_admin_password(
    payload: AdminResetPasswordRequest,
    request: Request,
    known_device: Optional[str] = Cookie(default=None, alias=DEVICE_COOKIE),
    db: AsyncIOMotorDatabase = Depends(get_db),
):
    """Chủ tiệm tự đổi mật khẩu bằng mã khôi phục. Không bao giờ đặt hay xoá
    cookie ở đây: header sẽ lộ ra SĐT nào là chủ tiệm."""
    await AuthService(db).reset_admin_password_with_code(
        payload.phone,
        payload.recovery_code,
        payload.new_password,
        ip=_client_ip(request),
        device_token=known_device,
    )


@router.post("/users", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
async def create_user(
    payload: CreateUserRequest,
    _: User = Depends(require_admin),
    db: AsyncIOMotorDatabase = Depends(get_db),
):
    user = await AuthService(db).create_user(
        payload.phone, payload.password, payload.full_name, payload.role
    )
    return _to_response(user)


@router.get("/users", response_model=list[UserResponse])
async def list_users(
    _: User = Depends(require_admin), db: AsyncIOMotorDatabase = Depends(get_db)
):
    return [_to_response(u) for u in await UserRepository(db).list_all()]


@router.get("/me", response_model=UserResponse)
async def me(user: User = Depends(get_current_user)):
    return _to_response(user)
