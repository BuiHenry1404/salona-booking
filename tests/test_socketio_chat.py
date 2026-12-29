import asyncio

import pytest

from app.agents import salon
from app.agents.salon import TURN_ERROR_MESSAGE, AgentEvent, ButtonReply
from app.agents.salon.turn.events import TOOL_LABELS
from app.realtime import socketio_service
from app.realtime.socketio_service import SocketIOService
from app.services.auth import AuthService
from tests.socket_helpers import session_for

pytestmark = pytest.mark.asyncio


class Recorder:
    """Ghi lại mọi emit thay vì gửi qua mạng."""

    def __init__(self):
        self.sent = []
        self.disconnected = []

    async def emit(self, event, data=None, room=None, **kwargs):
        self.sent.append((event, data, room))

    async def leave_room(self, sid, room):
        pass

    async def disconnect(self, sid):
        self.disconnected.append(sid)

    def events(self):
        return [e for e, _, _ in self.sent]


@pytest.fixture
def service(test_db):
    svc = SocketIOService(test_db)
    svc.sio = Recorder()
    return svc


async def test_chat_is_served_by_the_salon_package():
    """Task 16: Socket.IO chạy lượt của gói `salon`, không còn gói cũ."""
    assert socketio_service.run_turn is salon.run_turn
    assert socketio_service.ButtonReply is salon.ButtonReply
    assert socketio_service.TURN_ERROR_MESSAGE == salon.TURN_ERROR_MESSAGE


async def test_send_message_runs_the_salon_turn(service, test_db, monkeypatch):
    """Câu gõ (đã `strip`) đi thẳng vào `run_turn`; mọi sự kiện của lượt — kể cả
    `label` tiếng Việt của tool — tới đúng socket, đúng thứ tự, không thêm bớt."""
    user = await AuthService(test_db).create_user("0912345678", "matkhau123", "Cô Lan")
    received = []
    label = TOOL_LABELS["find_free_slots"]
    script = [
        AgentEvent("turn_started"),
        AgentEvent("tool_started", {"name": "find_free_slots", "label": label}),
        AgentEvent("tool_finished", {"name": "find_free_slots", "label": label, "ok": True}),
        AgentEvent("status", {"label": "Đang đối chiếu dữ liệu…"}),
        AgentEvent("token", {"text": "Dạ được ạ"}),
        AgentEvent("complete", {"answer": "Dạ được ạ", "proposal": None}),
    ]

    async def fake_turn(db, u, question, **kwargs):
        received.append((db, str(u.id), question))
        for event in script:
            yield event

    monkeypatch.setattr("app.realtime.socketio_service.run_turn", fake_turn)

    await service.handle_message(sid="s1", user=user, message="  mai 3h được không  ")

    assert received == [(test_db, str(user.id), "mai 3h được không")]
    assert service.sio.sent == [(event.type, event.data, "s1") for event in script]


async def test_every_event_goes_only_to_that_users_socket(service, test_db, monkeypatch):
    user = await AuthService(test_db).create_user("0912345678", "matkhau123", "Cô Lan")

    async def fake_turn(db, u, question, **kwargs):
        yield AgentEvent("turn_started")
        yield AgentEvent("complete", {"answer": "riêng tư", "proposal": None})

    monkeypatch.setattr("app.realtime.socketio_service.run_turn", fake_turn)
    await service.handle_message(sid="s1", user=user, message="hỏi gì đó")

    assert {room for _, _, room in service.sio.sent} == {"s1"}


async def test_agent_failure_emits_error_not_a_crash(service, test_db, monkeypatch):
    user = await AuthService(test_db).create_user("0912345678", "matkhau123", "Cô Lan")

    async def broken(db, u, question, **kwargs):
        raise RuntimeError("hỏng")
        yield  # pragma: no cover

    monkeypatch.setattr("app.realtime.socketio_service.run_turn", broken)
    await service.handle_message(sid="s1", user=user, message="gì đó")

    assert "error" in service.sio.events()


async def test_empty_message_is_ignored(service, test_db):
    user = await AuthService(test_db).create_user("0912345678", "matkhau123", "Cô Lan")
    await service.handle_message(sid="s1", user=user, message="   ")
    assert service.sio.events() == []


