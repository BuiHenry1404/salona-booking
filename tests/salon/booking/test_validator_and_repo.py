from datetime import datetime, timedelta

import pytest

from app.agents.salon.shared.schemas import Moment, PendingOutcome, PromotionFailure
from app.core.clock import TZ, now_utc, to_local
from app.core.slots import booking_slot_keys
from app.models.proposal import AssemblyRecovery
from app.repositories.appointment import AppointmentRepository
from app.repositories.proposal import ProposalRepository
from app.services.appointment import AppointmentService
from app.services.proposal_validator import ProposalValidator
from app.services.rate_limit import RateLimitService
from app.services.shop import ShopService
from tests.salon.subagents import a_user, seed_mock_catalogue


def _next_weekday(base_date, target_weekday: int):
    days = (target_weekday - base_date.weekday()) % 7 or 7
    return base_date + timedelta(days=days)


@pytest.mark.asyncio
async def test_validator_reports_held_reason_and_multi_ignore(test_db):
    user = await a_user(test_db)
    ids = await seed_mock_catalogue(test_db)
    await ShopService(test_db).set_hours("08:00", "19:00", [0])
    now = to_local(now_utc())
    mon = _next_weekday(now.date(), 0)  # future Monday (open)
    sun = _next_weekday(now.date(), 6)  # future Sunday (closed_day=0)
    appts = AppointmentService(test_db)
    a1 = await appts.create(
        user, datetime(mon.year, mon.month, mon.day, 15, 0, tzinfo=TZ), None, service_ids=[ids["nail-son-gel"]]
    )
    a2 = await appts.create(
        user, datetime(mon.year, mon.month, mon.day, 17, 0, tzinfo=TZ), None, service_ids=[ids["toc-cat-nu"]]
    )

    validator = ProposalValidator(test_db)

    def _book_intent(at: datetime) -> dict:
        return {
            "intent_id": "i1",
            "kind": "book",
            "service_ids": [ids["nail-son-gel"]],
            "service_wanted": True,
            "day": {"iso": at.date().isoformat(), "spoken": at.date().isoformat()},
            "held": {"iso": at.isoformat(), "spoken": at.isoformat()},
            "target_id": None,
            "previous_at": None,
            "asks": [],
        }

    # off_grid
    r_off = await validator.validate(user, _book_intent(datetime(mon.year, mon.month, mon.day, 15, 10, tzinfo=TZ)), asked_at=now)
    assert r_off["status"] == "invalid" and r_off["held_reason"] == "off_grid"

    # closed_day (future Sunday)
    r_closed = await validator.validate(user, _book_intent(datetime(sun.year, sun.month, sun.day, 15, 0, tzinfo=TZ)), asked_at=now)
    assert r_closed["status"] == "invalid" and r_closed["held_reason"] == "closed_day"

    # outside_hours (20:00)
    r_out = await validator.validate(user, _book_intent(datetime(mon.year, mon.month, mon.day, 20, 0, tzinfo=TZ)), asked_at=now)
    assert r_out["status"] == "invalid" and r_out["held_reason"] == "outside_hours"

    # past_time
    r_past = await validator.validate(user, _book_intent(now - timedelta(hours=2)), asked_at=now)
    assert r_past["status"] == "invalid" and r_past["held_reason"] == "past_time"

    # slot_taken on a1 (15:00) when not ignoring a1
    at_15 = datetime(mon.year, mon.month, mon.day, 15, 0, tzinfo=TZ)
    move_a2_to_15 = {
        "intent_id": "i2",
        "kind": "move",
        "service_ids": [],
        "service_wanted": False,
        "day": {"iso": mon.isoformat(), "spoken": mon.isoformat()},
        "held": {"iso": at_15.isoformat(), "spoken": "3 giờ chiều"},
        "target_id": str(a2.id),
        "previous_at": {"iso": to_local(a2.start_at).isoformat(), "spoken": "5 giờ chiều"},
        "asks": [],
    }
    r_taken = await validator.validate(user, move_a2_to_15, asked_at=now)
    assert r_taken["status"] == "invalid" and r_taken["held_reason"] == "slot_taken"

    # Ignoring a1 frees 15:00 -> valid
    r_free = await validator.validate(user, move_a2_to_15, asked_at=now, ignore_appointment_ids=[str(a1.id)])
    assert r_free["status"] == "valid"


