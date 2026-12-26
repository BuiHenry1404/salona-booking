"""Tests for slim `guard/templates.py` (`short_label`, `button_reply`, `card_fallback_reply`)."""
from __future__ import annotations

from datetime import date, datetime, timedelta

from app.agents.salon.shared.schemas import Moment, PendingOutcome, PromotionFailure
from app.agents.salon.shared.templates import (
    GENERIC_FALLBACK,
    button_reply,
    card_fallback_reply,
    short_label,
)
from app.agents.salon.shared.text_scan import split_sentences
from app.core.clock import TZ, now_utc
from app.core.vi_format import format_vi_datetime
from app.models.proposal import Proposal

ADDRESS = "chị Lan"
SHOP_PHONE = "0912345678"
TODAY = date(2026, 11, 9)
TOMORROW = TODAY + timedelta(days=1)


def _at(hour: int, *, day: date = TOMORROW) -> Moment:
    dt = datetime(day.year, day.month, day.day, hour, 0, tzinfo=TZ)
    return Moment(iso=dt.isoformat(), spoken=format_vi_datetime(dt))


def _outcome(
    moment: Moment,
    *,
    outcome: str = "approved",
    kind: str = "book",
    nearest: list[Moment] | None = None,
    reason: str | None = None,
) -> PendingOutcome:
    return PendingOutcome(
        outcome=outcome,
        proposal_id="p-1",
        kind=kind,
        at=moment,
        nearest=nearest or [],
        reason=reason,
    )


def _starts_upper(sentence: str) -> bool:
    first = next((ch for ch in sentence if ch.isalpha()), "")
    return first == "" or first.isupper()


def test_button_reply_unchanged_cases():
    """Literal sentences for approved, rejected, failed+nearest, failed+phone, failed-no-phone."""
    approved = _outcome(_at(16), outcome="approved", kind="book")
    rejected = _outcome(_at(16), outcome="rejected", kind="book")
    rejected_cancel = _outcome(_at(16), outcome="rejected", kind="cancel")
    failed_nearest = _outcome(_at(16), outcome="failed", nearest=[_at(17), _at(18)])
    failed_slot_taken = _outcome(_at(16), outcome="failed", reason="slot_taken")
    failed_no_phone = _outcome(_at(16), outcome="failed")

    expected = [
        (approved, "Dạ em đã đặt xong 4 giờ chiều mai cho chị Lan ạ."),
        (
            rejected,
            "Dạ vâng, em bỏ lịch 4 giờ chiều mai rồi ạ. "
            "Chị Lan muốn giờ khác thì nhắn em nhé.",
        ),
        (
            rejected_cancel,
            "Dạ vâng, em giữ nguyên lịch 4 giờ chiều mai cho chị Lan ạ.",
        ),
        (
            failed_nearest,
            "Dạ 4 giờ chiều mai vừa có người đặt mất rồi ạ. Còn trống 5 giờ chiều "
            "mai hoặc 6 giờ tối mai, chị Lan nhắn em giờ muốn đặt nhé.",
        ),
        (
            failed_slot_taken,
            "Dạ 4 giờ chiều mai vừa có người đặt mất rồi ạ. Chị Lan nhắn em giờ khác nhé.",
        ),
        (
            failed_no_phone,
            "Chị Lan ơi, 4 giờ chiều mai em chưa ghi được, chị Lan gọi giúp em số 0912345678 nhé ạ.",
        ),
    ]
    for pending_outcome, sentence in expected:
        got = button_reply(pending_outcome, address=ADDRESS, shop_phone=SHOP_PHONE, today=TODAY)
        assert got == sentence
        for s in split_sentences(got):
            assert _starts_upper(s), s

    assert (
        button_reply(failed_no_phone, address=ADDRESS, shop_phone=None, today=TODAY)
        == "Dạ 4 giờ chiều mai em chưa ghi được, chị Lan nhắn lại giờ khác giúp em nhé."
    )