class TestChatRateLimit:
    """Trần chi phí LLM cho chat.

    Mỗi lượt chạy ít nhất 2 lượt gọi LLM (supervisor + subagent), thêm timeparse
    khi khách nhắc giờ. Một tài khoản hợp lệ giữ socket và bắn liên tục sẽ nhân
    chi phí theo ý muốn, và vì hệ chạy đúng 1 worker, tải nặng còn làm chậm cả
    Telegram lẫn khách khác.
    """

    @staticmethod
    def _model(monkeypatch):
        from langchain_core.messages import AIMessage

        from tests.salon.turn.test_run import orchestrator
        return orchestrator(monkeypatch, [AIMessage("Dạ vâng ạ.")] * 20).calls

    async def test_a_normal_conversation_is_never_touched(
        self, service, test_db, monkeypatch
    ):
        """15 tin là một cuộc đặt lịch thật. Hàng rào không được cản người dùng
        thật — chạm phải nó là hỏng sản phẩm, không phải bảo vệ sản phẩm."""
        user = await AuthService(test_db).create_user("0912345678", "matkhau123", "Cô Lan")
        calls = self._model(monkeypatch)

        for i in range(15):
            await service.handle_message(sid="s1", user=user, message=f"tin {i}")

        assert len(calls) == 15
        assert "error" not in service.sio.events()

    async def test_over_the_limit_the_agent_is_never_called(
        self, service, test_db, monkeypatch
    ):
        """Đây là chỗ tiết kiệm tiền: vượt trần thì KHÔNG chạm LLM."""
        from app.core.config import settings

        monkeypatch.setattr(settings, "chat_max_per_hour", 3)
        user = await AuthService(test_db).create_user("0912345678", "matkhau123", "Cô Lan")
        calls = self._model(monkeypatch)

        for i in range(6):
            await service.handle_message(sid="s1", user=user, message=f"tin {i}")

        assert len(calls) == 3
        assert service.sio.events().count("error") == 3

    async def test_the_limit_message_does_not_blame_the_machine(
        self, service, test_db, monkeypatch
    ):
        """Nếu RateLimitedError rơi vào `except Exception` chung thì khách nhận
        "Máy đang bận chút xíu" — đổ lỗi cho máy trong khi thật ra là họ nhắn
        quá nhanh. Hai câu phải khác nhau."""
        from app.core.config import settings

        monkeypatch.setattr(settings, "chat_max_per_hour", 1)
        user = await AuthService(test_db).create_user("0912345678", "matkhau123", "Cô Lan")
        self._model(monkeypatch)

        await service.handle_message(sid="s1", user=user, message="tin 1")
        await service.handle_message(sid="s1", user=user, message="tin 2")

        errors = [d for e, d, _ in service.sio.sent if e == "error"]
        assert len(errors) == 1
        assert "Máy đang bận" not in errors[0]["message"]
        assert "nhanh" in errors[0]["message"]

    async def test_the_customer_is_told_how_long_to_wait(
        self, service, test_db, monkeypatch
    ):
        """Chuẩn IETF (Retry-After) khuyên nói rõ chờ bao lâu để client tự điều
        tiết. Không có con số thì cụ già bấm hoài, mà mỗi lần bấm lại tính thêm
        một dấu — tự khoá mình lâu hơn."""
        from app.core.config import settings

        monkeypatch.setattr(settings, "chat_max_per_hour", 1)
        user = await AuthService(test_db).create_user("0912345678", "matkhau123", "Cô Lan")
        self._model(monkeypatch)

        await service.handle_message(sid="s1", user=user, message="tin 1")
        await service.handle_message(sid="s1", user=user, message="tin 2")

        payload = [d for e, d, _ in service.sio.sent if e == "error"][0]
        assert 0 < payload["retry_after_seconds"] <= 3600
        # Câu phải mang một mốc thời gian; cách diễn đạt do TestTooFastWording lo.
        assert "phút" in payload["message"] or "tiếng" in payload["message"]

    async def test_the_limit_follows_the_user_not_the_socket(
        self, service, test_db, monkeypatch
    ):
        """Mở thêm tab là có sid mới. Tính theo sid thì nhân đôi hạn mức bằng
        một cú Ctrl+T."""
        from app.core.config import settings

        monkeypatch.setattr(settings, "chat_max_per_hour", 2)
        user = await AuthService(test_db).create_user("0912345678", "matkhau123", "Cô Lan")
        calls = self._model(monkeypatch)

        await service.handle_message(sid="tab1", user=user, message="a")
        await service.handle_message(sid="tab2", user=user, message="b")
        await service.handle_message(sid="tab2", user=user, message="c")

        assert len(calls) == 2
        assert service.sio.events().count("error") == 1

    async def test_two_customers_do_not_share_a_quota(
        self, service, test_db, monkeypatch
    ):
        """Khách này spam không được làm khách kia câm."""
        from app.core.config import settings

        monkeypatch.setattr(settings, "chat_max_per_hour", 1)
        lan = await AuthService(test_db).create_user("0912345678", "matkhau123", "Cô Lan")
        tu = await AuthService(test_db).create_user("0987654321", "matkhau123", "Cô Tư")
        calls = self._model(monkeypatch)

        await service.handle_message(sid="s1", user=lan, message="a")
        await service.handle_message(sid="s1", user=lan, message="b")
        await service.handle_message(sid="s2", user=tu, message="c")

        assert len(calls) == 2

    async def test_an_empty_message_costs_no_quota(self, service, test_db, monkeypatch):
        """Gõ hụt rồi bấm Gửi không được tiêu hạn mức: không có lượt LLM nào chạy."""
        from app.core.config import settings

        monkeypatch.setattr(settings, "chat_max_per_hour", 1)
        user = await AuthService(test_db).create_user("0912345678", "matkhau123", "Cô Lan")
        calls = self._model(monkeypatch)

        for _ in range(5):
            await service.handle_message(sid="s1", user=user, message="   ")
        await service.handle_message(sid="s1", user=user, message="thật")

        assert len(calls) == 1
        assert "error" not in service.sio.events()


