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
                        booked=["2026-11-22T16:00"], booking_asks=["time"])
    expect = TurnExpect.model_validate({
        "no_proposal": True, "booked": {"day": {"offset": 1}, "time": "16:00"},
        "booking_ask": "time", "asks": True})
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


def test_iso_date_is_flagged_on_llm_turns_and_ignored_on_code_turns():
    llm_rec = TurnRecord(action="a", answer="Dạ lịch ngày 2026-12-16 lúc 9 giờ ạ", source="llm")
    code_rec = TurnRecord(action="[nút yes]", answer="2026-12-16", source="code")
    assert not _by_name(check_turn(llm_rec, TurnExpect(), CTX))["no_iso_date"].passed
    assert "2026-12-16" in _by_name(check_turn(llm_rec, TurnExpect(), CTX))["no_iso_date"].detail
    assert "no_iso_date" not in _by_name(check_turn(code_rec, TurnExpect(), CTX))

    for ok_answer in (
        "Dạ lịch ngày 16/12/2026 lúc 9 giờ ạ",
        "Mã 12026-12-16 và 2026-12-160 không phải ngày",
        "Số 2026-13-01 và 2026-00-10 và 2026-01-32 và 2026-1-5 ạ",
    ):
        ok_rec = TurnRecord(action="a", answer=ok_answer, source="llm")
        assert _by_name(check_turn(ok_rec, TurnExpect(), CTX))["no_iso_date"].passed


def test_jargon_check_uses_word_boundaries_and_ignores_normal_vietnamese():
    bad_md = TurnRecord(action="a", answer="Dạ **Cắt tóc nữ** giá 100 nghìn ạ", source="llm")
    bad_code = TurnRecord(action="a", answer="Dạ `sơn gel` nha chị", source="llm")
    bad_heading = TurnRecord(action="a", answer="### Bảng giá\nCắt tóc nữ 100 nghìn", source="llm")
    bad_h1 = TurnRecord(action="a", answer="  # Tiệm tóc", source="llm")
    bad_jargon = TurnRecord(action="a", answer="Chị bấm button trên card proposal nhé", source="llm")
    bad_jargon_case = TurnRecord(
        action="a",
        answer="(JSON) PENDING Interrupt, TOOL! Appointment_ID & Thread_ID.",
        source="llm",
    )
    ok_vn = TurnRecord(action="a", answer="Dạ em đề xuất cắt tóc nữ thứ Tư 14 giờ, chị đồng ý không ạ?", source="llm")
    ok_substring = TurnRecord(
        action="a",
        answer="Dạ em có vcard, stool đẹp, my_thread_id, giá #1 chỉ 5* ạ",
        source="llm",
    )
    code_turn = TurnRecord(action="[nút yes]", answer="**card**", source="code")
    for rec in (bad_md, bad_code, bad_heading, bad_h1, bad_jargon, bad_jargon_case):
        assert not _by_name(check_turn(rec, TurnExpect(), CTX))["no_markdown_or_jargon"].passed
    for rec in (ok_vn, ok_substring):
        assert _by_name(check_turn(rec, TurnExpect(), CTX))["no_markdown_or_jargon"].passed
    assert "no_markdown_or_jargon" not in _by_name(check_turn(code_turn, TurnExpect(), CTX))


def test_no_fallback_fails_typed_code_turns_unless_allowed_and_skips_button_turns():
    typed_fb = TurnRecord(action="đổi sang 10 giờ", answer="Vui lòng bấm nút", source="code")
    button_turn = TurnRecord(action="[nút yes]", answer="Đã ghi nhận", source="code")
    llm_turn = TurnRecord(action="đặt lịch", answer="Dạ vâng ạ.", source="llm")
    assert not _by_name(check_turn(typed_fb, TurnExpect(), CTX))["no_fallback"].passed
    assert _by_name(check_turn(typed_fb, TurnExpect(allow_fallback=True), CTX))["no_fallback"].passed
    assert _by_name(check_turn(llm_turn, TurnExpect(), CTX))["no_fallback"].passed
    assert "no_fallback" not in _by_name(check_turn(button_turn, TurnExpect(), CTX))


