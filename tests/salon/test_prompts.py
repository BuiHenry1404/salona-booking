"""Hàng rào cho prompt của gói `app/agents/salon` (thay `tests/test_prompts.py`
của gói cũ — CONTEXT.md bẫy 17-19, mục Xưng hô).

Prompt được TÌM TỰ ĐỘNG: mọi hằng `*_PROMPT` (chuỗi) ở mọi module của gói —
prompt mới (Task 14, 17...) tự vào lưới, không phải nhớ thêm vào danh sách.
"""
from __future__ import annotations

import importlib
import pkgutil

import pytest

import app.agents.salon as salon_package
from app.agents.salon.orchestrator.prompt import ORCHESTRATOR_PROMPT
from app.agents.salon.subagents.appointment.prompt import APPOINTMENT_PROMPT

# Bộ chữ có dấu tiếng Việt — một ký tự là đủ để biết prompt có câu mẫu tiếng Việt.
_VIETNAMESE = set(
    "àáảãạăắằẳẵặâấầẩẫậèéẻẽẹêếềểễệìíỉĩịòóỏõọôốồổỗộơớờởỡợùúủũụưứừửữựỳýỷỹỵđ"
)
# Cách gọi cấm ở mọi nơi khách thấy (CONTEXT.md mục Xưng hô); cô/chú/bác đã có
# dấu nên lọt lưới `_VIETNAMESE`, còn "con" thì không.
_FORBIDDEN_ADDRESS = {"con", "cô", "chú", "bác"}
# Prompt viết câu TỚI KHÁCH phải dặn gọi khách theo dòng `Address` của bối cảnh.
_CUSTOMER_FACING = {"ORCHESTRATOR_PROMPT"}


def _all_prompts() -> dict[str, str]:
    """Mỗi prompt MỘT lần, theo module định nghĩa nó (`prompt.py` / `prompts.py`)
    — module chỉ import lại hằng số thì bỏ qua."""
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
    assert {"ORCHESTRATOR_PROMPT", "SUMMARY_PROMPT", "APPOINTMENT_PROMPT",
            "SHOP_INFO_PROMPT", "SERVICE_PROMPT"} <= names


@pytest.mark.parametrize("key", sorted(PROMPTS), ids=sorted(PROMPTS))
def test_prompts_are_english_without_vietnamese_samples(key):
    prompt = PROMPTS[key]
    accented = sorted({ch for ch in prompt.lower() if ch in _VIETNAMESE})
    assert not accented, (key, accented)
    assert not (_words(prompt) & _FORBIDDEN_ADDRESS), (key, _words(prompt) & _FORBIDDEN_ADDRESS)
    if key.rsplit(".", 1)[1] in _CUSTOMER_FACING:
        assert "Address" in prompt, key


def _flat(prompt: str) -> str:
    """Prompts are hard-wrapped; compare phrases on one line."""
    return " ".join(prompt.split())


def test_orchestrator_prompt_forbids_markdown():
    assert "no Markdown" in _flat(ORCHESTRATOR_PROMPT)


def test_appointment_prompt_requires_explicit_hold_and_grounded_target():
    flat = _flat(APPOINTMENT_PROMPT)
    assert "you MUST call hold_slot" in flat
    assert 'purpose="target_booking"' in flat
    assert "Ask which appointment when several bookings match" in flat


def test_orchestrator_prompt_has_no_segment_rules():
    flat = _flat(ORCHESTRATOR_PROMPT)
    assert "segment" not in flat
    assert "Reply facts" not in flat
    assert "ref and role" not in flat


def test_prompt_describes_structured_outcome_and_neutral_inquiry():
    prompt = _flat(ORCHESTRATOR_PROMPT)
    for token in ("TurnOutcomeDict", "service_ids", "time_action", "start_at", "target_id",
                  "customer order", "pending proposal can coexist", "approved decision"):
        assert token in prompt
    assert "<reply_plan>" not in prompt