class TestTooFastWording:
    """Câu báo phải đọc lên nghe được. Người nhận là cô chú lớn tuổi."""

    def test_a_full_hour_is_said_as_an_hour_not_sixty_minutes(self):
        from app.services.rate_limit import too_fast_message

        assert "1 tiếng" in too_fast_message(3600)
        assert "60 phút" not in too_fast_message(3600)

    def test_under_a_minute_still_rounds_up_to_one_minute(self):
        """Không bao giờ nói "0 phút nữa" — nghe như đùa."""
        from app.services.rate_limit import too_fast_message

        assert "1 phút" in too_fast_message(5)

    def test_a_normal_wait_is_said_in_minutes(self):
        from app.services.rate_limit import too_fast_message

        assert "12 phút" in too_fast_message(720)


class TestConfirmProposalEvent:
    """Nút Đồng ý/Không: đường riêng, không qua trần chat (Task 5)."""

    async def test_confirm_proposal_runs_a_button_turn_without_rate_limit(
        self, service, test_db, monkeypatch
    ):
        user = await AuthService(test_db).create_user("0912345678", "matkhau123", "Cô Lan")
        received = {}

        async def fake_turn(db, u, reply, **kwargs):
            received["reply"] = reply
            yield AgentEvent("complete", {"answer": "Dạ xong rồi ạ", "proposal": None})

        monkeypatch.setattr("app.realtime.socketio_service.run_turn", fake_turn)

        rate_limit_calls = []
        monkeypatch.setattr(
            "app.services.rate_limit.RateLimitService.check_and_hit",
            lambda *a, **kw: rate_limit_calls.append((a, kw)),
        )

        await service.handle_button(sid="s1", user=user,
                                    data={"proposal_id": "p1", "decision": "yes"})

        assert received["reply"] == ButtonReply(proposal_id="p1", decision="yes")
        assert rate_limit_calls == []
        assert ("complete", {"answer": "Dạ xong rồi ạ", "proposal": None}, "s1") in service.sio.sent

    async def test_confirm_proposal_rejects_bad_payload(
        self, service, test_db, monkeypatch
    ):
        user = await AuthService(test_db).create_user("0912345678", "matkhau123", "Cô Lan")
        called = []

        async def fake_turn(db, u, reply, **kwargs):
            called.append(reply)
            yield AgentEvent("complete", {"answer": "x", "proposal": None})

        monkeypatch.setattr("app.realtime.socketio_service.run_turn", fake_turn)

        await service.handle_button(sid="s1", user=user,
                                    data={"proposal_id": "p1", "decision": "maybe"})

        assert called == []
        assert service.sio.sent == [("error", {"message": TURN_ERROR_MESSAGE}, "s1")]

    async def test_confirm_proposal_rejects_an_unhashable_decision(
        self, service, test_db, monkeypatch
    ):
        """`decision` sai kiểu nặng (dict/list, không chỉ chuỗi lạ) không được
        làm nổ `.get()` trước khi kịp trả `error`."""
        user = await AuthService(test_db).create_user("0912345678", "matkhau123", "Cô Lan")
        called = []

        async def fake_turn(db, u, reply, **kwargs):
            called.append(reply)
            yield AgentEvent("complete", {"answer": "x", "proposal": None})

        monkeypatch.setattr("app.realtime.socketio_service.run_turn", fake_turn)

        await service.handle_button(sid="s1", user=user,
                                    data={"proposal_id": "p1", "decision": ["yes"]})

        assert called == []
        assert service.sio.sent == [("error", {"message": TURN_ERROR_MESSAGE}, "s1")]

    async def test_registered_confirm_proposal_event_rejects_a_non_dict_payload(
        self, test_db, monkeypatch
    ):
        """Đi qua đúng handler ĐÃ ĐĂNG KÝ `confirm_proposal` (không phải
        `handle_button` trực tiếp): payload không phải dict (vd. client gửi
        nhầm một mảng) không được làm nổ `.get()` trước khi tới nhánh `error`
        — review finding sau Task 5 (lấy handler từ `AsyncServer` thật TRƯỚC
        khi thay `sio` bằng `Recorder`, vì đăng ký xảy ra trong `__init__`)."""
        svc = SocketIOService(test_db)
        handler = svc.sio.handlers["/"]["confirm_proposal"]
        svc.sio = Recorder()

        user = await AuthService(test_db).create_user("0912345678", "matkhau123", "Cô Lan")
        svc.sid_to_session["s1"] = session_for(user)
        called = []

        async def fake_turn(db, u, reply, **kwargs):
            called.append(reply)
            yield AgentEvent("complete", {"answer": "x", "proposal": None})

        monkeypatch.setattr("app.realtime.socketio_service.run_turn", fake_turn)

        await handler("s1", ["x"])

        assert called == []
        assert svc.sio.sent == [("error", {"message": TURN_ERROR_MESSAGE}, "s1")]


