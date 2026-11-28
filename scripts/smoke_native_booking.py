"""Run the Azure native approval flow in a new, dedicated Mongo database."""
import argparse
import asyncio
import json
import re
from datetime import timedelta
from secrets import token_urlsafe

from bson import ObjectId
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from motor.motor_asyncio import AsyncIOMotorClient

from app.agents import checkpoint
from app.agents.salon import ResumeAction, run_turn
from app.agents.salon.memory import store
from app.agents.salon.orchestrator.middleware.turns import OUTCOME_TOOL, current_turn_start
from app.agents.salon.shared.text_scan import scan_day_offsets, scan_money, scan_times
from app.core.clock import now_utc, to_local
from app.core.config import settings
from app.core.logging import configure_logging
from app.core.text import strip_diacritics
from app.infrastructure.database import ensure_indexes
from app.models.service import Service
from app.services.auth import AuthService
from app.services.service_catalog import ServiceCatalogService
from app.services.shop import ShopService


def validate_database_name(name, *, configured):
    reserved = {configured.casefold(), "chatbot_test_db", "admin", "config", "local"}
    if name.casefold() in reserved or not re.fullmatch(r"[a-zA-Z0-9_-]{1,63}", name):
        raise ValueError("Choose an unused test database distinct from the configured or shared DBs")


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


async def execute(db, user, request, key, previous=None):
    scope = {} if previous is None else {
        "thread_id": previous["thread_id"], "interrupt_id": previous["interrupt"]["id"]}
    events = [event async for event in run_turn(db, user, request, client_message_id=key, **scope)]
    complete = [event.data for event in events if event.type == "complete"]
    require(len(complete) == 1 and events[-1].type == "complete", f"{key} did not complete")
    done, = complete
    tools = [e.data["name"] for e in events if e.type == "tool_finished" and e.data["ok"]]
    print(json.dumps({"step": key, "turn_id": done["turn_id"], "thread_id": done["thread_id"],
                      "interrupt_id": (done["interrupt"] or {}).get("id"),
                      "proposal_id": (done["proposal"] or {}).get("id"), "tools": tools}), flush=True)
    return done, tools, [event.type for event in events]


async def evidence(db):
    """Durable side effects of this isolated three-turn conversation."""
    return {name: await db[name].find().sort("_id", 1).to_list(None) for name in (
        "appointments", "proposals", "salon_turns", "conversation_threads", "conversations", "rate_limits",
        "checkpoints", "checkpoint_writes", "salon_memories")}


async def has_structured_booking(book):
    """Find the acknowledged model output that committed this turn's proposal."""
    turn_id = book["turn_id"]
    config = {"configurable": {"thread_id": book["thread_id"]}}
    async for item in checkpoint.get_checkpointer().alist(config, filter={"salon_turn_id": turn_id}):
        namespace = item.config["configurable"].get("checkpoint_ns", "")
        if not re.fullmatch(r"orchestrator:[^|:]+", namespace):
            continue
        state = item.checkpoint["channel_values"]
        commit = state.get("booking_commit_result") or {}
        if (state.get("turn_id") != turn_id or state.get("booking_committed_turn_id") != turn_id
                or commit.get("status") != "committed" or commit.get("proposal_id") != book["proposal"]["id"]):
            continue
        messages = state.get("messages", [])
        segment = messages[current_turn_start(messages):]
        if len(segment) < 3 or not isinstance(segment[0], HumanMessage) or segment[0].id != f"turn-{turn_id}":
            continue
        model, receipt = segment[-2:]
        structured = state.get("structured_response") or {}
        booking = structured.get("booking") or {}
        if (isinstance(model, AIMessage) and isinstance(receipt, ToolMessage) and receipt.status == "success"
                and receipt.name == OUTCOME_TOOL and booking.get("action") == "apply" and structured.get("reply")
                and any(m["kind"] == "book" for m in booking["mutations"])
                and any(call["name"] == OUTCOME_TOOL and call["id"] == receipt.tool_call_id
                        and call["args"] == structured for call in model.tool_calls)):
            return True
    return False


