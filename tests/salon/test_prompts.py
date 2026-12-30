"""Prompt invariants for `app/agents/salon` (pure English, no Vietnamese diacritics, no forbidden address words)."""
from __future__ import annotations

import importlib
import pkgutil

import pytest

import app.agents.salon as salon_package
from app.agents.salon.orchestrator.prompt import ORCHESTRATOR_PROMPT
from app.agents.salon.subagents.appointment.prompt import APPOINTMENT_PROMPT

_VIETNAMESE = set(
    "àáảãạăắằẳẵặâấầẩẫậèéẻẽẹêếềểễệìíỉĩịòóỏõọôốồổỗộơớờởỡợùúủũụưứừửữựỳýỷỹỵđ"
)
_FORBIDDEN_ADDRESS = {"con", "cô", "chú", "bác"}
_CUSTOMER_FACING = {"ORCHESTRATOR_PROMPT"}


def _all_prompts() -> dict[str, str]:
    found: dict[str, str] = {}
    for info in pkgutil.walk_packages(salon_package.__path__, prefix="app.agents.salon."):
        module = importlib.import_module(info.name)
        for name, value in vars(module).items():
            if not (name.endswith("_PROMPT") and isinstance(value, str)):
                continue
            same = [key for key, seen in found.items() if seen is value]
            if same and not info.name.rsplit(".", 1)[1].startswith("prompt"):
                continue
            for key in same:
                del found[key]
            found[f"{info.name}.{name}"] = value
    return found


PROMPTS = _all_prompts()


def _words(text: str) -> set[str]:
    cleaned = "".join(ch.lower() if ch.isalpha() else " " for ch in text)
    return set(cleaned.split())


def test_every_known_prompt_is_discovered():
    names = {key.rsplit(".", 1)[1] for key in PROMPTS}
    assert {
        "ORCHESTRATOR_PROMPT",
        "SUMMARY_PROMPT",
        "APPOINTMENT_PROMPT",
        "SHOP_INFO_PROMPT",
        "SERVICE_PROMPT",
    } <= names


@pytest.mark.parametrize("key", sorted(PROMPTS), ids=sorted(PROMPTS))
def test_prompts_are_english_without_vietnamese_samples(key):
    prompt = PROMPTS[key]
    accented = sorted({ch for ch in prompt.lower() if ch in _VIETNAMESE})
    assert not accented, (key, accented)
    assert not (_words(prompt) & _FORBIDDEN_ADDRESS), (key, _words(prompt) & _FORBIDDEN_ADDRESS)
    if key.rsplit(".", 1)[1] in _CUSTOMER_FACING:
        assert "Address" in prompt, key


def _flat(prompt: str) -> str:
    return " ".join(prompt.split())


def test_orchestrator_prompt_forbids_markdown():
    assert "no Markdown" in _flat(ORCHESTRATOR_PROMPT)


def test_appointment_prompt_requires_explicit_hold_and_grounded_target():
    flat = _flat(APPOINTMENT_PROMPT)
    assert "you MUST call hold_slot" in flat
    assert 'purpose="target_booking"' in flat
    assert "Ask which appointment when several bookings match" in flat
    assert "service_query_unmatched" in flat


def test_orchestrator_prompt_has_no_segment_rules():
    flat = _flat(ORCHESTRATOR_PROMPT)
    assert "segment" not in flat
    assert "Reply facts" not in flat
    assert "ref and role" not in flat


def test_prompt_describes_plain_text_proposals_and_truth_rules():
    prompt = _flat(ORCHESTRATOR_PROMPT)
    for token in (
        "propose_book",
        "propose_move",
        "propose_cancel",
        "service_ids",
        "start_at",
        "target_id",
        "Recently verified",
        "Re-time available",
        "Never claim a booking, move, or cancellation is completed",
    ):
        assert token in prompt, token
    for removed in ("TurnOutcomeDict", "decide_pending", "Booking state", "BookingMutationDict", "<reply_plan>"):
        assert removed not in prompt, removed


def _descriptions(schema) -> list[str]:
    if isinstance(schema, dict):
        found = [schema["description"]] if isinstance(schema.get("description"), str) else []
        return found + [d for value in schema.values() for d in _descriptions(value)]
    if isinstance(schema, list):
        return [d for value in schema for d in _descriptions(value)]
    return []


def _accented(text: str) -> list[str]:
    return sorted({ch for ch in text.lower() if ch in _VIETNAMESE})


def test_orchestrator_tool_descriptions_are_english():
    from app.agents.salon.orchestrator.tools import make_orchestrator_tools

    tools = make_orchestrator_tools(None, None, None)
    assert {tool.name for tool in tools} == {
        "appointment_task",
        "shop_info_task",
        "service_task",
        "propose_book",
        "propose_move",
        "propose_cancel",
        "remember_address",
    }
    for tool in tools:
        texts = [tool.description, *_descriptions(tool.tool_call_schema.model_json_schema())]
        for text in texts:
            assert not _accented(text), (tool.name, text)
            assert not (_words(text) & _FORBIDDEN_ADDRESS), (tool.name, text)