async def test_registered_chat_events_echo_their_request_id(test_db, monkeypatch):
    user = await AuthService(test_db).create_user("0912345678", "matkhau123", "Cô Lan")
    service = SocketIOService(test_db)
    handlers = service.sio.handlers["/"]
    service.sid_to_session["s1"] = session_for(user)
    service.sio = Recorder()
    complete = {"answer": "Dạ được ạ", "client_message_id": "question", "turn_id": "turn",
                "thread_id": "thread", "interrupt": None, "proposal": None}

    async def turn(db, customer, question, **kwargs):
        if isinstance(question, str):
            yield AgentEvent("turn_started")
            yield AgentEvent("tool_started", {"name": "parse_time", "label": "Đang xem lịch…"})
            yield AgentEvent("tool_finished", {"name": "parse_time", "ok": True})
            yield AgentEvent("complete", complete)
        else:
            yield AgentEvent("error", {"code": "stale", "message": "Cần câu hỏi mới"})

    monkeypatch.setattr(socketio_service, "run_turn", turn)
    await handlers["send_message"]("s1", {"message_id": "question", "message": "Còn lịch không?"})
    await handlers["confirm_proposal"]("s1", {"client_message_id": "click", "action": "approve",
                                             "interrupt_id": "I1", "thread_id": "thread"})

    assert service.sio.sent == [
        ("turn_started", {"client_message_id": "question"}, "s1"),
        ("tool_started", {"client_message_id": "question", "name": "parse_time",
                          "label": "Đang xem lịch…"}, "s1"),
        ("tool_finished", {"client_message_id": "question", "name": "parse_time", "ok": True}, "s1"),
        ("complete", complete, "s1"),
        ("error", {"client_message_id": "click", "code": "stale", "message": "Cần câu hỏi mới"}, "s1"),
    ]