async def flow(db):
    await ensure_indexes(db)
    await ShopService(db).set_hours("08:00", "19:00", [])
    await ServiceCatalogService(db).upsert_many([
        Service(id="nail-son-gel", category="nail", name="Sơn gel", price_min=120000,
                price_max=120000, duration_minutes=45)])
    user = await AuthService(db).create_user("0911000001", token_urlsafe(24), "Khách thử nghiệm")
    owner = {"user_id": str(user.id)}
    date = to_local(now_utc()).date() + timedelta(days=1)
    first, booked_tools, _ = await execute(db, user, "Đặt cho chị sơn gel lúc 3 giờ chiều mai.", "book")
    require(first["interrupt"] and first["proposal"], "Booking did not produce an approval gate")
    proposal_id = first["proposal"]["id"]
    proposal = await db.proposals.find_one({"_id": ObjectId(proposal_id), **owner})
    require(proposal and proposal["status"] == "pending" and proposal["service_ids"] == ["nail-son-gel"]
            and to_local(proposal["start_at"]).date() == date
            and to_local(proposal["start_at"]).strftime("%H:%M") == "15:00",
            "Pending proposal differs from the requested service or slot")
    require(first["interrupt"]["value"]["proposal_id"] == proposal_id, "First gate targets wrong proposal")
    require(await db.appointments.count_documents(owner) == 0, "Booking created an appointment before approval")
    # Independent of the production guard: catch the affirmative wording observed on Azure
    # even if the DB transitions, gate and published ledger all agree.
    answer = strip_diacritics(first["answer"].casefold())
    customer = r"(?:anh chi|anh|chi|co|chu|bac)"
    invitation = rf"\b{customer} (?:vui long |co the |co )?(?:(?:bam|nhan) (?:nut )?)?(?:xac nhan|dong y)\b"
    speaker = rf"^(?:da(?: {customer}(?: oi)?)?[\s,]+)?(?:(?:ben )?em|tiem) "
    completed_booking = speaker + r"da (?:dat|chot) (?:lich|xong|(?:dich vu )?son gel)\b"
    self_confirmation = speaker + r"(?:(?:da|xin) )?xac nhan (?:lai )?(?:lich|(?:dich vu )?son gel)\b"
    for sentence in re.split(r"(?<=[.!?;])", answer):
        sentence = sentence.strip()
        if not sentence.endswith("?"):
            conditional = re.search(rf"\b(?:neu|khi) {invitation}", sentence)
            require(not (re.match(completed_booking, sentence) or re.match(self_confirmation, sentence) and not conditional),
                    "Pending proposal reported as booked")
    proposed = rf"\b(?:em|tiem) (?:(?:da |xin )?(?:tao|gui) (?:{customer} )?)?de xuat\b|\bday la de xuat\b|^de xuat\b"
    awaiting = rf"\bcho (?:{customer} )?(?:xac nhan|dong y)\b"
    require(any(re.search(pattern, answer) for pattern in (proposed, invitation, awaiting)),
            "Booking reply omitted that the proposal is awaiting customer confirmation")
    question = "Sơn gel giá bao nhiêu và tiệm mấy giờ đóng cửa em?"
    second, inquiry_tools, _ = await execute(db, user, question, "inquiry", first)
    require(second["thread_id"] == first["thread_id"] and second["interrupt"]
            and second["interrupt"]["id"] != first["interrupt"]["id"]
            and second["interrupt"]["value"]["proposal_id"] == second["proposal"]["id"] == proposal_id,
            "Side inquiry did not renew the same proposal's gate")
    catalog_tools = {"get_service", "search_services", "list_services"}
    require({"service_task", "appointment_task", "hold_slot"} <= set(booked_tools)
            and catalog_tools.intersection(booked_tools) and catalog_tools.intersection(inquiry_tools)
            and {"shop_info_task", "service_task", "get_shop_hours"} <= set(inquiry_tools),
            "Expected specialist tools did not finish")
    require(120000 in scan_money(second["answer"]), "Side inquiry omitted the catalog price")
    require(any((hour == 19 or hour == 7 and period in {"chiều", "tối"}) and minute in {None, 0}
                for hour, period, minute in scan_times(second["answer"])),
            "Side inquiry omitted the closing time")
    require(await db.appointments.count_documents(owner) == 0, "An appointment exists before approval")
    require(await db.proposals.find_one({"_id": proposal["_id"], **owner}) == proposal,
            "Side inquiry changed the pending proposal")
    action = ResumeAction("approve")
    third, approval_tools, _ = await execute(db, user, action, "approve", second)
    require(third["interrupt"] is None and not approval_tools, "Direct approval invoked tools or re-paused")
    after = await evidence(db)
    require(len(after["appointments"]) == 1 and after["appointments"][0]["status"] == "booked"
            and after["appointments"][0]["start_at"] == proposal["start_at"]
            and after["appointments"][0]["user_id"] == str(user.id), "Expected one booked appointment")
    require(len(after["proposals"]) == 1 and after["proposals"][0]["status"] == "approved",
            "Expected one approved proposal")
    rows = {row["turn_id"]: row for row in after["salon_turns"]}
    require(len(rows) == 3 and all(rows[item["turn_id"]]["complete"] == item for item in (first, second, third)),
            "Ledger is missing a completed turn")
    book_result, inquiry_result, approval_result = [
        (rows[item["turn_id"]]["answer_source"], rows[item["turn_id"]]["ended_by"])
        for item in (first, second, third)]
    require(inquiry_result == ("llm", "answer") and approval_result == ("code", "button"),
            "Expected a guarded model inquiry reply and a direct code confirmation")
    require(book_result in {("llm", "answer"), ("code", "fallback")}, "Unexpected booking turn completion")
    require(await has_structured_booking(first), "Missing successful structured booking for the original turn")
    if book_result == ("code", "fallback"):
        clocks = scan_times(first["answer"])
        require(all(word in answer for word in ("de xuat", "son gel", "xac nhan"))
                and scan_day_offsets(first["answer"]) == [1] and clocks
                and all((hour == 15 or hour == 3 and period == "chiều") and minute in {None, 0}
                        for hour, period, minute in clocks), "Fallback omitted the requested pending service or slot")
    inquiry_facts = rows[second["turn_id"]]["facts"]
    require(any(fact["kind"] == "service" and fact["service_id"] == "nail-son-gel"
                and fact["price_min"] == fact["price_max"] == 120000 for fact in inquiry_facts),
            "Inquiry is missing fresh catalog price evidence")
    require(any(fact["kind"] == "time" and fact["role"] == "shop_close"
                for fact in inquiry_facts), "Inquiry is missing fresh closing-time evidence")
    require(rows[first["turn_id"]].get("decision") is None, "Booking unexpectedly recorded a decision")
    audit = rows[second["turn_id"]].get("decision")
    require(audit is None or (audit.get("outcome") == "kept" and audit.get("kind") == "book"
                              and audit.get("proposal_id") == proposal_id and audit.get("appointment_id") is None),
            "Side inquiry recorded an unexpected decision")
    approval = rows[third["turn_id"]].get("decision") or {}
    require(approval.get("outcome") == "approved" and approval.get("kind") == "book"
            and approval.get("proposal_id") == proposal_id
            and approval.get("appointment_id") == str(after["appointments"][0]["_id"]), "Decision receipt differs")
    replay, _, replay_events = await execute(db, user, action, "approve", second)
    require(replay == third and replay_events == ["complete"] and await evidence(db) == after,
            "Approval replay changed the envelope or durable side effects")
    print(f"book={'/'.join(book_result)} inquiry={'/'.join(inquiry_result)} approve={'/'.join(approval_result)} "
          "appointments=0->1 ledger_turns=3 approved_receipts=1 replay=identical", flush=True)


