"""Tiến trình con chạy một lượt chat rồi tự tắt ngang (`os._exit`) giữa chừng.

`python -m tests.salon.turn.crash_worker <kịch bản> <user_id> <client_message_id>`

Chạy ngoài pytest nên fixture của conftest KHÔNG bảo vệ: `boot` phải tự đặt
checkpointer, store và model giả trước khi graph được dựng, nếu không worker
sẽ chạm database dev hoặc gọi Azure thật. Tên database lấy từ `TEST_DB_NAME`
(conftest từ chối tên không bắt đầu bằng `chatbot_test_db`).
"""
from __future__ import annotations

import asyncio
import json
import os
import sys

from bson import ObjectId
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.checkpoint.mongodb import MongoDBSaver
from langgraph.store.memory import InMemoryStore
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo import MongoClient

from app.agents import checkpoint
from app.agents.salon.memory import long_term
from app.agents.salon.memory import store as memory_store_module
from app.agents.salon.orchestrator import decide as decide_module
from app.agents.salon.orchestrator import graph as graph_module
from app.agents.salon.orchestrator import middleware as middleware_pkg
from app.core.config import settings
from app.models.user import User
from tests.conftest import TEST_DB_NAME, TEST_MONGO_URI
from tests.fakes import Hang, scripted, tool_call, tool_calls
from tests.salon.subagents import result
from tests.salon.turn import test_run as helpers

EXIT_CODE = 9
# Chế độ "async" ghi checkpoint ở luồng nền; chờ nó ghi xong rồi mới chết để
# trạng thái lúc chết luôn giống nhau.
SETTLE_SECONDS = 0.7

INQUIRY = "inquiry"
PROPOSAL = "proposal"
TWO_BOOKINGS = "two_bookings"
APPROVE = "approve"

QUESTIONS = {
    INQUIRY: "cắt tóc nữ giá bao nhiêu em",
    PROPOSAL: "Đặt cho chị 3 giờ chiều mai.",
    TWO_BOOKINGS: "Đặt ngày mai 3 giờ chiều và 4 giờ chiều",
}
ANSWERS = {
    INQUIRY: "Dạ cắt tóc nữ từ 100 nghìn tới 150 nghìn ạ.",
    PROPOSAL: f"Dạ em đã tạo đề xuất đặt lịch {helpers.S15} để chị Lan xác nhận ạ.",
    TWO_BOOKINGS: (
        f"Dạ em đã tạo đề xuất đặt lịch {helpers.L15} để chị Lan xác nhận, "
        f"sau đó sẽ gửi tiếp {helpers.L16} ạ."
    ),
}


def _slot(hour: int) -> dict:
    return {
        "date_kind": "relative_day", "relative_day": "tomorrow",
        "hour": hour, "part_of_day": "chieu", "purpose": "booking_slot",
    }


def _propose_both(messages):
    message = next(m for m in reversed(messages)
                   if isinstance(m, ToolMessage) and m.name == "appointment_task")
    holds = [entry["result"]["held"] for entry in message.artifact["results"]
             if entry["source_tool"] == "hold_slot"]
    return tool_calls(*(("propose_book", {"start_at": held["iso"], "service_ids": []}) for held in holds))


def install_script(patch, scenario: str, *, last=None) -> str:
    """Model giả cho lượt gõ chữ; `last` thay câu trả lời cuối. Trả câu khách gõ."""
    steps, specialist = {
        INQUIRY: (
            [tool_call("service_task", {"request": "Price of a women's haircut.", "purpose": "inquiry"})],
            [tool_call("search_services", {"query": "cắt tóc nữ"})],
        ),
        PROPOSAL: (
            [tool_call("appointment_task", helpers.BOOK_15),
             tool_call("propose_book", {"start_at": helpers.ISO15, "service_ids": []})],
            [tool_call("parse_time", _slot(3)), tool_call("hold_slot", {"iso": helpers.ISO15})],
        ),
        TWO_BOOKINGS: (
            [tool_call("appointment_task", {"request": "Hold 3pm and 4pm tomorrow", "purpose": "book"}),
             _propose_both],
            [tool_calls(("parse_time", _slot(3)), ("parse_time", _slot(4))),
             tool_calls(("hold_slot", {"iso": helpers.ISO15}), ("hold_slot", {"iso": helpers.ISO16}))],
        ),
    }[scenario]
    helpers.orchestrator(patch, [*steps, last or AIMessage(ANSWERS[scenario])])
    helpers.subagents(patch, [*specialist, result(status="ok")])
    return QUESTIONS[scenario]


class _Patch:
    """`monkeypatch.setattr` không cần hoàn tác: tiến trình này sắp chết."""

    @staticmethod
    def setattr(target, name, value) -> None:
        setattr(target, name, value)


def _die(_messages=None):
    os._exit(EXIT_CODE)


def _die_after_decision() -> None:
    original = decide_module.apply_decision

    async def apply_then_die(*args, **kwargs):
        await original(*args, **kwargs)
        await asyncio.sleep(SETTLE_SECONDS)
        _die()

    decide_module.apply_decision = apply_then_die


def boot() -> None:
    settings.langfuse_public_key = settings.langfuse_secret_key = None
    client = MongoClient(TEST_MONGO_URI)
    checkpoint.set_checkpointer(
        MongoDBSaver(client, db_name=TEST_DB_NAME, serde=checkpoint.make_serde()))
    memory_store_module.set_store(InMemoryStore())
    graph_module.CHECKPOINT_DURABILITY = os.environ["SALON_TEST_DURABILITY"]
    graph_module.reset_salon_graph()
    middleware_pkg.build_chat_model = lambda **kwargs: scripted([], tags=("summary",))
    long_term.build_chat_model = lambda **kwargs: scripted([], tags=("memory",))
    # Kịch bản không dùng tới model nào thì gọi nhầm cũng hết câu trả lời, không ra Azure.
    helpers.orchestrator(_Patch, [])
    helpers.subagents(_Patch, [])


async def main(scenario: str, user_id: str, message_id: str) -> None:
    boot()
    db = AsyncIOMotorClient(TEST_MONGO_URI, tz_aware=True)[TEST_DB_NAME]
    user = User(**await db.users.find_one({"_id": ObjectId(user_id)}))
    if scenario == APPROVE:
        _die_after_decision()
        scope = json.loads(os.environ["CRASH_SCOPE"])
        await helpers.keyed(db, user, helpers.run_module.ResumeAction("approve"), message_id, **scope)
    else:
        question = install_script(_Patch, scenario, last=Hang(SETTLE_SECONDS, then=_die))
        await helpers.keyed(db, user, question, message_id)
    print("worker finished the turn without dying", file=sys.stderr)


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:4]))