@pytest.mark.asyncio
async def test_occupied_keys_and_validator_multi_id_nin_ignore(test_db):
    user = await a_user(test_db)
    ids = await seed_mock_catalogue(test_db)
    await ShopService(test_db).set_hours("08:00", "19:00", [0])
    now = to_local(now_utc())
    mon = _next_weekday(now.date(), 0)
    appts = AppointmentService(test_db)
    a1 = await appts.create(
        user, datetime(mon.year, mon.month, mon.day, 14, 0, tzinfo=TZ), None, service_ids=[ids["nail-son-gel"]]
    )
    a2 = await appts.create(
        user, datetime(mon.year, mon.month, mon.day, 15, 0, tzinfo=TZ), None, service_ids=[ids["toc-cat-nu"]]
    )
    b = await appts.create(
        user, datetime(mon.year, mon.month, mon.day, 17, 0, tzinfo=TZ), None, service_ids=[ids["nail-son-gel"]]
    )
    at_1430 = datetime(mon.year, mon.month, mon.day, 14, 30, tzinfo=TZ)
    keys_1430 = booking_slot_keys(at_1430)

    appt_repo = AppointmentRepository(test_db)
    assert await appt_repo.occupied_keys(keys_1430, ignore_ids=[str(a1.id)])
    assert await appt_repo.occupied_keys(keys_1430, ignore_ids=[str(a1.id), str(a2.id)]) == set()

    validator = ProposalValidator(test_db)
    move_b_to_1430 = {
        "intent_id": "i-multi",
        "kind": "move",
        "service_ids": [],
        "service_wanted": False,
        "day": {"iso": mon.isoformat(), "spoken": mon.isoformat()},
        "held": {"iso": at_1430.isoformat(), "spoken": "2 giờ 30 chiều"},
        "target_id": str(b.id),
        "previous_at": {"iso": to_local(b.start_at).isoformat(), "spoken": "5 giờ chiều"},
        "asks": [],
    }
    r_one = await validator.validate(user, move_b_to_1430, asked_at=now, ignore_appointment_ids=[str(a1.id)])
    assert r_one["status"] == "invalid" and r_one["held_reason"] == "slot_taken"

    r_both = await validator.validate(
        user, move_b_to_1430, asked_at=now, ignore_appointment_ids=[str(a1.id), str(a2.id)]
    )
    assert r_both["status"] == "valid"


@pytest.mark.asyncio
async def test_append_next_request_idempotent_and_dropped_reported(test_db):
    user = await a_user(test_db)
    ids = await seed_mock_catalogue(test_db)
    now = to_local(now_utc())
    mon = _next_weekday(now.date(), 0)
    repo = ProposalRepository(test_db)
    start = datetime(mon.year, mon.month, mon.day, 15, 0, tzinfo=TZ)
    prop = await repo.insert(
        {
            "intent_id": "p1",
            "assembly_key": "k1",
            "kind": "book",
            "start_at": start,
            "duration_minutes": 45,
            "service_ids": [ids["nail-son-gel"]],
            "status": "pending",
            "expires_at": now + timedelta(minutes=10),
            "recovery": AssemblyRecovery(
                request={"intent_id": "p1", "next_requests": []},
                commit_turn_id="turn-1",
                previous_digest="d0",
            ).model_dump(),
        },
        user_id=str(user.id),
        thread_id="th-1",
        now=now,
    )
    queued = {"intent_id": "q1", "kind": "book", "held": {"iso": start.isoformat(), "spoken": "3h"}}

    updated = await repo.append_next_request(
        str(user.id), str(prop.id), queued, thread_id="th-1", commit_turn_id="turn-1"
    )
    assert updated is not None and len(updated.recovery.request["next_requests"]) == 1

    # Empty/missing intent_id must be rejected without mutating next_requests
    assert await repo.append_next_request(
        str(user.id), str(prop.id), {"kind": "book"}, thread_id="th-1", commit_turn_id="turn-1"
    ) is None
    assert await repo.append_next_request(
        str(user.id), str(prop.id), {"intent_id": "", "kind": "book"}, thread_id="th-1", commit_turn_id="turn-1"
    ) is None

    # Replay with same intent_id must NOT duplicate
    dup = await repo.append_next_request(
        str(user.id), str(prop.id), queued, thread_id="th-1", commit_turn_id="turn-1"
    )
    assert dup is None
    fresh = await repo.get_owned(str(user.id), str(prop.id), thread_id="th-1")
    assert len(fresh.recovery.request["next_requests"]) == 1

    # Past-TTL pending proposal must reject append_next_request even before status flips to expired
    await test_db.proposals.update_one({"_id": prop.id}, {"$set": {"expires_at": now - timedelta(seconds=1)}})
    assert await repo.append_next_request(
        str(user.id), str(prop.id), {"intent_id": "q2", "kind": "book"}, thread_id="th-1", commit_turn_id="turn-1"
    ) is None
    fresh = await repo.get_owned(str(user.id), str(prop.id), thread_id="th-1")
    assert len(fresh.recovery.request["next_requests"]) == 1

    # Mark expired and verify unreported_expired_with_queue + mark_dropped_reported
    await repo.transition(str(prop.id), "pending", "expired", user_id=str(user.id), thread_id="th-1")
    unreported = await repo.unreported_expired_with_queue(str(user.id), thread_id="th-1")
    assert [str(p.id) for p in unreported] == [str(prop.id)]
    assert await repo.mark_dropped_reported(str(user.id), str(prop.id), thread_id="th-1") is True
    assert await repo.unreported_expired_with_queue(str(user.id), thread_id="th-1") == []


