"""`guard/templates.py`: Vietnamese sentences built from a `ReplyFacts` (guard
rebuild, Task 6). `button_reply` keeps the exact sentences the old
`guard/fallback.py::button_reply` gave (captured before Task 8 deleted it).
"""
from __future__ import annotations

from app.agents.salon.guard.planner import PlanAct, ReplyFacts, build_plan
from app.agents.salon.guard.templates import (
    GENERIC_FALLBACK,
    body,
    button_reply,
    card_fallback_reply,
    compose,
    short_label,
    taken_sentence,
    with_taken,
)
from app.agents.salon.shared.schemas import Moment, PromotionFailure
from app.agents.salon.shared.text_scan import split_sentences
from app.core.clock import TZ, now_utc
from app.models.proposal import Proposal
from tests.salon.guard.builders import DAY, TODAY, at, outcome
from tests.salon.guard.plan_cases import PLAN_CASES, RESULTS, SHOP_PHONE

ADDRESS = "chị Lan"


def _plan(name: str) -> ReplyFacts:
    return build_plan(RESULTS[name])


def test_compose_prefixes_taken():
    plan = _plan("taken_with_free_offer")
    assert compose(plan, ADDRESS) == (
        "Dạ 3 giờ chiều mai đã có khách rồi ạ. "
        "Dạ còn trống 4 giờ chiều mai hoặc 5 giờ chiều mai, "
        f"{ADDRESS} chọn giờ nào ạ?"
    )


def test_with_taken_drops_the_model_text_leading_da():
    """Review F9: the code's taken sentence + a model text starting with "Dạ"
    must not read "Dạ … ạ. Dạ …"."""
    plan = _plan("taken_with_free_offer")
    taken = "Dạ 3 giờ chiều mai đã có khách rồi ạ."
    assert with_taken(plan, ADDRESS, "Dạ chị Lan, còn trống 4 giờ chiều mai ạ?") == (
        f"{taken} Chị Lan, còn trống 4 giờ chiều mai ạ?")
    assert with_taken(plan, ADDRESS, "Dạ, còn trống 4 giờ chiều mai ạ?") == (
        f"{taken} Còn trống 4 giờ chiều mai ạ?")
    assert with_taken(plan, ADDRESS, "dạ vâng, còn trống 4 giờ chiều mai ạ?") == (
        f"{taken} Vâng, còn trống 4 giờ chiều mai ạ?")
    # Not the word "Dạ" (a longer word), or no other text: kept as is.
    assert with_taken(plan, ADDRESS, "Dạo này còn trống 4 giờ ạ?") == (
        f"{taken} Dạo này còn trống 4 giờ ạ?")
    assert with_taken(plan, ADDRESS, "Còn trống 4 giờ chiều mai ạ?") == (
        f"{taken} Còn trống 4 giờ chiều mai ạ?")
    # No taken sentence: the model text is untouched.
    assert with_taken(_plan("greeting"), ADDRESS, "Dạ chào chị ạ.") == "Dạ chào chị ạ."


def test_price_sentence_is_spoken():
    plan = ReplyFacts(acts=[PlanAct(act="price", fields={"service": "Sơn gel",
                                                        "price": "120 đến 150 nghìn"})])
    assert compose(plan, ADDRESS) == "Dạ sơn gel giá 120 đến 150 nghìn ạ."


def test_taken_only_plan():
    plan = ReplyFacts(taken=["3 giờ chiều mai"])
    assert compose(plan, ADDRESS) == "Dạ 3 giờ chiều mai đã có khách rồi ạ."
    assert taken_sentence(plan, ADDRESS) == "Dạ 3 giờ chiều mai đã có khách rồi ạ."
    assert body(plan, ADDRESS) == ""


def test_failed_with_phone():
    plan = _plan("failed_no_nearest")
    assert compose(plan, ADDRESS) == (
        "Chị Lan ơi, 3 giờ chiều mai em chưa ghi được, "
        f"{ADDRESS} gọi giúp em số {SHOP_PHONE} nhé ạ."
    )


def test_failed_with_nearest_has_no_phone():
    plan = _plan("failed_with_nearest")
    text = compose(plan, ADDRESS)
    assert "vừa có người đặt mất rồi" in text
    assert SHOP_PHONE not in text
    assert "Còn trống 4 giờ chiều mai hoặc 5 giờ chiều mai" in text


def test_empty_plan_is_generic():
    plan = ReplyFacts()
    assert plan.is_empty()
    assert compose(plan, ADDRESS) == GENERIC_FALLBACK.format(address=ADDRESS)


