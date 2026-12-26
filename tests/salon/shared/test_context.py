"""TDD cho `shared/context.py` (Task 7) — bối cảnh của lượt: `load_snapshot`
dựng `TurnSnapshot` từ DB, `render_context` biến nó thành chữ theo đúng phần
mà mỗi audience cần (context engineering, chủ dự án duyệt 08/11), và
`SnapshotHolder` giữ một bối cảnh cho cả lượt, đọc lại khi được báo DB vừa đổi.
"""
from __future__ import annotations

import uuid
from datetime import timedelta

import pytest

from app.agents.salon.shared.context import (
    MEMORY_LABEL,
    UNTRUSTED_LABEL,
    SnapshotHolder,
    _render_fact,
    address_phrase,
    load_snapshot,
    render_context,
)
from app.agents.salon.shared.schemas import (
    Moment,
    ServiceFact,
    TimeFact,
)
from app.core.clock import TZ, now_utc, to_local
from app.models.service import Service
from app.models.user import User
from app.repositories.user import UserRepository
from app.services.appointment import AppointmentService
from app.services.proposal import ProposalService
from app.services.service_catalog import ServiceCatalogService
from app.services.shop import ShopService
from tests.proposal_fixtures import prepare_proposal

HAIR = Service(category="toc", name="Cắt tóc", price_min=50000,
               price_max=50000, duration_minutes=30)
NAIL = Service(category="nail", name="Sơn móng", price_min=80000,
               price_max=80000, duration_minutes=45)


_HEX_CHARS = set("0123456789abcdef")


def _hex24_tokens(text: str) -> set[str]:
    """Mọi chuỗi hex 24 ký tự (hình dạng `ObjectId.__str__`) xuất hiện trong
    `text`, tách bằng tay (không `re`): gom từng đoạn ký tự hex LIÊN TỤC,
    chỉ giữ đoạn dài ĐÚNG 24 — dài hơn/ngắn hơn không phải một id thật."""
    tokens: set[str] = set()
    current = ""
    for ch in text + " ":
        if ch in _HEX_CHARS:
            current += ch
        else:
            if len(current) == 24:
                tokens.add(current)
            current = ""
    return tokens


def _phone() -> str:
    return "0" + "".join(str((uuid.uuid4().int + i) % 10) for i in range(9))


async def _make_user(db, *, full_name="Nguyễn Thị Lan", self_address=None,
                      staff_note=None) -> User:
    return await UserRepository(db).create({
        "phone": _phone(),
        "hashed_password": "x",
        "full_name": full_name,
        "role": "user",
        "self_address": self_address,
        "staff_note": staff_note,
    })


def _tomorrow_at(hour: int, minute: int = 0):
    day = (to_local(now_utc()) + timedelta(days=1)).date()
    from datetime import datetime
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=TZ)


async def _snapshot(db, user, *, thread_id=None, asked_at=None):
    return await load_snapshot(
        db, user,
        asked_at=asked_at or now_utc(),
        thread_id=thread_id or "context")


# ---------------------------------------------------------------------------
# address_phrase
# ---------------------------------------------------------------------------


async def test_address_phrase_defaults_to_anh_chi(test_db):
    """Tên đầy đủ "Nguyễn Thị Lan" không mang tiền tố xưng hô và khách chưa
    tự xưng -> mặc định "anh chị" (CONTEXT.md mục Xưng hô, không đoán giới
    tính từ tên)."""
    user = await _make_user(test_db, full_name="Nguyễn Thị Lan")
    assert address_phrase(user) == "anh chị"


async def test_address_phrase_uses_name_prefix_when_present(test_db):
    """Tên admin gõ CÓ tiền tố xưng hô -> đúng cách gọi đó: "Chị Lan" -> "chị
    Lan", "Cô Lan" -> "cô Lan" (live try 15/11, L3b)."""
    user = await _make_user(test_db, full_name="Chị Lan")
    assert address_phrase(user) == "chị Lan"
    user = await _make_user(test_db, full_name="Cô Lan")
    assert address_phrase(user) == "cô Lan"