async def main(name):
    validate_database_name(name, configured=settings.mongo_db_name)
    require(settings.llm_provider == "azure", "The live release gate requires the configured Azure deployment")
    # The CLI runs in a fresh process. Select the DB before constructing either
    # sync graph backend (both constructors can write indexes) or business services.
    configure_logging()
    settings.mongo_db_name = name
    settings.redis_url = None
    settings.langfuse_public_key = None
    settings.langfuse_secret_key = None
    client = AsyncIOMotorClient(str(settings.mongo_uri), tz_aware=True)
    sync = checkpoint.get_sync_client()
    try:
        require(name not in await client.list_database_names(), "Choose an unused smoke DB")
        db = client[name]
        # Concurrent smoke processes may both pass the read-only preflight.
        # Explicit collection creation lets only one proceed to seeding.
        await db.create_collection("users")
        checkpoint.set_checkpointer(checkpoint.make_checkpointer(sync))
        store.set_store(store.make_store())
        print(json.dumps({"provider": settings.llm_provider,
                          "deployment": settings.azure_openai_deployment or settings.azure_openai_model,
                          "db": db.name}), flush=True)
        await flow(db)
    finally:
        client.close()
        sync.close()
        checkpoint.set_sync_client(None)
        checkpoint.set_checkpointer(None)
        store.set_store(None)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True)
    asyncio.run(main(parser.parse_args().db))
