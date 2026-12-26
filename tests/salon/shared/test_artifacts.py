from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.agents.salon.shared.artifacts import (
    SUMMARY_SOURCE,
    VERIFY_HINT_MARK,
    artifact_facts,
    current_artifacts,
    grounded_service_rows,
    is_summary,
    is_verify_hint,
    opens_turn,
    recent_artifacts,
    turn_openers,
)
from app.agents.salon.shared.schemas import ProposalFact, ServiceFact, TimeFact

GEL_ID = "65f1a0000000000000000001"


def test_current_and_recent_artifacts_handle_proposals_and_3_turn_window():
    msgs = [
        HumanMessage("turn 1"),
        ToolMessage(
            content="{}",
            name="service_task",
            tool_call_id="c1",
            status="success",
            artifact={
                "turn_id": "t1",
                "domain": "service",
                "subagent_status": "ok",
                "results": [{"source_tool": "search_services", "result": {"services": [
                    {"id": GEL_ID, "name": "Sơn gel", "price_min": 150000, "price_max": 250000, "duration_minutes": 45}
                ]}}],
            },
        ),
        AIMessage("Sơn gel giá 150 đến 250 nghìn ạ."),
        HumanMessage("turn 2"),
        AIMessage("Dạ."),
        HumanMessage("turn 3"),
        ToolMessage(
            content="{}",
            name="propose_book",
            tool_call_id="c2",
            status="success",
            artifact={
                "turn_id": "t3",
                "domain": "proposal",
                "status": "refused",
                "kind": "book",
                "reason": "slot_taken",
                "at": {"iso": "2026-12-10T15:00:00+07:00", "spoken": "3 giờ chiều"},
                "nearest": [{"iso": "2026-12-10T15:30:00+07:00", "spoken": "3 giờ 30 chiều"}],
            },
        ),
        HumanMessage("hint", additional_kwargs={VERIFY_HINT_MARK: ["claims_card_missing"]}),
        ToolMessage(
            content="{}",
            name="propose_book",
            tool_call_id="c3",
            status="success",
            artifact={
                "turn_id": "t3",
                "domain": "proposal",
                "status": "proposed",
                "proposal_id": "p-1",
                "kind": "book",
                "at": {"iso": "2026-12-10T15:30:00+07:00", "spoken": "3 giờ 30 chiều"},
                "service_ids": [GEL_ID],
            },
        ),
    ]
    # VERIFY_HINT_MARK does not count as a customer turn, so t1 stays in the 3-turn window
    rec = recent_artifacts(msgs, "t3", turns=3)
    assert [a["turn_id"] for a in rec] == ["t1", "t3", "t3"]

    cur = list(current_artifacts(msgs, "t3"))
    assert len(cur) == 2
    facts = artifact_facts(rec)
    assert any(isinstance(f, ServiceFact) and f.service_id == GEL_ID and f.asked_price for f in facts)
    assert any(isinstance(f, ProposalFact) and f.proposal_id == "p-1" for f in facts)
    assert any(isinstance(f, TimeFact) and f.role == "free" and f.moment.spoken == "3 giờ 30 chiều" for f in facts)


def test_recent_artifacts_single_turn_conversation_and_message_markers():
    summary_msg = HumanMessage("summary", additional_kwargs={"lc_source": SUMMARY_SOURCE})
    hint_msg = HumanMessage("hint", additional_kwargs={VERIFY_HINT_MARK: ["empty"]})
    customer_msg = HumanMessage("turn 1")
    tool_msg = ToolMessage(
        content="{}",
        name="service_task",
        tool_call_id="c1",
        status="success",
        artifact={
            "turn_id": "t1",
            "domain": "service",
            "subagent_status": "ok",
            "results": [{"source_tool": "list_services", "result": {"services": [
                {"id": GEL_ID, "name": "Sơn gel", "price_min": 150000, "price_max": 250000, "duration_minutes": 45}
            ]}}],
        },
    )
    msgs = [summary_msg, customer_msg, tool_msg, hint_msg]
    assert is_summary(summary_msg) is True
    assert is_verify_hint(hint_msg) is True
    assert opens_turn(summary_msg) is False
    assert opens_turn(hint_msg) is False
    assert opens_turn(customer_msg) is True
    assert turn_openers(msgs) == [1]

    # len(openers) == 1 < turns=3 must not raise IndexError
    rec = recent_artifacts(msgs, "t1", turns=3)
    assert [a["turn_id"] for a in rec] == ["t1"]
    facts = artifact_facts(rec)
    assert any(isinstance(f, ServiceFact) and f.service_id == GEL_ID and not f.asked_price for f in facts)


def test_grounded_service_rows_enforces_single_full_search_and_get_service():
    # Non-service artifact always yields empty
    assert grounded_service_rows({"domain": "appointment", "results": []}) == []

    # get_service, 1-hit full, and legacy 1-hit (missing match_type) ground;
    # 1-hit partial, multi-hit even with subagent_status="ok", list_services, and error/stale entries do NOT.
    art = {
        "domain": "service",
        "subagent_status": "ok",
        "results": [
            {"source_tool": "get_service", "result": {"service": {"id": "id-get", "name": "Gội sấy"}}},
            {"source_tool": "search_services", "result": {"services": [{"id": "id-full", "name": "Sơn gel", "match_type": "full"}]}},
            {"source_tool": "search_services", "result": {"services": [{"id": "id-legacy", "name": "Nhuộm"}]}},
            {"source_tool": "search_services", "result": {"services": [{"id": "id-partial", "name": "Cắt tóc nữ", "match_type": "partial"}]}},
            {
                "source_tool": "search_services",
                "result": {
                    "services": [
                        {"id": "id-multi-1", "name": "A", "match_type": "full"},
                        {"id": "id-multi-2", "name": "B", "match_type": "full"},
                    ]
                },
            },
            {"source_tool": "list_services", "result": {"services": [{"id": "id-list", "name": "Listed"}]}},
            {"source_tool": "get_service", "stale": True, "result": {"service": {"id": "id-stale", "name": "Stale"}}},
            {"source_tool": "get_service", "result": {"error": "service_not_found", "service": {"id": "id-err", "name": "Err"}}},
        ],
    }
    rows = grounded_service_rows(art)
    assert [r["id"] for r in rows] == ["id-get", "id-full", "id-legacy"]
