"""A service switched off after the card was shown, before the customer approves."""
from __future__ import annotations

from datetime import timedelta

import pytest
from bson import ObjectId

from app.agents.salon.shared.templates import button_reply
from app.core.clock import now_utc, to_local
from app.services.appointment import AppointmentService
from tests.salon.booking.test_queue import _create_card, _req, _run_decision
from tests.salon.booking.test_queue import ids as ids  # noqa: F401
from tests.salon.booking.test_queue import scope as scope  # noqa: F401
from tests.salon.subagents import a_user, tomorrow_at


async def _switch_off(scope, service_id: str) -> None:  # noqa: F811
    res = await scope["db"].services.update_one({"_id": ObjectId(service_id)}, {"$set": {"active": False}})
    assert res.modified_count == 1


def _reply(outcome) -> str:
    return button_reply(outcome, address="chị Lan", shop_phone="0912345678", today=to_local(now_utc()).date())


async def _booked(scope) -> list[dict]:  # noqa: F811
    return await scope["db"].appointments.find({"status": "booked"}).to_list(None)


async def test_booking_is_refused_and_the_customer_hears_why(scope, ids):  # noqa: F811
    card = await _create_card(scope, _req(ids, "one", 15))
    await _switch_off(scope, ids["Sơn gel"])

    res = await _run_decision(scope, str(card.id), "approve")

    assert await _booked(scope) == []
    assert (res.outcome.outcome, res.outcome.reason) == ("failed", "service_unavailable")
    assert res.outcome.unavailable_services == ["Sơn gel"]
    assert (await scope["db"].proposals.find_one({"_id": card.id}))["status"] == "failed"
    assert _reply(res.outcome) == (
        "Dạ dịch vụ sơn gel hiện đã tạm ngừng nên em chưa đặt lịch 3 giờ chiều mai được ạ. "
        "Chị Lan chọn giúp em dịch vụ khác nhé."
    )


async def test_one_stopped_service_of_two_refuses_the_booking_and_names_only_that_one(scope, ids):  # noqa: F811
    request = {**_req(ids, "one", 15), "service_ids": [ids["Sơn gel"], ids["Nhuộm"]]}
    card = await _create_card(scope, request)
    await _switch_off(scope, ids["Nhuộm"])

    res = await _run_decision(scope, str(card.id), "approve")

    assert await _booked(scope) == []
    assert res.outcome.unavailable_services == ["Nhuộm"]


async def test_removed_service_is_refused_without_a_name(scope, ids):  # noqa: F811
    card = await _create_card(scope, _req(ids, "one", 15))
    await scope["db"].services.delete_one({"_id": ObjectId(ids["Sơn gel"])})

    res = await _run_decision(scope, str(card.id), "approve")

    assert await _booked(scope) == []
    assert res.outcome.reason == "service_unavailable" and res.outcome.unavailable_services == []
    assert _reply(res.outcome).startswith("Dạ dịch vụ này hiện đã tạm ngừng")


@pytest.mark.parametrize("new_services", [False, True])
async def test_move_is_refused_and_the_old_booking_stays(scope, ids, new_services):  # noqa: F811
    old = await AppointmentService(scope["db"]).create(
        scope["user"], tomorrow_at(9), None, service_ids=[ids["Nhuộm"]])
    request = _req(ids, "mv", 15, kind="move", target=old)
    if new_services:
        request["service_ids"] = [ids["Sơn gel"]]
    card = await _create_card(scope, request)
    await _switch_off(scope, ids["Sơn gel"] if new_services else ids["Nhuộm"])

    res = await _run_decision(scope, str(card.id), "approve")

    booked = await _booked(scope)
    assert [b["_id"] for b in booked] == [old.id]
    assert booked[0]["start_at"] == old.start_at
    assert res.outcome.reason == "service_unavailable"
    assert "lịch cũ vẫn giữ nguyên" in _reply(res.outcome)


async def test_cancel_still_works_when_the_service_is_off(scope, ids):  # noqa: F811
    old = await AppointmentService(scope["db"]).create(
        scope["user"], tomorrow_at(9), None, service_ids=[ids["Nhuộm"]])
    card = await _create_card(scope, _req(ids, "cx", None, kind="cancel", target=old))
    await _switch_off(scope, ids["Nhuộm"])

    res = await _run_decision(scope, str(card.id), "approve")

    assert res.outcome.outcome == "approved" and await _booked(scope) == []


async def test_second_booking_of_the_message_still_gets_its_card(scope, ids):  # noqa: F811
    second = {**_req(ids, "two", 16), "service_ids": [ids["Nhuộm"]]}
    card = await _create_card(scope, _req(ids, "one", 15), second)
    await _switch_off(scope, ids["Sơn gel"])

    res = await _run_decision(scope, str(card.id), "approve")

    assert res.outcome.reason == "service_unavailable"
    assert res.next_proposal is not None and res.next_proposal.intent_id == "two"
    done = await _run_decision(
        scope, str(res.next_proposal.id), "approve", turn_id="dec-2",
        asked_at=scope["asked_at"] + timedelta(seconds=20))
    assert done.outcome.outcome == "approved"


async def test_second_booking_of_a_stopped_service_is_not_blamed_on_the_time(scope, ids):  # noqa: F811
    card = await _create_card(scope, _req(ids, "one", 15), _req(ids, "two", 16))
    await _switch_off(scope, ids["Sơn gel"])

    res = await _run_decision(scope, str(card.id), "approve")

    reply = _reply(res.outcome)
    assert res.next_proposal is None and await _booked(scope) == []
    assert "chưa làm được vì dịch vụ đã tạm ngừng" in reply
    assert "giờ khác" not in reply


async def test_stopped_service_is_named_before_a_taken_slot(scope, ids):  # noqa: F811
    """Both wrong at once: a new time would only be refused again."""
    card = await _create_card(scope, _req(ids, "one", 15), _req(ids, "two", 16))
    await _switch_off(scope, ids["Sơn gel"])
    other = await a_user(scope["db"], phone="0987654321")
    await AppointmentService(scope["db"]).create(other, tomorrow_at(16), None)

    res = await _run_decision(scope, str(card.id), "approve")

    assert [f.reason for f in res.outcome.promotion_failures] == ["service_ids"]
    reply = _reply(res.outcome)
    assert "chưa làm được vì dịch vụ đã tạm ngừng" in reply
    assert "giờ khác" not in reply
