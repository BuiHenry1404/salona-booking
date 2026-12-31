"""Checkpoint chỉ ghi khi kết thúc lượt, và những gì lượt sau cần vẫn còn đủ.

Chạy lại file này cùng `test_process_crash.py` mỗi khi nâng cấp LangGraph.
"""
import asyncio
from datetime import timedelta

import pytest
from langchain_core.messages import AIMessage, SystemMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.agents import checkpoint
from app.agents.salon.orchestrator import graph as graph_module
from app.agents.salon.turn import run as run_module
from app.core.clock import now_utc
from app.core.config import settings
from tests.fakes import Hang, tool_call
from tests.salon.subagents import a_user, default_hours, seed_mock_catalogue
from tests.salon.turn import crash_worker as scripts
from tests.salon.turn.test_run import (  # noqa: F401
    S15,
    SHOP,
    a_proposal,
    booked_starts,
    completed,
    keyed,
    ledger_rows,
    no_azure,
    orchestrator,
    restart_mongo_saver,
    shop_hours,
    subagents,
    turn,
    wait_until,
)

APPROVE = run_module.ResumeAction("approve")
SUMMARY = "The customer chatted."


async def test_inquiry_saves_one_checkpoint(test_db, monkeypatch, memory_checkpointer):
    await default_hours(test_db)
    await seed_mock_catalogue(test_db)
    user = await a_user(test_db)
    writes = []
    original = memory_checkpointer.aput

    async def counting(*args, **kwargs):
        writes.append(args)
        return await original(*args, **kwargs)

    monkeypatch.setattr(memory_checkpointer, "aput", counting)
    question = scripts.install_script(monkeypatch, scripts.INQUIRY)

    completed(await turn(test_db, user, question))

    # Đo được 1. Chừa một lần để thay đổi nhỏ của thư viện không làm đỏ test;
    # ghi sau từng bước là 24 lần.
    assert 1 <= len(writes) <= 2


async def test_confirmation_card_survives_restart(test_db, monkeypatch, restart_mongo_saver):  # noqa: F811
    await default_hours(test_db)
    user = await a_user(test_db)
    question = scripts.install_script(monkeypatch, scripts.PROPOSAL)
    done = completed(await turn(test_db, user, question))

    restart_mongo_saver()
    graph_module.reset_salon_graph()
    completed(await keyed(test_db, user, APPROVE, "ok",
                          thread_id=done["thread_id"], interrupt_id=done["interrupt"]["id"]))

    assert len(await booked_starts(test_db, user)) == 1


@pytest.mark.parametrize("failure", ["error", "timeout"])
async def test_failed_turn_keeps_tool_facts(test_db, monkeypatch, failure):
    """Câu dự phòng đọc kết quả tool từ state của graph con lúc lượt hỏng."""
    await default_hours(test_db)
    user = await a_user(test_db)
    if failure == "timeout":
        monkeypatch.setattr(settings, "orch_orchestrate_timeout_seconds", 3)
    broken = Hang() if failure == "timeout" else RuntimeError("boom")
    model = orchestrator(monkeypatch, [tool_call("shop_info_task", SHOP), broken, RuntimeError("boom")])
    subagents(monkeypatch, shop_hours())

    done = completed(await turn(test_db, user, "mấy giờ mở cửa em"))

    assert len(model.calls) >= 2 and done["answer"]
    [row] = await ledger_rows(test_db, user)
    assert row["ended_by"] == "fallback"
    assert row["facts"]


@pytest.mark.parametrize("same_gate", [True, False])
async def test_new_message_replaces_running_turn(test_db, monkeypatch, same_gate):
    await default_hours(test_db)
    user = await a_user(test_db)
    proposal = await a_proposal(test_db, user)
    opened = await run_module.open_booking_thread(test_db, user)
    thread, gate = opened["thread_id"], opened["interrupt"]["id"]
    await test_db.proposals.update_one(
        {"_id": proposal.id}, {"$set": {"expires_at": now_utc() - timedelta(minutes=1)}})
    model = orchestrator(monkeypatch, [Hang(), AIMessage("Dạ em nghe ạ.")])
    first = asyncio.create_task(keyed(test_db, user, "Tin một", "t1", thread_id=thread, interrupt_id=gate))
    await wait_until(lambda: len(model.calls) == 1)

    events = await keyed(test_db, user, "Tin hai", "t2", thread_id=thread,
                         interrupt_id=gate if same_gate else "sai")

    if same_gate:
        assert completed(events)["answer"] == "Dạ em nghe ạ."
        with pytest.raises(asyncio.CancelledError):
            await first
    else:
        assert events[-1].data["code"] == "stale"
        assert not first.done()
        first.cancel()
        await asyncio.wait({first})


async def _long_chat(db, monkeypatch, mode, phone, turns=14):
    monkeypatch.setattr(graph_module, "CHECKPOINT_DURABILITY", mode)
    checkpoint.set_checkpointer(InMemorySaver())
    graph_module.reset_salon_graph()
    user = await a_user(db, phone=phone)
    model = orchestrator(monkeypatch, [
        AIMessage(f"Dạ câu trả lời số {i} " + "rất dài " * 20) for i in range(turns)])
    for i in range(turns):
        completed(await turn(db, user, f"câu hỏi số {i} " + "dài dài " * 20))
    # Bỏ SystemMessage: khối bối cảnh có giờ phút hiện tại.
    return [[(m.type, m.content) for m in call if not isinstance(m, SystemMessage)] for call in model.calls]


async def test_long_chat_sends_the_same_history_in_both_modes(test_db, monkeypatch):
    monkeypatch.setattr(settings, "salon_summary_trigger_tokens", 50)
    monkeypatch.setattr(settings, "salon_summary_keep_messages", 4)
    await default_hours(test_db)

    every_step = await _long_chat(test_db, monkeypatch, "async", "0911111111")
    at_the_end = await _long_chat(test_db, monkeypatch, "exit", "0922222222")

    assert at_the_end == every_step
    assert any(SUMMARY in content for call in at_the_end for _, content in call)


async def test_booking_is_known_after_a_replaced_turn(test_db, monkeypatch):
    await default_hours(test_db)
    user = await a_user(test_db)
    await a_proposal(test_db, user)
    opened = await run_module.open_booking_thread(test_db, user)
    model = orchestrator(monkeypatch, [Hang(), AIMessage(f"Dạ chị có lịch {S15} ạ.")])
    completed(await keyed(test_db, user, APPROVE, "ok",
                          thread_id=opened["thread_id"], interrupt_id=opened["interrupt"]["id"]))
    hanging = asyncio.create_task(turn(test_db, user, "alo"))
    await wait_until(lambda: len(model.calls) == 1)

    await turn(test_db, user, "chị có lịch nào chưa")

    with pytest.raises(asyncio.CancelledError):
        await hanging
    context = "\n".join(m.content for m in model.calls[1] if isinstance(m, SystemMessage))
    [line] = [line for line in context.splitlines() if line.startswith("- CONFIRMED BOOKINGS")]
    assert S15 in line