async def test_registered_chat_replays_authoritative_thread_day_across_midnight(test_db, monkeypatch):
    from datetime import datetime, timezone

    from langchain_core.messages import AIMessage

    from app.agents.salon.turn import run as run_module
    from tests.salon.subagents import a_user, default_hours
    from tests.salon.turn.test_run import orchestrator

    await default_hours(test_db)
    user = await a_user(test_db)
    model = orchestrator(monkeypatch, [AIMessage("Dạ vâng ạ.")] * 3)
    service = SocketIOService(test_db)
    send = service.sio.handlers["/"]["send_message"]
    service.sid_to_session["first"] = service.sid_to_session["remount"] = session_for(user)
    service.sio = Recorder()
    clock = datetime(2026, 11, 28, 16, 55, tzinfo=timezone.utc)  # 23:55 VN
    monkeypatch.setattr(run_module, "now_ms", lambda: clock)

    async def skip_memory(*args, **kwargs):
        pass

    monkeypatch.setattr(run_module, "consolidate_memory", skip_memory)
    await send("first", {"message": "Chào", "message_id": "before-midnight"})
    before = service.sio.sent[-1][1]

    clock = datetime(2026, 11, 28, 17, 5, tzinfo=timezone.utc)  # 00:05 VN
    carried_request = {"message": "Cho chị hỏi", "message_id": "carry"}
    await send("remount", carried_request)
    carried = service.sio.sent[-1][1]
    assert carried["thread_id"] == before["thread_id"]
    assert carried["thread_day"] == before["thread_day"] == "2026-11-28"
    stored = await test_db.salon_turns.find_one({"client_message_id": "carry"})
    assert stored["complete"] == carried

    clock = datetime(2026, 11, 28, 17, 45, tzinfo=timezone.utc)  # 00:45 VN
    await send("remount", {"message": "Tiệm mở cửa không?", "message_id": "after-gap"})
    after = service.sio.sent[-1][1]
    assert after["thread_id"] != carried["thread_id"]
    assert after["thread_day"] == "2026-11-29"

    await send("remount", carried_request)
    assert service.sio.sent[-1] == ("complete", carried, "remount")

    await test_db.salon_turns.update_one(
        {"client_message_id": "before-midnight"}, {"$unset": {"complete.thread_day": ""}},
    )
    await send("first", {"message": "Chào", "message_id": "before-midnight"})
    legacy = {key: value for key, value in before.items() if key != "thread_day"}
    assert service.sio.sent[-1] == ("complete", legacy, "first")
    assert len(model.calls) == 3


@pytest.mark.parametrize("still_connected", [True, False])
async def test_registered_chat_reports_reordered_supersession_to_live_sockets(test_db, monkeypatch, still_connected):
    from langchain_core.messages import AIMessage

    from app.services.rate_limit import RateLimitService
    from tests.fakes import Hang
    from tests.salon.subagents import a_user, default_hours
    from tests.salon.turn.test_run import orchestrator, wait_until

    await default_hours(test_db)
    user = await a_user(test_db)
    model = orchestrator(monkeypatch, [AIMessage("Dạ vâng ạ."), Hang(), AIMessage("Dạ vâng ạ.")])
    service = SocketIOService(test_db)
    handlers = service.sio.handlers["/"]
    send = handlers["send_message"]
    newer_sid = "s1" if still_connected else "s2"
    service.sid_to_session["s1"] = service.sid_to_session[newer_sid] = session_for(user)
    service.sio = Recorder()
    await send("s1", {"message_id": "opening", "message": "Chào"})
    thread_id = service.sio.sent[-1][1]["thread_id"]

    blocked, release = asyncio.Event(), asyncio.Event()
    admit = RateLimitService.check_and_hit

    async def delayed_admission(quota, *args, **kwargs):
        await admit(quota, *args, **kwargs)
        if await test_db.salon_turns.find_one({"turn_id": kwargs["turn_id"], "client_message_id": "older"}):
            blocked.set()
            await release.wait()

    monkeypatch.setattr(RateLimitService, "check_and_hit", delayed_admission)
    older = asyncio.create_task(send("s1", {"message_id": "older", "message": "Tin một", "thread_id": thread_id}))
    newer = None
    try:
        await asyncio.wait_for(blocked.wait(), 5)
        newer = asyncio.create_task(
            send(newer_sid, {"message_id": "newer", "message": "Tin hai", "thread_id": thread_id}))
        await wait_until(lambda: len(model.calls) == 2)
        if not still_connected:
            await handlers["disconnect"](newer_sid)
        release.set()
        results = await asyncio.wait_for(asyncio.gather(older, newer, return_exceptions=True), 5)
    finally:
        release.set()
        tasks = [task for task in (older, newer) if task is not None]
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    terminal = [(event, data["client_message_id"], data.get("code"), room)
                for event, data, room in service.sio.sent if event in {"complete", "error"}]
    assert terminal[0] == ("complete", "opening", None, "s1")
    expected = [("complete", "older", None, "s1")]
    assert results[0] is None
    if still_connected:
        assert results[1] is None
        expected.append(("error", "newer", "superseded", newer_sid))
    else:
        assert isinstance(results[1], asyncio.CancelledError)
    assert sorted(terminal[1:]) == expected


