"""TDD cho `run_turn` (Task 15, spec §3.2, §3.4, §5, §5.1, §8; docs/architech-agent.md
luật 3, 7, 8).

Mỗi test chạy `run_turn` thật trên Mongo thật: Orchestrator (`build_orchestrator`)
với chồng middleware thật, agent con thật, tool thật — chỉ MODEL là giả
(`tests/fakes.py`, không Azure): model Orchestrator thay ở
`orchestrator/agent.py`, model agent con ở `subagents/dispatch.py`, model nén ở
`orchestrator/middleware`, model gom bộ nhớ ở `memory/long_term.py`.
Checkpointer / store là `InMemorySaver` / `InMemoryStore` của fixture autouse.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, time, timedelta
from uuid import uuid4

import httpx
import openai
import pytest
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.outputs import ChatGenerationChunk

from app.agents import checkpoint
from app.agents.salon import TURN_ERROR_MESSAGE, AgentEvent, ButtonReply, run_turn
from app.agents.salon.memory import long_term
from app.agents.salon.memory.long_term import MEMORY_NAMESPACE
from app.agents.salon.orchestrator import agent as agent_module
from app.agents.salon.orchestrator import graph as graph_module
from app.agents.salon.orchestrator import middleware as middleware_pkg
from app.agents.salon.orchestrator.prompt import ORCHESTRATOR_PROMPT
from app.agents.salon.shared import context as context_module
from app.agents.salon.shared.ledger import TurnLedger
from app.agents.salon.shared.schemas import Moment, PendingOutcome
from app.agents.salon.shared.templates import (
    BUTTON_STALE_REPLY,
    FIELD_QUESTION,
    GENERIC_FALLBACK,
)
from app.agents.salon.turn import run as run_module
from app.agents.salon.turn import stream as stream_module
from app.agents.salon.turn.events import TOOL_LABELS
from app.core.clock import TZ, now_utc, to_local
from app.core.config import settings
from app.core.vi_format import format_vi_hhmm
from app.repositories.user import UserRepository
from app.services.appointment import AppointmentService
from app.services.proposal import ProposalService
from app.services.service_catalog import ServiceCatalogService
from tests.fakes import Hang, ScriptedChatModel, scripted, tool_call, tool_calls
from tests.proposal_fixtures import prepare_proposal
from tests.salon.subagents import (
    a_user,
    default_hours,
    moment,
    result,
    seed_mock_catalogue,
    tomorrow_at,
    use_model,
)
from tests.socket_helpers import session_for

S15 = moment(tomorrow_at(15))["spoken"]
S16 = moment(tomorrow_at(16))["spoken"]
ISO15 = moment(tomorrow_at(15))["iso"]
ISO16 = moment(tomorrow_at(16))["iso"]
DAY = tomorrow_at(15).date().isoformat()

# Câu mẫu code (câu kế hoạch, câu báo nút bấm) nêu giờ bằng nhãn ngắn
# (`results.short_label`: "3 giờ chiều mai").
L15 = f"{format_vi_hhmm('15:00')} mai"
L16 = f"{format_vi_hhmm('16:00')} mai"


# ---------------------------------------------------------------------------
# Model giả
# ---------------------------------------------------------------------------


def _check_history(messages: list[BaseMessage]) -> None:
    """Giả Azure: mỗi tool call cần đúng một ToolMessage ngay sau, không
    ToolMessage lẻ — sai là 400 (CONTEXT.md bẫy 13)."""
    i = 0
    while i < len(messages):
        message = messages[i]
        if isinstance(message, ToolMessage):
            raise ValueError("400 INVALID_TOOL_RESULTS: orphan ToolMessage")
        calls = [*message.tool_calls, *message.invalid_tool_calls] if isinstance(
            message, AIMessage) else []
        if calls:
            expected = sorted(call["id"] for call in calls)
            answered = []
            j = i + 1
            while j < len(messages) and isinstance(messages[j], ToolMessage):
                answered.append(messages[j].tool_call_id)
                j += 1
            if sorted(answered) != expected:
                raise ValueError("400 INVALID_TOOL_RESULTS: tool call without result")
            i = j
            continue
        i += 1


class AzureLike(ScriptedChatModel):
    """`ScriptedChatModel` kiểm lịch sử như Azure ở mỗi lần gọi."""

    def _pop(self, messages):
        _check_history([m for m in messages if not isinstance(m, SystemMessage)])
        return super()._pop(messages)


def _model_filter():
    return openai.BadRequestError(
        "Filtered",
        response=httpx.Response(400, request=httpx.Request("POST", "https://example.test")),
        body={"code": "content_filter", "message": "sensitive provider details"},
    )


def orchestrator(monkeypatch, replies) -> AzureLike:
    model = AzureLike(replies=list(replies), calls=[], bind_kwargs=[], tags=["orchestrate"])
    monkeypatch.setattr(agent_module, "build_chat_model", lambda **kwargs: model)
    return model


def subagents(monkeypatch, replies) -> ScriptedChatModel:
    model = scripted(replies, tags=("subagent",))
    use_model(monkeypatch, model)
    return model


@pytest.fixture(autouse=True)
def no_azure(monkeypatch):
    """Model nén và model gom bộ nhớ giả — không bao giờ Azure."""
    summary = scripted([AIMessage("The customer chatted.")] * 40, tags=("summary",))
    monkeypatch.setattr(middleware_pkg, "build_chat_model", lambda **kwargs: summary)
    memory = scripted([], tags=("memory",))
    monkeypatch.setattr(long_term, "build_chat_model", lambda **kwargs: memory)
    return memory


# ---------------------------------------------------------------------------
# Chạy lượt, đọc kết quả
# ---------------------------------------------------------------------------


async def turn(db, user, question) -> list[AgentEvent]:
    return [event async for event in run_turn(db, user, question, client_message_id=uuid4().hex)]


def completed(events: list[AgentEvent]) -> dict:
    found = [event.data for event in events if event.type == "complete"]
    assert len(found) == 1, [event.type for event in events]
    return found[0]


async def wait_until(condition, timeout: float = 5.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not condition():
        assert loop.time() < deadline, "timed out waiting"
        await asyncio.sleep(0.01)


async def latest_thread_id(db, user) -> str:
    doc = await db["conversation_threads"].find_one(
        {"user_id": str(user.id)}, sort=[("started_at", -1)])
    return str(doc["_id"])


async def thread_messages(db, user, saver=None) -> list[BaseMessage]:
    saver = saver or checkpoint.get_checkpointer()
    found = await saver.aget_tuple({"configurable": {"thread_id": await latest_thread_id(db, user)}})
    return list(found.checkpoint["channel_values"]["messages"])


def assert_valid_thread(messages: list[BaseMessage]) -> None:
    _check_history(messages)


async def ledger_rows(db, user) -> list[dict]:
    return [doc async for doc in db["salon_turns"].find({"user_id": str(user.id)}).sort("asked_at", 1)]


async def block_15(db) -> None:
    """15:00 mai đã có khách khác đặt."""
    other = await a_user(db, phone="0987654321", name="Chú Ba")
    await AppointmentService(db).create(other, tomorrow_at(15), None)


async def a_proposal(db, user, hour: int = 15):
    from app.services.conversation_thread import ConversationThreadService
    thread, _ = await ConversationThreadService(db).current(str(user.id), now_utc())
    proposal = await prepare_proposal(db, user, "book", tomorrow_at(hour), thread_id=str(thread.id))
    # `approve` chỉ nhận đề xuất tạo TRƯỚC lượt bấm nút (so mốc mili-giây).
    await asyncio.sleep(0.01)
    return proposal


async def booked_starts(db, user) -> list[datetime]:
    return [to_local(appt.start_at) for appt in await AppointmentService(db).upcoming_for(user)]


# Kịch bản dựng sẵn ---------------------------------------------------------

BOOK_15 = {"request": "HOLD exact requested slot tomorrow at 3pm.", "purpose": "book"}
SHOP = {"request": "Opening hours."}

# Câu trả lời cuối của Orchestrator là plain-text Vietnamese reply.
ASK_OTHER_TIME_TEXT = (
    f"Dạ {L15} đã có khách rồi ạ. Còn trống 1 giờ 45, 2 giờ hoặc 4 giờ chiều mai, chị Lan chọn giờ nào ạ?"
)
ASK_OTHER_TIME = AIMessage(ASK_OTHER_TIME_TEXT)
TAKEN_15_ANSWER = ASK_OTHER_TIME_TEXT
OFFER_16_TEXT = f"Dạ vâng, em tạo đề xuất đặt chỗ {S16} để chị Lan bấm nút xác nhận ạ."
HOURS_TEXT = "Dạ tiệm mở cửa từ 8 giờ sáng tới 7 giờ tối ạ."
HOURS = AIMessage(HOURS_TEXT)


def need_info_15() -> list[AIMessage]:
    """Agent con: 15:00 kín → need_info, đưa giờ trống gần nhất."""
    return [
        tool_call("parse_time", {
            "date_kind": "relative_day",
            "relative_day": "tomorrow",
            "hour": 3,
            "part_of_day": "chieu",
            "purpose": "booking_slot",
        }),
        tool_call("find_free_slots", {"day": DAY, "around": ISO15}),
        result(status="need_info", question_fields=["time"],
               question_text="3pm is taken; ask which free time the customer wants."),
    ]


def shop_hours() -> list[AIMessage]:
    return [tool_call("get_shop_hours", {}), result(status="ok")]


# ---------------------------------------------------------------------------
# Lượt gõ chữ
# ---------------------------------------------------------------------------


async def test_typed_turn_emits_started_tools_status_tokens_and_complete(test_db, monkeypatch):
    await default_hours(test_db)
    user = await a_user(test_db)
    model = orchestrator(monkeypatch, [tool_call("shop_info_task", SHOP), HOURS])
    subagents(monkeypatch, shop_hours())

    events = await turn(test_db, user, "tiệm mở cửa mấy giờ vậy em")

    # System prompt cố định trước, khối bối cảnh của lượt là SystemMessage THỨ HAI.
    first_call = model.calls[0]
    assert isinstance(first_call[0], SystemMessage) and first_call[0].content == ORCHESTRATOR_PROMPT
    assert isinstance(first_call[1], SystemMessage) and first_call[1].content.startswith(
        "<context>\nToday: ")

    types = [event.type for event in events]
    assert types[0] == "turn_started"
    assert types[-1] == "complete"
    assert "error" not in types
    assert set(types) <= {"turn_started", "status", "tool_started", "tool_finished", "token", "complete"}
    assert {"status", "token"} <= set(types)
    assert [event.data for event in events if event.type == "status"] == [
        {"label": "Đang đối chiếu dữ liệu…"},
    ]
    assert "".join(event.data["text"] for event in events if event.type == "token") == HOURS_TEXT
    started = [event.data["name"] for event in events if event.type == "tool_started"]
    assert "shop_info_task" in started and "get_shop_hours" in started
    assert "SubagentResult" not in started
    done = completed(events)
    assert done["answer"] == HOURS_TEXT and done["proposal"] is done["interrupt"] is None
    [row] = await ledger_rows(test_db, user)
    assert (row["kind"], row["ended_by"], row["answer_source"]) == ("typed", "answer", "llm")
    log = await test_db["conversation_days"].find_one({"user_id": str(user.id)})
    assert [(m["role"], m["content"], m["source"]) for m in log["messages"]] == [
        ("user", "tiệm mở cửa mấy giờ vậy em", "llm"), ("assistant", HOURS_TEXT, "llm")]


async def test_customer_text_is_one_line_and_capped_at_1000_chars(test_db, monkeypatch):
    """Chữ khách gõ thành ĐÚNG MỘT dòng (xuống dòng là lối chèn luật vào prompt)
    và tối đa `CUSTOMER_TEXT_MAX_CHARS` ký tự — cả câu model đọc lẫn nhật ký."""
    await default_hours(test_db)
    user = await a_user(test_db)
    model = orchestrator(monkeypatch, [HOURS])
    raw = "tiệm mở\nmấy giờ\r\n\tvậy em  " + "à" * 2000
    expected = " ".join(raw.split())[:run_module.CUSTOMER_TEXT_MAX_CHARS]
    assert run_module.CUSTOMER_TEXT_MAX_CHARS == 1000 and len(expected) == 1000

    completed(await turn(test_db, user, raw))

    humans = [m.content for m in model.calls[0] if isinstance(m, HumanMessage)]
    assert humans and humans[-1] == f"{context_module.UNTRUSTED_LABEL}\n{expected}"
    log = await test_db["conversation_days"].find_one({"user_id": str(user.id)})
    assert log["messages"][0]["content"] == expected


async def test_remember_address_updates_the_address_line(test_db, monkeypatch):
    """Task 3 (spec "Xưng hô"): Orchestrator gọi `remember_address` khi khách tự
    nói cách xưng — tool ghi DB và `mark_stale`, nên lần gọi model kế trong
    CÙNG lượt đã thấy dòng `Address` mới."""
    await default_hours(test_db)
    user = await a_user(test_db)
    model = orchestrator(monkeypatch, [
        tool_call("remember_address", {"form": "cô"}),
        AIMessage("Dạ tiệm mở cả tuần ạ."),
    ])

    completed(await turn(test_db, user, "cô muốn hỏi tiệm mở cửa mấy giờ"))

    assert len(model.calls) >= 2
    second_call = model.calls[1]
    # Hai SystemMessage mỗi lần gọi (`system_prompt` cố định + khối bối cảnh
    # của lượt, `agent.py`) — khối bối cảnh mới mang dòng `Address`.
    context_block = next(m for m in second_call
                         if isinstance(m, SystemMessage) and "Address:" in m.content)
    assert "Address: cô" in context_block.content
    assert (await UserRepository(test_db).get_by_id(str(user.id))).self_address == "cô"


async def test_typed_turn_no_longer_guesses_address(test_db, monkeypatch):
    """Code không còn đoán cách xưng từ câu khách gõ (Task 3): chỉ tool
    `remember_address` mới ghi `self_address`."""
    await default_hours(test_db)
    user = await a_user(test_db)
    orchestrator(monkeypatch, [HOURS])

    completed(await turn(test_db, user, "chị muốn làm móng"))

    assert (await UserRepository(test_db).get_by_id(str(user.id))).self_address is None


async def test_button_turn_does_not_call_the_model(test_db, monkeypatch):
    await default_hours(test_db)
    user = await a_user(test_db)
    orchestrator(monkeypatch, [RuntimeError("the model must not be called")])
    proposal = await a_proposal(test_db, user)

    completed(await turn(test_db, user, ButtonReply(str(proposal.id), "no")))

    assert (await UserRepository(test_db).get_by_id(str(user.id))).self_address is None


async def test_inner_tool_events_carry_vietnamese_labels(test_db, monkeypatch):
    await default_hours(test_db)
    await block_15(test_db)
    user = await a_user(test_db)
    orchestrator(monkeypatch, [tool_call("appointment_task", BOOK_15), ASK_OTHER_TIME])
    subagents(monkeypatch, need_info_15())

    events = await turn(test_db, user, "đặt cho chị 3 giờ chiều mai")

    started = [event.data for event in events if event.type == "tool_started"]
    finished = [event.data for event in events if event.type == "tool_finished"]
    [slots] = [data for data in started if data["name"] == "find_free_slots"]
    assert slots["label"] == TOOL_LABELS["find_free_slots"]
    assert "find_free_slots" in [data["name"] for data in finished]
    for data in started + finished:
        assert data["label"] and "_" not in data["label"]
        assert data["name"] not in data["label"]
    assert "decide_pending" not in TOOL_LABELS
    assert completed(events)["answer"] == TAKEN_15_ANSWER


# ---------------------------------------------------------------------------
# Nút bấm
# ---------------------------------------------------------------------------


async def test_button_stale_does_not_call_the_model(test_db, monkeypatch):
    await default_hours(test_db)
    user = await a_user(test_db)
    model = orchestrator(monkeypatch, [RuntimeError("the model must not be called")])

    events = await turn(test_db, user, ButtonReply(proposal_id="0" * 24, decision="yes"))

    stale = completed(events)
    assert stale["answer"] == BUTTON_STALE_REPLY.format(address="chị Lan")
    assert stale["proposal"] is stale["interrupt"] is None
    assert model.calls == []
    [row] = await ledger_rows(test_db, user)
    assert (row["kind"], row["ended_by"], row["answer_source"]) == (
        "button", "stale_button", "code")


async def test_button_stale_for_an_expired_proposal(test_db, monkeypatch):
    await default_hours(test_db)
    user = await a_user(test_db)
    model = orchestrator(monkeypatch, [RuntimeError("the model must not be called")])
    proposal = await a_proposal(test_db, user)
    await test_db["proposals"].update_one(
        {"_id": proposal.id}, {"$set": {"expires_at": now_utc() - timedelta(minutes=1)}})

    events = await turn(test_db, user, ButtonReply(proposal_id=str(proposal.id), decision="yes"))

    assert completed(events)["answer"] == BUTTON_STALE_REPLY.format(address="chị Lan")
    assert model.calls == []
    assert await booked_starts(test_db, user) == []


async def test_button_approve_replies_in_code_without_calling_the_model(test_db, monkeypatch):
    await default_hours(test_db)
    user = await a_user(test_db)
    model = orchestrator(monkeypatch, [RuntimeError("the model must not be called")])
    proposal = await a_proposal(test_db, user)

    events = await turn(test_db, user, ButtonReply(proposal_id=str(proposal.id), decision="yes"))

    done = completed(events)
    assert done["answer"] == f"Dạ em đã đặt xong {L15} cho chị Lan ạ."
    assert done["proposal"] is None
    assert model.calls == []
    assert await booked_starts(test_db, user) == [tomorrow_at(15)]
    messages = await thread_messages(test_db, user)
    assert isinstance(messages[-2], HumanMessage) and messages[-2].additional_kwargs["salon_button"]
    assert isinstance(messages[-1], AIMessage)
    assert messages[-1].additional_kwargs["salon_source"] == "code"
    assert messages[-1].content == done["answer"]
    [row] = await ledger_rows(test_db, user)
    assert (row["kind"], row["ended_by"], row["answer_source"]) == ("button", "button", "code")
    assert row["decision"]["outcome"] == "approved" and row["complete"] == done
    log = await test_db["conversation_days"].find_one({"user_id": str(user.id)})
    assert [(m["role"], m["content"], m["source"]) for m in log["messages"]] == [
        ("user", "Đồng ý", "llm"), ("assistant", done["answer"], "code")]

    # Lượt gõ chữ sau vẫn chạy trên thread đó.
    model.replies[:] = [AIMessage("Dạ không có gì ạ, hẹn gặp chị Lan.")]
    after = await turn(test_db, user, "cảm ơn em")
    assert completed(after)["answer"] == "Dạ không có gì ạ, hẹn gặp chị Lan."
    assert_valid_thread(await thread_messages(test_db, user))


async def test_button_reject_replies_in_code(test_db, monkeypatch):
    await default_hours(test_db)
    user = await a_user(test_db)
    model = orchestrator(monkeypatch, [RuntimeError("the model must not be called")])
    proposal = await a_proposal(test_db, user)

    events = await turn(test_db, user, ButtonReply(proposal_id=str(proposal.id), decision="no"))

    done = completed(events)
    assert done["answer"] == f"Dạ vâng, em bỏ lịch {L15} rồi ạ. Chị Lan muốn giờ khác thì nhắn em nhé."
    assert done["proposal"] is done["interrupt"] is None
    assert model.calls == []
    assert (await ProposalService(test_db).get(user, str(proposal.id), thread_id=await latest_thread_id(test_db, user))).status == "rejected"
    assert await booked_starts(test_db, user) == []


async def open_two_bookings(db, user, monkeypatch):
    def queue(messages):
        message = next(m for m in reversed(messages) if isinstance(m, ToolMessage) and m.name == "appointment_task")
        holds = [
            entry["result"]["held"]
            for entry in message.artifact["results"]
            if entry["source_tool"] == "hold_slot"
        ]
        assert len(holds) == 2
        return tool_calls(
            ("propose_book", {"start_at": holds[0]["iso"], "service_ids": []}),
            ("propose_book", {"start_at": holds[1]["iso"], "service_ids": []}),
        )

    model = orchestrator(monkeypatch, [
        tool_call("appointment_task", {"request": "Hold 3pm and 4pm tomorrow", "purpose": "book"}),
        queue,
        AIMessage(f"Dạ em đã tạo đề xuất đặt lịch {L15} để chị Lan xác nhận, sau đó sẽ gửi tiếp {L16} ạ."),
    ])
    subagents(monkeypatch, [
        tool_calls(
            ("parse_time", {
                "date_kind": "relative_day", "relative_day": "tomorrow",
                "hour": 3, "part_of_day": "chieu", "purpose": "booking_slot",
            }),
            ("parse_time", {
                "date_kind": "relative_day", "relative_day": "tomorrow",
                "hour": 4, "part_of_day": "chieu", "purpose": "booking_slot",
            }),
        ),
        tool_calls(("hold_slot", {"iso": ISO15}), ("hold_slot", {"iso": ISO16})),
        result(status="ok"),
    ])
    first = completed(await keyed(db, user, "Đặt ngày mai 3 giờ chiều và 4 giờ chiều", "initial"))
    return model, first


@pytest.mark.parametrize("decision", ["yes", "no"])
async def test_second_request_after_first_decision_is_replayable(test_db, monkeypatch, decision):
    await default_hours(test_db)
    user = await a_user(test_db)
    model, first = await open_two_bookings(test_db, user, monkeypatch)
    first_id = first["interrupt"]["value"]["proposal_id"]
    action = ButtonReply(first_id, decision)
    done = completed(await keyed(test_db, user, action, "legacy"))
    assert done["proposal"]["when_spoken"] == S16
    assert done["interrupt"]["value"]["proposal_id"] == done["proposal"]["id"] != first_id
    assert done["interrupt"]["id"] != first["interrupt"]["id"]
    assert await keyed(test_db, user, action, "legacy") == [AgentEvent("complete", done)]
    assert len(model.calls) == 3
    assert await test_db.appointments.count_documents({}) == int(decision == "yes")
    assert await test_db.salon_turns.count_documents({"decision.outcome": {"$exists": True}}) == 1


async def test_guard_error_falls_back_to_the_code_template(test_db, monkeypatch):
    """`finalize_reply` raising after a valid reply falls back to `code_fallback_reply` via `recover_fallback`."""
    await default_hours(test_db)
    await block_15(test_db)
    user = await a_user(test_db)
    orchestrator(monkeypatch, [tool_call("appointment_task", BOOK_15), ASK_OTHER_TIME])
    subagents(monkeypatch, need_info_15())

    def _boom_finalize(*args, **kwargs):
        async def _fail(state, runtime):
            raise RuntimeError("finalize_reply blew up after a valid reply")

        return _fail

    monkeypatch.setattr(graph_module, "build_finalize_reply_node", _boom_finalize)

    events = await turn(test_db, user, "đặt cho chị 3 giờ chiều mai")

    answer = completed(events)["answer"]
    assert answer == FIELD_QUESTION["time"].format(address="chị Lan")
    messages = await thread_messages(test_db, user)
    assert_valid_thread(messages)
    assert messages[-1].content == answer
    assert messages[-1].additional_kwargs["salon_source"] == "code"


# Lỗi, trần, thời gian
# ---------------------------------------------------------------------------


async def test_limit_error_gives_a_code_reply_not_english(test_db, monkeypatch):
    await default_hours(test_db)
    await block_15(test_db)
    user = await a_user(test_db)
    monkeypatch.setattr(settings, "salon_model_calls_per_turn", 2)
    orchestrator(monkeypatch, [
        tool_call("appointment_task", BOOK_15),
        tool_call("shop_info_task", SHOP),
        AIMessage("never reached"),
    ])
    subagents(monkeypatch, need_info_15() + shop_hours())

    events = await turn(test_db, user, "đặt cho chị 3 giờ chiều mai")

    answer = completed(events)["answer"]
    assert answer == FIELD_QUESTION["time"].format(address="chị Lan")
    messages = await thread_messages(test_db, user)
    assert_valid_thread(messages)
    assert messages[-1].content == answer
    assert messages[-1].additional_kwargs["salon_source"] == "code"
    [row] = await ledger_rows(test_db, user)
    assert (row["ended_by"], row["answer_source"]) == ("limit", "code")
    assert any(fact["kind"] == "time" for fact in row["facts"])


async def test_limit_without_facts_still_gives_a_code_reply(test_db, monkeypatch):
    await default_hours(test_db)
    user = await a_user(test_db)
    monkeypatch.setattr(settings, "salon_model_calls_per_turn", 1)
    # Tool lạ: không tool nào chạy được, không có dữ kiện nào.
    orchestrator(monkeypatch, [tool_call("no_such_tool", {}), AIMessage("never reached")])

    events = await turn(test_db, user, "alo")

    assert completed(events)["answer"] == GENERIC_FALLBACK.format(address="chị Lan")
    assert_valid_thread(await thread_messages(test_db, user))


async def test_model_call_limit_not_graph_recursion_ends_a_long_turn(test_db, monkeypatch):
    # Với trần mặc định (`salon_model_calls_per_turn`), cái dừng lượt phải là
    # ModelCallLimit (câu mẫu, ended_by="limit"), không phải GraphRecursionError.
    await default_hours(test_db)
    user = await a_user(test_db)
    calls = settings.salon_model_calls_per_turn
    orchestrator(monkeypatch, [tool_call("no_such_tool", {})] * calls + [AIMessage("never reached")])

    events = await turn(test_db, user, "alo")

    assert completed(events)["answer"] == GENERIC_FALLBACK.format(address="chị Lan")
    [row] = await ledger_rows(test_db, user)
    assert (row["ended_by"], row["answer_source"]) == ("limit", "code")


async def test_budget_exhausted_before_any_call_gives_the_turn_error_message(test_db, monkeypatch):
    await default_hours(test_db)
    user = await a_user(test_db)
    monkeypatch.setattr(settings, "orch_llm_calls_per_user_per_hour", 0)
    model = orchestrator(monkeypatch, [AIMessage("never reached")])

    events = await turn(test_db, user, "alo")

    assert [event.type for event in events] == ["turn_started", "error"]
    assert events[-1].data == {"message": TURN_ERROR_MESSAGE}
    assert model.calls == []
    [row] = await ledger_rows(test_db, user)
    assert row["ended_by"] == "error"


async def test_orchestrator_timeout_gives_the_turn_error_message(test_db, monkeypatch):
    await default_hours(test_db)
    user = await a_user(test_db)
    monkeypatch.setattr(settings, "orch_orchestrate_timeout_seconds", 0.3)
    orchestrator(monkeypatch, [Hang(), AIMessage("Dạ em đây ạ.")])

    events = await turn(test_db, user, "alo")

    assert events[-1] == AgentEvent("error", {"message": TURN_ERROR_MESSAGE})
    after = await turn(test_db, user, "alo em")
    assert completed(after)["answer"] == "Dạ em đây ạ."


# ---------------------------------------------------------------------------
# Huỷ / lượt chồng nhau
# ---------------------------------------------------------------------------


def _consume(db, user, question, sink: list) -> asyncio.Task:
    async def _run() -> None:
        async for event in run_turn(db, user, question, client_message_id=uuid4().hex):
            sink.append(event)
    return asyncio.ensure_future(_run())


async def test_cancelled_turn_leaves_a_thread_the_next_turn_can_use(test_db, monkeypatch):
    await default_hours(test_db)
    user = await a_user(test_db)
    orchestrator(monkeypatch, [
        tool_call("appointment_task", BOOK_15), AIMessage("Dạ em đây ạ, chị Lan cần gì ạ?")])
    sub = subagents(monkeypatch, [Hang()])

    events: list = []
    task = _consume(test_db, user, "đặt cho chị 3 giờ chiều mai", events)
    await wait_until(lambda: len(sub.calls) >= 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert "complete" not in [event.type for event in events]

    after = await turn(test_db, user, "alo em")
    assert completed(after)["answer"] == "Dạ em đây ạ, chị Lan cần gì ạ?"
    assert_valid_thread(await thread_messages(test_db, user))


async def test_new_turn_supersedes_the_running_one(test_db, monkeypatch):
    await default_hours(test_db)
    user = await a_user(test_db)
    model = orchestrator(monkeypatch, [Hang(), AIMessage("Dạ em đây ạ.")])

    first: list = []
    task = _consume(test_db, user, "alo", first)
    await wait_until(lambda: len(model.calls) >= 1)
    second = await turn(test_db, user, "alo em ơi")

    with pytest.raises(asyncio.CancelledError):
        await task
    assert "complete" not in [event.type for event in first]
    assert completed(second)["answer"] == "Dạ em đây ạ."
    messages = await thread_messages(test_db, user)
    assert_valid_thread(messages)
    assert [m.content for m in messages if isinstance(m, HumanMessage)] == ["alo", "alo em ơi"]
    log = await test_db["conversation_days"].find_one({"user_id": str(user.id)})
    assert [m["content"] for m in log["messages"]] == ["alo em ơi", "Dạ em đây ạ."]
    assert run_module._ACTIVE_TURNS == {}


async def test_superseded_uncommitted_specialist_cannot_open_an_intent(test_db, monkeypatch):
    await default_hours(test_db)
    await block_15(test_db)
    user = await a_user(test_db)
    model = orchestrator(monkeypatch, [
        tool_call("appointment_task", BOOK_15), Hang(), AIMessage("Dạ vâng ạ.")])
    subagents(monkeypatch, need_info_15())

    first: list = []
    task = _consume(test_db, user, "đặt cho chị 3 giờ chiều mai", first)
    await wait_until(lambda: len(model.calls) >= 2)
    second = await turn(test_db, user, "thôi em")

    with pytest.raises(asyncio.CancelledError):
        await task
    assert completed(second)["answer"] == "Dạ vâng ạ."
    assert not await test_db.proposals.count_documents({})
    saved = await checkpoint.get_checkpointer().aget_tuple(
        {"configurable": {"thread_id": await latest_thread_id(test_db, user)}})
    assert "booking_intent" not in saved.checkpoint["channel_values"]


# ---------------------------------------------------------------------------
# Cuộc trò chuyện mới mỗi ngày + gom bộ nhớ
# ---------------------------------------------------------------------------


def _vn(day, hour: int, minute: int) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=TZ)


async def test_first_turn_of_a_new_conversation_consolidates_memory(
        test_db, monkeypatch, no_azure, memory_store):
    await default_hours(test_db)
    user = await a_user(test_db)
    orchestrator(monkeypatch, [
        AIMessage("Dạ em chào chị Lan ạ."), AIMessage("Dạ em vẫn ở đây ạ."),
        AIMessage("Dạ chào buổi sáng chị Lan."), AIMessage("Dạ em nghe đây ạ."),
    ])
    no_azure.replies[:] = [
        {"preferences": ["Thích sơn gel màu nhạt"], "notes": [], "last_visit": None},
        RuntimeError("memory model down"),
    ]
    start = to_local(now_utc()).date() - timedelta(days=3)
    clock: dict[str, datetime | None] = {"now": None}
    monkeypatch.setattr(run_module, "now_ms", lambda: clock["now"])

    clock["now"] = _vn(start, 23, 58)
    completed(await turn(test_db, user, "chào em"))
    first_thread = await latest_thread_id(test_db, user)
    clock["now"] = _vn(start + timedelta(days=1), 0, 10)
    completed(await turn(test_db, user, "em ơi"))
    assert await latest_thread_id(test_db, user) == first_thread
    assert no_azure.calls == []

    clock["now"] = _vn(start + timedelta(days=1), 8, 0)
    completed(await turn(test_db, user, "chào buổi sáng"))
    assert await latest_thread_id(test_db, user) != first_thread
    assert len(no_azure.calls) == 1
    stored = await memory_store.aget((MEMORY_NAMESPACE, str(user.id)), "preferences")
    assert stored.value["data"] == ["Thích sơn gel màu nhạt"]

    clock["now"] = _vn(start + timedelta(days=2), 8, 0)
    events = await turn(test_db, user, "alo em")
    assert completed(events)["answer"] == "Dạ em nghe đây ạ."
    assert len(no_azure.calls) == 2


async def test_consolidation_finishes_even_if_its_turn_is_superseded(
        test_db, monkeypatch, no_azure, memory_store):
    await default_hours(test_db)
    user = await a_user(test_db)
    orchestrator(monkeypatch, [AIMessage("Dạ em chào chị Lan ạ."), AIMessage("Dạ em nghe đây ạ.")])
    no_azure.replies[:] = [
        Hang(0.5, then={"preferences": ["Thích sơn gel màu nhạt"], "notes": [], "last_visit": None})]
    start = to_local(now_utc()).date() - timedelta(days=3)
    clock: dict[str, datetime | None] = {"now": _vn(start, 10, 0)}
    monkeypatch.setattr(run_module, "now_ms", lambda: clock["now"])
    completed(await turn(test_db, user, "chào em"))

    clock["now"] = _vn(start + timedelta(days=1), 8, 0)
    first: list = []
    task = _consume(test_db, user, "chào buổi sáng", first)
    await wait_until(lambda: len(no_azure.calls) >= 1)
    clock["now"] = _vn(start + timedelta(days=1), 8, 1)
    completed(await turn(test_db, user, "alo em"))
    with pytest.raises(asyncio.CancelledError):
        await task

    # Gom chạy tiếp ở nền sau khi lượt của nó bị huỷ.
    namespace = (MEMORY_NAMESPACE, str(user.id))
    for _ in range(100):
        item = await memory_store.aget(namespace, "preferences")
        if item is not None:
            break
        await asyncio.sleep(0.05)
    assert item is not None, "consolidation never finished"
    assert item.value["data"] == ["Thích sơn gel màu nhạt"]
    assert len(no_azure.calls) == 1


# ---------------------------------------------------------------------------
# Dịch vụ & giá (Task 17, Ruling R16)
# ---------------------------------------------------------------------------

S9 = moment(tomorrow_at(9))["spoken"]
ISO9 = moment(tomorrow_at(9))["iso"]
S10 = moment(tomorrow_at(10))["spoken"]
OFFER_9_TEXT = f"Dạ vâng, em đã tạo đề xuất giữ chỗ {S9} để chị Lan xác nhận ạ."
OFFER_9_DYE_TEXT = f"Dạ vâng, em đã tạo đề xuất nhuộm tóc {S9} để chị Lan xác nhận ạ."
DYE_PRICE = {"request": "Price of hair dyeing.", "purpose": "inquiry"}
DYE = {"request": "Hair dyeing.", "purpose": "book"}
HAIR_LIST = {"request": "Hair price list.", "purpose": "inquiry"}
CANCEL_10_TEXT = f"Dạ em đã tạo đề xuất huỷ lịch {S10} để chị Lan xác nhận ạ."
ASK_NAIL_TEXT = "Dạ chị Lan muốn sơn thường hay sơn gel ạ?"
LISTED_TEXT = "Dạ tiệm có gội sấy, cắt tóc, nhuộm, uốn và hấp dầu ạ."
LISTED = AIMessage(LISTED_TEXT)
DYE_PRICE_TEXT = "Dạ nhuộm tóc khoảng 350 nghìn tới 700 nghìn ạ."
DYE_PRICE_REPLY = AIMessage(DYE_PRICE_TEXT)


def dye_found() -> list[AIMessage]:
    """Agent Dịch vụ: "nhuộm" khớp đúng một dịch vụ → ok (dịch vụ được chốt)."""
    return [tool_call("search_services", {"query": "nhuộm"}), result(status="ok")]


def hair_list() -> list[AIMessage]:
    """Agent Dịch vụ: bảng giá tóc — liệt kê, không chốt dịch vụ nào."""
    return [tool_call("list_services", {"category": "toc"}), result(status="ok")]


async def gel_at_10(db, user):
    """Lịch sơn gel (45') của khách lúc 10:00 mai."""
    svc = await ServiceCatalogService(db).get_by_name("Sơn gel")
    assert svc is not None
    return await AppointmentService(db).create(user, tomorrow_at(10), None,
                                               service_ids=[str(svc.id)])


async def test_two_subagents_fit_in_one_turn(test_db, monkeypatch):
    await default_hours(test_db)
    await seed_mock_catalogue(test_db)
    user = await a_user(test_db)
    monkeypatch.setattr(settings, "salon_model_calls_per_turn", 3)
    answer = "Dạ nhuộm tóc khoảng 350 nghìn tới 700 nghìn, tiệm mở cửa từ 8 giờ sáng tới 7 giờ tối ạ."
    model = orchestrator(monkeypatch, [
        tool_call("service_task", {"request": "Look up dye prices.", "purpose": "inquiry"}),
        tool_call("shop_info_task", SHOP),
        AIMessage(answer),
    ])
    subs = subagents(monkeypatch, dye_found() + shop_hours())

    events = await turn(test_db, user, "Giá nhuộm tóc và giờ mở cửa thế nào em?")

    assert completed(events)["answer"] == answer
    assert len(model.calls) == 3 and len(subs.calls) == 4
    ctx_sys = next(m.content for m in model.calls[-1] if isinstance(m, SystemMessage) and m.content.startswith("<context>"))
    assert "Nhuộm: 350 đến 700 nghìn" in ctx_sys
    assert {e.data["name"] for e in events if e.type == "tool_finished"} == {
        "service_task", "search_services", "shop_info_task", "get_shop_hours"}
    [row] = await ledger_rows(test_db, user)
    assert (row["ended_by"], row["answer_source"]) == ("answer", "llm")


@pytest.mark.parametrize("expired", [False, True])
async def test_collecting_day_survives_an_inquiry_until_expiry(test_db, monkeypatch, expired):
    await default_hours(test_db)
    await block_15(test_db)
    user = await a_user(test_db)
    proposal = await a_proposal(test_db, user, 14)
    opened = await run_module.open_booking_thread(test_db, user, thread_id=proposal.thread_id)
    assert opened["interrupt"] is not None
    await keyed(
        test_db,
        user,
        run_module.ResumeAction("change_time"),
        "change-day",
        thread_id=proposal.thread_id,
        interrupt_id=opened["interrupt"]["id"],
    )
    reply = "Dạ chị muốn đặt ngày nào ạ?" if expired else OFFER_16_TEXT
    orchestrator(monkeypatch, [
        tool_call("shop_info_task", SHOP),
        HOURS,
        tool_call("appointment_task", {"request": "Hold 4pm.", "purpose": "book"}),
        *([AIMessage(reply)] if expired else [tool_call("propose_book", {"start_at": ISO16, "service_ids": []}), AIMessage(reply)]),
    ])
    subagents(monkeypatch, shop_hours() + [
        tool_call("parse_time", {
            "date_kind": "none", "hour": 4, "part_of_day": "chieu", "purpose": "booking_slot",
        }),
        tool_call("hold_slot", {"iso": ISO16}), result(status="ok"),
    ])

    assert completed(await keyed(test_db, user, "tiệm mở cửa mấy giờ vậy em", "inq", thread_id=proposal.thread_id))["answer"] == HOURS_TEXT
    if expired:
        later = now_utc() + timedelta(minutes=31)
        monkeypatch.setattr(run_module, "now_ms", lambda: later)
    done = completed(await keyed(test_db, user, "4 giờ chiều đi", "pick-4pm", thread_id=proposal.thread_id))
    assert reply in done["answer"]
    if expired:
        assert done["proposal"] is None
    else:
        assert done["proposal"]["when_spoken"] == S16 and done["interrupt"]


def haircut_price(amount: str) -> AIMessage:
    return AIMessage(f"Dạ cắt tóc nữ {amount} ạ.")


async def test_price_question_is_answered_from_the_catalogue(test_db, monkeypatch):
    await default_hours(test_db)
    ids = await seed_mock_catalogue(test_db)
    user = await a_user(test_db)
    good = "Dạ cắt tóc nữ từ 100 nghìn tới 150 nghìn ạ."
    model = orchestrator(monkeypatch, [
        tool_call("service_task", {"request": "Price of a women's haircut.", "purpose": "inquiry"}),
        haircut_price("từ 100 nghìn tới 150 nghìn"),
    ])
    subagents(monkeypatch, [tool_call("search_services", {"query": "cắt tóc nữ"}),
                            result(status="ok")])

    done = completed(await turn(test_db, user, "cắt tóc nữ giá bao nhiêu em"))

    assert done["answer"] == good
    assert len(model.calls) == 2
    ctx_sys = next(m.content for m in model.calls[1] if isinstance(m, SystemMessage) and m.content.startswith("<context>"))
    assert "Cắt tóc nữ: 100 đến 150 nghìn" in ctx_sys
    [row] = await ledger_rows(test_db, user)
    assert row["answer_source"] == "llm"
    assert [f["service_id"] for f in row["facts"] if f["kind"] == "service"] == [ids["Cắt tóc nữ"]]


@pytest.mark.parametrize("price_first", [False, True])
async def test_dye_booking_uses_current_service_evidence(test_db, monkeypatch, price_first):
    await default_hours(test_db)
    ids = await seed_mock_catalogue(test_db)
    user = await a_user(test_db)
    replies = [tool_call("service_task", DYE_PRICE), DYE_PRICE_REPLY] if price_first else []
    orchestrator(monkeypatch, replies + [
        tool_call("service_task", DYE),
        tool_call("appointment_task", {"request": "HOLD exact requested slot tomorrow at 9am.", "purpose": "book"}),
        tool_call("propose_book", {"start_at": ISO9, "service_ids": [ids["Nhuộm"]]}),
        AIMessage(OFFER_9_DYE_TEXT),
    ])
    subagents(monkeypatch, dye_found() * (2 if price_first else 1) + [
        tool_call("parse_time", {
            "date_kind": "relative_day", "relative_day": "tomorrow",
            "hour": 9, "part_of_day": "sang", "purpose": "booking_slot",
        }),
        tool_call("hold_slot", {"iso": ISO9}), result(status="ok")])
    if price_first:
        assert completed(await turn(test_db, user, "nhuộm tóc giá bao nhiêu em"))["answer"] == DYE_PRICE_TEXT
    request = "đặt dịch vụ đó cho chị 9 giờ sáng mai" if price_first else "đặt nhuộm tóc cho chị 9 giờ sáng mai"
    events = await turn(test_db, user, request)
    done = completed(events)
    assert done["proposal"]["when_spoken"] == S9 and done["answer"] == OFFER_9_DYE_TEXT
    proposal = await ProposalService(test_db).latest(user, thread_id=done["thread_id"])
    assert (proposal.service_ids, proposal.duration_minutes) == ([ids["Nhuộm"]], 120)
    assert {event.data["name"] for event in events if event.type == "tool_started"} >= {
        "service_task", "search_services", "hold_slot", "propose_book"}


async def test_two_services_at_one_time_make_one_proposal(test_db, monkeypatch):
    await default_hours(test_db)
    ids = await seed_mock_catalogue(test_db)
    user = await a_user(test_db)
    both = [ids["Nhuộm"], ids["Sơn gel"]]
    orchestrator(monkeypatch, [
        tool_call("service_task", {"request": "nhuộm tóc với sơn gel", "purpose": "book"}),
        tool_call("appointment_task", {"request": "Book tomorrow at 9am.", "purpose": "book"}),
        tool_call("propose_book", {"start_at": ISO9, "service_ids": both}),
        AIMessage(OFFER_9_DYE_TEXT),
    ])
    subagents(monkeypatch, [
        tool_call("search_services", {"query": "nhuộm tóc"}),
        tool_call("search_services", {"query": "sơn gel"}),
        result(status="ok"),
        tool_call("parse_time", {
            "date_kind": "relative_day", "relative_day": "tomorrow",
            "hour": 9, "part_of_day": "sang", "purpose": "booking_slot",
        }),
        tool_call("hold_slot", {"iso": ISO9}), result(status="ok"),
    ])

    done = completed(await turn(test_db, user, "đặt nhuộm tóc với sơn gel 9 giờ sáng mai"))

    assert done["proposal"]["when_spoken"] == S9
    proposal = await ProposalService(test_db).latest(user, thread_id=done["thread_id"])
    assert (proposal.service_ids, proposal.duration_minutes) == (both, 165)


async def test_named_but_unclear_service_is_asked_not_proposed(test_db, monkeypatch):
    await default_hours(test_db)
    await seed_mock_catalogue(test_db)
    user = await a_user(test_db)
    orchestrator(monkeypatch, [
        tool_call("service_task", {"request": "Find the nail service.", "purpose": "book"}),
        tool_call("appointment_task", {"request": "HOLD exact requested slot tomorrow at 9am.", "purpose": "book"}),
        AIMessage(ASK_NAIL_TEXT),
    ])
    subagents(monkeypatch, [tool_call("search_services", {"query": "sơn móng"}),
        result(status="need_info", question_fields=["service"], question_text="Regular or gel?"),
        tool_call("parse_time", {
            "date_kind": "relative_day", "relative_day": "tomorrow",
            "hour": 9, "part_of_day": "sang", "purpose": "booking_slot",
        }),
        tool_call("hold_slot", {"iso": ISO9}), result(status="ok")])
    done = completed(await turn(test_db, user, "làm móng cho chị 9 giờ sáng mai"))
    assert done["answer"] == ASK_NAIL_TEXT and done["proposal"] is None
    assert not await test_db.proposals.count_documents({})


async def test_vague_nail_booking_blocked_by_check_4b_even_if_service_task_returns_ok(test_db, monkeypatch):
    await default_hours(test_db)
    await seed_mock_catalogue(test_db)
    user = await a_user(test_db)
    orchestrator(monkeypatch, [
        tool_call("service_task", {"request": "Identify nail service for làm móng", "purpose": "book"}),
        tool_call("appointment_task", {"request": "Check tomorrow 9am for booking.", "purpose": "book"}),
        tool_call("propose_book", {"start_at": ISO9, "service_ids": []}),
        AIMessage(ASK_NAIL_TEXT),
    ])
    subagents(monkeypatch, [
        tool_call("search_services", {"query": "làm móng"}),
        tool_call("list_services", {"category": "nail"}),
        result(status="ok"),
        tool_call("parse_time", {
            "date_kind": "relative_day", "relative_day": "tomorrow",
            "hour": 9, "part_of_day": "sang", "purpose": "booking_slot",
        }),
        tool_call("hold_slot", {"iso": ISO9}),
        result(status="ok"),
    ])

    done = completed(await turn(test_db, user, "mai 9 giờ chị qua làm móng nhé"))

    assert done["answer"] == ASK_NAIL_TEXT
    assert done["proposal"] is None
    assert await test_db.proposals.count_documents({}) == 0
    saved = await checkpoint.get_checkpointer().aget_tuple({"configurable": {"thread_id": done["thread_id"]}})
    values = saved.checkpoint["channel_values"]
    qfs = [
        qf
        for m in values.get("messages") or []
        if isinstance(getattr(m, "artifact", None), dict) and m.artifact.get("turn_id") == done["turn_id"]
        for qf in (m.artifact.get("question_fields") or [])
    ]
    assert "service" in qfs


async def test_move_after_a_price_question_keeps_its_length(test_db, monkeypatch):
    """Ruling R16: hỏi giá nhuộm rồi dời lịch sơn gel → vẫn 45', dịch vụ giữ nguyên."""
    await default_hours(test_db)
    ids = await seed_mock_catalogue(test_db)
    user = await a_user(test_db)
    appt = await gel_at_10(test_db, user)
    move_text = f"Dạ vâng, em đã tạo đề xuất dời lịch 10 giờ sáng mai sang {S9} để chị Lan xác nhận ạ."
    orchestrator(monkeypatch, [
        tool_call("service_task", DYE_PRICE), DYE_PRICE_REPLY,
        tool_call("appointment_task", {"request": "HOLD exact requested slot for a move tomorrow at 9am.", "purpose": "move"}),
        tool_call("propose_move", {"target_id": str(appt.id), "start_at": ISO9, "service_ids": []}),
        AIMessage(move_text),
    ])
    subagents(monkeypatch, dye_found() + [
        tool_call("resolve_target", {}),
        tool_call("parse_time", {
            "date_kind": "relative_day", "relative_day": "tomorrow",
            "hour": 9, "part_of_day": "sang", "purpose": "booking_slot",
        }),
        tool_call("hold_slot", {"iso": ISO9, "replaces_appointment_id": str(appt.id)}),
        result(status="ok"),
    ])

    completed(await turn(test_db, user, "nhuộm tóc giá bao nhiêu em"))
    done = completed(await turn(test_db, user, "dời lịch 10 giờ sáng mai sang 9 giờ sáng giúp chị"))

    assert done["answer"] == move_text
    proposal = await ProposalService(test_db).latest(user, thread_id=await latest_thread_id(test_db, user))
    assert (proposal.kind, proposal.duration_minutes, proposal.service_ids) == ("move", 45, None)

    completed(await turn(test_db, user, ButtonReply(str(proposal.id), "yes")))
    [moved] = await AppointmentService(test_db).upcoming_for(user)
    assert to_local(moved.start_at) == tomorrow_at(9)
    assert (moved.duration_minutes, moved.service_ids) == (45, [ids["Sơn gel"]])


async def test_list_and_cancel_after_a_price_list_are_allowed(test_db, monkeypatch):
    await default_hours(test_db)
    await seed_mock_catalogue(test_db)
    user = await a_user(test_db)
    appt = await gel_at_10(test_db, user)
    listed_text = f"Dạ chị Lan có lịch {S10} ạ."
    listed = AIMessage(listed_text)
    orchestrator(monkeypatch, [
        tool_call("service_task", HAIR_LIST), LISTED,
        tool_call("appointment_task", {"request": "List the customer's appointments.", "purpose": "inquiry"}), listed,
        tool_call("appointment_task", {"request": "Cancel the 10am appointment tomorrow.", "purpose": "cancel"}),
        tool_call("propose_cancel", {"target_id": str(appt.id)}),
        AIMessage(CANCEL_10_TEXT),
    ])
    subagents(monkeypatch, hair_list() + [
        tool_call("list_my_appointments", {}), result(status="ok"),
        tool_call("resolve_target", {}), result(status="ok"),
    ])

    assert completed(await turn(test_db, user, "bảng giá làm tóc"))["answer"] == LISTED_TEXT
    assert completed(await turn(test_db, user, "lịch của chị khi nào em"))["answer"] == listed_text
    done = completed(await turn(test_db, user, "huỷ lịch đó giúp chị"))

    assert done["answer"] == CANCEL_10_TEXT
    assert done["proposal"]["kind"] == "cancel"


async def test_cancel_is_proposed_when_the_specialist_calls_itself_read_only(test_db, monkeypatch):
    await default_hours(test_db)
    await seed_mock_catalogue(test_db)
    user = await a_user(test_db)
    appt = await gel_at_10(test_db, user)
    main = orchestrator(monkeypatch, [
        tool_call("appointment_task", {"request": "Cancel the sơn gel appointment.", "purpose": "cancel"}),
        tool_call("propose_cancel", {"target_id": str(appt.id)}),
        AIMessage(CANCEL_10_TEXT),
    ])
    subagents(monkeypatch, [
        tool_call("resolve_target", {"service_query": "sơn gel"}),
        result(status="failed", summary="Read-only.", error_code="READ_ONLY"),
    ])

    done = completed(await turn(test_db, user, "huỷ lịch sơn gel giúp chị"))

    assert done["proposal"]["kind"] == "cancel"
    [task] = [m for m in main.calls[1] if isinstance(m, ToolMessage) and m.name == "appointment_task"]
    assert json.loads(task.content)["status"] == "ok"
    assert "READ_ONLY" not in task.content


async def test_booking_after_a_price_list_uses_the_default_length(test_db, monkeypatch):
    await default_hours(test_db)
    await seed_mock_catalogue(test_db)
    user = await a_user(test_db)
    orchestrator(monkeypatch, [
        tool_call("service_task", HAIR_LIST), LISTED,
        tool_call("appointment_task", {"request": "HOLD exact requested slot tomorrow at 9am.", "purpose": "book"}),
        tool_call("propose_book", {"start_at": ISO9, "service_ids": []}),
        AIMessage(OFFER_9_TEXT),
    ])
    subagents(monkeypatch, hair_list() + [
        tool_call("parse_time", {
            "date_kind": "relative_day", "relative_day": "tomorrow",
            "hour": 9, "part_of_day": "sang", "purpose": "booking_slot",
        }),
        tool_call("hold_slot", {"iso": ISO9}), result(status="ok"),
    ])

    completed(await turn(test_db, user, "bảng giá làm tóc"))
    done = completed(await turn(test_db, user, "đặt cho chị 9 giờ sáng mai"))

    assert done["answer"] == OFFER_9_TEXT
    proposal = await ProposalService(test_db).latest(user, thread_id=await latest_thread_id(test_db, user))
    assert (proposal.duration_minutes, proposal.service_ids) == (settings.booking_slot_minutes, [])


async def test_cancel_replaces_incomplete_service_request(test_db, monkeypatch):
    await default_hours(test_db)
    await seed_mock_catalogue(test_db)
    user = await a_user(test_db)
    appt = await gel_at_10(test_db, user)
    orchestrator(monkeypatch, [
        tool_call("service_task", {"request": "Nail service.", "purpose": "book"}),
        AIMessage(ASK_NAIL_TEXT),
        tool_call("appointment_task", {"request": "Cancel the 10am appointment tomorrow.", "purpose": "cancel"}),
        tool_call("propose_cancel", {"target_id": str(appt.id)}),
        AIMessage(CANCEL_10_TEXT),
    ])
    subagents(monkeypatch, [
        tool_call("search_services", {"query": "sơn móng"}),
        result(status="need_info", question_fields=["service"], question_text="Regular or gel?"),
        tool_call("resolve_target", {}), result(status="ok"),
    ])

    completed(await turn(test_db, user, "làm móng cho chị"))
    done = completed(await turn(test_db, user, "thôi huỷ lịch 10 giờ mai giúp chị"))

    assert done["answer"] == CANCEL_10_TEXT
    assert done["proposal"]["kind"] == "cancel"


# ---------------------------------------------------------------------------
# Đánh dấu "đã báo"
# ---------------------------------------------------------------------------


async def seed_r0(db, user, hour: int = 15) -> str:
    """Quyết định đã duyệt của một lượt trước, chưa báo khách (R0)."""
    ledger = TurnLedger(db)
    turn_id = "r0-turn"
    await ledger.start(turn_id=turn_id, user_id=str(user.id), thread_id="old-thread",
                       asked_at=now_utc() - timedelta(minutes=1), kind="typed")
    await ledger.set_decision(turn_id, PendingOutcome(
        outcome="approved", proposal_id="p-r0", kind="book", at=Moment(**moment(tomorrow_at(hour)))))
    return turn_id


@pytest.mark.parametrize("filtered", [True, False])
async def test_different_thread_decision_never_leaks_into_reply(test_db, monkeypatch, filtered):
    await default_hours(test_db)
    user = await a_user(test_db)
    await seed_r0(test_db, user)
    model = orchestrator(monkeypatch, [_model_filter() if filtered else AIMessage("Dạ vâng ạ.")])
    done = completed(await keyed(test_db, user, "Chào", "new"))
    assert "đặt xong" not in done["answer"] and L15 not in done["answer"]
    assert done["proposal"] is done["interrupt"] is None
    assert await keyed(test_db, user, "Chào", "new") == [AgentEvent("complete", done)]
    assert len(model.calls) == 1


async def test_button_decision_replays_its_own_receipt(test_db, monkeypatch):
    await default_hours(test_db)
    user = await a_user(test_db)
    await a_proposal(test_db, user, hour=9)
    orchestrator(monkeypatch, [RuntimeError("orchestrator must not run on open_thread/button")])
    opened = await run_module.open_booking_thread(test_db, user)
    scope = {"thread_id": opened["thread_id"], "interrupt_id": opened["interrupt"]["id"]}
    done = completed(await keyed(test_db, user, run_module.ResumeAction("approve"), "accept", **scope))
    assert "đặt xong" in done["answer"]
    assert await keyed(test_db, user, run_module.ResumeAction("approve"), "accept", **scope) == [AgentEvent("complete", done)]
    assert await test_db.appointments.count_documents({"status": "booked"}) == 1
    assert await test_db.salon_turns.count_documents({"decision.outcome": "approved"}) == 1


@pytest.mark.parametrize(
    "broken",
    [
        AIMessage(""),
        AIMessage(
            "Dạ để em...",
            invalid_tool_calls=[{"name": "shop_info_task", "args": "not-json", "id": "bad-1", "error": "json"}],
        ),
    ],
    ids=["empty", "invalid_tool_calls"],
)
async def test_broken_reply_ends_the_turn_on_the_template(test_db, monkeypatch, broken):
    await default_hours(test_db)
    user = await a_user(test_db)
    orchestrator(monkeypatch, [broken])

    events = await turn(test_db, user, "alo em")

    assert "error" not in [event.type for event in events]
    assert completed(events)["answer"] == GENERIC_FALLBACK.format(address="chị Lan")
    [row] = await ledger_rows(test_db, user)
    assert (row["ended_by"], row["answer_source"]) == ("fallback", "code")
    messages = await thread_messages(test_db, user)
    assert_valid_thread(messages)
    assert not any(getattr(m, "invalid_tool_calls", None) for m in messages)


# ---------------------------------------------------------------------------
async def test_button_slot_conflict_checkpoints_retry(test_db, monkeypatch):
    from app.services.proposal import ProposalService

    await default_hours(test_db)
    user = await a_user(test_db)
    model = orchestrator(monkeypatch, [])
    proposal = await a_proposal(test_db, user)
    await block_15(test_db)
    events = await turn(test_db, user, ButtonReply(proposal_id=str(proposal.id), decision="yes"))
    done = completed(events)
    assert done["proposal"] is None
    assert model.calls == []
    thread_id = await latest_thread_id(test_db, user)
    saved = await checkpoint.get_checkpointer().aget_tuple({"configurable": {"thread_id": thread_id}})
    state = saved.checkpoint["channel_values"]
    assert "booking_intent" not in state and "retime_revision" not in state
    revision = await ProposalService(test_db).active_retime_revision(user, thread_id=thread_id, now=now_utc())
    assert revision is not None and (revision.kind, revision.day) == ("book", DAY)
    assert revision.source_proposal_id == str(proposal.id)
    record = await TurnLedger(test_db).decision_for_turn(
        user_id=str(user.id), thread_id=thread_id, turn_id=done["turn_id"],
    )
    assert record is not None and record.decision.reason == "slot_taken"


async def keyed(db, user, question, message_id, **scope):
    return [event async for event in run_turn(db, user, question, client_message_id=message_id, **scope)]


async def test_retry_consumed_interrupt(test_db, monkeypatch):
    await default_hours(test_db)
    user = await a_user(test_db)
    model, first = await open_two_bookings(test_db, user, monkeypatch)
    scope = {"thread_id": first["thread_id"], "interrupt_id": first["interrupt"]["id"]}
    second = completed(await keyed(test_db, user, run_module.ResumeAction("approve"), "accept", **scope))
    assert second["interrupt"]["id"] != scope["interrupt_id"]
    retry = await keyed(test_db, user, run_module.ResumeAction("approve"), "accept", **scope)
    assert retry == [AgentEvent("complete", second)]
    assert (await keyed(test_db, user, run_module.ResumeAction("reject"), "accept", **scope))[-1].data["code"] == "conflict"
    stale = await keyed(test_db, user, run_module.ResumeAction("approve"), "old", **scope)
    assert stale[-1].data["code"] == "stale"
    assert await test_db.proposals.count_documents({"status": "pending"}) == 1
    assert len(model.calls) == 3
    assert [m.text for m in await thread_messages(test_db, user) if isinstance(m, HumanMessage)] == [
        "Đặt ngày mai 3 giờ chiều và 4 giờ chiều", "Đồng ý",
    ]
    assert await test_db.rate_limits.count_documents({"key": f"chat:user:{user.id}"}) == 1
    record = await test_db.salon_turns.find_one({"turn_id": second["turn_id"]})
    assert record["complete"] == second and record["client_message_id"] == "accept"


@pytest.mark.parametrize("incoming", [
    "Tin từ thẻ cũ",
    run_module.ResumeAction("approve"),
])
async def test_stale_native_request_preserves_running_inquiry(test_db, monkeypatch, incoming):
    await default_hours(test_db)
    user = await a_user(test_db)
    proposal = await a_proposal(test_db, user)
    model = orchestrator(monkeypatch, [AIMessage("Dạ em nghe ạ.")])
    opened = await run_module.open_booking_thread(test_db, user, thread_id=proposal.thread_id)
    old = {"thread_id": proposal.thread_id, "interrupt_id": opened["interrupt"]["id"]}
    completed(await keyed(test_db, user, run_module.ResumeAction("change_time"), "retime", **old))
    entered, release = asyncio.Event(), asyncio.Event()
    respond = type(model)._anext

    async def held_reply(self, messages):
        entered.set()
        await release.wait()
        return await respond(self, messages)

    monkeypatch.setattr(type(model), "_anext", held_reply)
    inquiry = asyncio.create_task(keyed(test_db, user, "Chị hỏi thêm", "inquiry", thread_id=proposal.thread_id))
    await asyncio.wait_for(entered.wait(), 5)
    try:
        stale = await asyncio.wait_for(keyed(test_db, user, incoming, "fresh-id", **old), 5)
        assert stale[-1].data["code"] == "stale"
    finally:
        release.set()
        events, = await asyncio.gather(inquiry, return_exceptions=True)
    assert not isinstance(events, BaseException), "stale request cancelled the active inquiry"
    done = completed(events)
    assert await keyed(test_db, user, "Chị hỏi thêm", "inquiry", thread_id=proposal.thread_id) == [
        AgentEvent("complete", done)
    ]
    row = await test_db.salon_turns.find_one({"client_message_id": "inquiry"})
    assert row["complete"] == done and done["interrupt"] is None
    history = await test_db.conversation_days.find_one({"user_id": str(user.id)})
    assert [m["content"] for m in history["messages"] if m["role"] == "user"] == ["Chọn giờ khác", "Chị hỏi thêm"]
    assert (await test_db.proposals.find_one({"_id": proposal.id}))["status"] == "superseded"
    assert len(model.calls) == 1


@pytest.mark.parametrize("terminal", [False, True])
async def test_superseded_inquiry_recovers_exact_gate(test_db, monkeypatch, terminal):
    await default_hours(test_db)
    user = await a_user(test_db)
    proposal = await a_proposal(test_db, user)
    model = orchestrator(monkeypatch, [Hang(), AIMessage("Dạ em nghe ạ.")])
    lost = asyncio.create_task(keyed(test_db, user, "Tin dở", "lost", thread_id=proposal.thread_id))
    await wait_until(lambda: len(model.calls) == 1)
    if terminal:
        await test_db.proposals.update_one({"_id": proposal.id}, {"$set": {"status": "rejected"}})
    new = completed(await keyed(test_db, user, "Tin mới", "new", thread_id=proposal.thread_id))
    with pytest.raises(asyncio.CancelledError):
        await lost
    assert bool(new["interrupt"]) != terminal
    record = await test_db.salon_turns.find_one({"turn_id": new["turn_id"]})
    if not terminal:
        assert record["execution_interrupt_id"] not in (None, new["interrupt"]["id"])
    assert [m.text for m in await thread_messages(test_db, user) if isinstance(m, HumanMessage)] == [
        "Tin dở", "Tin mới"]
    assert (await keyed(test_db, user, "Tin mới", "new", thread_id=proposal.thread_id)) == [AgentEvent("complete", new)]
    assert await test_db.rate_limits.count_documents({"key": f"chat:user:{user.id}"}) == 2


@pytest.mark.parametrize("disconnect", [False, True])
async def test_button_transaction_and_checkpoint_finish_before_new_action(test_db, monkeypatch, disconnect):
    from app.agents.salon.orchestrator import graph
    await default_hours(test_db)
    user = await a_user(test_db)
    proposal = await a_proposal(test_db, user)
    model = orchestrator(monkeypatch, [AIMessage("Dạ.")])
    first = completed(await keyed(test_db, user, "Chào", "start"))
    scope = {"thread_id": first["thread_id"], "interrupt_id": first["interrupt"]["id"]}
    committed, release = asyncio.Event(), asyncio.Event()
    real = graph.decide_and_advance

    async def after_transaction(*args, **kwargs):
        patch = await real(*args, **kwargs)
        committed.set()
        await release.wait()
        return patch

    monkeypatch.setattr(graph, "decide_and_advance", after_transaction)
    monkeypatch.setattr(settings, "orch_orchestrate_timeout_seconds", 0.04)
    action = run_module.ResumeAction("approve")
    first_press = asyncio.create_task(keyed(test_db, user, action, "button", **scope))
    await asyncio.wait_for(committed.wait(), 5)
    assert (await test_db.proposals.find_one({"_id": proposal.id}))["status"] == "approved"
    if disconnect:
        first_press.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first_press
    different = asyncio.create_task(keyed(test_db, user, action, "other", **scope))
    retry = asyncio.create_task(keyed(test_db, user, action, "button", **scope))
    await asyncio.sleep(0.05)
    assert not different.done() and not retry.done()
    release.set()
    stored = completed(await retry)
    if not disconnect:
        assert completed(await first_press) == stored
    assert (await different)[-1].data["code"] == "stale"
    assert await keyed(test_db, user, action, "button", **scope) == [AgentEvent("complete", stored)]
    assert await test_db.appointments.count_documents({}) == 1
    assert await test_db.salon_turns.count_documents({"decision.outcome": "approved"}) == 1
    assert len((await test_db.conversation_days.find_one({}))["messages"]) == 4
    assert len(model.calls) == 1


async def test_receipt_restores_decision_checkpoint_before_publication(test_db, monkeypatch):
    from app.agents.salon.orchestrator import graph
    await default_hours(test_db)
    user = await a_user(test_db)
    proposal = await a_proposal(test_db, user)
    orchestrator(monkeypatch, [AIMessage("Dạ.")])
    first = completed(await keyed(test_db, user, "Chào", "first"))
    scope = {"thread_id": first["thread_id"], "interrupt_id": first["interrupt"]["id"]}
    action = run_module.ResumeAction("change_time")
    original = graph.decide_and_advance

    committed = asyncio.Event()

    async def stop_after_write(*args, **kwargs):
        await original(*args, **kwargs)
        committed.set()
        await asyncio.Future()

    with monkeypatch.context() as patch:
        patch.setattr(graph, "decide_and_advance", stop_after_write)
        request = asyncio.create_task(keyed(test_db, user, action, "decision", **scope))
        await asyncio.wait_for(committed.wait(), 5)
        row = await test_db.salon_turns.find_one({"client_message_id": "decision"})
        run_module._RUNNING[row["turn_id"]].task.cancel()  # process death before node checkpoint
        with pytest.raises(asyncio.CancelledError):
            await request
    done = completed(await keyed(test_db, user, action, "decision", **scope))
    assert "khung giờ nào" in done["answer"]
    assert (await test_db.proposals.find_one({"_id": proposal.id}))["status"] == "superseded"
    saved = await checkpoint.get_checkpointer().aget_tuple({"configurable": {"thread_id": first["thread_id"]}})
    state = saved.checkpoint["channel_values"]
    from app.services.proposal import ProposalService

    assert "booking_intent" not in state and "retime_revision" not in state
    rev = await ProposalService(test_db).active_retime_revision(
        user, thread_id=first["thread_id"], now=now_utc(),
    )
    assert rev is not None and rev.day == DAY and rev.source_proposal_id == str(proposal.id)
    assert state["messages"][-1].text == done["answer"]
    assert len([m for m in state["messages"] if m.id == f"turn-{done['turn_id']}"]) == 1
    assert await test_db.salon_turns.count_documents({"decision.outcome": "superseded"}) == 1
    assert len((await test_db.conversation_days.find_one({}))["messages"]) == 4


async def test_foreign_thread_and_other_users_gate_are_never_dispatched(test_db, monkeypatch):
    await default_hours(test_db)
    user = await a_user(test_db)
    foreign = await a_user(test_db, phone="0987654321", name="Chú Ba")
    await a_proposal(test_db, user)
    await a_proposal(test_db, foreign)
    model = orchestrator(monkeypatch, [AIMessage("Dạ."), AIMessage("Dạ.")])
    one = completed(await keyed(test_db, user, "Chào", "same"))
    two = completed(await keyed(test_db, foreign, "Chào", "same"))
    action = run_module.ResumeAction("approve")
    for scope, code in [
        ({"thread_id": two["thread_id"], "interrupt_id": two["interrupt"]["id"]}, "invalid_thread"),
        ({"thread_id": one["thread_id"], "interrupt_id": two["interrupt"]["id"]}, "stale"),
        ({"thread_id": one["thread_id"]}, "invalid_request"),
    ]:
        assert (await keyed(test_db, user, action, "press", **scope))[-1].data["code"] == code
    assert await test_db.appointments.count_documents({}) == 0
    assert await test_db.salon_turns.count_documents({"decision.outcome": {"$exists": True}}) == 0
    assert [m.text for m in await thread_messages(test_db, user) if isinstance(m, HumanMessage)] == ["Chào"]
    assert len(model.calls) == 2


async def test_explicit_threads_of_one_user_run_independently(test_db, monkeypatch):
    from app.repositories.conversation_thread import ConversationThreadRepository
    await default_hours(test_db)
    user = await a_user(test_db)
    repo = ConversationThreadRepository(test_db)
    now = now_utc()
    threads = [await repo.create(user_id=str(user.id), started_at=now, day=to_local(now).date(),
                                 previous_id=None) for _ in range(2)]
    model = orchestrator(monkeypatch, [Hang(0.3, AIMessage("Dạ vâng ạ.")), AIMessage("Dạ vâng ạ.")])
    first = asyncio.create_task(keyed(test_db, user, "Chào", "first", thread_id=str(threads[0].id)))
    await wait_until(lambda: bool(model.calls))
    second = completed(await keyed(test_db, user, "Chào", "second", thread_id=str(threads[1].id)))
    assert second["thread_id"] != completed(await first)["thread_id"]
    assert len(model.calls) == 2


async def test_implicit_retry_after_midnight_uses_original_ledger_and_thread(test_db, monkeypatch):
    user = await a_user(test_db)
    await default_hours(test_db)
    model = orchestrator(monkeypatch, [AIMessage("Dạ vâng ạ.")])
    original = completed(await keyed(test_db, user, "Chào", "bound"))
    monkeypatch.setattr(run_module, "now_ms", lambda: now_utc() + timedelta(days=1))
    assert await keyed(test_db, user, "Chào", "bound") == [AgentEvent("complete", original)]
    assert len(model.calls) == 1 and await test_db.conversation_threads.count_documents({}) == 1


async def test_quota_retries_after_interrupted_admission_and_after_cooldown(test_db, monkeypatch):
    from app.services.rate_limit import RateLimitService
    await default_hours(test_db)
    user = await a_user(test_db)
    monkeypatch.setattr(settings, "chat_max_per_hour", 1)
    model = orchestrator(monkeypatch, [AIMessage("Dạ vâng ạ."), AIMessage("Dạ vâng ạ.")])
    check = RateLimitService.check_and_hit

    async def crash(service, *args, **kwargs):
        await check(service, *args, **kwargs)
        raise asyncio.CancelledError()

    with monkeypatch.context() as patch:
        patch.setattr(RateLimitService, "check_and_hit", crash)
        with pytest.raises(asyncio.CancelledError):
            await keyed(test_db, user, "Một", "m1")
    completed(await keyed(test_db, user, "Một", "m1"))
    results = await asyncio.gather(*(keyed(test_db, user, "Hai", "m2") for _ in range(4)))
    assert all(result[-1].data["code"] == "rate_limited" and result[-1].data["retry_after_seconds"] > 0
               for result in results)
    key = {"key": f"chat:user:{user.id}"}
    assert await test_db.rate_limits.count_documents(key) == 1 and len(model.calls) == 1
    await test_db.rate_limits.update_many(key, {"$set": {"created_at": now_utc() - timedelta(hours=2)}})
    completed(await keyed(test_db, user, "Hai", "m2"))
    assert await test_db.rate_limits.count_documents(key) == 2 and len(model.calls) == 2

@pytest.mark.parametrize("before_binding", [True, False])
async def test_retry_original_text_after_prepare_checkpoint(test_db, monkeypatch, before_binding):
    await default_hours(test_db)
    user = await a_user(test_db)
    proposal = await a_proposal(test_db, user)
    model = orchestrator(monkeypatch, [Hang(), AIMessage("Dạ em nghe ạ.")])
    older = asyncio.create_task(keyed(test_db, user, "Tin dở", "older", thread_id=proposal.thread_id))
    await wait_until(lambda: len(model.calls) == 1)

    async def disconnect(*args):
        raise asyncio.CancelledError()
        yield

    with monkeypatch.context() as patch:
        if before_binding:
            async def stop_before_binding(*args):
                raise asyncio.CancelledError()
            patch.setattr(TurnLedger, "execution", stop_before_binding)
        else:
            patch.setattr(run_module, "_orchestrate", disconnect)
        with pytest.raises(asyncio.CancelledError):
            await keyed(test_db, user, "Tin mới", "retry", thread_id=proposal.thread_id)
    with pytest.raises(asyncio.CancelledError):
        await older
    row = await test_db.salon_turns.find_one({"client_message_id": "retry"})
    done = completed(await keyed(test_db, user, "Tin mới", "retry", thread_id=proposal.thread_id))
    assert done["turn_id"] == row["turn_id"] and done["interrupt"] is not None
    assert done["interrupt"]["value"]["proposal_id"] == str(proposal.id)
    assert await test_db.appointments.count_documents({}) == 0
    quota = await test_db.rate_limits.count_documents({"key": f"chat:user:{user.id}"})
    if before_binding:
        # The cut came before the ledger bound the text to the reopened gate,
        # so the retry is a fresh typed message facing a live card: the
        # composer lock refuses it, re-publishes the card and refunds quota.
        assert row.get("execution_interrupt_id") is None
        assert "bấm một nút trên thẻ" in done["answer"]
        assert len(model.calls) == 1 and quota == 1
    else:
        # Already bound for dispatch: the retry resumes the gate it was bound to.
        assert row.get("execution_interrupt_id")
        assert done["answer"] == "Dạ em nghe ạ."
        assert len(model.calls) == 2 and quota == 2


async def test_retry_after_transaction_promotes_queue_from_proposal_receipt(test_db, monkeypatch):
    from app.agents.salon.orchestrator import decide
    await default_hours(test_db)
    user = await a_user(test_db)
    model, first = await open_two_bookings(test_db, user, monkeypatch)
    scope = {"thread_id": first["thread_id"], "interrupt_id": first["interrupt"]["id"]}
    action = run_module.ResumeAction("approve")
    committed = asyncio.Event()
    real = decide.apply_decision

    async def stop_before_promotion(*args, **kwargs):
        await real(*args, **kwargs)
        committed.set()
        await asyncio.Future()

    with monkeypatch.context() as patch:
        patch.setattr(decide, "apply_decision", stop_before_promotion)
        request = asyncio.create_task(keyed(test_db, user, action, "press", **scope))
        await asyncio.wait_for(committed.wait(), 5)
        row = await test_db.salon_turns.find_one({"client_message_id": "press"})
        run_module._RUNNING[row["turn_id"]].task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request

    assert await test_db.proposals.count_documents({"status": "pending"}) == 0
    ledger = TurnLedger(test_db)
    recovery = run_module._build_turn(test_db, user, ledger, row)
    await recovery.agent.aupdate_state(recovery.config, {"proposal_interrupt_payload": None,
                                      "decision_target": None}, as_node="orchestrator")
    done = completed(await keyed(test_db, user, action, "press", **scope))
    assert done["proposal"]["when_spoken"] == S16 and done["interrupt"]["id"] != scope["interrupt_id"]
    assert done["interrupt"]["value"]["proposal_id"] == done["proposal"]["id"]
    assert len(model.calls) == 3 and await test_db.appointments.count_documents({}) == 1
    assert await test_db.proposals.count_documents({"status": "pending"}) == 1
    assert (await test_db.salon_turns.find_one({"turn_id": done["turn_id"]}))["complete"] == done


async def test_stale_legacy_button_cannot_adopt_unrelated_current_proposal(test_db, monkeypatch):
    await default_hours(test_db)
    user = await a_user(test_db)
    proposal = await a_proposal(test_db, user)
    model = orchestrator(monkeypatch, [AIMessage("Dạ vâng ạ.")])
    first = completed(await keyed(test_db, user, "Chào", "opening"))
    stale = completed(await keyed(test_db, user, ButtonReply("0" * 24, "yes"), "wrong"))
    assert "answer" in stale and stale["proposal"] is stale["interrupt"] is None
    assert (await test_db.proposals.find_one({"_id": proposal.id}))["status"] == "pending"
    assert len(model.calls) == 1 and len((await test_db.conversation_days.find_one({}))["messages"]) == 2
    assert await keyed(test_db, user, "Chào", "opening") == [AgentEvent("complete", first)]


async def test_exact_press_after_gate_consumption_before_transaction(test_db, monkeypatch):
    from langgraph.checkpoint.mongodb import MongoDBSaver
    from pymongo import MongoClient

    from app.agents.salon.orchestrator import graph
    from tests.conftest import TEST_DB_NAME, TEST_MONGO_URI

    await default_hours(test_db)
    user = await a_user(test_db)
    proposal = await a_proposal(test_db, user)
    model = orchestrator(monkeypatch, [AIMessage("Dạ vâng ạ.")])
    entered = asyncio.Event()

    async def before_transaction(*args, **kwargs):
        entered.set()
        await asyncio.Future()

    with MongoClient(TEST_MONGO_URI) as first_client:
        checkpoint.set_checkpointer(MongoDBSaver(first_client, db_name=TEST_DB_NAME, serde=checkpoint.make_serde()))
        first = completed(await keyed(test_db, user, "Chào", "open"))
        scope = {"thread_id": first["thread_id"], "interrupt_id": first["interrupt"]["id"]}
        action = run_module.ResumeAction("approve")
        with monkeypatch.context() as patch:
            patch.setattr(graph, "decide_and_advance", before_transaction)
            request = asyncio.create_task(keyed(test_db, user, action, "press", **scope))
            await asyncio.wait_for(entered.wait(), 5)
            row = await test_db.salon_turns.find_one({"client_message_id": "press"})
            run_module._RUNNING[row["turn_id"]].task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await request

    with MongoClient(TEST_MONGO_URI) as restarted:
        checkpoint.set_checkpointer(MongoDBSaver(restarted, db_name=TEST_DB_NAME, serde=checkpoint.make_serde()))
        turn = run_module._build_turn(test_db, user, TurnLedger(test_db), row)
        cut = await turn.agent.aget_state(turn.config)
        assert cut.next == ("decision",) and not cut.interrupts
        assert cut.values["decision_target"] == row["execution_proposal_id"] == str(proposal.id)
        assert (await test_db.proposals.find_one({"_id": proposal.id}))["status"] == "pending"
        assert (await keyed(test_db, user, action, "different", **scope))[-1].data["code"] == "stale"
        assert await test_db.appointments.count_documents({}) == 0
        first_retry, second_retry = await asyncio.gather(*(keyed(test_db, user, action, "press", **scope) for _ in range(2)))
        done = completed(first_retry)
        assert completed(second_retry) == done
        assert done["turn_id"] == row["turn_id"] and done["interrupt"] is None
        assert (await test_db.salon_turns.find_one({"turn_id": row["turn_id"]}))["asked_at"] == row["asked_at"]
        messages = (await turn.agent.aget_state(turn.config)).values["messages"]
        assert sum(m.id == f"turn-{row['turn_id']}" for m in messages) == 1
        assert messages[-1].text == done["answer"] and "đặt xong" in done["answer"]
        assert await test_db.appointments.count_documents({}) == 1
        assert await test_db.salon_turns.count_documents({"decision.outcome": "approved"}) == 1
        assert await test_db.rate_limits.count_documents({"key": f"chat:user:{user.id}"}) == 1
        assert len((await test_db.conversation_days.find_one({}))["messages"]) == 4 and len(model.calls) == 1


@pytest.fixture
def restart_mongo_saver():
    from langgraph.checkpoint.mongodb import MongoDBSaver
    from pymongo import MongoClient

    from tests.conftest import TEST_DB_NAME, TEST_MONGO_URI

    clients = []
    def restart():
        if clients:
            clients[-1].close()
        client = MongoClient(TEST_MONGO_URI)
        clients.append(client)
        checkpoint.set_checkpointer(MongoDBSaver(client, db_name=TEST_DB_NAME, serde=checkpoint.make_serde()))
    restart()
    yield restart
    clients[-1].close()


@pytest.mark.parametrize("decision", [False, True])
async def test_unpublished_result_keeps_original_pause_after_a_later_turn(
        test_db, monkeypatch, decision, restart_mongo_saver):
    await default_hours(test_db)
    user = await a_user(test_db)
    if decision:
        model, first = await open_two_bookings(test_db, user, monkeypatch)
        request = run_module.ResumeAction("approve")
        scope = {"thread_id": first["thread_id"], "interrupt_id": first["interrupt"]["id"]}
    else:
        await a_proposal(test_db, user)
        opened = await run_module.open_booking_thread(test_db, user)
        await keyed(test_db, user, run_module.ResumeAction("change_time"), "retime",
                    thread_id=opened["thread_id"], interrupt_id=opened["interrupt"]["id"])
        model = orchestrator(monkeypatch, [
            tool_call("appointment_task", {"request": "Hold 3pm tomorrow", "purpose": "book"}),
            tool_call("propose_book", {"start_at": ISO15, "service_ids": []}),
            AIMessage(f"Dạ em đã tạo đề xuất đặt lịch {L15} để chị xác nhận ạ."),
            AIMessage("Dạ vâng ạ."),
        ])
        subagents(monkeypatch, [
            tool_call("parse_time", {
                "date_kind": "relative_day", "relative_day": "tomorrow",
                "hour": 3, "part_of_day": "chieu", "purpose": "booking_slot",
            }),
            tool_call("hold_slot", {"iso": ISO15}),
            result(status="ok"),
        ])
        request = "Tin A"
        scope = {"thread_id": opened["thread_id"]}
    expected = {}

    async def disconnect(self, turn_id, payload, **kwargs):
        expected.update(payload)
        raise asyncio.CancelledError()

    with monkeypatch.context() as patch:
        patch.setattr(TurnLedger, "complete", disconnect)
        with pytest.raises(asyncio.CancelledError):
            await keyed(test_db, user, request, "lost-publish", **scope)
    restart_mongo_saver()
    second_gate = expected["interrupt"]["id"]
    await test_db.proposals.update_one({"status": "pending"}, {"$set": {"status": "expired"}})
    if decision:
        model.replies.append(AIMessage("Dạ vâng ạ."))
    third = completed(await keyed(test_db, user, "Tin B", "later", thread_id=scope["thread_id"]))
    assert third["interrupt"] is None
    retry = completed(await keyed(test_db, user, request, "lost-publish", **scope))
    assert retry == expected and retry["interrupt"]["id"] == second_gate
    assert await keyed(test_db, user, request, "lost-publish", **scope) == [AgentEvent("complete", expected)]
    assert await test_db.salon_turns.count_documents({"decision.outcome": "approved"}) == int(decision)


async def test_superseded_ordinary_retry_cannot_consume_later_gate(test_db, monkeypatch):
    await default_hours(test_db)
    user = await a_user(test_db)
    model = orchestrator(monkeypatch, [Hang(), AIMessage("Dạ vâng ạ.")])
    old = asyncio.create_task(keyed(test_db, user, "Tin cũ", "old"))
    await wait_until(lambda: bool(model.calls))
    proposal = await a_proposal(test_db, user)
    new = completed(await keyed(test_db, user, "Tin mới", "new"))
    with pytest.raises(asyncio.CancelledError):
        await old
    assert new["interrupt"]["value"]["proposal_id"] == str(proposal.id)
    stale = await keyed(test_db, user, "Tin cũ", "old")
    assert stale[-1].data["code"] == "stale"
    row = await test_db.salon_turns.find_one({"client_message_id": "new"})
    turn = run_module._build_turn(test_db, user, TurnLedger(test_db), row)
    assert run_module.current_interrupt(await turn.agent.aget_state(turn.config)) == new["interrupt"]
    assert len(model.calls) == 2 and await test_db.salon_turns.count_documents({"decision.outcome": {"$exists": True}}) == 0


async def test_exact_recovered_text_retries_its_consumed_execution_gate(test_db, monkeypatch):
    await default_hours(test_db)
    user = await a_user(test_db)
    proposal = await a_proposal(test_db, user)
    model = orchestrator(monkeypatch, [Hang(), Hang(), AIMessage("Dạ vâng ạ.")])
    older = asyncio.create_task(keyed(test_db, user, "Trước", "older", thread_id=proposal.thread_id))
    await wait_until(lambda: len(model.calls) == 1)
    new = asyncio.create_task(keyed(test_db, user, "Sau", "new", thread_id=proposal.thread_id))
    await wait_until(lambda: len(model.calls) == 2)
    with pytest.raises(asyncio.CancelledError):
        await older
    new.cancel()
    with pytest.raises(asyncio.CancelledError):
        await new
    row = await test_db.salon_turns.find_one({"client_message_id": "new"})
    assert row["execution_interrupt_id"]
    done = completed(await keyed(test_db, user, "Sau", "new", thread_id=proposal.thread_id))
    assert done["turn_id"] == row["turn_id"] and done["interrupt"]["id"] != row["execution_interrupt_id"]
    assert [m.text for m in await thread_messages(test_db, user) if isinstance(m, HumanMessage)] == ["Trước", "Sau"]
    assert await test_db.rate_limits.count_documents({"key": f"chat:user:{user.id}"}) == 2


@pytest.mark.parametrize("implicit_first", [True, False])
async def test_native_replay_precedes_an_unrelated_implicit_binding(test_db, monkeypatch, implicit_first):
    from app.repositories.conversation_thread import ConversationThreadRepository
    await default_hours(test_db)
    user = await a_user(test_db)
    proposal = await a_proposal(test_db, user)
    model = orchestrator(monkeypatch, [AIMessage("Dạ vâng ạ.")])
    opened = await run_module.open_booking_thread(test_db, user, thread_id=proposal.thread_id)
    scope = {"thread_id": proposal.thread_id, "interrupt_id": opened["interrupt"]["id"]}
    now = now_utc()
    second = await ConversationThreadRepository(test_db).create(user_id=str(user.id),
        day=to_local(now).date(), started_at=now, previous_id=None)
    if implicit_first:
        implicit = completed(await keyed(test_db, user, "Tin B", "m", thread_id=str(second.id)))
    native = completed(await keyed(test_db, user, run_module.ResumeAction("reject"), "m", **scope))
    if not implicit_first:
        implicit = completed(await keyed(test_db, user, "Tin B", "m", thread_id=str(second.id)))
    assert native["turn_id"] != implicit["turn_id"]
    assert await keyed(test_db, user, run_module.ResumeAction("reject"), "m", **scope) == [AgentEvent("complete", native)]
    assert await keyed(test_db, user, "Tin B", "m", thread_id=str(second.id)) == [AgentEvent("complete", implicit)]
    assert len(model.calls) == 1


async def test_denied_turns_do_not_extend_carryover_or_claim_consolidation(test_db, monkeypatch):
    from bson import ObjectId
    await default_hours(test_db)
    user = await a_user(test_db)
    model = orchestrator(monkeypatch, [AIMessage("Dạ vâng ạ."), AIMessage("Dạ vâng ạ.")])
    day = to_local(now_utc()).date() - timedelta(days=1)
    clock = [_vn(day, 23, 40)]
    monkeypatch.setattr(run_module, "now_ms", lambda: clock[0])
    previous = completed(await keyed(test_db, user, "Hôm qua", "yesterday"))
    seen = []
    async def memory(*args, previous_thread_id, **kwargs):
        seen.append(previous_thread_id)
    monkeypatch.setattr(run_module, "consolidate_memory", memory)
    monkeypatch.setattr(settings, "chat_max_per_hour", 1)
    for minute, key in [(9, "carry"), (9, "carry"), (20, "new"), (20, "new")]:
        clock[0] = _vn(day + timedelta(days=1), 0, minute)
        assert (await keyed(test_db, user, "Bị chặn", key))[-1].data["code"] == "rate_limited"
    original = await test_db.conversation_threads.find_one({"_id": ObjectId(previous["thread_id"])})
    assert original["last_turn_at"] == _vn(day, 23, 40)
    assert seen == [] and await test_db.conversation_threads.count_documents({}) == 1
    monkeypatch.setattr(settings, "chat_max_per_hour", 2)
    new = completed(await keyed(test_db, user, "Chào", "accepted"))
    assert new["thread_id"] != previous["thread_id"] and seen == [previous["thread_id"]]
    assert len(model.calls) == 2 and await test_db.conversation_threads.count_documents({}) == 2


async def test_late_retry_cannot_cancel_writer_that_started_during_quota(test_db, monkeypatch):
    from app.services.rate_limit import RateLimitService

    await default_hours(test_db)
    user = await a_user(test_db)
    model = orchestrator(monkeypatch, [AIMessage("Dạ vâng ạ."), Hang(), AIMessage("Dạ em nghe ạ.")])
    intro = completed(await keyed(test_db, user, "Chào", "intro"))
    interrupted = asyncio.create_task(keyed(test_db, user, "Tin cũ", "old"))
    await wait_until(lambda: len(model.calls) == 2)
    interrupted.cancel()
    with pytest.raises(asyncio.CancelledError):
        await interrupted
    old = await test_db.salon_turns.find_one({"client_message_id": "old"})

    quota_entered, release_retry = asyncio.Event(), asyncio.Event()
    writer_entered, release_writer = asyncio.Event(), asyncio.Event()
    admit = RateLimitService.check_and_hit
    respond = type(model)._anext

    async def held_admission(service, *args, **kwargs):
        await admit(service, *args, **kwargs)
        if kwargs.get("turn_id") == old["turn_id"]:
            quota_entered.set()
            await release_retry.wait()

    async def held_reply(self, messages):
        writer_entered.set()
        await release_writer.wait()
        return await respond(self, messages)

    monkeypatch.setattr(RateLimitService, "check_and_hit", held_admission)
    monkeypatch.setattr(type(model), "_anext", held_reply)
    retry = asyncio.create_task(keyed(test_db, user, "Tin cũ", "old"))
    await asyncio.wait_for(quota_entered.wait(), 5)
    writer = asyncio.create_task(keyed(test_db, user, "Tin mới", "new"))
    try:
        await asyncio.wait_for(writer_entered.wait(), 5)
        assert await keyed(test_db, user, "Chào", "intro") == [AgentEvent("complete", intro)]
        release_retry.set()
        result = await asyncio.wait_for(retry, 5)
        assert result[-1].data.get("code") == "stale"
        release_writer.set()
        assert completed(await writer)["answer"] == "Dạ em nghe ạ."
    finally:
        release_retry.set()
        release_writer.set()
        await asyncio.gather(retry, writer, return_exceptions=True)

    messages = await thread_messages(test_db, user)
    assert [m.text for m in messages if isinstance(m, HumanMessage)] == ["Chào", "Tin cũ", "Tin mới"]
    assert len(model.calls) == 3
    history = (await test_db.conversation_days.find_one({}))["messages"]
    assert [m["content"] for m in history if m["role"] == "user"] == ["Chào", "Tin mới"]
    assert await test_db.rate_limits.count_documents({"key": f"chat:user:{user.id}"}) == 3


@pytest.mark.parametrize("question", ["Chào em", "legacy-button"])
async def test_migrated_proposal_first_request_binds_gate_from_legacy_checkpoint(
    test_db, monkeypatch, question,
):
    from langgraph.graph import END, START, StateGraph
    from typing_extensions import TypedDict

    from scripts.migrate_booking_proposals import migrate

    class Historical(TypedDict):
        messages: list
        turn_facts: list
        booking_folded: dict
        announced_turn_ids: list

    await default_hours(test_db)
    user = await a_user(test_db)
    proposal = await a_proposal(test_db, user)
    thread_id = proposal.thread_id
    await test_db.proposals.update_one({"_id": proposal.id}, {"$unset": {
        "thread_id": "", "assembly_key": "", "recovery": "", "intent_id": ""}})
    await test_db.salon_turns.insert_one({"user_id": str(user.id), "thread_id": thread_id,
        "facts": [{"kind": "proposal", "proposal_id": str(proposal.id)}]})
    graph = StateGraph(Historical)
    graph.add_node("legacy", lambda _: {})
    graph.add_edge(START, "legacy")
    graph.add_edge("legacy", END)
    config = {"configurable": {"thread_id": thread_id}}
    old = graph.compile(checkpointer=checkpoint.get_checkpointer())
    await old.ainvoke({"messages": [HumanMessage("Chào tiệm", id="historical"),
                                    AIMessage("Dạ chào chị", id="old-reply")],
                       "turn_facts": [{"kind": "obsolete"}], "booking_folded": {"held": "bad"},
                       "announced_turn_ids": ["other-thread"]}, config)
    await migrate(test_db, apply=True)
    button = question == "legacy-button"
    model = orchestrator(monkeypatch, [] if button else [AIMessage("Dạ em chào chị.")])
    request = ButtonReply(str(proposal.id), "no") if button else question
    done = completed(await keyed(test_db, user, request, "first", thread_id=thread_id))
    record = await test_db.salon_turns.find_one({"turn_id": done["turn_id"]})
    assert record["dispatch_mode"] == "resume"
    assert record["execution_proposal_id"] == str(proposal.id) and record["bound_interrupt_id"]
    assert len(model.calls) == (0 if button else 1)
    assert (await test_db.proposals.find_one({"_id": proposal.id}))["status"] == (
        "rejected" if button else "pending")
    assert not await test_db.appointments.count_documents({})
    messages = await thread_messages(test_db, user)
    assert [m.content for m in messages if isinstance(m, HumanMessage)] == [
        "Chào tiệm", "Từ chối" if button else question]
    assert await keyed(test_db, user, request, "first", thread_id=thread_id) == [AgentEvent("complete", done)]


async def test_replay_decision_stays_in_original_thread_after_different_thread_reply(test_db, monkeypatch):
    from app.repositories.conversation_thread import ConversationThreadRepository

    await default_hours(test_db)
    user = await a_user(test_db)
    proposal = await a_proposal(test_db, user)
    model = orchestrator(monkeypatch, [AIMessage("Dạ em chào chị Lan.")])
    press = ButtonReply(str(proposal.id), "yes")
    scope = {"thread_id": proposal.thread_id}
    receipt = completed(await keyed(test_db, user, press, "confirmed", **scope))
    assert "đặt xong" in receipt["answer"]
    await test_db.salon_turns.update_one({"turn_id": receipt["turn_id"]}, {"$set": {"announced": False}})
    now = now_utc()
    other = await ConversationThreadRepository(test_db).create(
        user_id=str(user.id), day=to_local(now).date(), started_at=now, previous_id=None)
    separate = completed(await keyed(test_db, user, "Chào", "other", thread_id=str(other.id)))
    assert separate["answer"] == "Dạ em chào chị Lan."
    assert separate["proposal"] is separate["interrupt"] is None
    assert await keyed(test_db, user, press, "confirmed", **scope) == [AgentEvent("complete", receipt)]
    assert len(model.calls) == 1
    assert await test_db.salon_turns.count_documents({"decision.outcome": "approved"}) == 1
    assert await test_db.appointments.count_documents({"status": "booked"}) == 1


async def test_collecting_intent_survives_a_mongo_saver_restart(test_db, monkeypatch):
    from langgraph.checkpoint.mongodb import MongoDBSaver
    from pymongo import MongoClient

    from tests.conftest import TEST_DB_NAME, TEST_MONGO_URI

    await default_hours(test_db)
    await block_15(test_db)
    user = await a_user(test_db)
    orchestrator(monkeypatch, [
        tool_call("appointment_task", BOOK_15), AIMessage(ASK_OTHER_TIME_TEXT),
        tool_call("appointment_task", {"request": "HOLD exact requested slot at 4pm.", "purpose": "book"}),
        tool_call("propose_book", {"start_at": ISO16, "service_ids": []}),
        AIMessage(OFFER_16_TEXT),
    ])
    subagents(monkeypatch, need_info_15() + [
        tool_call("parse_time", {
            "date_kind": "none", "hour": 4, "part_of_day": "chieu", "purpose": "booking_slot",
        }),
        tool_call("hold_slot", {"iso": ISO16}), result(status="ok"),
    ])
    with MongoClient(TEST_MONGO_URI) as first:
        checkpoint.set_checkpointer(MongoDBSaver(first, db_name=TEST_DB_NAME, serde=checkpoint.make_serde()))
        assert completed(await turn(test_db, user, "đặt cho chị 3 giờ chiều mai"))["proposal"] is None
    with MongoClient(TEST_MONGO_URI) as restarted:
        checkpoint.set_checkpointer(MongoDBSaver(restarted, db_name=TEST_DB_NAME, serde=checkpoint.make_serde()))
        done = completed(await turn(test_db, user, "4 giờ chiều đi em"))
        assert done["proposal"]["when_spoken"] == S16
        assert done["interrupt"]["value"]["proposal_id"] == done["proposal"]["id"]


@pytest.mark.parametrize("first_input", ["text", "legacy-button"])
async def test_authenticated_open_races_first_input_on_same_gate(test_db, monkeypatch, first_input):
    from langgraph.graph.state import CompiledStateGraph

    from app.realtime.socketio_service import SocketIOService

    await default_hours(test_db)
    owner = await a_user(test_db)
    other = await a_user(test_db, phone="0987654321")
    p = await a_proposal(test_db, owner)
    await test_db.proposals.update_one({"_id": p.id}, {"$unset": {"assembly_key": "", "recovery": "", "intent_id": ""}})
    svc = SocketIOService(test_db)
    svc.sid_to_session = {"owner-sid": session_for(owner), "other-sid": session_for(other)}
    open_thread = svc.sio.handlers["/"]["open_thread"]
    assert (await open_thread("unconnected", {}))["error"] == "unauthorized"
    assert (await open_thread("other-sid", {"thread_id": p.thread_id}))["error"] == "invalid_thread"
    assert (await open_thread("other-sid", {}))["thread_id"] is None
    assert await test_db.conversation_threads.count_documents({}) == 1
    before = await test_db.conversation_threads.find_one({})
    model = orchestrator(monkeypatch, [RuntimeError("model must not run")])
    original = CompiledStateGraph.ainvoke
    started, release = asyncio.Event(), asyncio.Event()

    async def pause_prepare(self, input, *args, **kwargs):
        if input == {"prepare_only": True}:
            started.set()
            await release.wait()
        return await original(self, input, *args, **kwargs)

    monkeypatch.setattr(CompiledStateGraph, "ainvoke", pause_prepare)
    opening = asyncio.create_task(open_thread("owner-sid", {}))
    await asyncio.wait_for(started.wait(), 5)
    assert not model.calls
    assert before == await test_db.conversation_threads.find_one({})
    for name in ("salon_turns", "conversation_days", "rate_limits", "appointments"):
        assert not await test_db[name].count_documents({})
    repeat = asyncio.create_task(open_thread("owner-sid", {"thread_id": p.thread_id}))
    request = "Chào em" if first_input == "text" else ButtonReply(str(p.id), "no")
    write = asyncio.create_task(keyed(test_db, owner, request, "simultaneous-first"))
    try:
        await wait_until(lambda: bool(run_module._RUNNING))
    finally:
        release.set()
    opened, reopened, events = await asyncio.gather(opening, repeat, write)
    assert opened == reopened
    assert opened["thread_id"] == p.thread_id and opened["proposal"]["id"] == str(p.id)
    gate = opened["interrupt"]
    assert gate["value"]["proposal_id"] == str(p.id)
    record, = await ledger_rows(test_db, owner)
    done = completed(events)
    if first_input == "text":
        assert "bấm một nút trên thẻ" in done["answer"]
        assert done["interrupt"] == gate
        assert await test_db.rate_limits.count_documents({"key": f"chat:user:{owner.id}"}) == 0
    else:
        assert record["bound_interrupt_id"] == gate["id"] and record["dispatch_mode"] == "resume"
        assert [m.content for m in await thread_messages(test_db, owner) if isinstance(m, HumanMessage)] == ["Từ chối"]
        assert done["interrupt"] is None
    assert not model.calls
    assert not await test_db.appointments.count_documents({})


async def test_authenticated_open_only_prepares_migrated_interrupt(test_db, monkeypatch):
    from app.realtime.socketio_service import SocketIOService

    await default_hours(test_db)
    user = await a_user(test_db)
    p = await a_proposal(test_db, user)
    await test_db.proposals.update_one({"_id": p.id}, {"$unset": {"assembly_key": "", "recovery": "", "intent_id": ""}})
    model = orchestrator(monkeypatch, [])
    svc = SocketIOService(test_db)
    svc.sid_to_session = {"s": session_for(user)}
    op = svc.sio.handlers["/"]["open_thread"]
    before = await test_db.conversation_threads.find_one({})
    gate = await op("s", {})
    config = {"configurable": {"thread_id": p.thread_id}}
    snapshot = await checkpoint.get_checkpointer().aget_tuple(config)
    assert snapshot and gate["interrupt"]["value"]["proposal_id"] == str(p.id)
    assert not snapshot.checkpoint["channel_values"].get("messages")
    assert not snapshot.checkpoint["channel_values"].get("last_customer_at")
    assert await op("s", {}) == gate
    assert (await checkpoint.get_checkpointer().aget_tuple(config)).config == snapshot.config
    assert before == await test_db.conversation_threads.find_one({})
    for name in ("salon_turns", "conversation_days", "rate_limits", "appointments"):
        assert not await test_db[name].count_documents({})
    assert (await test_db.proposals.find_one({"_id": p.id}))["status"] == "pending"
    assert not model.calls


async def test_open_waits_for_first_writer_before_reading_its_successor_gate(test_db, monkeypatch):
    await default_hours(test_db)
    user = await a_user(test_db)
    p = await a_proposal(test_db, user)
    await test_db.proposals.update_one({"_id": p.id}, {"$unset": {"assembly_key": "", "recovery": "", "intent_id": ""}})
    model = orchestrator(monkeypatch, [AIMessage("Dạ em chào chị.")])
    started, release = asyncio.Event(), asyncio.Event()
    respond = type(model)._anext

    async def held_reply(self, messages):
        started.set()
        await release.wait()
        return await respond(self, messages)

    monkeypatch.setattr(type(model), "_anext", held_reply)
    writer = asyncio.create_task(keyed(test_db, user, "Chào em", "first-text"))
    await asyncio.wait_for(started.wait(), 5)
    opening = asyncio.create_task(run_module.open_booking_thread(test_db, user, thread_id=p.thread_id))
    waiting = asyncio.Event()
    wait = asyncio.wait

    async def observe_open(tasks, *args, **kwargs):
        if asyncio.current_task() == opening:
            waiting.set()
        return await wait(tasks, *args, **kwargs)

    monkeypatch.setattr(asyncio, "wait", observe_open)
    try:
        await asyncio.wait_for(waiting.wait(), 5)
        assert not opening.done()
    finally:
        release.set()
    events, opened = await asyncio.gather(writer, opening)
    done = completed(events)
    assert opened["interrupt"] == done["interrupt"]
    row, = await ledger_rows(test_db, user)
    assert opened["interrupt"]["id"] != row["bound_interrupt_id"]
    assert len(model.calls) == 1


@pytest.mark.parametrize("protected", [False, True], ids=["typed", "button"])
async def test_open_does_not_block_a_later_writers_supersede(test_db, monkeypatch, protected):
    await default_hours(test_db)
    user = await a_user(test_db)
    p = await a_proposal(test_db, user)
    await test_db.proposals.update_one({"_id": p.id}, {"$unset": {"assembly_key": "", "intent_id": "", "recovery": ""}})
    orchestrator(monkeypatch, [AIMessage("Dạ em nghe ạ.")])
    started_a, release_a = asyncio.Event(), asyncio.Event()
    open_waiting, b_waiting = asyncio.Event(), asyncio.Event()
    graph_turn = run_module._graph_turn
    original_wait = asyncio.wait
    owner_a = None

    async def hold_a(turn, record, events):
        nonlocal owner_a
        if record["client_message_id"] == "A":
            owner_a = asyncio.current_task()
            started_a.set()
            await release_a.wait()
        return await graph_turn(turn, record, events)

    async def observe_wait(tasks, *args, **kwargs):
        if owner_a in tasks:
            if asyncio.current_task() == opening:
                open_waiting.set()
            else:
                b_waiting.set()
        return await original_wait(tasks, *args, **kwargs)

    monkeypatch.setattr(run_module, "_graph_turn", hold_a)
    question = ButtonReply(str(p.id), "no") if protected else "Tin A"
    first = asyncio.create_task(keyed(test_db, user, question, "A", thread_id=p.thread_id))
    await asyncio.wait_for(started_a.wait(), 5)
    opening = asyncio.create_task(run_module.open_booking_thread(test_db, user, thread_id=p.thread_id))
    monkeypatch.setattr(asyncio, "wait", observe_wait)
    await asyncio.wait_for(open_waiting.wait(), 5)
    second = asyncio.create_task(keyed(test_db, user, "Tin B", "B", thread_id=p.thread_id))
    try:
        await asyncio.wait_for(b_waiting.wait(), 3)
        assert owner_a.cancelling() == int(not protected)
    finally:
        release_a.set()
        first_events, opened, second_events = await asyncio.gather(first, opening, second, return_exceptions=True)

    if protected:
        assert completed(first_events)["interrupt"] is None
    else:
        assert isinstance(first_events, asyncio.CancelledError)
    assert opened["interrupt"] == completed(second_events)["interrupt"]
    assert (await test_db.proposals.find_one({"_id": p.id}))["status"] == ("rejected" if protected else "pending")


async def test_composer_lock_refuses_typed_message_without_consuming_interrupt_or_charging_quota(test_db, monkeypatch):
    await default_hours(test_db)
    user = await a_user(test_db)
    proposal = await a_proposal(test_db, user)
    opened = await run_module.open_booking_thread(test_db, user, thread_id=proposal.thread_id)
    assert opened["interrupt"] is not None

    model = orchestrator(monkeypatch, [RuntimeError("orchestrator must not run while locked")])
    events = await keyed(
        test_db,
        user,
        "em ơi mấy giờ đóng cửa",
        "locked-msg",
        thread_id=proposal.thread_id,
        interrupt_id=opened["interrupt"]["id"],
    )

    assert [e.type for e in events] == ["turn_started", "complete"]
    done = completed(events)
    assert "bấm một nút trên thẻ" in done["answer"]
    assert done["interrupt"] == opened["interrupt"]
    assert done["proposal"]["expires_at"] == opened["proposal"]["expires_at"]
    assert model.calls == []
    assert await test_db.rate_limits.count_documents({"key": f"chat:user:{user.id}"}) == 0

    approved = completed(await keyed(
        test_db,
        user,
        run_module.ResumeAction("approve"),
        "approve-after-lock",
        thread_id=proposal.thread_id,
        interrupt_id=opened["interrupt"]["id"],
    ))
    assert "đặt xong" in approved["answer"]
    assert await booked_starts(test_db, user) == [tomorrow_at(15)]


async def test_propose_marks_running_turn_protected_synchronously(test_db, monkeypatch):
    from app.agents.salon.orchestrator import tools as tools_module

    await default_hours(test_db)
    user = await a_user(test_db)
    slot_iso = ISO15
    model = scripted([
        tool_call("appointment_task", {"request": "Hold 3pm tomorrow", "purpose": "book"}),
        tool_call("propose_book", {"start_at": slot_iso, "service_ids": []}),
        AIMessage("Dạ em đã tạo đề xuất đặt lịch lúc 3 giờ chiều mai để chị xác nhận ạ."),
    ], tags=("orchestrate",))
    monkeypatch.setattr(agent_module, "build_chat_model", lambda **kwargs: model)
    subagents(monkeypatch, [
        tool_call("parse_time", {
            "date_kind": "relative_day", "relative_day": "tomorrow",
            "hour": 3, "part_of_day": "chieu", "purpose": "booking_slot",
        }),
        tool_call("hold_slot", {"iso": slot_iso}),
        result(status="ok"),
    ])

    observed_protected: list[bool] = []
    real_submit = tools_module.submit_proposal

    async def spy_submit(*args, **kwargs):
        running = run_module._ACTIVE_TURNS[kwargs["thread_id"]]
        observed_protected.append(running.protected)
        return await real_submit(*args, **kwargs)

    monkeypatch.setattr(tools_module, "submit_proposal", spy_submit)
    events = await turn(test_db, user, "Đặt cho chị 3 giờ chiều mai")
    assert completed(events)["proposal"] is not None
    assert observed_protected == [True]


async def test_open_gate_builds_interrupt_for_proposal_with_assembly_key(test_db):
    await default_hours(test_db)
    user = await a_user(test_db)
    proposal = await a_proposal(test_db, user)
    assert proposal.assembly_key is not None

    opened = await run_module.open_booking_thread(test_db, user, thread_id=proposal.thread_id)
    assert opened["interrupt"] is not None
    assert opened["interrupt"]["value"]["proposal_id"] == str(proposal.id)
    assert opened["proposal"]["id"] == str(proposal.id)


async def test_checkpoint_answer_recovers_persisted_promotion_failures(test_db, monkeypatch):
    from app.agents.salon.orchestrator import decide as decide_module
    from app.services.conversation_thread import ConversationThreadService
    from app.services.proposal import ProposalService
    from app.services.proposal_validator import ProposalValidator
    from tests.salon.subagents import seed_services

    await default_hours(test_db)
    ids = await seed_services(test_db)
    user = await a_user(test_db)
    a_block = await AppointmentService(test_db).create(user, tomorrow_at(10), None, service_ids=[ids["Sơn gel"]])
    a_move = await AppointmentService(test_db).create(user, tomorrow_at(14), None, service_ids=[ids["Sơn gel"]])

    now = now_utc()
    thread, _ = await ConversationThreadService(test_db).current(str(user.id), now)
    thread_id = str(thread.id)
    req1 = {
        "intent_id": "can-1",
        "kind": "cancel",
        "service_ids": [],
        "service_wanted": False,
        "day": {"iso": to_local(tomorrow_at(10)).date().isoformat(), "spoken": "ngày mai"},
        "held": None,
        "target_id": str(a_block.id),
        "previous_at": moment(a_block.start_at),
        "asks": [],
        "opened_turn_id": "seed",
        "progress_turn_id": "seed",
        "expires_at": (now + timedelta(minutes=30)).isoformat(),
    }
    req2 = {
        "intent_id": "mv-2",
        "kind": "move",
        "service_ids": [],
        "service_wanted": False,
        "day": {"iso": to_local(tomorrow_at(10)).date().isoformat(), "spoken": "ngày mai"},
        "held": moment(tomorrow_at(10)),
        "target_id": str(a_move.id),
        "previous_at": moment(a_move.start_at),
        "asks": [],
        "opened_turn_id": "seed",
        "progress_turn_id": "seed",
        "expires_at": (now + timedelta(minutes=30)).isoformat(),
    }
    validated = await ProposalValidator(test_db).validate(user, req1, asked_at=now)
    assert validated["status"] == "valid", validated
    await ProposalService(test_db).create_from_intent(
        user,
        thread_id=thread_id,
        intent=req1,
        validated=validated,
        recovery={"request": {**req1, "next_requests": [req2]}, "commit_turn_id": "seed", "dropped_reported": False},
        asked_at=now,
    )
    await asyncio.sleep(0.01)
    holder = context_module.SnapshotHolder(test_db, user, asked_at=now, thread_id=thread_id, turn_id="prep")
    graph = run_module.build_salon_graph(test_db, user, holder)
    cfg = {"configurable": {"thread_id": thread_id}}
    ctx = run_module.SalonContext(str(user.id), "prep", thread_id, now, "", None)
    await graph.ainvoke({"prepare_only": True}, cfg, context=ctx)
    gate = run_module.current_interrupt(await graph.aget_state(cfg))
    assert gate is not None

    committed = asyncio.Event()
    real_apply = decide_module.apply_decision

    async def crash_after_commit(*args, **kwargs):
        out = await real_apply(*args, **kwargs)
        committed.set()
        await asyncio.Future()
        return out

    action = run_module.ResumeAction("reject")
    scope = {"thread_id": thread_id, "interrupt_id": gate["id"]}
    with monkeypatch.context() as patch_ctx:
        patch_ctx.setattr(decide_module, "apply_decision", crash_after_commit)
        req = asyncio.create_task(keyed(test_db, user, action, "reject-crash", **scope))
        await asyncio.wait_for(committed.wait(), 5)
        row = await test_db.salon_turns.find_one({"client_message_id": "reject-crash"})
        run_module._RUNNING[row["turn_id"]].task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await req

    done = completed(await keyed(test_db, user, action, "reject-crash", **scope))
    assert "chưa làm được" in done["answer"] and "còn trống" in done["answer"]


async def test_post_publish_marks_dropped_proposals_reported(test_db, monkeypatch):
    from app.models.proposal import RetimeRevisionDoc
    from app.repositories.proposal import ProposalRepository
    from app.services.conversation_thread import ConversationThreadService

    await default_hours(test_db)
    ids = await seed_mock_catalogue(test_db)
    user = await a_user(test_db)
    thread, _ = await ConversationThreadService(test_db).current(str(user.id), now_utc())
    thread_id = str(thread.id)
    start = tomorrow_at(15)
    exp = await ProposalRepository(test_db).insert(
        {
            "intent_id": "p-exp-drop",
            "assembly_key": "k-exp-drop",
            "kind": "book",
            "start_at": start,
            "duration_minutes": 45,
            "service_ids": [ids["Sơn gel"]],
            "status": "expired",
            "expires_at": now_utc() - timedelta(minutes=1),
            "recovery": {
                "request": {
                    "intent_id": "p-exp-drop",
                    "kind": "book",
                    "service_ids": [ids["Sơn gel"]],
                    "held": {"iso": start.isoformat(), "spoken": "3 giờ chiều mai"},
                    "next_requests": [{
                        "intent_id": "q-exp-drop",
                        "kind": "book",
                        "service_ids": [ids["Sơn gel"]],
                        "held": {"iso": tomorrow_at(16).isoformat(), "spoken": "4 giờ chiều mai"},
                    }],
                },
                "commit_turn_id": "old-turn",
                "dropped_reported": False,
            },
        },
        user_id=str(user.id),
        thread_id=thread_id,
        now=now_utc() - timedelta(minutes=20),
    )
    exp_retime = await ProposalRepository(test_db).insert(
        {
            "intent_id": "p-exp-retime",
            "assembly_key": "k-exp-retime",
            "kind": "book",
            "start_at": start,
            "duration_minutes": 45,
            "service_ids": [ids["Sơn gel"]],
            "status": "superseded",
            "expires_at": now_utc() - timedelta(minutes=5),
            "retime_revision": RetimeRevisionDoc(
                kind="book",
                day=to_local(start).date().isoformat(),
                day_spoken="ngày mai",
                service_ids=[ids["Sơn gel"]],
                source_proposal_id="p-old-src",
                expires_at=now_utc() - timedelta(seconds=30),
            ).model_dump(),
        },
        user_id=str(user.id),
        thread_id=thread_id,
        now=now_utc() - timedelta(minutes=25),
    )

    model = scripted([AIMessage("Dạ em chào chị ạ."), AIMessage("Dạ vâng ạ.")], tags=("orchestrate",))
    monkeypatch.setattr(agent_module, "build_chat_model", lambda **kwargs: model)

    first = completed(await keyed(test_db, user, "Chào em", "msg-1", thread_id=thread_id))
    assert "chưa làm" in first["answer"]
    saved_exp = await test_db.proposals.find_one({"_id": exp.id})
    saved_retime = await test_db.proposals.find_one({"_id": exp_retime.id})
    assert saved_exp["recovery"]["dropped_reported"] is True
    assert saved_retime["retime_revision"]["dropped_reported"] is True

    second = completed(await keyed(test_db, user, "Tiệm mở cửa không?", "msg-2", thread_id=thread_id))
    assert "chưa làm" not in second["answer"]


async def test_unpublished_typed_recovery_marks_dropped_proposals_reported(
    test_db, monkeypatch, restart_mongo_saver,
):
    from app.repositories.proposal import ProposalRepository
    from app.services.conversation_thread import ConversationThreadService

    await default_hours(test_db)
    ids = await seed_mock_catalogue(test_db)
    user = await a_user(test_db)
    thread, _ = await ConversationThreadService(test_db).current(str(user.id), now_utc())
    thread_id = str(thread.id)
    start = tomorrow_at(15)
    exp = await ProposalRepository(test_db).insert(
        {
            "intent_id": "p-exp-unpub",
            "assembly_key": "k-exp-unpub",
            "kind": "book",
            "start_at": start,
            "duration_minutes": 45,
            "service_ids": [ids["Sơn gel"]],
            "status": "expired",
            "expires_at": now_utc() - timedelta(minutes=1),
            "recovery": {
                "request": {
                    "intent_id": "p-exp-unpub",
                    "kind": "book",
                    "service_ids": [ids["Sơn gel"]],
                    "held": {"iso": start.isoformat(), "spoken": "3 giờ chiều mai"},
                    "next_requests": [{
                        "intent_id": "q-exp-unpub",
                        "kind": "book",
                        "service_ids": [ids["Sơn gel"]],
                        "held": {"iso": tomorrow_at(16).isoformat(), "spoken": "4 giờ chiều mai"},
                    }],
                },
                "commit_turn_id": "old-turn",
                "previous_digest": None,
                "dropped_reported": False,
            },
        },
        user_id=str(user.id),
        thread_id=thread_id,
        now=now_utc() - timedelta(minutes=20),
    )

    model = orchestrator(monkeypatch, [AIMessage("Dạ em chào chị ạ."), AIMessage("Dạ vâng ạ.")])
    expected = {}

    async def disconnect(self, turn_id, payload, **kwargs):
        expected.update(payload)
        raise asyncio.CancelledError()

    with monkeypatch.context() as patch:
        patch.setattr(TurnLedger, "complete", disconnect)
        with pytest.raises(asyncio.CancelledError):
            await keyed(test_db, user, "Chào em", "msg-unpub", thread_id=thread_id)

    assert (await test_db.proposals.find_one({"_id": exp.id}))["recovery"]["dropped_reported"] is False
    restart_mongo_saver()

    recovered = completed(await keyed(test_db, user, "Chào em", "msg-unpub", thread_id=thread_id))
    assert recovered == expected and "chưa làm" in recovered["answer"]
    assert len(model.calls) == 1
    assert (await test_db.proposals.find_one({"_id": exp.id}))["recovery"]["dropped_reported"] is True

    follow_up = completed(await keyed(test_db, user, "Tiệm mở cửa không?", "msg-after", thread_id=thread_id))
    assert "chưa làm" not in follow_up["answer"]


# ---------------------------------------------------------------------------
# Streaming events (`token`, `status`, `stream_reset`), fan-out & reconnect
# ---------------------------------------------------------------------------


def _synthetic_turn(raw_events: list[dict]):
    from types import SimpleNamespace

    class _FakeAgent:
        async def astream_events(self, graph_input, config=None, context=None, version="v2", **kwargs):
            for item in raw_events:
                yield item

    return SimpleNamespace(kind="typed", agent=_FakeAgent(), config={})


async def test_stream_graph_events_emits_tokens_preserves_inner_whitespace_and_ignores_subagent_tags():
    raw_events = [
        {"event": "on_chat_model_stream", "tags": ["service"], "data": {"chunk": AIMessageChunk(content="subagent leak")}},
        {"event": "on_chat_model_stream", "tags": ["summary"], "data": {"chunk": AIMessageChunk(content="summary leak")}},
        {"event": "on_chat_model_stream", "tags": ["orchestrate"], "data": {"chunk": AIMessageChunk(content="  \n")}},
        {"event": "on_chat_model_stream", "tags": ["orchestrate"], "data": {"chunk": AIMessageChunk(content="")}},
        {"event": "on_chat_model_stream", "tags": ["orchestrate"], "data": {"chunk": AIMessageChunk(content="Dạ")}},
        {"event": "on_chat_model_stream", "tags": ["orchestrate"], "data": {"chunk": AIMessageChunk(content=" ")}},
        {"event": "on_chat_model_stream", "tags": ["orchestrate"], "data": {"chunk": AIMessageChunk(content="cô")}},
        {"event": "on_chat_model_stream", "tags": ["orchestrate"], "data": {"chunk": AIMessageChunk(content="\n")}},
        {
            "event": "on_chat_model_stream",
            "tags": ["orchestrate"],
            "data": {
                "chunk": AIMessageChunk(
                    content=[
                        {"type": "reasoning", "reasoning": "internal thought"},
                        {"type": "text", "text": "Lan"},
                    ]
                )
            },
        },
        {"event": "on_custom_event", "name": "salon_token", "data": {"text": ""}},
        {"event": "on_custom_event", "name": "salon_token", "data": {"text": "\n\nThông báo"}},
    ]

    events = [ev async for ev in stream_module.stream_graph_events(_synthetic_turn(raw_events), {}, None)]

    assert events == [
        AgentEvent("token", {"text": "Dạ"}),
        AgentEvent("token", {"text": " "}),
        AgentEvent("token", {"text": "cô"}),
        AgentEvent("token", {"text": "\n"}),
        AgentEvent("token", {"text": "Lan"}),
        AgentEvent("token", {"text": "\n\nThông báo"}),
    ]
    assert "".join(ev.data["text"] for ev in events) == "Dạ cô\nLan\n\nThông báo"


async def test_stream_graph_events_emits_status_after_tools_and_resets_on_preamble_retry_and_custom_reset():
    raw_events = [
        {"event": "on_chat_model_start", "tags": ["orchestrate"], "data": {}},
        {"event": "on_chat_model_stream", "tags": ["orchestrate"], "data": {"chunk": AIMessageChunk(content="Dạ để em")}},
        {
            "event": "on_chat_model_stream",
            "tags": ["orchestrate"],
            "data": {"chunk": AIMessageChunk(content="", tool_call_chunks=[{"name": "shop_info_task", "args": "", "id": "c1", "index": 0}])},
        },
        {"event": "on_tool_start", "name": "shop_info_task", "data": {}},
        {"event": "on_tool_end", "name": "shop_info_task", "data": {}},
        {"event": "on_chat_model_start", "tags": ["orchestrate"], "data": {}},
        {"event": "on_chat_model_stream", "tags": ["orchestrate"], "data": {"chunk": AIMessageChunk(content="Mở cửa ")}},
        {"event": "on_chat_model_start", "tags": ["orchestrate"], "data": {}},
        {"event": "on_chat_model_stream", "tags": ["orchestrate"], "data": {"chunk": AIMessageChunk(content="Nhạy cảm")}},
        {"event": "on_custom_event", "name": "salon_stream_reset", "data": {}},
        {"event": "on_custom_event", "name": "salon_stream_reset", "data": {}},
        {"event": "on_chat_model_stream", "tags": ["orchestrate"], "data": {"chunk": AIMessageChunk(content="Trước tool 2")}},
        {"event": "on_tool_start", "name": "get_shop_hours", "data": {}},
        {"event": "on_tool_end", "name": "get_shop_hours", "data": {}},
    ]

    events = [ev async for ev in stream_module.stream_graph_events(_synthetic_turn(raw_events), {}, None)]

    assert events == [
        AgentEvent("token", {"text": "Dạ để em"}),
        AgentEvent("stream_reset", {}),
        AgentEvent("tool_started", {"name": "shop_info_task", "label": TOOL_LABELS["shop_info_task"]}),
        AgentEvent("tool_finished", {"name": "shop_info_task", "label": TOOL_LABELS["shop_info_task"], "ok": True}),
        AgentEvent("status", {"label": "Đang đối chiếu dữ liệu…"}),
        AgentEvent("token", {"text": "Mở cửa "}),
        AgentEvent("stream_reset", {}),
        AgentEvent("status", {"label": "Đang đối chiếu dữ liệu…"}),
        AgentEvent("token", {"text": "Nhạy cảm"}),
        AgentEvent("stream_reset", {}),
        AgentEvent("token", {"text": "Trước tool 2"}),
        AgentEvent("stream_reset", {}),
        AgentEvent("tool_started", {"name": "get_shop_hours", "label": TOOL_LABELS["get_shop_hours"]}),
        AgentEvent("tool_finished", {"name": "get_shop_hours", "label": TOOL_LABELS["get_shop_hours"], "ok": True}),
    ]


async def emit_scripted_chunk(m: AIMessage, run_manager=None) -> ChatGenerationChunk:
    chunk = ChatGenerationChunk(
        message=AIMessageChunk(
            content=m.content,
            additional_kwargs=dict(m.additional_kwargs),
            response_metadata=dict(m.response_metadata),
            tool_call_chunks=[
                {"name": t["name"], "args": json.dumps(t["args"]), "id": t["id"], "index": i}
                for i, t in enumerate(m.tool_calls)
            ],
        )
    )
    if run_manager:
        await run_manager.on_llm_new_token(m.content or "", chunk=chunk)
    return chunk


async def test_running_turn_reconnect_catches_up_atomically_and_never_hangs_after_completion(test_db, monkeypatch):
    await default_hours(test_db)
    user = await a_user(test_db)

    class _ChunkedStreamingModel(AzureLike):
        mid_stream_gate: asyncio.Event | None = None

        async def _astream(self, messages, stop=None, run_manager=None, **kw):
            m = await self._anext(messages)
            if m.tool_calls or m.invalid_tool_calls:
                yield await emit_scripted_chunk(m, run_manager)
                return
            parts = ["Dạ ", "chào", " chị", " Lan ạ."]
            for idx, part in enumerate(parts):
                chunk = ChatGenerationChunk(message=AIMessageChunk(content=part))
                if run_manager:
                    await run_manager.on_llm_new_token(part, chunk=chunk)
                yield chunk
                if idx == 1 and self.mid_stream_gate is not None:
                    await self.mid_stream_gate.wait()

    mid_gate = asyncio.Event()
    model = _ChunkedStreamingModel(
        replies=[tool_call("shop_info_task", SHOP), AIMessage("Dạ chào chị Lan ạ.")],
        calls=[],
        bind_kwargs=[],
        tags=["orchestrate"],
        mid_stream_gate=mid_gate,
    )
    monkeypatch.setattr(agent_module, "build_chat_model", lambda **kwargs: model)
    subagents(monkeypatch, shop_hours())

    sub1_events: list[AgentEvent] = []
    sub1_two_tokens = asyncio.Event()

    async def _collect_sub1() -> None:
        async for ev in run_turn(test_db, user, "tiệm mở cửa mấy giờ", client_message_id="reconn-1"):
            sub1_events.append(ev)
            if sum(1 for item in sub1_events if item.type == "token") == 2:
                sub1_two_tokens.set()

    sub1_task = asyncio.create_task(_collect_sub1())
    sub2_task = None
    early_gen = None
    try:
        await asyncio.wait_for(sub1_two_tokens.wait(), 5)

        row = await test_db.salon_turns.find_one({"client_message_id": "reconn-1"})
        running = run_module._RUNNING[row["turn_id"]]
        assert not running.task.done()

        sub2_events: list[AgentEvent] = []
        sub2_caught_up = asyncio.Event()

        async def _collect_sub2() -> None:
            async for ev in run_turn(test_db, user, "tiệm mở cửa mấy giờ", client_message_id="reconn-1"):
                sub2_events.append(ev)
                if ev.type == "token":
                    sub2_caught_up.set()

        sub2_task = asyncio.create_task(_collect_sub2())
        await asyncio.wait_for(sub2_caught_up.wait(), 5)

        # Subscriber #2 nhận catch-up theo đúng thứ tự: turn_started -> tools -> single token("Dạ chào") (không lặp status).
        assert sub2_events[0] == AgentEvent("turn_started")
        assert [ev.type for ev in sub2_events] == [
            "turn_started",
            "tool_started",
            "tool_finished",
            "tool_started",
            "tool_finished",
            "token",
        ]
        assert sub2_events[-1] == AgentEvent("token", {"text": "Dạ chào"})

        # Subscriber #2b ngắt kết nối sớm -> queue phải bị discard khỏi running.queues.
        early_gen = run_turn(test_db, user, "tiệm mở cửa mấy giờ", client_message_id="reconn-1")
        first_early = await anext(early_gen)
        assert first_early == AgentEvent("turn_started")
        assert len(running.queues) == 3
        await early_gen.aclose()
        early_gen = None
        assert len(running.queues) == 2
        assert running.subscribers == 2

        mid_gate.set()
        await asyncio.wait_for(asyncio.gather(sub1_task, sub2_task), 5)
        assert running.queues == set()
        assert running.subscribers == 0
    finally:
        mid_gate.set()
        if early_gen is not None:
            await early_gen.aclose()
        for t in (sub1_task, sub2_task):
            if t is not None and not t.done():
                t.cancel()
        await asyncio.gather(*(t for t in (sub1_task, sub2_task) if t is not None), return_exceptions=True)

    assert sub1_events[-1].type == "complete"
    assert sub2_events[-1] == sub1_events[-1]
    assert "".join(ev.data["text"] for ev in sub1_events if ev.type == "token") == "Dạ chào chị Lan ạ."
    assert "".join(ev.data["text"] for ev in sub2_events if ev.type == "token") == "Dạ chào chị Lan ạ."
    assert [ev.type for ev in sub2_events] == [
        "turn_started",
        "tool_started",
        "tool_finished",
        "tool_started",
        "tool_finished",
        "token",
        "token",
        "token",
        "complete",
    ]

    # Subscriber #3 reconnect đúng lúc running.task vừa xong trong khi đang chờ admitted.wait() -> trả complete, không treo.
    race_model = orchestrator(monkeypatch, [AIMessage("Dạ xong rồi ạ.")])
    paused_before_admit = asyncio.Event()
    release_admit = asyncio.Event()
    real_touch = run_module.ConversationThreadService.touch

    async def slow_touch(self, *args, **kwargs):
        paused_before_admit.set()
        await release_admit.wait()
        return await real_touch(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(run_module.ConversationThreadService, "touch", slow_touch)
        race_primary = asyncio.create_task(keyed(test_db, user, "alo", "race-finish"))
        await asyncio.wait_for(paused_before_admit.wait(), 5)
        race_row = await test_db.salon_turns.find_one({"client_message_id": "race-finish"})
        race_running = run_module._RUNNING[race_row["turn_id"]]
        orig_wait = race_running.admitted.wait

        async def wait_until_task_finishes():
            await orig_wait()
            await race_running.task

        race_running.admitted.wait = wait_until_task_finishes
        sub3_task = asyncio.create_task(keyed(test_db, user, "alo", "race-finish"))
        await wait_until(lambda: race_running.subscribers == 2)
        release_admit.set()
        race_primary_events, sub3_events = await asyncio.wait_for(asyncio.gather(race_primary, sub3_task), 3)

    assert len(race_model.calls) == 1
    assert completed(sub3_events) == completed(race_primary_events)
    assert race_running.queues == set()

    # Primary subscriber ngắt kết nối sớm -> queue của primary cũng bị discard khỏi running.queues.
    orchestrator(monkeypatch, [Hang()])
    primary_gen = run_turn(test_db, user, "chào", client_message_id="primary-early")
    assert await anext(primary_gen) == AgentEvent("turn_started")
    p_row = await test_db.salon_turns.find_one({"client_message_id": "primary-early"})
    p_running = run_module._RUNNING[p_row["turn_id"]]
    assert len(p_running.queues) == 1
    await primary_gen.aclose()
    assert p_running.queues == set()
    assert p_running.subscribers == 0


async def test_running_turn_attach_during_supersede_does_not_duplicate_turn_started(test_db, monkeypatch):
    await default_hours(test_db)
    user = await a_user(test_db)
    model = orchestrator(monkeypatch, [Hang(), AIMessage("Dạ em nghe ạ.")])

    first = asyncio.create_task(keyed(test_db, user, "Tin 1", "sup-1"))
    await wait_until(lambda: len(model.calls) == 1)

    supersede_entered = asyncio.Event()
    release_supersede = asyncio.Event()
    real_supersede = run_module._supersede

    async def pause_supersede(turn_handle, running_turn, record):
        supersede_entered.set()
        await release_supersede.wait()
        return await real_supersede(turn_handle, running_turn, record)

    second_a = second_b = None
    try:
        with monkeypatch.context() as patch:
            patch.setattr(run_module, "_supersede", pause_supersede)
            second_a = asyncio.create_task(keyed(test_db, user, "Tin 2", "sup-2"))
            await asyncio.wait_for(supersede_entered.wait(), 5)
            second_row = await test_db.salon_turns.find_one({"client_message_id": "sup-2"})
            second_running = run_module._RUNNING[second_row["turn_id"]]
            assert second_running.admitted.is_set() and not second_running.started
            second_b = asyncio.create_task(keyed(test_db, user, "Tin 2", "sup-2"))
            await wait_until(lambda: len(second_running.queues) == 2)
            release_supersede.set()
            ev_a, ev_b = await asyncio.wait_for(asyncio.gather(second_a, second_b), 5)
    finally:
        release_supersede.set()
        for t in (first, second_a, second_b):
            if t is not None and not t.done():
                t.cancel()
        await asyncio.gather(*(t for t in (second_a, second_b) if t is not None), return_exceptions=True)

    with pytest.raises(asyncio.CancelledError):
        await first
    assert [ev.type for ev in ev_a] == ["turn_started", "token", "complete"]
    assert [ev.type for ev in ev_b] == ["turn_started", "token", "complete"]
    assert completed(ev_a) == completed(ev_b)


@pytest.mark.parametrize("case", ["exception_fallback", "code_answer"])
async def test_graph_turn_safety_net_emits_stream_reset_on_code_answer_or_exception(test_db, monkeypatch, case):
    await default_hours(test_db)
    await block_15(test_db)
    user = await a_user(test_db)
    orchestrator(monkeypatch, [tool_call("appointment_task", BOOK_15), ASK_OTHER_TIME])
    subagents(monkeypatch, need_info_15())

    if case == "exception_fallback":
        def _boom_finalize(*args, **kwargs):
            async def _fail(state, runtime):
                raise RuntimeError("boom after streamed tokens")

            return _fail

        monkeypatch.setattr(graph_module, "build_finalize_reply_node", _boom_finalize)
    else:
        from app.agents.salon.turn.types import TurnAnswer

        async def _partial_tokens(turn_handle, graph_input, context):
            yield AgentEvent("token", {"text": "Nháp dở"})

        monkeypatch.setattr(run_module, "_orchestrate", _partial_tokens)
        monkeypatch.setattr(
            run_module,
            "final_answer",
            lambda turn_handle, state, opener: TurnAnswer("Câu mẫu", "code", "fallback"),
        )

    events = await turn(test_db, user, "đặt cho chị 3 giờ chiều mai")

    types = [ev.type for ev in events]
    assert "token" in types and "stream_reset" in types
    assert types.index("token") < types.index("stream_reset") < types.index("complete")
    if case == "exception_fallback":
        assert completed(events)["answer"] == FIELD_QUESTION["time"].format(address="chị Lan")
    else:
        assert completed(events)["answer"] == "Câu mẫu"