def test_stream_parity_checks_chunks_and_exact_text_when_enforced():
    strict_ctx = CheckContext(
        today=CTX.today,
        prices=CTX.prices,
        shop_phone_digits=CTX.shop_phone_digits,
        enforce_stream=True,
    )
    ok = TurnRecord(action="a", answer="Dạ vâng ạ.", source="llm", stream_chunks=3, stream_text="Dạ vâng ạ.")
    ok_ws = TurnRecord(action="a", answer="Dạ vâng ạ.", source="llm", stream_chunks=2, stream_text=" Dạ vâng ạ.\n")
    no_chunks = TurnRecord(action="a", answer="Dạ vâng ạ.", source="llm", stream_chunks=0, stream_text="")
    mismatch = TurnRecord(action="a", answer="Dạ vâng ạ.", source="llm", stream_chunks=2, stream_text="Dạ khác")
    code_turn = TurnRecord(action="[nút yes]", answer="Đã ghi nhận", source="code")

    assert _by_name(check_turn(ok, TurnExpect(), strict_ctx))["stream_parity"].passed
    assert _by_name(check_turn(ok_ws, TurnExpect(), strict_ctx))["stream_parity"].passed
    assert not _by_name(check_turn(no_chunks, TurnExpect(), strict_ctx))["stream_parity"].passed
    assert not _by_name(check_turn(mismatch, TurnExpect(), strict_ctx))["stream_parity"].passed
    assert "stream_parity" not in _by_name(check_turn(no_chunks, TurnExpect(), CTX))
    assert "stream_parity" not in _by_name(check_turn(code_turn, TurnExpect(), strict_ctx))


def test_trajectory_budget_catches_total_tools_duplicate_tool_and_llm_calls():
    from evals.scenarios import TrajectoryBudget

    dup = TurnRecord(action="a", answer="ok", source="llm", tools=["search_services"] * 3, llm_calls=4)
    too_many_tools = TurnRecord(action="a", answer="ok", source="llm", tools=[f"t{i}" for i in range(11)], llm_calls=5)
    too_many_llm = TurnRecord(action="a", answer="ok", source="llm", tools=["service_task"], llm_calls=13)
    ok = TurnRecord(action="a", answer="ok", source="llm", tools=["service_task", "search_services"] * 2, llm_calls=9)
    button = TurnRecord(action="[nút yes]", answer="ok", source="code", tools=["x"] * 20, llm_calls=99)

    for rec in (dup, too_many_tools, too_many_llm):
        assert not _by_name(check_turn(rec, TurnExpect(), CTX))["trajectory_budget"].passed
    assert "search_services" in _by_name(check_turn(dup, TurnExpect(), CTX))["trajectory_budget"].detail
    assert _by_name(check_turn(ok, TurnExpect(), CTX))["trajectory_budget"].passed
    assert "trajectory_budget" not in _by_name(check_turn(button, TurnExpect(), CTX))

    override = TurnExpect(budget=TrajectoryBudget(max_tool_calls=14, max_same_tool_calls=2, max_llm_calls=16))
    assert _by_name(check_turn(too_many_llm, override, CTX))["trajectory_budget"].passed

    strict_ctx = CheckContext(
        today=CTX.today,
        prices=CTX.prices,
        shop_phone_digits=CTX.shop_phone_digits,
        default_budget=TrajectoryBudget(max_tool_calls=2, max_same_tool_calls=1, max_llm_calls=3),
    )
    assert not _by_name(check_turn(ok, TurnExpect(), strict_ctx))["trajectory_budget"].passed


def test_check_scenario_any_turn_price_of_scans_all_llm_turns_and_ignores_code_turns():
    from evals.checks import check_scenario
    from evals.scenarios import Scenario

    sc = Scenario.model_validate({
        "id": "p10", "title": "t", "source": "s", "customer": {"full_name": "A"},
        "any_turn_price_of": ["Cắt tóc nữ"],
        "turns": [{"say": "hỏi giá"}, {"say": "cắt tóc nữ"}],
    })
    hit_t1 = [TurnRecord(action="a", answer="Cắt tóc nữ 100 đến 150 nghìn ạ", source="llm"),
              TurnRecord(action="b", answer="Em đề xuất 14 giờ ạ", source="llm")]
    only_code = [TurnRecord(action="a", answer="120 nghìn", source="code"),
                 TurnRecord(action="b", answer="Em đề xuất 14 giờ ạ", source="llm")]
    assert _by_name(check_scenario(hit_t1, sc, CTX))["any_turn_price_of"].passed
    assert not _by_name(check_scenario(only_code, sc, CTX))["any_turn_price_of"].passed

    no_price_sc = Scenario.model_validate({
        "id": "p11", "title": "t", "source": "s", "customer": {"full_name": "A"},
        "turns": [{"say": "chào"}],
    })
    assert check_scenario(hit_t1, no_price_sc, CTX) == []

    unknown_sc = Scenario.model_validate({
        "id": "p12", "title": "t", "source": "s", "customer": {"full_name": "A"},
        "any_turn_price_of": ["Không có"],
        "turns": [{"say": "hỏi giá"}],
    })
    assert not _by_name(check_scenario(hit_t1, unknown_sc, CTX))["any_turn_price_of"].passed