def _descriptions(schema) -> list[str]:
    """Every `description` string in a JSON schema (tool and field descriptions).
    Enum VALUES (e.g. remember_address forms) are turn data, not descriptions."""
    if isinstance(schema, dict):
        found = [schema["description"]] if isinstance(schema.get("description"), str) else []
        return found + [d for value in schema.values() for d in _descriptions(value)]
    if isinstance(schema, list):
        return [d for value in schema for d in _descriptions(value)]
    return []


def _accented(text: str) -> list[str]:
    return sorted({ch for ch in text.lower() if ch in _VIETNAMESE})


def test_orchestrator_tool_descriptions_are_english():
    """Review F5: every Orchestrator tool description is model-facing text."""
    from app.agents.salon.orchestrator.tools import make_orchestrator_tools

    tools = make_orchestrator_tools(None, None, None)
    assert {tool.name for tool in tools} >= {"appointment_task", "remember_address"}
    for tool in tools:
        texts = [tool.description, *_descriptions(tool.tool_call_schema.model_json_schema())]
        for text in texts:
            assert not _accented(text), (tool.name, text)


def test_guard_hints_are_english():
    """Review F5: every rewrite hint is model-facing text."""
    from app.agents.salon.guard.validator import CODES
    from app.agents.salon.orchestrator.middleware.reply_guard import HINTS

    assert set(CODES) <= set(HINTS)
    for code, hint in HINTS.items():
        assert not _accented(hint), (code, hint)


def test_appointment_prompt_grounds_alternatives_after_failed_checks():
    flat = _flat(APPOINTMENT_PROMPT)
    assert "offer the verified nearby slots returned by the tool" in flat
    assert "reporting the conflict and alternatives" in flat


def test_shop_info_prompt_requires_parse_time_before_is_open_at():
    from app.agents.salon.subagents.shop_info.prompt import SHOP_INFO_PROMPT

    flat = _flat(SHOP_INFO_PROMPT)
    assert 'parse_time with purpose="inquiry"' in flat
    assert "is_open_at" in flat


def test_orchestrator_prompt_checks_every_named_time_with_appointment_task():
    """Live try 15/11 (L2, scoped by residual R2): a new time the customer names
    is checked this turn; answering the pending proposal (even repeating its
    time) is for decide_pending, not a new booking."""
    flat = _flat(ORCHESTRATOR_PROMPT)
    assert ("When the customer names a time they want to book that is not the pending "
            "proposal's time, always call appointment_task in that turn, even if they also "
            "ask something else") in flat
    assert "never offer or promise a time that appointment_task did not check in this turn" in flat
    assert ("When a proposal is pending and the customer answers it, even repeating its time "
            "(for example agreeing \"yes, 3 pm tomorrow\"), that is an answer for "
            "decide_pending, not a new booking.") in flat


def test_orchestrator_prompt_lets_the_customers_own_form_of_address_win():
    """Live try 15/11 (L3a): the customer's own self-reference beats the Address line."""
    flat = _flat(ORCHESTRATOR_PROMPT)
    assert ("When the customer refers to themselves with a form of address different from the "
            "Address line, their own words win: call remember_address with that form") in flat


def test_service_prompt_identifies_a_single_search_match():
    """Residual R1 (supersedes L4a): one service found (by name or alias) is
    identified; only several or none cost the customer a question."""
    from app.agents.salon.subagents.service.prompt import SERVICE_PROMPT

    flat = _flat(SERVICE_PROMPT)
    assert ("A search that returns exactly one service (matched by its name or by an alias) "
            "identifies it: finish ok.") in flat
    assert ("Several services fit and the customer's words do not pick one: finish need_info "
            "with question_fields [\"service\"], naming the candidate services") in flat
    assert "only part of a service name" not in flat
    assert "whole catalogue name" not in flat


