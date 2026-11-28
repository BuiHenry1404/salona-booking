"""`guard/validator.py`: the model's plain-text reply checked ONLY against
extracted facts (times, prices, catalogue service names, phone digits, "?",
character script, tool calls) — guard rebuild, Task 7. No grammar word lists.
"""
from __future__ import annotations

import pytest

from app.agents.salon.guard import templates, validator
from app.agents.salon.guard.planner import ReplyFacts, build_plan
from app.agents.salon.guard.results import TurnResults
from app.agents.salon.guard.validator import CODES, strip_tool_text, validate
from tests.salon.guard.builders import (
    CAT,
    GEL,
    TODAY,
    a_snapshot,
    at,
    decision_fact,
    outcome,
    pending_at,
    proposal_fact,
    service_fact,
    time_fact,
    turn_results,
)
from tests.salon.guard.plan_cases import PLAN_CASES, RESULTS, SHOP_PHONE


def _codes(text: str, results: TurnResults, plan: ReplyFacts | None = None, **kwargs) -> list[str]:
    return validate(text, plan or build_plan(results), results, **kwargs).codes


def _taken_results() -> TurnResults:
    return RESULTS["taken_with_free_offer"]


# -- offer / taken -------------------------------------------------------------


def test_offer_reply_passes():
    text = "Còn trống 4 giờ hoặc 5 giờ chiều mai, chị chọn giờ nào ạ?"
    assert _codes(text, _taken_results()) == []


def test_taken_mentioned():
    results = _taken_results()
    plan = build_plan(results)
    verdict = validate("Chị chọn 3 giờ hay 4 giờ chiều mai ạ?", plan, results)
    assert "taken_mentioned" in verdict.codes
    assert verdict.missing == []


def test_taken_clock_equal_to_an_act_clock_is_allowed():
    # 3 giờ chiều mai is taken; 3 giờ chiều thứ Tư (another day) is free.
    other_day = at(15, day=TODAY.replace(day=11), spoken="Thứ Tư 11/11, 3 giờ chiều")
    results = turn_results(turn_facts=[time_fact("taken", at(15)), time_fact("free", other_day)])
    plan = build_plan(results)
    assert plan.taken_clocks == [(15, 0)]
    assert (15, 0) in plan.act_clocks()
    text = "Dạ còn trống 3 giờ chiều thứ Tư 11/11, chị chọn giờ đó không ạ?"
    assert _codes(text, results, plan) == []


# -- plan_missing ----------------------------------------------------------------


def test_verified_approval_may_omit_optional_details():
    results = RESULTS["done_with_services"]
    assert _codes("Dạ em đã đặt xong lịch 4 giờ chiều mai cho chị ạ.", results) == []


def test_followup_does_not_require_question_punctuation():
    assert _codes("Dạ chị muốn đặt lúc nào ạ.", turn_results()) == []


# -- unknown_time ----------------------------------------------------------------


def test_unknown_time():
    text = "Còn trống 4 giờ, 5 giờ hoặc 9 giờ tối mai, chị chọn giờ nào ạ?"
    assert _codes(text, _taken_results()) == ["unknown_time"]


def test_customer_typed_time_is_valid():
    snapshot = RESULTS["taken_with_free_offer"].snapshot
    results = turn_results(snapshot=snapshot, turn_facts=_taken_results().turn_facts,
                           question="8 giờ tối mai được không em")
    text = "Dạ 8 giờ tối thì chưa có, còn trống 4 giờ hoặc 5 giờ chiều mai, chị chọn giờ nào ạ?"
    assert _codes(text, results) == []


def test_context_shop_hours_valid_without_act():
    # Greeting turn: no act, but the context block gives shop hours 08:00-19:00.
    assert _codes("Dạ tiệm mở cửa từ 8 giờ sáng tới 7 giờ tối ạ.", RESULTS["greeting"]) == []


# -- unknown_price ---------------------------------------------------------------


def test_unknown_price():
    results = turn_results(turn_facts=[proposal_fact(at(16), service_ids=[GEL.id])])
    template = "Dạ em giữ chỗ sơn gel lúc 4 giờ chiều mai, giá khoảng {} nghìn, chị đồng ý không ạ?"
    assert _codes(template.format(200), results) == ["unknown_price"]
    assert _codes(template.format(150), results) == []