async def test_cancelling_a_registered_chat_handler_does_not_emit_a_superseded_error(test_db, monkeypatch):
    from tests.fakes import Hang
    from tests.salon.subagents import a_user, default_hours
    from tests.salon.turn.test_run import orchestrator, wait_until

    await default_hours(test_db)
    user = await a_user(test_db)
    model = orchestrator(monkeypatch, [Hang()])
    service = SocketIOService(test_db)
    handler = service.sio.handlers["/"]["send_message"]
    service.sid_to_session["s1"] = session_for(user)
    service.sio = Recorder()
    task = asyncio.create_task(handler("s1", {"message_id": "request", "message": "Chào"}))
    try:
        await wait_until(lambda: len(model.calls) == 1)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert service.sio.sent == [("turn_started", {"client_message_id": "request"}, "s1")]


async def test_duplicate_sockets_join_and_replay_one_turn(service, test_db, monkeypatch):
    from langchain_core.messages import AIMessage

    from tests.fakes import Hang
    from tests.salon.turn.test_run import orchestrator, wait_until

    user = await AuthService(test_db).create_user("0912345678", "matkhau123", "Cô Lan")
    model = orchestrator(monkeypatch, [Hang(0.2, AIMessage("Dạ vâng ạ."))])
    first = asyncio.create_task(service.handle_message("one", user, "Chào", "m"))
    await wait_until(lambda: bool(model.calls))
    await asyncio.gather(first, service.handle_message("two", user, "Chào", "m"))
    await service.handle_message("three", user, "Chào", "m")
    await service.handle_message("four", user, "Khác", "m")
    results = [(data, room) for event, data, room in service.sio.sent if event == "complete"]
    assert sorted(room for _, room in results) == ["one", "three", "two"]
    assert all(data == results[0][0] for data, _ in results)
    assert service.sio.sent[-1][1]["code"] == "conflict"
    assert len(model.calls) == 1
    assert await test_db.rate_limits.count_documents({"key": f"chat:user:{user.id}"}) == 1


