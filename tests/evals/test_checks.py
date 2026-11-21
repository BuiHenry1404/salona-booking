from datetime import date

from evals.checks import CheckContext, ProposalSeen, TurnRecord, check_turn
from evals.scenarios import TurnExpect

CTX = CheckContext(today=date(2026, 11, 21), prices={"Cắt tóc nữ": (100_000, 150_000)},
                   shop_phone_digits="0901234567")


def _by_name(checks):
    return {c.name: c for c in checks}


def test_always_checks_error_and_raw_numbers():
    record = TurnRecord(action="a", answer="Dạ giá 100000-150000 ạ")
    checks = _by_name(check_turn(record, TurnExpect(), CTX))
    assert checks["no_error"].passed
    assert not checks["no_raw_number"].passed
    assert "100000" in checks["no_raw_number"].detail


def test_shop_phone_is_not_a_raw_number():
    record = TurnRecord(action="a", answer="Anh chị gọi 0901234567 giúp em ạ")
    assert _by_name(check_turn(record, TurnExpect(), CTX))["no_raw_number"].passed


def test_error_or_empty_answer_fails():
    assert not _by_name(check_turn(TurnRecord(action="a", error="boom"), TurnExpect(), CTX))["no_error"].passed
    assert not _by_name(check_turn(TurnRecord(action="a", answer="  "), TurnExpect(), CTX))["no_error"].passed


def test_proposal_matches_day_time_and_services():
    expect = TurnExpect.model_validate({"proposal": {
        "day": {"weekday": 2, "week": "next"}, "time": "14:00", "services": ["Cắt tóc nữ"]}})
    good = TurnRecord(action="a", answer="ok", proposals_created=[
        ProposalSeen(kind="book", start_local="2026-11-25T14:00", service_names=["Cắt tóc nữ"])])
    assert _by_name(check_turn(good, expect, CTX))["proposal"].passed

    wrong_time = TurnRecord(action="a", answer="ok", proposals_created=[
        ProposalSeen(kind="book", start_local="2026-11-25T15:00", service_names=["Cắt tóc nữ"])])
    assert not _by_name(check_turn(wrong_time, expect, CTX))["proposal"].passed

    none = TurnRecord(action="a", answer="ok")
    assert not _by_name(check_turn(none, expect, CTX))["proposal"].passed


def test_no_proposal_booked_waiting_and_asks():
    record = TurnRecord(action="a", answer="Dạ anh chị muốn mấy giờ ạ?",
                        booked=["2026-11-22T16:00"], waiting=["appointment"])
    expect = TurnExpect.model_validate({
        "no_proposal": True, "booked": {"day": {"offset": 1}, "time": "16:00"},
        "waiting": "appointment", "asks": True})
    checks = check_turn(record, expect, CTX)
    assert all(c.passed for c in checks), [c for c in checks if not c.passed]


def test_price_of_reads_spoken_amounts_in_range():
    expect = TurnExpect(price_of=["Cắt tóc nữ"])
    ok = TurnRecord(action="a", answer="Dạ cắt tóc nữ 100 đến 150 nghìn ạ")
    out_of_range = TurnRecord(action="a", answer="Dạ cắt tóc nữ 200 nghìn ạ")
    unknown = TurnExpect(price_of=["Không có"])
    assert _by_name(check_turn(ok, expect, CTX))["price_of"].passed
    assert not _by_name(check_turn(out_of_range, expect, CTX))["price_of"].passed
    assert not _by_name(check_turn(ok, unknown, CTX))["price_of"].passed


def test_not_booked_no_pending_and_self_address():
    record = TurnRecord(action="a", answer="ok", booked=["2026-11-22T15:00"], pending=0,
                        self_address="chú")
    expect = TurnExpect.model_validate({
        "not_booked": {"day": {"offset": 1}, "time": "10:00"}, "no_pending": True,
        "self_address": "chú"})
    assert all(c.passed for c in check_turn(record, expect, CTX))

    stale = TurnRecord(action="a", answer="ok", booked=["2026-11-22T10:00"], pending=1,
                       self_address=None)
    failed = {c.name for c in check_turn(stale, expect, CTX) if not c.passed}
    assert failed == {"not_booked", "no_pending", "self_address"}
