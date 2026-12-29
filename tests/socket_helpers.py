from app.core.clock import now_utc
from app.models.user import User
from app.realtime.socketio_service import SocketSession


def session_for(user: User, *, exp: int | None = None) -> SocketSession:
    """Phiên socket còn sống của `user`, như thể vừa nối bằng token mới cấp."""
    return SocketSession(
        user_id=str(user.id),
        token_version=user.token_version,
        exp=int(now_utc().timestamp()) + 3600 if exp is None else exp,
    )