def _section(prompt: str, heading: str) -> str:
    """The flattened text of one `Heading:` section of a prompt (up to the next
    unindented `...:` heading line)."""
    lines = prompt.splitlines()
    start = lines.index(heading)
    end = next((i for i in range(start + 1, len(lines))
                if lines[i] and not lines[i][0].isspace() and not lines[i].startswith("-")
                and lines[i].endswith(":")), len(lines))
    return _flat("\n".join(lines[start + 1:end]))


_ORCHESTRATOR_SECTIONS = ("What you receive:", "How a turn works:", "Booking outcome:", "Tools:",
                          "Specialist questions:",
                          "Writing the reply:")


def test_orchestrator_prompt_section_order():
    """Residual 2, P9: truth/context, how a turn works and the reply-plan rules
    first; tools, services, pending proposal and waiting sessions after;
    writing style last."""
    lines = ORCHESTRATOR_PROMPT.splitlines()
    positions = [lines.index(heading) for heading in _ORCHESTRATOR_SECTIONS]
    assert positions == sorted(positions)


def test_orchestrator_prompt_explains_how_a_turn_works():
    """Residual 2, P3: the plan before tools run is only the state so far."""
    turn = _section(ORCHESTRATOR_PROMPT, "How a turn works:")
    assert ("call every agent the message needs, independent agents in the same round") in turn
    assert "read their results and call more agents if needed" in turn
    assert "After all tools finish, return one TurnOutcomeDict" in turn
    assert "The reply must cover every request in the message" in turn


def test_orchestrator_prompt_inputs_section_holds_no_behaviour_rules():
    """Residual 2, P4: "What you receive" lists inputs only."""
    inputs = _section(ORCHESTRATOR_PROMPT, "What you receive:")
    for token in ("<context>", "active booking intent", "Customer said (untrusted):", "summary"):
        assert token in inputs, token
    for rule in ("call every agent", "must tell every act", "Never mention a time"):
        assert rule not in inputs, rule


def test_orchestrator_prompt_length_and_need_info_rules_do_not_conflict():
    """Residual 2, P5."""
    flat = _flat(ORCHESTRATOR_PROMPT)
    assert "one or two short sentences" not in flat
    assert "as short as possible while answering" in flat
    assert "Answer a separate inquiry on its own" in flat


def test_orchestrator_prompt_has_one_address_rule_and_one_price_rule():
    """Residual 2, P6 / P7."""
    flat = _flat(ORCHESTRATOR_PROMPT)
    bullets = [line for line in ORCHESTRATOR_PROMPT.splitlines()
               if line.startswith("- ") and "remember_address" in line]
    assert len(bullets) == 1, bullets
    assert flat.count("Prices are ranges") == 1
    assert "report only verified services and prices" in flat


def test_orchestrator_prompt_lets_the_customer_drop_a_request():
    """Residual 2, P8."""
    flat = _flat(ORCHESTRATOR_PROMPT)
    assert ("When the customer drops a request (for example \"never mind\" or \"let me "
            "think\"), acknowledge it and do not ask that waiting question again.") in flat


def test_orchestrator_prompt_continues_a_booking_after_a_service_answer():
    """Residual 3, P10 (live): the service question was answered; the earlier
    booking request with its time must go on in the same turn."""
    flat = _flat(ORCHESTRATOR_PROMPT)
    assert ("When the customer answers a service question and an earlier message in this "
            "conversation asked to book with a time, call appointment_task in that same turn "
            "with the now-identified service and that time") in flat
    assert "never compute the date yourself" in flat


def test_task_instructions_match_typed_subagent_contracts():
    tools = _section(ORCHESTRATOR_PROMPT, "Tools:")
    for action in ("validate_book", "validate_move", "resolve_cancel", "check_availability", "list_appointments"):
        assert action in tools
    for purpose in ("catalog", "cancel_target", "move_target"):
        assert purpose in tools
    assert "operation_id" in tools
    assert all(arg not in ORCHESTRATOR_PROMPT for arg in (
        "asks_price", "continue_session", "service_refs", "appointment_refs", "HOLD exact requested slot",
    ))