def test_button_reply_unchanged_cases():
    """Literal sentences of the old `fallback.button_reply` for the same inputs."""
    approved = outcome(at(16), outcome="approved", kind="book")
    rejected = outcome(at(16), outcome="rejected", kind="book")
    failed_nearest = outcome(at(16), outcome="failed", nearest=[at(17), at(18)])
    failed_no_phone = outcome(at(16), outcome="failed")
    expected = [
        (approved, "Dạ em đã đặt xong 4 giờ chiều mai cho chị Lan ạ."),
        (rejected, "Dạ vâng, em bỏ lịch 4 giờ chiều mai rồi ạ. "
                   "Chị Lan muốn giờ khác thì nhắn em nhé."),
        (failed_nearest, "Dạ 4 giờ chiều mai vừa có người đặt mất rồi ạ. Còn trống 5 giờ chiều "
                         "mai hoặc 6 giờ tối mai, chị Lan nhắn em giờ muốn đặt nhé."),
        (failed_no_phone, "Chị Lan ơi, 4 giờ chiều mai em chưa ghi được, chị Lan gọi giúp em "
                          "số 0912345678 nhé ạ."),
    ]

    for pending_outcome, sentence in expected:
        assert button_reply(pending_outcome, address=ADDRESS, shop_phone=SHOP_PHONE,
                            today=TODAY) == sentence

    assert button_reply(failed_no_phone, address=ADDRESS, shop_phone=None, today=TODAY) == (
        "Dạ 4 giờ chiều mai em chưa ghi được, chị Lan nhắn lại giờ khác giúp em nhé.")


def _starts_upper(sentence: str) -> bool:
    first = next((ch for ch in sentence if ch.isalpha()), "")
    return first == "" or first.isupper()


def test_every_template_sentence_starts_with_a_capital():
    """Controller ruling (Task 8): `{address}` can open a sentence ("chị Lan
    ơi, …"); `body`, `compose` and `taken_sentence` capitalize every sentence."""
    for name, _results, plan in PLAN_CASES:
        for text in (compose(plan, ADDRESS), body(plan, ADDRESS), taken_sentence(plan, ADDRESS)):
            for sentence in split_sentences(text):
                assert _starts_upper(sentence), (name, sentence)
    rejected = ReplyFacts(acts=[PlanAct(act="released", fields={"kind": "book",
                                                               "at": "4 giờ chiều mai"})])
    assert body(rejected, ADDRESS) == (
        "Dạ vâng, em bỏ lịch 4 giờ chiều mai rồi ạ. Chị Lan muốn giờ khác thì nhắn em nhé.")
    failed = build_plan(RESULTS["failed_no_nearest"])
    assert body(failed, ADDRESS).startswith("Chị Lan ơi, ")


def test_short_label_and_button_reply_with_promotion_failures():
    from datetime import datetime, timedelta

    assert short_label(at(15, day=TODAY), TODAY) == "3 giờ chiều hôm nay"
    assert short_label(at(15, day=DAY), TODAY) == "3 giờ chiều mai"
    later = TODAY + timedelta(days=3)
    assert short_label(Moment(iso=datetime(later.year, later.month, later.day, 15, 0, tzinfo=TZ).isoformat(),
                              spoken="Thứ Năm 12/11, 3 giờ chiều"), TODAY) == "Thứ Năm 12/11, 3 giờ chiều"
    assert short_label(Moment(iso="bad-iso", spoken="3 giờ chiều"), TODAY) == "3 giờ chiều"

    with_nearest = outcome(at(16), outcome="approved", kind="book")
    with_nearest.promotion_failures = [
        PromotionFailure(kind="move", when="5 giờ chiều mai", reason="slot_taken", nearest=[at(17), at(18)])
    ]
    text_nearest = button_reply(with_nearest, address=ADDRESS, shop_phone=SHOP_PHONE, today=TODAY)
    assert text_nearest.startswith("Dạ em đã đặt xong 4 giờ chiều mai cho chị Lan ạ.")
    assert "Yêu cầu dời lịch lúc 5 giờ chiều mai chưa làm được vì khung giờ đã có khách, còn trống 5 giờ chiều mai hoặc 6 giờ tối mai, chị Lan chọn giờ khác giúp em nhé." in text_nearest

    without_nearest = outcome(at(16), outcome="approved", kind="book")
    without_nearest.promotion_failures = [
        PromotionFailure(kind="book", when="5 giờ chiều mai", reason="outside_hours", nearest=[])
    ]
    text_no_nearest = button_reply(without_nearest, address=ADDRESS, shop_phone=SHOP_PHONE, today=TODAY)
    assert "Yêu cầu đặt lịch lúc 5 giờ chiều mai chưa làm được, chị Lan nhắn lại giờ khác giúp em nhé." in text_no_nearest


def test_card_fallback_reply_covers_live_queued_nearest_questions_generic_and_drops():
    from datetime import datetime, timedelta

    start = datetime(DAY.year, DAY.month, DAY.day, 15, 0, tzinfo=TZ)
    live_book = Proposal(
        user_id="u-1",
        thread_id="th-1",
        kind="book",
        start_at=start,
        duration_minutes=45,
        service_ids=["nail-gel"],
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
    assert "Dạ em đã tạo đề xuất đặt lịch sơn gel lúc 3 giờ chiều mai, chị Lan bấm nút trên thẻ để xác nhận ạ." in txt_live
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
        None, service_names=[], address=ADDRESS, today=TODAY, nearest=["4 giờ chiều mai", "5 giờ chiều mai"]
    )
    assert txt_nearest == "Dạ còn trống 4 giờ chiều mai hoặc 5 giờ chiều mai, chị Lan chọn giờ nào ạ?"

    txt_q = card_fallback_reply(None, service_names=[], address=ADDRESS, today=TODAY, question_fields=["time"])
    assert txt_q == "Dạ chị Lan muốn mấy giờ ạ?"

    txt_generic = card_fallback_reply(None, service_names=[], address=ADDRESS, today=TODAY)
    assert txt_generic == "Dạ chị Lan nói lại giúp em được không ạ?"
