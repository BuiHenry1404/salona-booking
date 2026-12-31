"""App bị giết THẬT giữa lượt (tiến trình con tự `os._exit`), rồi khách gửi lại.

Không được đặt trùng, mất đề xuất, hay để khách kẹt ở cuộc chat không trả lời.
Chạy lại file này mỗi khi nâng cấp LangGraph.
"""
import asyncio
import json
import os
import sys
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage

from app.agents.salon.orchestrator import graph as graph_module
from app.agents.salon.turn import run as run_module
from tests.conftest import TEST_DB_NAME
from tests.salon.subagents import a_user, default_hours, seed_mock_catalogue
from tests.salon.turn import crash_worker as worker
from tests.salon.turn.test_run import (  # noqa: F401
    completed,
    keyed,
    no_azure,
    orchestrator,
    restart_mongo_saver,
)

ROOT = Path(__file__).resolve().parents[3]
APPROVE = run_module.ResumeAction("approve")


@pytest.fixture(params=["async", "exit"])
def durability(request, monkeypatch):
    monkeypatch.setattr(graph_module, "CHECKPOINT_DURABILITY", request.param)
    return request.param


@pytest.fixture
async def user(test_db, durability, restart_mongo_saver):  # noqa: F811
    await default_hours(test_db)
    await seed_mock_catalogue(test_db)
    return await a_user(test_db)


@pytest.fixture
def crash(user, durability, restart_mongo_saver):  # noqa: F811
    async def run(scenario, message_id, scope=None):
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "tests.salon.turn.crash_worker", scenario, str(user.id), message_id,
            cwd=ROOT, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            env={**os.environ, "TEST_DB_NAME": TEST_DB_NAME, "SALON_TEST_DURABILITY": durability,
                 "CRASH_SCOPE": json.dumps(scope or {})},
        )
        output, _ = await asyncio.wait_for(process.communicate(), 60)
        assert process.returncode == worker.EXIT_CODE, output.decode()[-3000:]
        # App "khởi động lại": saver mới, graph mới.
        restart_mongo_saver()
        graph_module.reset_salon_graph()
    return run


async def resend(db, user, monkeypatch, scenario, message_id="msg-1"):
    question = worker.install_script(monkeypatch, scenario)
    done = completed(await keyed(db, user, question, message_id))
    assert await said(db, question) == 1
    return done


async def said(db, text) -> int:
    days = await db.conversation_days.find({}).to_list(None)
    return sum(m["role"] == "user" and m["content"] == text for day in days for m in day["messages"])


def gate(done) -> dict:
    return {"thread_id": done["thread_id"], "interrupt_id": done["interrupt"]["id"]}


async def pending(db) -> list[dict]:
    return [doc async for doc in db.proposals.find({"status": "pending"})]


def queued(proposal) -> list:
    return ((proposal.get("recovery") or {}).get("request") or {}).get("next_requests") or []


async def booked(db) -> int:
    assert await db.appointments.count_documents({}) == await db.appointments.count_documents({"status": "booked"})
    return await db.appointments.count_documents({"status": "booked"})


async def test_crash_during_inquiry(test_db, monkeypatch, user, crash):
    await crash(worker.INQUIRY, "msg-1")

    done = await resend(test_db, user, monkeypatch, worker.INQUIRY)

    assert done["answer"] == worker.ANSWERS[worker.INQUIRY]
    orchestrator(monkeypatch, [AIMessage("Dạ vâng ạ.")])
    assert completed(await keyed(test_db, user, "cảm ơn em", "msg-2"))["answer"] == "Dạ vâng ạ."


async def test_new_message_after_crash(test_db, monkeypatch, user, crash):
    await crash(worker.INQUIRY, "msg-1")

    orchestrator(monkeypatch, [AIMessage("Dạ em chào chị Lan ạ.")])
    done = completed(await keyed(test_db, user, "alo em", "msg-2"))

    assert done["answer"] == "Dạ em chào chị Lan ạ."


async def test_crash_after_proposal_is_saved(test_db, monkeypatch, user, crash):
    await crash(worker.PROPOSAL, "msg-1")
    assert len(await pending(test_db)) == 1

    done = await resend(test_db, user, monkeypatch, worker.PROPOSAL)

    assert await test_db.proposals.count_documents({}) == 1
    assert done["proposal"] and done["interrupt"]
    completed(await keyed(test_db, user, APPROVE, "ok", **gate(done)))
    assert await booked(test_db) == 1


async def test_open_thread_after_crash_shows_the_card(test_db, monkeypatch, user, crash, durability):
    await crash(worker.PROPOSAL, "msg-1")

    opened = await run_module.open_booking_thread(test_db, user)

    if durability == "exit":
        assert opened["interrupt"]
    if not opened["interrupt"]:
        opened = await resend(test_db, user, monkeypatch, worker.PROPOSAL)
    completed(await keyed(test_db, user, APPROVE, "ok", **gate(opened)))
    assert await booked(test_db) == 1
    assert await test_db.proposals.count_documents({}) == 1


async def test_crash_after_booking_commit(test_db, monkeypatch, user, crash):
    first = await resend(test_db, user, monkeypatch, worker.PROPOSAL)
    await crash(worker.APPROVE, "press", gate(first))
    assert await booked(test_db) == 1

    done = completed(await keyed(test_db, user, APPROVE, "press", **gate(first)))

    assert "đã đặt" in done["answer"]
    assert await booked(test_db) == 1


async def test_crash_after_two_bookings_in_one_message(test_db, monkeypatch, user, crash):
    await crash(worker.TWO_BOOKINGS, "msg-1")

    done = await resend(test_db, user, monkeypatch, worker.TWO_BOOKINGS)

    [proposal] = await pending(test_db)
    assert await test_db.proposals.count_documents({}) == 1
    assert len(queued(proposal)) == 1
    assert done["interrupt"]


async def test_crash_after_approving_first_of_two(test_db, monkeypatch, user, crash):
    first = await resend(test_db, user, monkeypatch, worker.TWO_BOOKINGS)
    await crash(worker.APPROVE, "press", gate(first))

    second = completed(await keyed(test_db, user, APPROVE, "press", **gate(first)))

    assert await booked(test_db) == 1
    assert second["interrupt"] and second["interrupt"]["id"] != first["interrupt"]["id"]
    assert len(await pending(test_db)) == 1
    completed(await keyed(test_db, user, APPROVE, "press-2", **gate(second)))
    assert await booked(test_db) == 2
    assert await test_db.proposals.count_documents({}) == 2