class TestCompleteProposalContract:
    """`complete.proposal` qua ĐÚNG đường Socket.IO thật với `run_turn` THẬT của
    gói `salon` (không giả lượt): khác `None` khi và chỉ khi lượt kết thúc với
    một đề xuất còn `pending` và chưa hết hạn (spec §6). Chỉ MODEL là giả
    (`tests/fakes.py`, không Azure); Orchestrator, agent con, tool, Mongo thật."""

    @pytest.mark.parametrize("decision", ["yes", "no"])
    async def test_complete_proposal_follows_the_pending_proposal_rule(
        self, service, test_db, monkeypatch, decision
    ):
        from datetime import datetime

        from langchain_core.messages import AIMessage

        from app.agents.salon.memory import long_term
        from app.agents.salon.orchestrator import agent as agent_module
        from app.agents.salon.orchestrator import middleware as middleware_pkg
        from app.core.clock import now_utc, to_local
        from app.services.proposal import ProposalService
        from tests.fakes import scripted, tool_call
        from tests.salon.subagents import (
            a_user,
            default_hours,
            moment,
            result,
            tomorrow_at,
            use_model,
        )

        iso15, s15 = moment(tomorrow_at(15))["iso"], moment(tomorrow_at(15))["spoken"]
        s15_short = "3 giờ chiều mai"
        offer_text = f"Dạ em đã tạo đề xuất đặt lịch {s15_short} để chị Lan xác nhận ạ."

        orchestrator = scripted([
            tool_call("appointment_task", {"request": "HOLD exact requested slot tomorrow at 3pm.", "purpose": "book"}),
            tool_call("propose_book", {"start_at": iso15, "service_ids": []}),
            AIMessage(offer_text),
        ], tags=("orchestrate",))
        subagent = scripted([
            tool_call("parse_time", {
                "date_kind": "relative_day",
                "relative_day": "tomorrow",
                "hour": 3,
                "part_of_day": "chieu",
                "purpose": "booking_slot",
            }),
            tool_call("hold_slot", {"iso": iso15}), result(status="ok"),
        ], tags=("subagent",))
        monkeypatch.setattr(agent_module, "build_chat_model", lambda **kw: orchestrator)
        use_model(monkeypatch, subagent)
        summary = scripted([AIMessage("The customer chatted.")] * 10, tags=("summary",))
        monkeypatch.setattr(middleware_pkg, "build_chat_model", lambda **kw: summary)
        monkeypatch.setattr(long_term, "build_chat_model",
                            lambda **kw: scripted([], tags=("memory",)))

        await default_hours(test_db)
        user = await a_user(test_db)

        def last_complete():
            assert service.sio.events().count("error") == 0, service.sio.sent
            return [d for e, d, _ in service.sio.sent if e == "complete"][-1]

        # Lượt 1: tạo đề xuất → nút hiện.
        await service.handle_message(sid="s1", user=user, message="đặt cho chị 3 giờ chiều mai")
        turn = await test_db.salon_turns.find_one({"user_id": str(user.id)})
        thread_id = turn["thread_id"]
        pending = await ProposalService(test_db).latest(user, thread_id=thread_id)
        assert pending is not None and pending.status == "pending"
        assert to_local(pending.start_at) == tomorrow_at(15)
        first = last_complete()
        assert first["answer"] == offer_text
        proposal = first["proposal"]
        assert set(proposal) == {"id", "kind", "expires_at", "when_spoken"}
        assert proposal["id"] == str(pending.id)
        assert proposal["kind"] == "book"
        assert proposal["when_spoken"] == s15
        assert datetime.fromisoformat(proposal["expires_at"]) > now_utc()

        # Lượt 2: gõ tin khác khi thẻ đang mở → Composer Lock từ chối bằng code, giữ nguyên thẻ & interrupt.
        await service.handle_message(sid="s1", user=user, message="tiệm mở cửa mấy giờ vậy em")
        locked = last_complete()
        assert "bấm một nút trên thẻ" in locked["answer"]
        assert locked["proposal"] == proposal
        assert locked["interrupt"] == first["interrupt"]
        assert await test_db.rate_limits.count_documents({"key": f"chat:user:{user.id}"}) == 1

        # Lượt 3: bấm nút → đề xuất đã duyệt/từ chối, nút biến mất.
        await service.handle_button(sid="s1", user=user,
                                    data={"proposal_id": proposal["id"], "decision": decision})
        assert service.sio.events()[-1] == "complete"
        assert last_complete()["proposal"] is None
        decided = await ProposalService(test_db).get(user, proposal["id"], thread_id=thread_id)
        assert decided.status == ("approved" if decision == "yes" else "rejected")
        assert orchestrator.replies == [] and subagent.replies == []
        events = service.sio.events()
        assert events.count("turn_started") == 3 and events.count("complete") == 3
        assert "status" in events and "token" in events
        assert "".join(d["text"] for e, d, _ in service.sio.sent if e == "token") == offer_text
        shown = [d for e, d, _ in service.sio.sent if e in ("tool_started", "tool_finished")]
        assert "hold_slot" in {d["name"] for d in shown}
        assert "propose_book" in {d["name"] for d in shown}
        for data in shown:
            assert data["label"] == TOOL_LABELS[data["name"]]
            assert "_" not in data["label"]