async def test_address_phrase_self_address_wins(test_db):
    user = await _make_user(test_db, full_name="Nguyễn Thị Lan", self_address="chị")
    assert address_phrase(user).startswith("chị")


# ---------------------------------------------------------------------------
# load_snapshot / render_context
# ---------------------------------------------------------------------------


async def test_first_line_states_today(test_db):
    user = await _make_user(test_db)
    asked_at = now_utc()
    snapshot = await _snapshot(test_db, user, asked_at=asked_at)

    text = render_context(
        snapshot, audience="service", turn_facts=[], memory_text=None, now=asked_at,
    )

    local = to_local(asked_at)
    first_line = text.splitlines()[0]
    assert first_line.startswith(f"Today: {local.date().isoformat()}")
    assert local.strftime("%H:%M") in first_line


@pytest.mark.parametrize(
    "audience,expected,forbidden",
    [
        ("orchestrator",
         ["Address", "Shop hours", "Calendar", "Upcoming", "Pending proposal",
          "Facts this turn"],
         ["Unannounced", "Waiting sessions", "Services identified"]),
        ("appointment",
         ["Calendar", "Shop hours", "Upcoming", "Pending proposal"],
         ["Address", "Unannounced", "Waiting sessions", "Services identified",
          MEMORY_LABEL]),
        ("shop_info",
         ["Calendar", "Shop hours"],
         ["Upcoming", "Pending proposal", "Address", MEMORY_LABEL]),
        ("service", [], ["Address", "Calendar", "Shop hours", "Upcoming",
                          "Pending proposal", MEMORY_LABEL]),
    ],
)
async def test_render_for_each_audience_includes_only_its_parts(
    test_db, audience, expected, forbidden,
):
    user = await _make_user(test_db)
    asked_at = now_utc()
    snapshot = await _snapshot(test_db, user, asked_at=asked_at)

    text = render_context(
        snapshot, audience=audience, turn_facts=[], memory_text="khách thích màu đỏ",
        now=asked_at,
    )

    for label in expected:
        assert label in text, f"{label!r} missing for {audience}"
    for label in forbidden:
        assert label not in text, f"{label!r} leaked into {audience}"


async def test_ids_and_isos_come_from_objects(test_db):
    """Mọi id trong khối bối cảnh phải là id THẬT của một lịch/đề xuất đang
    có (task brief: "mọi id trong chuỗi ∈ id của upcoming / pending") — không
    bịa chuỗi trông giống id. Gom id-shaped token bằng tay (không `re`), rồi
    kiểm tập đó là TẬP CON của id các object đã tạo (⊆, không phải ngược
    lại: khối bối cảnh không bắt buộc phải nhắc lại MỌI object, chỉ không
    được nhắc tới object nào khác).

    Các iso so bằng GIÁ TRỊ thời điểm (`datetime.fromisoformat`), không so
    chuỗi: cùng một mốc đọc lại từ Mongo có offset khác bản trong bộ nhớ
    (cùng khoảnh khắc, khác cách viết)."""
    from datetime import datetime as _dt

    user = await _make_user(test_db)
    catalog = ServiceCatalogService(test_db)
    await catalog.upsert_many([HAIR])
    appts = AppointmentService(test_db)
    appt = await appts.create(user, _tomorrow_at(10), None, service_ids=[str(HAIR.id)])
    proposal = await prepare_proposal(test_db, user, "book", _tomorrow_at(15), thread_id="context", service_ids=[str(HAIR.id)])

    snapshot = await _snapshot(test_db, user)
    text = render_context(
        snapshot, audience="orchestrator", turn_facts=[], memory_text=None,
        now=now_utc(),
    )

    known_ids = {str(appt.id), str(proposal.id), str(HAIR.id)}
    assert _hex24_tokens(text) <= known_ids
    # Không chỉ là tập con rỗng — cả ba id phải thật sự có mặt:
    assert str(appt.id) in text
    assert str(proposal.id) in text
    assert str(HAIR.id) in text

    assert snapshot.upcoming[0].id == str(appt.id)
    assert _dt.fromisoformat(snapshot.upcoming[0].at.iso) == appt.start_at
    assert snapshot.pending is not None
    assert snapshot.pending.id == str(proposal.id)
    assert _dt.fromisoformat(snapshot.pending.at.iso) == proposal.start_at