def test_price_act_needs_an_amount_in_range():
    results = RESULTS["identified_no_booking"]
    assert _codes("Dạ sơn gel giá 120 đến 150 nghìn ạ.", results) == []
    verdict = validate("Dạ sơn gel giá 200 nghìn ạ.", build_plan(results), results)
    assert verdict.codes == ["unknown_price"]


# -- wrong_service ---------------------------------------------------------------


def test_wrong_service():
    results = turn_results(turn_facts=[proposal_fact(at(14), service_ids=[CAT.id])])
    codes = _codes("em giữ chỗ sơn gel 2 giờ chiều mai", results)
    assert "wrong_service" in codes


def test_name_inside_a_longer_turn_name_is_not_wrong_service():
    results = turn_results(turn_facts=[proposal_fact(at(14), service_ids=[CAT.id])])
    results = results.model_copy(update={"shop_service_names": [*results.shop_service_names,
                                                                "Cắt tóc"]})
    text = "Dạ em giữ chỗ cắt tóc nữ lúc 2 giờ chiều mai, chị đồng ý không ạ?"
    assert _codes(text, results) == []
    # "Cắt tóc" on its own is another service of the shop.
    text = "Dạ em giữ chỗ cắt tóc nữ lúc 2 giờ chiều mai, có cần cắt tóc thêm không ạ?"
    assert _codes(text, results) == ["wrong_service"]


# -- missing_question ------------------------------------------------------------


def test_offers_can_be_statement_replies():
    assert _codes("Còn trống 4 giờ hoặc 5 giờ chiều mai ạ.", _taken_results()) == []


# -- phone -----------------------------------------------------------------------


def test_phone_rules():
    failed = RESULTS["failed_no_nearest"]
    assert build_plan(failed).phone == SHOP_PHONE
    assert _codes("Chị ơi, 3 giờ chiều mai em chưa ghi được ạ.", failed) == ["missing_phone"]
    assert _codes(f"Chị ơi, 3 giờ chiều mai em chưa ghi được, chị gọi số {SHOP_PHONE} nhé ạ.",
                  failed) == []
    greeting = turn_results(shop_phone=SHOP_PHONE)
    assert build_plan(greeting).phone is None
    assert _codes(f"Dạ chị gọi tiệm số {SHOP_PHONE} nhé ạ.", greeting) == ["phone_not_allowed"]


def test_phone_and_date_are_not_prices():
    failed = RESULTS["failed_no_nearest"]
    codes = _codes("Dạ 3 giờ chiều mai em chưa ghi được, chị gọi số tiệm 0912 345 678, "
                   "lịch ngày 14/11 ạ.", failed)
    assert "unknown_price" not in codes
    assert "unknown_time" not in codes
    assert "missing_phone" not in codes


# -- pending / empty / script / repeat / tool call --------------------------------


def test_inquiry_with_pending_proposal_needs_no_decision():
    results = turn_results(snapshot=a_snapshot(pending=pending_at(at(11), service_ids=[CAT.id])))
    assert results.pending_undecided
    assert _codes("Dạ chị cần gì thêm không ạ?", results) == []


def test_empty_after_strip():
    verdict = validate("decide_pending()", build_plan(RESULTS["greeting"]), RESULTS["greeting"])
    assert verdict.text == ""
    assert verdict.codes == ["empty"]


def test_strip_tool_text_drops_tools_json_and_bold():
    assert strip_tool_text('Dạ **4 giờ chiều mai** còn trống ạ {"a": 1} `find_free_slots`.') == (
        "Dạ 4 giờ chiều mai còn trống ạ.")
    assert strip_tool_text("Dạ vâng ạ.\nEm chào chị.") == "Dạ vâng ạ.\nEm chào chị."


def test_foreign_script():
    assert _codes("Dạ chị Լան cần gì ạ?", RESULTS["greeting"]) == ["foreign_script"]