@pytest.mark.parametrize("id_field", ["message_id", "client_message_id"])
async def test_registered_native_payload_uses_client_scope_and_replays(test_db, monkeypatch, id_field):
    from langchain_core.messages import AIMessage

    from tests.salon.subagents import a_user, default_hours
    from tests.salon.turn.test_run import a_proposal, orchestrator

    await default_hours(test_db)
    user = await a_user(test_db)
    proposal = await a_proposal(test_db, user)
    model = orchestrator(monkeypatch, [AIMessage("Dạ vâng ạ.")])
    service = SocketIOService(test_db)
    handlers = service.sio.handlers["/"]
    service.sid_to_session["first"] = service.sid_to_session["return"] = session_for(user)
    service.sio = Recorder()
    await handlers["send_message"]("first", {id_field: "opening", "message": "Chào"})
    first = service.sio.sent[-1][1]
    payload = {id_field: "click", "thread_id": first["thread_id"], "interrupt_id": first["interrupt"]["id"],
               "action": "change_time"}
    await handlers["confirm_proposal"]("first", payload)
    done = service.sio.sent[-1][1]
    assert "khung giờ nào" in done["answer"] and done["client_message_id"] == "click"
    assert done["interrupt"] is done["proposal"] is None
    await handlers["confirm_proposal"]("return", payload)
    assert service.sio.sent[-1] == ("complete", done, "return")
    assert (await test_db.proposals.find_one({"_id": proposal.id}))["status"] == "superseded"
    assert len(model.calls) == 1 and await test_db.rate_limits.count_documents({"key": f"chat:user:{user.id}"}) == 1


async def test_streaming_events_are_scoped_with_client_message_id(test_db, monkeypatch):
    import httpx
    from langchain_core.messages import AIMessage, AIMessageChunk
    from langchain_core.outputs import ChatGenerationChunk

    from app.agents.salon.memory import long_term
    from app.agents.salon.orchestrator import agent as agent_module
    from app.agents.salon.orchestrator import middleware as middleware_pkg
    from tests.fakes import scripted, tool_call
    from tests.salon.subagents import a_user, default_hours, result
    from tests.salon.turn.test_run import AzureLike, emit_scripted_chunk, subagents

    await default_hours(test_db)
    user = await a_user(test_db)

    class _RetryAfterPartialModel(AzureLike):
        attempts: int = 0

        async def _astream(self, messages, stop=None, run_manager=None, **kw):
            m = await self._anext(messages)
            if m.tool_calls or m.invalid_tool_calls:
                yield await emit_scripted_chunk(m, run_manager)
                return
            self.attempts += 1
            if self.attempts == 1:
                chunk = ChatGenerationChunk(message=AIMessageChunk(content="Nháp "))
                if run_manager:
                    await run_manager.on_llm_new_token("Nháp ", chunk=chunk)
                yield chunk
                raise httpx.ReadTimeout("transient network glitch")
            yield await emit_scripted_chunk(m, run_manager)

    model = _RetryAfterPartialModel(
        replies=[
            tool_call("shop_info_task", {"request": "Opening hours"}),
            AIMessage("unused on failing attempt"),
            AIMessage("Dạ tiệm mở cửa tới 7 giờ tối ạ."),
        ],
        calls=[],
        bind_kwargs=[],
        tags=["orchestrate"],
    )
    monkeypatch.setattr(agent_module, "build_chat_model", lambda **kwargs: model)
    monkeypatch.setattr(middleware_pkg, "build_chat_model", lambda **kw: scripted([AIMessage("The customer chatted.")] * 10, tags=("summary",)))
    monkeypatch.setattr(long_term, "build_chat_model", lambda **kw: scripted([], tags=("memory",)))
    subagents(monkeypatch, [tool_call("get_shop_hours", {}), result(status="ok")])

    service = SocketIOService(test_db)
    send = service.sio.handlers["/"]["send_message"]
    service.sid_to_session["s1"] = session_for(user)
    service.sio = Recorder()

    await send("s1", {"client_message_id": "stream-1", "message": "Mấy giờ đóng cửa em?"})

    sent_events = [event for event, _, _ in service.sio.sent]
    assert "status" in sent_events
    assert "token" in sent_events
    assert "stream_reset" in sent_events
    assert sent_events.index("token") < sent_events.index("stream_reset") < sent_events.index("complete")
    for event, data, room in service.sio.sent:
        assert room == "s1"
        assert data["client_message_id"] == "stream-1", (event, data)
    reset_idx = sent_events.index("stream_reset")
    after_reset_tokens = "".join(
        data["text"] for event, data, _ in service.sio.sent[reset_idx + 1:] if event == "token"
    )
    assert after_reset_tokens == "Dạ tiệm mở cửa tới 7 giờ tối ạ."