async def test_free_text_is_single_lined(test_db):
    user = await _make_user(test_db, staff_note="Khách quen,\nthích ngồi gần cửa")
    snapshot = await _snapshot(test_db, user)
    assert "\n" not in (snapshot.customer.staff_note or "")

    text = render_context(
        snapshot, audience="orchestrator", turn_facts=[], memory_text=None,
        now=now_utc(),
    )
    assert "Khách quen, thích ngồi gần cửa" in text


async def test_memory_sits_under_its_label(test_db):
    user = await _make_user(test_db)
    snapshot = await _snapshot(test_db, user)

    text = render_context(
        snapshot, audience="orchestrator", turn_facts=[], memory_text="thích màu đỏ",
        now=now_utc(),
    )

    lines = text.splitlines()
    idx = lines.index(MEMORY_LABEL)
    assert "thích màu đỏ" in lines[idx + 1]
    assert UNTRUSTED_LABEL not in text


async def test_expired_pending_is_not_listed(test_db):
    user = await _make_user(test_db)
    proposal = await prepare_proposal(test_db, user, "book", _tomorrow_at(15), thread_id="context")
    await test_db["proposals"].update_one(
        {"_id": proposal.id}, {"$set": {"expires_at": now_utc() - timedelta(minutes=1)}}
    )

    snapshot = await _snapshot(test_db, user)

    assert snapshot.pending is None
    text = render_context(
        snapshot, audience="orchestrator", turn_facts=[], memory_text=None,
        now=now_utc(),
    )
    assert str(proposal.id) not in text


async def test_closed_day_is_shown_in_vietnamese_and_marked_in_calendar(test_db):
    """`ShopHours.closed_days` dùng quy ước 0=Chủ Nhật..6=Thứ Bảy (app/models/
    shop.py), KHÁC quy ước `date.weekday()` của Python (0=Thứ Hai). `closed_days=[0]`
    nghĩa là tiệm nghỉ CHỦ NHẬT — khối bối cảnh phải gọi đúng tên "Chủ Nhật"
    (không phải "Thứ Hai"), và trong Lịch 14 ngày phải đánh dấu đúng NGÀY
    CHỦ NHẬT là nghỉ, không phải ngày Thứ Hai."""
    user = await _make_user(test_db)
    await ShopService(test_db).set_hours("08:00", "19:00", closed_days=[0])

    snapshot = await _snapshot(test_db, user)
    text = render_context(
        snapshot, audience="orchestrator", turn_facts=[], memory_text=None,
        now=now_utc(),
    )

    shop_block = text.split("Shop hours / status:", 1)[1].split("\n\n", 1)[0]
    assert "Chủ Nhật" in shop_block
    assert "Thứ Hai" not in shop_block

    sunday_label = next(label for day, label in snapshot.calendar_14d if day.weekday() == 6)
    monday_label = next(
        (label for day, label in snapshot.calendar_14d if day.weekday() == 0), None,
    )
    assert "(closed)" in sunday_label
    if monday_label is not None:
        assert "(closed)" not in monday_label