def test_short_label_and_button_reply_with_promotion_failures():
    assert short_label(_at(15, day=TODAY), TODAY) == "3 giờ chiều hôm nay"
    assert short_label(_at(15, day=TOMORROW), TODAY) == "3 giờ chiều mai"
    later = TODAY + timedelta(days=3)
    assert (
        short_label(
            Moment(
                iso=datetime(later.year, later.month, later.day, 15, 0, tzinfo=TZ).isoformat(),
                spoken="Thứ Năm 12/11, 3 giờ chiều",
            ),
            TODAY,
        )
        == "Thứ Năm 12/11, 3 giờ chiều"
    )
    assert short_label(Moment(iso="bad-iso", spoken="3 giờ chiều"), TODAY) == "3 giờ chiều"

    with_nearest = _outcome(_at(16), outcome="approved", kind="book")
    with_nearest.promotion_failures = [
        PromotionFailure(
            kind="move",
            when="5 giờ chiều mai",
            reason="slot_taken",
            nearest=[_at(17), _at(18)],
        )
    ]
    text_nearest = button_reply(with_nearest, address=ADDRESS, shop_phone=SHOP_PHONE, today=TODAY)
    assert text_nearest.startswith("Dạ em đã đặt xong 4 giờ chiều mai cho chị Lan ạ.")
    assert (
        "Yêu cầu dời lịch lúc 5 giờ chiều mai chưa làm được vì khung giờ đã có khách, "
        "còn trống 5 giờ chiều mai hoặc 6 giờ tối mai, chị Lan chọn giờ khác giúp em nhé."
        in text_nearest
    )

    without_nearest = _outcome(_at(16), outcome="approved", kind="book")
    without_nearest.promotion_failures = [
        PromotionFailure(kind="book", when="5 giờ chiều mai", reason="outside_hours", nearest=[])
    ]
    text_no_nearest = button_reply(without_nearest, address=ADDRESS, shop_phone=SHOP_PHONE, today=TODAY)
    assert (
        "Yêu cầu đặt lịch lúc 5 giờ chiều mai chưa làm được, chị Lan nhắn lại giờ khác giúp em nhé."
        in text_no_nearest
    )

    outside_with_nearest = _outcome(_at(16), outcome="approved", kind="book")
    outside_with_nearest.promotion_failures = [
        PromotionFailure(
            kind="move",
            when="8 giờ tối mai",
            reason="outside_hours",
            nearest=[_at(17)],
        )
    ]
    text_outside = button_reply(outside_with_nearest, address=ADDRESS, shop_phone=SHOP_PHONE, today=TODAY)
    assert "vì khung giờ đã có khách" not in text_outside
    assert (
        "Yêu cầu dời lịch lúc 8 giờ tối mai chưa làm được, "
        "còn trống 5 giờ chiều mai, chị Lan chọn giờ khác giúp em nhé."
        in text_outside
    )


def test_card_fallback_reply_covers_live_queued_nearest_questions_generic_and_drops():
    start = datetime(TOMORROW.year, TOMORROW.month, TOMORROW.day, 15, 0, tzinfo=TZ)
    live_book = Proposal(
        user_id="u-1",
        thread_id="th-1",
        kind="book",
        start_at=start,
        duration_minutes=45,
        service_ids=["65f1a0000000000000000001"],
        expires_at=now_utc() + timedelta(minutes=10),
    )
    txt_live = card_fallback_reply(
        live_book,
        service_names=["Sơn gel"],
        address=ADDRESS,
        today=TODAY,
        queued_summaries=["dời lịch 5 giờ chiều mai"],
        drop_notices=["Yêu cầu đặt lịch gội đầu em chưa làm, chị Lan cần thì nhắn lại ạ."],
    )
    assert (
        "Dạ em đã tạo đề xuất đặt lịch sơn gel lúc 3 giờ chiều mai, chị Lan bấm nút trên thẻ để xác nhận ạ."
        in txt_live
    )
    assert "Sau khi xác nhận, em sẽ gửi tiếp đề xuất dời lịch 5 giờ chiều mai ạ." in txt_live
    assert "Yêu cầu đặt lịch gội đầu em chưa làm, chị Lan cần thì nhắn lại ạ." in txt_live

    live_cancel = Proposal(
        user_id="u-1",
        thread_id="th-1",
        kind="cancel",
        start_at=start,
        duration_minutes=45,
        service_ids=[],
        expires_at=now_utc() + timedelta(minutes=10),
    )
    txt_cancel = card_fallback_reply(live_cancel, service_names=[], address=ADDRESS, today=TODAY)
    assert txt_cancel == "Dạ em đã tạo đề xuất huỷ lịch 3 giờ chiều mai, chị Lan bấm nút trên thẻ để xác nhận ạ."

    txt_nearest = card_fallback_reply(
        None,
        service_names=[],
        address=ADDRESS,
        today=TODAY,
        nearest=["4 giờ chiều mai", "5 giờ chiều mai"],
    )
    assert txt_nearest == "Dạ còn trống 4 giờ chiều mai hoặc 5 giờ chiều mai, chị Lan chọn giờ nào ạ?"

    txt_q = card_fallback_reply(None, service_names=[], address=ADDRESS, today=TODAY, question_fields=["time"])
    assert txt_q == "Dạ chị Lan muốn mấy giờ ạ?"

    txt_generic = card_fallback_reply(None, service_names=[], address=ADDRESS, today=TODAY)
    assert txt_generic == GENERIC_FALLBACK.format(address=ADDRESS)
    for text in (txt_live, txt_cancel, txt_nearest, txt_q, txt_generic):
        for s in split_sentences(text):
            assert _starts_upper(s), s