def test_prompts_stay_within_character_ceilings():
    from app.agents.salon.subagents.service.prompt import SERVICE_PROMPT

    assert len(ORCHESTRATOR_PROMPT) <= 6500, len(ORCHESTRATOR_PROMPT)
    assert len(APPOINTMENT_PROMPT) <= 3500, len(APPOINTMENT_PROMPT)
    assert len(SERVICE_PROMPT) <= 900, len(SERVICE_PROMPT)


def test_appointment_prompt_grounds_alternatives_after_failed_checks():
    flat = _flat(APPOINTMENT_PROMPT)
    assert "nearby slots returned by the tool" in flat
    assert "reporting the conflict and alternatives" in flat


def test_appointment_prompt_maps_all_purposes():
    flat = _flat(APPOINTMENT_PROMPT)
    for token in (
        "Purpose",
        'purpose="booking_slot"',
        'purpose="target_booking"',
        'purpose="inquiry"',
        "replaces_appointment_id",
    ):
        assert token in flat, token


def test_appointment_prompt_leaves_cancelling_to_the_receptionist():
    flat = _flat(APPOINTMENT_PROMPT)
    assert "Once uniquely resolved, finish ok: the receptionist proposes the cancellation" in flat
    assert "never report it as unsupported or failed" in flat


def test_shop_info_prompt_requires_parse_time_before_is_open_at():
    from app.agents.salon.subagents.shop_info.prompt import SHOP_INFO_PROMPT

    flat = _flat(SHOP_INFO_PROMPT)
    assert 'parse_time with purpose="inquiry"' in flat
    assert "is_open_at" in flat


def test_orchestrator_prompt_checks_every_named_time_with_appointment_task():
    flat = _flat(ORCHESTRATOR_PROMPT)
    assert "always call appointment_task" in flat
    assert "never offer or promise a time not checked by appointment_task" in flat
    assert "Re-time available" in flat
    assert 'pass ONLY their time words (never add "today")' in flat


def test_orchestrator_prompt_lets_the_customers_own_form_of_address_win():
    flat = _flat(ORCHESTRATOR_PROMPT)
    assert "Address line" in flat
    assert "their own words win: call remember_address with that form" in flat


def test_service_prompt_identifies_a_single_search_match():
    from app.agents.salon.subagents.service.prompt import SERVICE_PROMPT

    flat = _flat(SERVICE_PROMPT)
    assert 'match_type="full"' in flat
    assert "without get_service" in flat
    assert "Orchestrator request" in flat
    assert "Customer said" not in flat
    assert "Purpose" in flat
    assert 'finish need_info with question_fields ["service"]' in flat
    assert "get_service only per chosen id from partial/multiple/list candidates" in flat
    assert "inquiry" in flat
    assert "only part of a service name" not in flat
    assert "whole catalogue name" not in flat


def test_service_prompt_separates_services_together_from_a_choice():
    from app.agents.salon.subagents.service.prompt import SERVICE_PROMPT

    flat = _flat(SERVICE_PROMPT)
    assert "several services to do together, search each one separately" in flat
    assert "if every search has one full hit, finish ok with all of them" in flat
    assert "or the customer is choosing between services, finish need_info" in flat


def _section(prompt: str, heading: str) -> str:
    lines = prompt.splitlines()
    start = lines.index(heading)
    end = next(
        (
            i
            for i in range(start + 1, len(lines))
            if lines[i] and not lines[i][0].isspace() and not lines[i].startswith("-") and lines[i].endswith(":")
        ),
        len(lines),
    )
    return _flat("\n".join(lines[start + 1:end]))


_ORCHESTRATOR_SECTIONS = (
    "What you receive:",
    "How a turn works:",
    "Tools:",
    "Specialist questions:",
    "Writing the reply:",
)


def test_orchestrator_prompt_section_order():
    lines = ORCHESTRATOR_PROMPT.splitlines()
    positions = [lines.index(heading) for heading in _ORCHESTRATOR_SECTIONS]
    assert positions == sorted(positions)
    assert "Booking outcome:" not in lines


def test_orchestrator_prompt_explains_how_a_turn_works():
    turn = _section(ORCHESTRATOR_PROMPT, "How a turn works:")
    assert "in parallel" in turn
    assert "proposal tools" in turn
    assert "one plain-text Vietnamese reply covering every request" in turn
    assert "TurnOutcomeDict" not in turn


def test_orchestrator_prompt_inputs_section_holds_no_behaviour_rules():
    inputs = _section(ORCHESTRATOR_PROMPT, "What you receive:")
    for token in ("<context>", "Recently verified", "Re-time available", "pending proposal", "Customer said (untrusted):", "summary"):
        assert token in inputs, token
    for rule in ("Call needed specialists", "Never claim", "Never mention"):
        assert rule not in inputs, rule