async def test_times_in_context_block_use_vn_local_offset(test_db):
    """`Today:` là giờ Việt Nam; mọi iso khác trong cùng khối (Upcoming,
    Pending proposal, Waiting sessions) phải CÙNG quy ước +07:00, không phải
    UTC Mongo trả về — hai quy ước lệch nhau trong cùng một khối là chỗ model
    tính sai giờ (CONTEXT.md bẫy 8)."""
    user = await _make_user(test_db)
    catalog = ServiceCatalogService(test_db)
    await catalog.upsert_many([HAIR])
    appts = AppointmentService(test_db)
    await appts.create(user, _tomorrow_at(10), None, service_ids=[str(HAIR.id)])
    await prepare_proposal(test_db, user, "book", _tomorrow_at(15), thread_id="context", service_ids=[str(HAIR.id)])
    snapshot = await _snapshot(test_db, user)
    text = render_context(
        snapshot, audience="orchestrator", turn_facts=[], memory_text=None,
        now=now_utc(),
    )

    upcoming_block = text.split("Upcoming:", 1)[1].split("\n\n", 1)[0]
    pending_block = text.split("Pending proposal:", 1)[1].split("\n\n", 1)[0]
    assert "+07:00" in upcoming_block
    assert "+07:00" in pending_block
    assert "Waiting sessions:" not in text


async def test_context_omits_legacy_waiting_questions(test_db):
    user = await _make_user(test_db)
    # A malformed retired document must never be read as booking evidence.
    await test_db.waiting_sessions.insert_one({"user_id": str(user.id), "status": "waiting",
                                               "expires_at": now_utc() + timedelta(hours=1)})
    snapshot = await _snapshot(test_db, user)
    text = render_context(
        snapshot, audience="orchestrator", turn_facts=[], memory_text=None, now=now_utc(),
    )

    assert "fields=day,time" not in text
    assert "Waiting sessions:" not in text


async def test_holder_reloads_after_mark_stale(test_db):
    user = await _make_user(test_db)
    proposals = ProposalService(test_db)
    proposal = await prepare_proposal(test_db, user, "book", _tomorrow_at(15), thread_id="context")
    asked_at = now_utc()

    holder = SnapshotHolder(
        test_db, user, asked_at=asked_at, thread_id="context")
    before = await holder.current()
    assert before.pending is not None
    assert before.pending.id == str(proposal.id)

    result = await proposals.approve(user, str(proposal.id), thread_id="context", turn_at=asked_at + timedelta(seconds=1))
    assert result.outcome == "approved"
    assert result.appointment is not None

    holder.mark_stale()
    after = await holder.current()

    assert after.pending is None
    assert len(after.upcoming) == 1
    assert after.upcoming[0].id == str(result.appointment.id)


async def test_context_keeps_turn_facts_and_omits_historical_decisions_and_services(test_db):
    user = await _make_user(test_db)
    asked_at = now_utc()
    moment = Moment(iso=asked_at.isoformat(), spoken="9 giờ sáng")
    await test_db.salon_turns.insert_one({
        "user_id": str(user.id), "thread_id": "context",
        "facts": [ServiceFact(service_id=str(NAIL.id), name=NAIL.name, price_min=NAIL.price_min,
                              price_max=NAIL.price_max, duration_minutes=NAIL.duration_minutes,
                              identified=True).model_dump()]})
    snapshot = await _snapshot(test_db, user, asked_at=asked_at)

    text = render_context(
        snapshot, audience="orchestrator",
        turn_facts=[TimeFact(role="asked", moment=moment)],
        memory_text=None, now=asked_at,
    )

    assert str(NAIL.id) not in text and NAIL.name not in text
    assert "approved" not in text
    assert "Facts this turn:" in text
    assert moment.iso in text


def test_render_fact_service_includes_spoken_price():
    fact = ServiceFact(service_id="65f1a0000000000000000001", name="Nhuộm", price_min=100000, price_max=150000,
                       duration_minutes=120, identified=True)

    line = _render_fact(fact)

    assert "price=100 đến 150 nghìn" in line


