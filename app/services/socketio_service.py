import asyncio
from typing import Dict, Optional
from uuid import uuid4

import socketio
from motor.motor_asyncio import AsyncIOMotorDatabase

from app.agents.salon import (
    TURN_ERROR_MESSAGE,
    ButtonReply,
    ResumeAction,
    open_booking_thread,
    run_turn,
)
from app.core.config import settings
from app.core.logging import get_logger
from app.core.security import verify_token
from app.models.user import User
from app.services.auth import AuthService

logger = get_logger(__name__)

# Hai giá trị `decision` hợp lệ của nút Đồng ý / Không.
BUTTON_DECISIONS = ("yes", "no")


class SocketIOService:
    """Kênh realtime duy nhất: chat của khách và thông báo cho chủ tiệm."""

    def __init__(self, db: AsyncIOMotorDatabase):
        self.db = db
        self.auth_service = AuthService(db)
        self.sio = socketio.AsyncServer(
            async_mode="asgi",
            cors_allowed_origins=settings.allowed_origins
            if isinstance(settings.allowed_origins, list)
            else [settings.allowed_origins],
            logger=False,
            engineio_logger=False,
        )
        self.sid_to_user: Dict[str, str] = {}
        self._register_handlers()

    def _register_handlers(self) -> None:
        @self.sio.event
        async def connect(sid, environ, auth):
            user = await self._authenticate(auth)
            if user is None:
                return False
            self.sid_to_user[sid] = str(user.id)
            await self.sio.enter_room(sid, self._room(str(user.id)))
            if user.role == "admin":
                await self.sio.enter_room(sid, "admins")
            await self.sio.emit("connected", {"full_name": user.full_name}, room=sid)
            return True

        @self.sio.event
        async def disconnect(sid):
            self.sid_to_user.pop(sid, None)

        @self.sio.event
        async def open_thread(sid, data):
            user_id = self.sid_to_user.get(sid)
            user = await self.auth_service.get_user_by_id(user_id) if user_id else None
            if not user or not user.is_active:
                return {"error": "unauthorized"}
            if not isinstance(data, dict):
                return {"error": "invalid_request"}
            return await open_booking_thread(self.db, user, thread_id=data.get("thread_id"))

        @self.sio.event
        async def send_message(sid, data):
            user_id = self.sid_to_user.get(sid)
            if not user_id:
                return
            user = await self.auth_service.get_user_by_id(user_id)
            if user:
                payload = data if isinstance(data, dict) else {}
                await self.handle_message(sid, user, payload.get("message", ""), self._message_id(payload),
                                          thread_id=payload.get("thread_id"), interrupt_id=payload.get("interrupt_id"))

        @self.sio.event
        async def confirm_proposal(sid, data):
            user_id = self.sid_to_user.get(sid)
            if not user_id:
                return
            user = await self.auth_service.get_user_by_id(user_id)
            if user:
                payload = data if isinstance(data, dict) else {}
                await self.handle_button(sid, user, payload, self._message_id(payload))

    async def _authenticate(self, auth) -> Optional[User]:
        if not auth or "token" not in auth:
            return None
        try:
            user_id = verify_token(auth["token"]).get("sub")
        except Exception:
            return None
        if not user_id:
            return None
        user = await self.auth_service.get_user_by_id(user_id)
        return user if user and user.is_active else None

    @staticmethod
    def _room(user_id: str) -> str:
        return f"user_{user_id}"

    @staticmethod
    def _message_id(payload):
        return payload.get("client_message_id", payload.get("message_id"))

    @staticmethod
    def _event_scope(message_id):
        return {"client_message_id": message_id} if isinstance(message_id, str) and message_id.strip() else {}

    async def _stream(self, sid, user, question, message_id, thread_id, interrupt_id):
        scope = self._event_scope(message_id)
        # Pre-id clients sent neither a thread nor a logical message ID. Each send
        # from those clients is a new action. Native resumes always supply an ID.
        if message_id is None and thread_id is None and interrupt_id is None:
            message_id = uuid4().hex
        try:
            async for event in run_turn(self.db, user, question, client_message_id=message_id,
                                        thread_id=thread_id, interrupt_id=interrupt_id):
                # Complete already carries its durable identity and must replay unchanged.
                data = event.data if event.type == "complete" else {**event.data, **scope}
                await self.sio.emit(event.type, data, room=sid)
        except asyncio.CancelledError:
            # run_turn also propagates a replaced worker's cancellation to its still-live subscriber.
            task = asyncio.current_task()
            if not scope or sid not in self.sid_to_user or (task is not None and task.cancelling()):
                raise
            await self.sio.emit("error", {
                "code": "superseded",
                "message": "Tin nhắn này chưa được trả lời, anh chị nhắn lại giúp em nhé.",
                **scope,
            }, room=sid)
        except Exception:
            logger.exception("chat_turn_failed")
            await self.sio.emit("error", {"message": TURN_ERROR_MESSAGE, **scope}, room=sid)

    async def handle_message(self, sid: str, user: User, message: str, message_id: Optional[str] = None,
                             *, thread_id=None, interrupt_id=None) -> None:
        if isinstance(message, str) and message.strip():
            await self._stream(sid, user, message.strip(), message_id, thread_id, interrupt_id)

    async def handle_button(self, sid: str, user: User, data: dict, message_id: Optional[str] = None) -> None:
        payload = data if isinstance(data, dict) else {}
        if message_id is None:
            message_id = self._message_id(payload)
        if "action" in payload:
            reply = ResumeAction(payload["action"])
        elif (isinstance(payload.get("proposal_id"), str) and payload["proposal_id"]
              and payload.get("decision") in BUTTON_DECISIONS):
            reply = ButtonReply(payload["proposal_id"], payload["decision"])
        else:
            await self.sio.emit("error", {"message": TURN_ERROR_MESSAGE, **self._event_scope(message_id)}, room=sid)
            return
        await self._stream(sid, user, reply, message_id, payload.get("thread_id"), payload.get("interrupt_id"))

    async def broadcast(self, event: str, data: dict) -> None:
        """Dùng cho shop_status_changed: mọi khách đang mở app phải thấy thẻ
        trạng thái đổi mà không cần tải lại."""
        await self.sio.emit(event, data)

    async def emit_to_admins(self, event: str, data: dict) -> None:
        await self.sio.emit(event, data, room="admins")

    def get_asgi_app(self):
        """App ASGI để main.py mount vào /socket.io.

        `socketio_path=""` là bắt buộc. Mặc định ASGIApp tự phục vụ dưới tiền tố
        "socket.io"; mount nó vào /socket.io nữa thì địa chỉ thật thành
        /socket.io/socket.io/ và mọi client gọi `io()` (đường mặc định
        /socket.io/) đều nhận 404.
        """
        return socketio.ASGIApp(self.sio, socketio_path="")
