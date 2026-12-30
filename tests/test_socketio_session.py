"""Phiên socket được kiểm lại ở mỗi event và trước khi phát tin cho chủ tiệm
(spec prod-security-hardening, mục 2)."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import jwt
import pytest
import pytest_asyncio
from structlog.testing import capture_logs

from app.agents.salon import AgentEvent
from app.core.clock import now_utc
from app.core.config import settings
from app.core.security import create_access_token, create_access_token_for
from app.realtime import socketio_service
from app.realtime.socketio_service import SocketIOService, SocketSession
from app.services.auth import AuthService
from tests.socket_helpers import session_for
from tests.test_socketio_chat import Recorder

pytestmark = pytest.mark.asyncio

EVENTS = {
    "open_thread": {},
    "send_message": {"message": "Chào", "client_message_id": "m1"},
    "confirm_proposal": {"action": "approve", "interrupt_id": "I1", "thread_id": "t", "client_message_id": "m1"},
}


@pytest_asyncio.fixture
async def user(test_db):
    return await AuthService(test_db).create_user("0912345678", "matkhau123", "Cô Lan")


async def _set(test_db, user, **fields):
    await test_db.users.update_one({"_id": user.id}, {"$set": fields})


def _recorded(test_db, monkeypatch):
    """Service với handler thật, `sio` giả, và danh sách các lần chạm tới agent."""
    service = SocketIOService(test_db)
    handlers = service.sio.handlers["/"]
    service.sio = Recorder()
    ran = []

    async def turn(db, customer, question, **kwargs):
        ran.append("run_turn")
        yield AgentEvent("complete", {"answer": "Dạ"})

    async def open_thread(db, customer, *, thread_id=None):
        ran.append("open_thread")
        return {"thread_id": None}

    monkeypatch.setattr(socketio_service, "run_turn", turn)
    monkeypatch.setattr(socketio_service, "open_booking_thread", open_thread)
    return service, handlers, ran


class TestAuthenticate:
    async def test_returns_the_user_and_the_session_in_the_token(self, test_db, user):
        token = create_access_token_for(user)
        exp = jwt.decode(token, options={"verify_signature": False})["exp"]

        found, session = await SocketIOService(test_db)._authenticate({"token": token})

        assert found.id == user.id
        assert session == SocketSession(user_id=str(user.id), token_version=0, exp=exp)

    async def test_token_without_tv_counts_as_version_zero(self, test_db, user):
        token = create_access_token({"sub": str(user.id)})
        _, session = await SocketIOService(test_db)._authenticate({"token": token})
        assert session.token_version == 0

    async def test_rejects_a_token_from_before_the_password_change(self, test_db, user):
        token = create_access_token_for(user)
        await _set(test_db, user, token_version=1)
        assert await SocketIOService(test_db)._authenticate({"token": token}) is None

    async def test_rejects_a_token_without_exp(self, test_db, user):
        token = jwt.encode({"sub": str(user.id), "tv": 0}, settings.jwt_secret.get_secret_value(),
                           algorithm=settings.jwt_algorithm)
        assert await SocketIOService(test_db)._authenticate({"token": token}) is None

    async def test_rejects_a_locked_user(self, test_db, user):
        token = create_access_token_for(user)
        await _set(test_db, user, is_active=False)
        assert await SocketIOService(test_db)._authenticate({"token": token}) is None

    @pytest.mark.parametrize("auth", [None, {}, {"token": "abc"}, {"token": None}])
    async def test_rejects_a_missing_or_malformed_token(self, test_db, auth):
        assert await SocketIOService(test_db)._authenticate(auth) is None

    async def test_rejects_an_expired_token_and_an_unknown_user(self, test_db, user):
        service = SocketIOService(test_db)
        expired = create_access_token({"sub": str(user.id), "tv": 0}, timedelta(seconds=-1))
        unknown = create_access_token({"sub": "0" * 24, "tv": 0})
        assert await service._authenticate({"token": expired}) is None
        assert await service._authenticate({"token": unknown}) is None


@pytest.mark.parametrize("event", EVENTS)
class TestEveryEventRevalidates:
    @pytest.mark.parametrize("reason", ["expired", "password_changed", "locked"])
    async def test_dead_session_is_disconnected_and_nothing_runs(
        self, test_db, user, monkeypatch, event, reason
    ):
        service, handlers, ran = _recorded(test_db, monkeypatch)
        service.sid_to_session["s1"] = session_for(user)
        if reason == "expired":
            service.sid_to_session["s1"] = session_for(user, exp=int(now_utc().timestamp()) - 1)
        elif reason == "password_changed":
            await _set(test_db, user, token_version=user.token_version + 1)
        else:
            await _set(test_db, user, is_active=False)

        result = await handlers[event]("s1", EVENTS[event])

        assert result == ({"error": "unauthorized"} if event == "open_thread" else None)
        assert service.sio.disconnected == ["s1"]
        assert "s1" not in service.sid_to_session
        assert ran == []
        assert service.sio.sent == []

    async def test_live_session_still_works(self, test_db, user, monkeypatch, event):
        service, handlers, ran = _recorded(test_db, monkeypatch)
        service.sid_to_session["s1"] = session_for(user)

        await handlers[event]("s1", EVENTS[event])

        assert ran == ["open_thread" if event == "open_thread" else "run_turn"]
        assert service.sio.disconnected == []
        assert "s1" in service.sid_to_session

    async def test_failed_disconnect_does_not_escape_the_handler(self, test_db, user, monkeypatch, event):
        service, handlers, ran = _recorded(test_db, monkeypatch)
        service.sid_to_session["s1"] = session_for(user, exp=0)

        async def broken(sid):
            raise RuntimeError("socket hỏng")

        service.sio.disconnect = broken
        result = await handlers[event]("s1", EVENTS[event])

        assert result == ({"error": "unauthorized"} if event == "open_thread" else None)
        assert service.sid_to_session == {}
        assert ran == []


@pytest.mark.parametrize("offset, alive", [(-1, True), (0, False), (0.5, False)])
async def test_session_dies_at_the_same_instant_pyjwt_rejects_the_token(
    test_db, user, monkeypatch, offset, alive
):
    service = SocketIOService(test_db)
    exp = 1_800_000_000
    service.sid_to_session["s1"] = session_for(user, exp=exp)
    now = datetime.fromtimestamp(exp, timezone.utc) + timedelta(seconds=offset)
    monkeypatch.setattr(socketio_service, "now_utc", lambda: now)

    found = await service._get_session_user("s1")

    assert (found is not None) is alive


async def test_unknown_sid_has_no_user(test_db):
    assert await SocketIOService(test_db)._get_session_user("nobody") is None


class Wire:
    """`AsyncServer` thật (phòng, connect, disconnect), chỉ thay tầng Engine.IO:
    ghi lại gói nào tới socket nào thay vì gửi qua mạng."""

    def __init__(self, service, monkeypatch):
        self.service = service
        self.sent = []
        self.broken = set()

        async def send(eio_sid, data):
            if eio_sid in self.broken:
                raise RuntimeError("socket hỏng")
            self.sent.append((eio_sid, data))

        async def send_packet(eio_sid, packet):
            self.sent.append((eio_sid, packet.data))

        monkeypatch.setattr(service.sio, "eio", SimpleNamespace(
            send=send, send_packet=send_packet, generate_id=service.sio.eio.generate_id))

    async def connect(self, name, user):
        """Nối bằng token thật; trả về sid. `name` là địa chỉ Engine.IO."""
        sio = self.service.sio
        sio.environ[name] = {}
        before = set(self.service.sid_to_session)
        await sio._handle_connect(name, "/", {"token": create_access_token_for(user)})
        self.sent = [item for item in self.sent if item[0] != name]
        [sid] = set(self.service.sid_to_session) - before
        return sid

    def got(self, name):
        return [data for to, data in self.sent if to == name]


DISCONNECT_PACKET = "1"
NOTICE = '2["appointment_created",{"phone":"0912345678"}]'


class TestAdminNotices:
    @pytest_asyncio.fixture
    async def admin(self, test_db, user):
        await _set(test_db, user, role="admin")
        return await AuthService(test_db).get_user_by_id(str(user.id))

    @pytest.fixture
    def service(self, test_db):
        return SocketIOService(test_db)

    @pytest.fixture
    def wire(self, service, monkeypatch):
        return Wire(service, monkeypatch)

    async def _change_password(self, test_db, admin):
        await _set(test_db, admin, token_version=admin.token_version + 1)
        return await AuthService(test_db).get_user_by_id(str(admin.id))

    async def test_stale_admin_socket_is_cut_before_the_notice_goes_out(self, test_db, service, wire, admin):
        stale = await wire.connect("old", admin)
        live = await wire.connect("new", await self._change_password(test_db, admin))

        await service.emit_to_admins("appointment_created", {"phone": "0912345678"})

        assert wire.sent == [("old", DISCONNECT_PACKET), ("new", NOTICE)]
        assert stale not in service.sid_to_session
        assert live in service.sid_to_session

    async def test_expired_customer_socket_is_left_alone(self, test_db, service, wire, admin):
        """Khách có thể đang giữa lượt chat; phiên của họ chỉ kiểm ở event của chính họ."""
        customer = await AuthService(test_db).create_user("0987654321", "matkhau123", "Cô Mai")
        customer_sid = await wire.connect("customer", customer)
        stale = await wire.connect("old", admin)
        for sid in (customer_sid, stale):
            service.sid_to_session[sid] = replace(service.sid_to_session[sid], exp=0)
        await wire.connect("new", admin)

        await service.emit_to_admins("appointment_created", {"phone": "0912345678"})

        assert wire.sent == [("old", DISCONNECT_PACKET), ("new", NOTICE)]
        assert customer_sid in service.sid_to_session
        assert stale not in service.sid_to_session

    async def test_socket_of_a_demoted_admin_gets_no_notice(self, test_db, service, wire, admin):
        sid = await wire.connect("demoted", admin)
        await _set(test_db, admin, role="user")

        await service.emit_to_admins("appointment_created", {"phone": "0912345678"})

        assert wire.sent == [("demoted", DISCONNECT_PACKET)]
        assert sid not in service.sid_to_session

    async def test_closed_admin_socket_is_not_checked_again(self, service, wire, admin, monkeypatch):
        await wire.connect("gone", admin)
        await service.sio._handle_disconnect("gone", "/")
        checked = []

        async def lookup(user_id):
            checked.append(user_id)

        monkeypatch.setattr(service.auth_service, "get_user_by_id", lookup)
        await service.emit_to_admins("appointment_created", {"phone": "0912345678"})

        assert checked == []
        assert wire.sent == []

    async def test_one_broken_socket_neither_blocks_the_others_nor_gets_the_notice(
        self, test_db, service, wire, admin
    ):
        await wire.connect("broken", admin)
        await wire.connect("old", admin)
        live = await wire.connect("new", await self._change_password(test_db, admin))
        wire.broken.add("broken")

        for _ in range(2):
            await service.emit_to_admins("appointment_created", {"phone": "0912345678"})

        assert wire.got("broken") == []
        assert wire.got("old") == [DISCONNECT_PACKET]
        assert wire.got("new") == [NOTICE, NOTICE]
        assert list(service.sid_to_session) == [live]

    async def test_nothing_is_sent_when_the_sessions_cannot_be_checked(self, service, wire, admin, monkeypatch):
        await wire.connect("new", admin)

        async def mongo_down(user_id):
            raise ConnectionError("mongo hỏng")

        monkeypatch.setattr(service.auth_service, "get_user_by_id", mongo_down)
        with pytest.raises(ConnectionError):
            await service.emit_to_admins("appointment_created", {"phone": "0912345678"})

        assert wire.sent == []

    async def test_broadcast_disconnects_nobody(self, service, wire, admin):
        sid = await wire.connect("old", admin)
        service.sid_to_session[sid] = replace(service.sid_to_session[sid], exp=0)

        await service.broadcast("shop_status_changed", {"is_busy": True})

        assert wire.sent == [("old", '2["shop_status_changed",{"is_busy":true}]')]
        assert sid in service.sid_to_session

    @pytest.mark.parametrize("role", ["user", "admin"])
    @pytest.mark.parametrize("others_online", [False, True])
    async def test_client_that_leaves_during_connect_leaves_no_session(
        self, test_db, service, wire, admin, monkeypatch, role, others_online
    ):
        """`disconnect` chạy xong trước khi `connect` kịp ghi phiên. Còn socket khác
        hay không thì python-socketio báo hai loại lỗi khác nhau."""
        online = {await wire.connect("other", admin)} if others_online else set()
        await _set(test_db, admin, role=role)
        authenticate = service._authenticate

        async def leave_meanwhile(auth):
            found = await authenticate(auth)
            await service.sio._handle_disconnect("gone", "/")
            return found

        monkeypatch.setattr(service, "_authenticate", leave_meanwhile)
        service.sio.environ["gone"] = {}
        await service.sio._handle_connect("gone", "/", {"token": create_access_token_for(admin)})

        assert set(service.sid_to_session) == online
        assert {sid for sid, _ in service.sio.manager.get_participants("/", "admins")} == online

    async def test_connected_admin_has_a_session_and_is_in_the_room(self, service, wire, admin):
        sid = await wire.connect("live", admin)
        assert sid in service.sid_to_session
        assert [s for s, _ in service.sio.manager.get_participants("/", "admins")] == [sid]

    async def test_database_failure_during_connect_refuses_the_client(
        self, service, wire, admin, monkeypatch
    ):
        """Không trả lời gì thì trình duyệt tưởng đang nối: không báo lỗi, không thử lại."""
        token = create_access_token_for(admin)

        async def broken(user_id):
            raise RuntimeError("mongo mất kết nối")

        monkeypatch.setattr(service.auth_service, "get_user_by_id", broken)
        service.sio.environ["new"] = {}
        with capture_logs() as logs:
            await service.sio._handle_connect("new", "/", {"token": token})

        [packet] = wire.got("new")
        assert packet.startswith("4")  # CONNECT_ERROR
        assert "mongo" not in packet
        assert service.sid_to_session == {}
        assert [log["event"] for log in logs] == ["socket_authenticate_failed"]
        assert token not in str(logs)