async def test_holder_never_caches_a_load_started_before_mark_stale(monkeypatch):
    """Task 13: một lần đọc bắt đầu TRƯỚC `mark_stale()` (DB đổi giữa chừng,
    vd hai tool cùng vòng) không được thành bối cảnh của cả lượt."""
    from app.agents.salon.shared import context as context_module

    holder = SnapshotHolder(None, None, asked_at=now_utc(), thread_id="t")
    loads: list[str] = []

    async def fake_load(db, user, **kwargs):
        loads.append("load")
        if len(loads) == 1:
            holder.mark_stale()   # DB vừa đổi trong lúc lần đọc này đang chạy
            return "stale"
        return "fresh"

    monkeypatch.setattr(context_module, "load_snapshot", fake_load)

    assert await holder.current() == "fresh"
    assert await holder.current() == "fresh"
    assert len(loads) == 2


async def test_load_snapshot_includes_retime_revision_and_pending_next_requests(test_db):
    from app.agents.salon.booking.queue import build_retime_revision

    user = await _make_user(test_db)
    asked_at = now_utc() + timedelta(seconds=5)
    proposals = ProposalService(test_db)

    p1 = await prepare_proposal(test_db, user, "book", _tomorrow_at(10), thread_id="snap-rt")
    rev = build_retime_revision(p1, [{"kind": "book", "intent_id": "q2"}], expires_at=asked_at + timedelta(minutes=30))
    assert await proposals.supersede(user, str(p1.id), thread_id="snap-rt", retime_revision=rev)

    snap1 = await load_snapshot(test_db, user, asked_at=asked_at, thread_id="snap-rt", turn_id="t1")
    assert snap1.pending is None
    assert snap1.retime_revision is not None
    assert snap1.retime_revision.source_proposal_id == str(p1.id)

    # New proposal created in t1 consumes retime_revision for later turns, while t1 still sees it
    p2 = await proposals.create_from_intent(
        user,
        thread_id="snap-rt",
        intent={"intent_id": "p2"},
        validated={
            "status": "valid", "kind": "book", "start_at": _tomorrow_at(14).isoformat(),
            "service_ids": [], "duration_minutes": 60, "target_id": None, "previous_at": None,
        },
        recovery={"request": {"intent_id": "p2", "next_requests": [{"kind": "book", "intent_id": "q2"}]},
                  "commit_turn_id": "t1", "dropped_reported": False},
        asked_at=asked_at,
    )
    snap_same_turn = await load_snapshot(test_db, user, asked_at=asked_at, thread_id="snap-rt", turn_id="t1")
    assert snap_same_turn.retime_revision is not None
    snap_next_turn = await load_snapshot(
        test_db, user, asked_at=asked_at + timedelta(seconds=10), thread_id="snap-rt", turn_id="t2",
    )
    assert snap_next_turn.retime_revision is None
    assert snap_next_turn.pending is not None
    assert snap_next_turn.pending.id == str(p2.id)
    assert snap_next_turn.pending.next_requests == [{"kind": "book", "intent_id": "q2"}]