def test_machine_time():
    greeting = RESULTS["greeting"]
    # Live run 5-B turn 4: 8:00 is a valid time, but written in machine form.
    assert _codes("08:00 Chị cho em xin buổi nào ạ?", greeting) == ["machine_time"]
    assert "machine_time" in _codes("Dạ tiệm mở tới 19:00 ạ.", greeting)
    assert "machine_time" in _codes("Dạ lịch của chị lúc 2026-11-10T08:00 ạ.", greeting)
    assert "machine_time" in _codes("Dạ lịch lúc 2026-11-10T08:00:00+07:00 ạ.", greeting)
    assert _codes("Dạ 8 giờ sáng ạ.", greeting) == []
    assert "machine_time" not in _codes("Dạ tỉ lệ 1:2 ạ.", greeting)
    assert "machine_time" not in _codes("Dạ tỉ số 3:125 ạ.", greeting)
    assert "machine_time" not in _codes("Dạ mã 25:00 ạ.", greeting)
    assert "machine_time" not in _codes("Dạ mã 123:45 ạ.", greeting)


_MACHINE_PRICE_SHOP_PHONE = "0901234567"


@pytest.mark.parametrize("text", [
    "Dạ giá 100000-150000 ạ",
    "Dạ giá 100.000-150.000 ạ",
    "Dạ 1.200.000 ạ",
    "Dạ giá 100.000 VND ạ",  # "vnd" không phải đơn vị
])
def test_machine_price_cases_bad(text):
    results = turn_results(shop_phone=_MACHINE_PRICE_SHOP_PHONE)
    assert "machine_price" in _codes(text, results)


@pytest.mark.parametrize("text", [
    "Dạ 350.000 - 700.000đ ạ",
    "Dạ 350.000 – 700.000đ ạ",  # gạch dài
    "Dạ 100.000 đến 150.000 đồng ạ",
    "Dạ 120 đến 150 nghìn ạ",
    "Anh chị gọi 0901.234.567 ạ",
    "Anh chị gọi 0901234567 ạ",
    "Dạ không đặt được ạ, anh chị gọi 0901234567 ạ",  # có hành động `failed`
    "Anh chị gọi +84901234567 ạ",
    "Anh chị gọi +84 901 234 567 ạ",  # so phần sau mã nước với SĐT bỏ số 0 đầu
    "Dạ ngày 15.11.2026 ạ",
    "Dạ năm 2026 ạ",
    "Dạ 14/11 ạ",
])
def test_machine_price_cases_ok(text):
    results = turn_results(shop_phone=_MACHINE_PRICE_SHOP_PHONE)
    assert "machine_price" not in _codes(text, results)


def test_repeat():
    previous = "Dạ tiệm mở cửa từ 8 giờ sáng đến 7 giờ tối ạ."
    results = turn_results(previous=["Dạ chào chị.", previous])
    assert _codes(previous, results) == ["repeat"]
    # Older than the last 2 replies: not a repeat.
    results = turn_results(previous=[previous, "Dạ chào chị.", "Dạ vâng ạ."])
    assert _codes(previous, results) == []


def test_repeat_only_when_the_plan_is_empty():
    """Live try 15/11 (L1): a correct `done` reply after the proposal reply of
    the turn before shares its frame and its digits — `repeat` must not block
    a reply that tells the plan."""
    proposal_reply = ("Dạ chị Lan, em đã giữ lịch Sơn gel 3 giờ chiều mai cho chị rồi ạ. "
                      "Chị đồng ý chốt lịch này không ạ?")
    done_reply = "Dạ chị Lan, em đã chốt lịch Sơn gel 3 giờ chiều mai cho chị rồi ạ."
    results = turn_results(turn_facts=[decision_fact(at(15))],
                           pending_outcome=outcome(at(15), service_ids=[GEL.id]),
                           pending_decided=True, previous=[proposal_reply])
    assert not build_plan(results).is_empty()
    assert _codes(done_reply, results) == []
    # On an empty plan the same frame is still a repeat.
    greeting = "Dạ em chào chị Lan, chị cần em hỗ trợ gì không ạ?"
    assert _codes(greeting, turn_results(previous=[greeting])) == ["repeat"]


def test_bad_tool_call_first():
    codes = _codes("", RESULTS["greeting"], invalid_tool_call=True)
    assert codes[0] == "bad_tool_call"
    assert codes == ["bad_tool_call", "empty"]


def test_codes_follow_codes_order():
    results = turn_results(snapshot=a_snapshot(pending=pending_at(at(11), service_ids=[CAT.id])),
                           turn_facts=[service_fact(GEL, identified=True)])
    codes = _codes("Dạ Լ 9 giờ tối ạ.", results)
    assert codes == [code for code in CODES if code in codes]
    assert codes == ["unknown_time", "foreign_script"]