def test_orchestrator_prompt_length_and_need_info_rules_do_not_conflict():
    flat = _flat(ORCHESTRATOR_PROMPT)
    assert "one or two short sentences" not in flat
    assert "as short as possible while answering" in flat
    assert "Answer a separate inquiry on its own" in flat


def test_orchestrator_prompt_has_one_address_rule_and_one_price_rule():
    flat = _flat(ORCHESTRATOR_PROMPT)
    bullets = [
        line
        for line in ORCHESTRATOR_PROMPT.splitlines()
        if line.startswith("- ") and "remember_address" in line
    ]
    assert len(bullets) == 1, bullets
    assert flat.count("Prices are ranges") == 1
    assert "quote ONLY services and prices in <verified_db_state>" in flat


def test_orchestrator_prompt_forbids_verified_internal_label_leak():
    flat = _flat(ORCHESTRATOR_PROMPT)
    writing = _section(ORCHESTRATOR_PROMPT, "Writing the reply:")
    assert "verified prices" not in flat.lower()
    assert "verified services" not in flat.lower()
    assert "verified catalog" not in flat.lower()
    assert "verified nearby" not in flat.lower()
    assert 'internal labels like "verified"' in writing


def test_orchestrator_prompt_lets_the_customer_drop_a_request():
    flat = _flat(ORCHESTRATOR_PROMPT)
    assert "When the customer drops a request" in flat
    assert '"never mind"' in flat
    assert "acknowledge it and do not ask that waiting question again" in flat


def test_orchestrator_prompt_continues_a_booking_after_a_service_answer():
    flat = _flat(ORCHESTRATOR_PROMPT)
    assert "answers a service question" in flat
    assert "asked to book with a time" in flat
    assert "call appointment_task" in flat
    assert "never compute the date yourself" in flat


def test_task_instructions_match_1arg_subagent_and_propose_contracts():
    tools = _section(ORCHESTRATOR_PROMPT, "Tools:")
    for sig in (
        "service_task(request, purpose)",
        "shop_info_task(request)",
        "appointment_task(request, purpose)",
        "remember_address(form)",
        "propose_book(start_at, service_ids)",
        "propose_move(target_id, start_at, service_ids)",
        "propose_cancel(target_id)",
        "service_needs_clarification",
        "service_lookup_failed",
    ):
        assert sig in tools, sig
    assert all(
        obsolete not in ORCHESTRATOR_PROMPT
        for obsolete in (
            "operation_id",
            "validate_book",
            "validate_move",
            "resolve_cancel",
            "check_availability",
            "list_appointments",
            "cancel_target",
            "move_target",
            "asks_price",
            "continue_session",
            "service_refs",
            "appointment_refs",
            "HOLD exact requested slot",
        )
    )


def test_orchestrator_prompt_forbids_english_ui_loanwords():
    flat = _flat(ORCHESTRATOR_PROMPT)
    assert 'Always use natural Vietnamese words for UI elements (never English loanwords like "card" or "button").' in flat
    assert "Card #1" not in ORCHESTRATOR_PROMPT


def test_orchestrator_prompt_always_calls_service_task_for_broad_booking_categories():
    flat = _flat(ORCHESTRATOR_PROMPT)
    assert "broad service category" in flat
    assert "call service_task" in flat
    assert "catalog options" in flat


def test_orchestrator_prompt_binds_to_verified_db_state_and_forbids_tool_preamble():
    flat = _flat(ORCHESTRATOR_PROMPT)
    inputs = _section(ORCHESTRATOR_PROMPT, "What you receive:")
    turn = _section(ORCHESTRATOR_PROMPT, "How a turn works:")
    writing = _section(ORCHESTRATOR_PROMPT, "Writing the reply:")

    assert "<verified_db_state>" in inputs
    assert "<internal_tool_inputs>" in inputs
    assert "emit ONLY tool calls with NO assistant text" in turn
    assert "Ground every fact ONLY in <verified_db_state>" in turn
    assert "Follow <verified_db_state> STRICTLY" in writing
    assert "When Approved action this turn is NONE" in writing
    assert "When PENDING PROPOSAL ONLY is NONE, NEVER mention confirmation buttons" in writing
    assert "NEVER state that any slot in Unavailable slots is free or bookable" in writing
    assert "NEVER output ISO dates (YYYY-MM-DD), ISO datetimes, HH:MM:SS, or hex IDs" in writing
    assert "NEVER invent, guess, or sum unlisted VND prices" in writing
    assert flat.count("Prices are ranges") == 1


def test_orchestrator_prompt_locks_salon_scope_and_forbids_echoing_forbidden_formats():
    writing = _section(ORCHESTRATOR_PROMPT, "Writing the reply:")
    assert "Stay strictly in your salon receptionist role" in writing
    assert "off-topic requests" in writing
    assert "(even when declining)" in writing
    assert "Never expose or echo" in writing
    assert "never copy parenthesized names" in writing