async def test_load_snapshot_populates_same_turn_live_pending_without_db_writes(test_db):
    from app.agents.salon.shared.schemas import LivePendingView, ServicePriceView
    from app.repositories.proposal import ProposalRepository

    user = await _make_user(test_db)
    catalog = ServiceCatalogService(test_db)
    ids = await catalog.upsert_many([HAIR, NAIL], overwrite=True)
    hair_id = ids[HAIR.name]
    nail_id = ids[NAIL.name]

    appts = AppointmentService(test_db)
    # Unrelated upcoming appointment (HAIR) must NOT leak into snapshot.service_prices.
    await appts.create(user, _tomorrow_at(9), None, service_ids=[hair_id])
    # Target appointment for move (NAIL).
    target_appt = await appts.create(user, _tomorrow_at(10), None, service_ids=[nail_id])

    # Expired pending proposal in another thread must remain untouched (zero DB writes).
    old_now = now_utc() - timedelta(minutes=20)
    expired_prop = await ProposalRepository(test_db).insert(
        {
            "intent_id": "exp-other",
            "assembly_key": "k-exp-other",
            "kind": "book",
            "start_at": _tomorrow_at(14),
            "duration_minutes": 45,
            "service_ids": [nail_id],
            "status": "pending",
            "expires_at": now_utc() - timedelta(minutes=1),
        },
        user_id=str(user.id),
        thread_id="other-thread",
        now=old_now,
    )

    asked_at = now_utc() - timedelta(seconds=2)
    proposals = ProposalService(test_db)
    move_at = _tomorrow_at(15)
    queued_at = _tomorrow_at(16)
    move_prop = await proposals.create_from_intent(
        user,
        thread_id="live-ctx",
        intent={"intent_id": "mv-1"},
        validated={
            "status": "valid",
            "kind": "move",
            "start_at": move_at.isoformat(),
            "service_ids": [],  # Keep target's services -> fallback resolves NAIL
            "duration_minutes": 45,
            "target_id": str(target_appt.id),
            "previous_at": target_appt.start_at.isoformat(),
        },
        recovery={
            "request": {
                "intent_id": "mv-1",
                "kind": "move",
                "next_requests": [
                    {
                        "intent_id": "q-hair",
                        "kind": "book",
                        "service_ids": [hair_id],
                        "held": {"iso": queued_at.isoformat(), "spoken": "4 giờ chiều mai"},
                    }
                ],
            },
            "commit_turn_id": "t-live",
            "dropped_reported": False,
        },
        asked_at=asked_at,
    )

    # Pure read-only peek_live_pending returns live proposal and does NOT mutate expired doc.
    assert await proposals.peek_live_pending(user, thread_id="other-thread", now=now_utc()) is None
    raw_expired = await test_db["proposals"].find_one({"_id": expired_prop.id})
    assert raw_expired["status"] == "pending"

    peeked = await proposals.peek_live_pending(user, thread_id="live-ctx", now=asked_at)
    assert peeked is not None and peeked.id == move_prop.id

    snapshot = await load_snapshot(test_db, user, asked_at=asked_at, thread_id="live-ctx", turn_id="t-live")
    assert snapshot.pending is None
    assert isinstance(snapshot.live_pending, LivePendingView)
    assert snapshot.live_pending.id == str(move_prop.id)
    assert snapshot.live_pending.kind == "move"
    assert snapshot.live_pending.created_this_turn is True
    assert snapshot.live_pending.service_names == [NAIL.name]
    from datetime import datetime as _dt

    assert snapshot.live_pending.previous_at is not None
    assert _dt.fromisoformat(snapshot.live_pending.previous_at.iso) == target_appt.start_at
    assert snapshot.live_pending.next_requests[0]["service_names"] == [HAIR.name]
    assert {p.service_id: p for p in snapshot.service_prices} == {
        nail_id: ServicePriceView(service_id=nail_id, name=NAIL.name, price_min=NAIL.price_min, price_max=NAIL.price_max),
        hair_id: ServicePriceView(service_id=hair_id, name=HAIR.name, price_min=HAIR.price_min, price_max=HAIR.price_max),
    }

    # Unrelated upcoming appointment alone must NOT populate snapshot.service_prices.
    other_snap = await load_snapshot(test_db, user, asked_at=asked_at, thread_id="unrelated-thread")
    assert other_snap.upcoming
    assert other_snap.live_pending is None
    assert other_snap.service_prices == []

    # Subagent render_context remains ISO-first for appointment and service audiences.
    iso_today = f"Today: {to_local(asked_at).date().isoformat()}"
    for aud in ("appointment", "service"):
        rendered = render_context(snapshot, audience=aud, turn_facts=[], memory_text=None, now=asked_at)
        assert rendered.startswith(iso_today), (aud, rendered)