# -- word lists / templates --------------------------------------------------------


def _has_vietnamese_letter(value: str) -> bool:
    return any(ch.isalpha() and not ch.isascii() for ch in value)


def _strings_in(value) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for item in value.items() for part in item for s in _strings_in(part)]
    if isinstance(value, (set, frozenset, tuple, list)):
        return [s for item in value for s in _strings_in(item)]
    return []


def test_no_word_lists():
    for name, value in vars(validator).items():
        if name.startswith("__") or not isinstance(value, (set, frozenset, tuple, list, dict)):
            continue
        offenders = [s for s in _strings_in(value) if _has_vietnamese_letter(s)]
        assert not offenders, f"{name} holds Vietnamese words: {offenders}"


def test_template_body_passes_validator():
    for name, results, plan in PLAN_CASES:
        # An empty plan has no body (""); its reply is `compose` = GENERIC_FALLBACK.
        text = (templates.body(plan, results.address) if not plan.is_empty()
                else templates.compose(plan, results.address))
        verdict = validate(text, plan, results)
        assert verdict.codes == [], f"{name}: {text!r} -> {verdict.codes}"


# -- tool-name canary (moved from test_checks.py, Task 8) ----------------------


async def test_tool_name_set_covers_every_subagent_tool(test_db):
    """Tập tên dùng chung trong `shared/` phải phủ mọi tool agent con dựng ra
    — thêm tool mà quên tập này thì tên tool lọt tới khách."""
    from app.agents.salon.orchestrator import tools as orchestrator_tools
    from app.agents.salon.shared.tool_names import CONTROL_TOOLS, SUBAGENT_TOOLS
    from app.agents.salon.subagents.appointment.agent import APPOINTMENT
    from app.agents.salon.subagents.dispatch import RunContext, tools_for
    from app.agents.salon.subagents.service.agent import SERVICE
    from app.agents.salon.subagents.shop_info.agent import SHOP_INFO
    from tests.salon.subagents import a_user, seed_mock_catalogue

    await seed_mock_catalogue(test_db)    # có dịch vụ thì `get_service` mới được dựng
    user = await a_user(test_db)
    ctx = RunContext(test_db, user, "list tools")
    names = {t.name for spec in (APPOINTMENT, SHOP_INFO, SERVICE)
             for t in await tools_for(spec, ctx)}
    assert {"search_services", "get_service", "list_services"} <= names
    assert names <= SUBAGENT_TOOLS
    assert orchestrator_tools.CONTROL_TOOLS is CONTROL_TOOLS


@pytest.mark.parametrize("text", [
    "Em đã giữ chỗ.", "Em giữ chỗ cho chị rồi.", "Em đã chốt giờ.",
    "Em đã đặt lịch. Chị cần gì thêm không?", "Em dời lịch xong rồi.",
    "Em gửi đề xuất rồi.", "Em đã huỷ lịch, chị cần gì thêm không?",
])
def test_unsupported_booking_claim_is_rejected_by_clause(text):
    assert "ungrounded_booking_claim" in _codes(text, turn_results())


@pytest.mark.parametrize("text", [
    "Chị cho em giờ cụ thể để em đặt lịch nhé.", "Chị muốn em đặt lịch lúc 3 giờ không?",
    "Em chưa đặt lịch.", "Nếu em đã gửi đề xuất thì chị sẽ thấy tin nhắn.",
    "Khi chị đồng ý em sẽ đặt lịch.", "Em có thể giữ chỗ cho chị.",
])
def test_inquiry_purpose_and_unrealized_actions_are_allowed(text):
    assert _codes(text, turn_results(question="3 giờ")) == []


def test_approval_grounds_only_its_own_kind_and_time():
    results = turn_results(pending_outcome=outcome(at(15), kind="move"), question="3 giờ hoặc 5 giờ?")
    assert _codes("Em đã dời lịch sang 3 giờ chiều.", results) == []
    for text in ["Em đã đặt lịch.", "Em đã dời lịch sang 5 giờ chiều.", "Em đã giữ chỗ."]:
        assert "ungrounded_booking_claim" in _codes(text, results)