@pytest.mark.asyncio
async def test_rate_limit_refund_and_promotion_failure_schema(test_db):
    rl = RateLimitService(test_db)
    await test_db.salon_turns.insert_one({"turn_id": "t-ref-1"})
    await rl.check_and_hit("chat:user:u1", limit=1, window_seconds=3600, turn_id="t-ref-1")
    assert await rl._count("chat:user:u1", 3600) == 1
    assert await rl.refund("chat:user:u1", turn_id="t-ref-1") is True
    assert await rl._count("chat:user:u1", 3600) == 0
    assert await rl.refund("chat:user:u1", turn_id="t-ref-1") is False

    # Verify refund also unsets quota_accepted on salon_turns
    turn_doc = await test_db.salon_turns.find_one({"turn_id": "t-ref-1"})
    assert turn_doc is not None and "quota_accepted" not in turn_doc

    out = PendingOutcome(
        outcome="rejected",
        proposal_id="p1",
        kind="cancel",
        at=Moment(iso="2026-12-07T15:00:00+07:00", spoken="3 giờ chiều"),
        promotion_failures=[
            PromotionFailure(
                kind="move",
                when="Thứ Hai 7/12, 3 giờ chiều",
                reason="slot_taken",
                nearest=[Moment(iso="2026-12-07T14:00:00+07:00", spoken="2 giờ chiều")],
            )
        ],
    )
    assert out.promotion_failures[0].reason == "slot_taken"


@pytest.mark.asyncio
async def test_rate_limit_refund_resets_flag_on_transaction_retry(test_db, monkeypatch):
    rl = RateLimitService(test_db)
    await test_db.salon_turns.insert_one({"turn_id": "t-retry-1"})
    await rl.check_and_hit("chat:user:u2", limit=1, window_seconds=3600, turn_id="t-retry-1")

    orig_start_session = test_db.client.start_session

    class _RetrySession:
        def __init__(self, inner):
            self._inner = inner

        async def __aenter__(self):
            await self._inner.__aenter__()
            return self

        async def __aexit__(self, *args):
            return await self._inner.__aexit__(*args)

        async def with_transaction(self, callback):
            # Simulate attempt 1 setting refunded=True, aborting, and another writer deleting first.
            async def _aborted_attempt(tx):
                await callback(tx)
                raise RuntimeError("simulated abort before commit")

            try:
                await self._inner.with_transaction(_aborted_attempt)
            except RuntimeError:
                pass
            await test_db.rate_limits.delete_many({"key": "chat:user:u2", "turn_id": "t-retry-1"})
            return await self._inner.with_transaction(callback)

    async def _wrapped_start_session(*args, **kwargs):
        return _RetrySession(await orig_start_session(*args, **kwargs))

    monkeypatch.setattr(test_db.client, "start_session", _wrapped_start_session)
    assert await rl.refund("chat:user:u2", turn_id="t-retry-1") is False