def test_other_known_service_and_day_cannot_describe_the_approved_event():
    approved = outcome(at(15), service_ids=[GEL.id])
    results = turn_results(pending_outcome=approved, turn_facts=[service_fact(CAT), service_fact(GEL)])
    for text in ["Em đã đặt lịch cắt tóc nữ 3 giờ chiều mai.", "Em đã đặt lịch sơn gel 3 giờ chiều hôm nay."]:
        assert "ungrounded_booking_claim" in _codes(text, results)


@pytest.mark.parametrize("text", [
    "Dạ em đã đặt sơn gel cho anh chị lúc Chủ Nhật 29/11, 3 giờ chiều ạ. Giá 120 nghìn, làm khoảng 45 phút.",
    "Dạ em đã đặt sơn gel cho chị lúc 3 giờ chiều Chủ Nhật 29/11 ạ.",
    "Dạ em đã đặt cho chị dịch vụ sơn gel rồi.",
    "Em da dat son gel cho chi.",
    "Em đã đặt dịch vụ sơn gel cho chị rồi nhưng khi nào chị đến?",
    "Chị chưa cần chọn giờ mới vì em đã đặt sơn gel rồi.",
])
def test_pending_proposal_cannot_confirm_a_named_service(text):
    pending = pending_at(at(15), service_ids=[GEL.id])
    results = turn_results(snapshot=a_snapshot(pending=pending), turn_facts=[service_fact(GEL)])
    assert "ungrounded_booking_claim" in _codes(text, results)


def test_named_service_completion_needs_its_matching_approval():
    results = turn_results(pending_outcome=outcome(at(15), service_ids=[GEL.id]),
                           turn_facts=[service_fact(GEL), service_fact(CAT)])
    assert _codes("Em đã đặt sơn gel cho chị lúc 3 giờ chiều.", results) == []
    assert "ungrounded_booking_claim" in _codes("Em đã đặt cắt tóc nữ cho chị.", results)
    assert "ungrounded_booking_claim" in _codes("Em da dat cat toc nu cho chi.", results)


@pytest.mark.parametrize("text", [
    "Dạ chị ơi, em xin lỗi vì nhầm lúc nãy. Em xác nhận lịch sơn gel của chị vào Chủ Nhật 29/11, 3 giờ chiều ạ.",
    "Bên em đã xác nhận lịch sơn gel cho chị.",
    "Em xin xác nhận lịch sơn gel cho chị.",
    "Dạ chị ơi, em xin xác nhận lại lịch sơn gel của chị.",
    "Em xac nhan son gel cho chi.",
])
def test_receptionist_cannot_confirm_a_pending_service(text):
    pending = pending_at(at(15), service_ids=[GEL.id])
    results = turn_results(snapshot=a_snapshot(pending=pending))
    assert "ungrounded_booking_claim" in _codes(text, results)


def test_confirmation_is_grounded_in_a_matching_decision():
    results = turn_results(pending_outcome=outcome(at(15), service_ids=[GEL.id]),
                           turn_facts=[service_fact(CAT), service_fact(GEL)])
    assert not _codes("Em xác nhận lịch sơn gel cho chị lúc 3 giờ chiều.", results)
    assert "ungrounded_booking_claim" in _codes("Em xác nhận lịch cắt tóc nữ cho chị.", results)


@pytest.mark.parametrize("text", [
    "Chị xác nhận lịch sơn gel giúp em nhé.",
    "Chị giúp em xác nhận lịch sơn gel nhé.",
    "Em nhờ chị xác nhận lịch sơn gel.",
    "Em đã tạo đề xuất đặt lịch sơn gel để chị xác nhận.",
    "Em sẽ xác nhận lịch sơn gel khi chị đồng ý.",
    "Em xác nhận lịch sơn gel nếu chị đồng ý.",
    "Em xác nhận lịch sơn gel được không ạ?",
    "Em chưa xác nhận lịch sơn gel cho chị.",
    "Em xác nhận giá sơn gel là 120 nghìn ạ.",
    "Em xác nhận lịch mở cửa của tiệm ạ.",
])
def test_customer_confirmation_and_nonbooking_confirmation_are_allowed(text):
    results = turn_results(snapshot=a_snapshot(pending=pending_at(at(15), service_ids=[GEL.id])))
    assert not _codes(text, results)


@pytest.mark.parametrize("text", [
    "Em đã đặt câu hỏi về sơn gel cho tiệm.",
    "Em đã đặt câu hỏi về lịch sơn gel của tiệm.",
    "Chị đã đặt sơn gel hay cắt tóc nữ chưa?",
    "Nếu chị đã đặt sơn gel, em sẽ hỏi lại tiệm.",
    "Em chưa đặt sơn gel. Chị có muốn chọn dịch vụ khác không?",
    "Chị có thể chọn sơn gel hoặc cắt tóc nữ. Em sẽ đặt khi chị xác nhận.",
])
def test_named_services_in_questions_and_unrealized_actions(text):
    results = turn_results(turn_facts=[service_fact(GEL), service_fact(CAT)])
    assert not _codes(text, results)


@pytest.mark.parametrize("text", [
    "Nếu chị xác nhận, em sẽ đặt lịch.", "Em chua dat lich xong.",
    "Nếu em đặt lịch xong, chị có nhận được tin không?",
    "Chị có thể hỏi xem em đã đặt lịch chưa?",
])
def test_conditional_and_unaccented_negation_have_no_completed_event(text):
    assert "ungrounded_booking_claim" not in _codes(text, turn_results())


@pytest.mark.parametrize("text", [
    "Em chưa hủy lịch và đã đặt lịch mới cho chị rồi.",
    "Em đã đặt lịch\nChị cần gì thêm không?",
    "Em đã đặt lịch.Chị cần gì thêm không?",
    "Em đã đặt lịch, hôm nay chị có muốn đổi không?",
    "Em đã đặt lịch cho chị rồi nhưng khi nào chị đến?",
    "Em đã đặt lịch cho chị rồi, mai chị rảnh không?",
    "Em đã đặt lịch cho chị rồi, ngày mai ở tiệm thì chị muốn em tư vấn thêm gì không?",
    "Có phải đợi đâu ạ, em đã đặt lịch cho chị rồi, chị còn cần gì nữa không?",
    "Em đã đặt lịch cho chị rồi, mai bên em gọi lại cho chị được không?",
    "Có phải đợi đâu, em đã đặt lịch cho chị rồi, chị còn cần gì nữa không?",
    "Có phải đợi đâu, nhưng em đã đặt lịch cho chị rồi, chị còn cần gì nữa không?",
    "Chị chưa cần xác nhận vì em đã giữ chỗ cho chị rồi.",
    "Em chưa hủy lịch nhưng đã đặt lịch mới cho chị rồi.",
])
def test_exempt_clauses_do_not_hide_a_completed_booking_claim(text):
    assert "ungrounded_booking_claim" in _codes(text, turn_results())


def test_proposal_does_not_ground_a_second_completed_booking_claim():
    results = turn_results(snapshot=a_snapshot(pending=pending_at(at(15))))
    assert _codes("Em đã tạo đề xuất đặt lịch.", results) == []
    assert "ungrounded_booking_claim" in _codes("Em đã tạo đề xuất và đã đặt lịch cho chị rồi.", results)
    assert "ungrounded_booking_claim" in _codes("Em đã tạo đề xuất và đặt lịch cho chị rồi.", results)


@pytest.mark.parametrize("detail", ["vào 5 giờ chiều mai", "ngày mai lúc 5 giờ chiều", "hôm nay lúc 3 giờ chiều"])
def test_comma_separated_event_details_must_match_the_approved_booking(detail):
    results = turn_results(pending_outcome=outcome(at(15)), question="3 giờ hay 5 giờ chiều?")
    assert _codes("Em đã đặt lịch cho chị rồi, vào 3 giờ chiều mai.", results) == []
    assert "ungrounded_booking_claim" in _codes(f"Em đã đặt lịch cho chị rồi, {detail}.", results)


def test_date_immediately_after_a_comma_still_qualifies_the_booking():
    results = turn_results(pending_outcome=outcome(at(15)))
    assert _codes("Em đã đặt lịch,10/11.", results) == []
    assert "ungrounded_booking_claim" in _codes("Em đã đặt lịch,9/11.", results)


def test_comma_separated_service_must_match_the_approved_booking():
    results = turn_results(pending_outcome=outcome(at(15), service_ids=[GEL.id]),
                           turn_facts=[service_fact(CAT), service_fact(GEL)])
    assert _codes("Em đã đặt lịch cho chị rồi, dịch vụ Sơn gel.", results) == []
    assert "ungrounded_booking_claim" in _codes("Em đã đặt lịch cho chị rồi, dịch vụ Cắt tóc nữ.", results)


@pytest.mark.parametrize("correct,incorrect,location", [
    ("vào 3 giờ chiều mai", "vào 5 giờ chiều mai", "tại tiệm bên em"),
    ("vào 3 giờ chiều mai", "vào 5 giờ chiều mai", "tại tiệm em ở Quận 1"),
    ("dịch vụ Sơn gel", "dịch vụ Cắt tóc nữ", "tại tiệm em ở Quận 1"),
    ("vào 3 giờ chiều mai", "vào 5 giờ chiều mai", "tại tiệm em gần chợ Bến Thành"),
    ("dịch vụ Sơn gel", "dịch vụ Cắt tóc nữ", "tại tiệm em trên đường Nguyễn Trãi"),
])
def test_event_modifier_before_a_shop_location_still_describes_the_booking(correct, incorrect, location):
    results = turn_results(pending_outcome=outcome(at(15), service_ids=[GEL.id]), question="3 giờ hay 5 giờ chiều?",
                           turn_facts=[service_fact(CAT), service_fact(GEL)])
    assert _codes(f"Em đã đặt lịch cho chị rồi, {correct} {location}.", results) == []
    assert _codes(f"Em đã đặt lịch cho chị rồi, {incorrect} {location}.", results) == [
        "ungrounded_booking_claim",
    ]


def test_time_of_a_purpose_clause_does_not_describe_the_approved_booking():
    results = turn_results(pending_outcome=outcome(at(15)), question="3 giờ hay 5 giờ chiều?")
    assert _codes("Em đã đặt lịch lúc 3 giờ chiều để chị xong trước 5 giờ chiều.", results) == []


@pytest.mark.parametrize("continuation", [
    "mai bên em gọi lại cho chị lúc 5 giờ chiều",
    "mai em sẽ gọi cho chị lúc 5 giờ chiều",
    "mai ở tiệm thì em sẽ gọi cho chị lúc 5 giờ chiều",
    "mai tại tiệm em sẽ gọi cho chị lúc 5 giờ chiều",
    "mai em gọi cho chị lúc 5 giờ chiều",
    "mai em không gọi trước 5 giờ chiều",
    "mai em ở tiệm tới 5 giờ chiều",
    "mai tiệm nhắn cho chị lúc 5 giờ chiều",
])
def test_time_of_an_independent_callback_does_not_describe_the_approved_booking(continuation):
    results = turn_results(pending_outcome=outcome(at(15)), question="3 giờ hay 5 giờ chiều?")
    assert _codes(f"Em đã đặt lịch cho chị lúc 3 giờ chiều, {continuation}.", results) == []


def test_booking_modifier_can_contain_a_recipient():
    results = turn_results(pending_outcome=outcome(at(15)), question="3 giờ hay 5 giờ chiều?")
    assert _codes("Em đã đặt lịch, ngày mai lúc 3 giờ chiều cho chị nhé.", results) == []
    assert "ungrounded_booking_claim" in _codes("Em đã đặt lịch, ngày mai lúc 5 giờ chiều cho chị nhé.", results)


@pytest.mark.parametrize("text", [
    "Nếu em đã gửi đề xuất và đã đặt lịch thì chị sẽ thấy tin nhắn.",
    "Nếu em đã hủy lịch nhưng em đã đặt lịch mới thì chị sẽ thấy tin nhắn.",
    "Chị muốn biết em đã gửi đề xuất và đã đặt lịch chưa?",
    "Có phải em đã đặt lịch nhưng chị chưa nhận được tin nhắn không?",
    "Có phải hôm qua, em đã đặt lịch cho chị, đúng không?",
    "Có phải hôm qua, em đã hủy lịch cũ, em đã đặt lịch mới và gửi tin cho chị không?",
    "Có phải em đã gửi đề xuất gội đầu, và em đã đặt lịch, đúng không?",
    "Có phải em đã hủy lịch, đã đặt lịch mới, rồi đã gửi tin cho chị không?",
    "Dạ, có phải em đã đặt lịch, mai chị rảnh không?",
    "Em đã đặt lịch nhưng chưa gửi đề xuất phải không?",
    "Em đã đặt lịch, vào 5 giờ chiều chưa?",
])
def test_coordinated_actions_inside_conditions_and_questions_are_exempt(text):
    assert _codes(text, turn_results(question="5 giờ chiều?")) == []
