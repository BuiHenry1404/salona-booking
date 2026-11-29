"""Defer mixed outcomes until tools finish and fence each successful booking commit."""
from langchain.agents.middleware import AgentMiddleware, ModelResponse, hook_config
from langchain_core.messages import AIMessage, ToolMessage

from app.agents.salon.booking.controller import BookingIntentController
from app.agents.salon.booking.lifecycle import prepare_proposal
from app.agents.salon.guard.results import current_artifacts, failed_turn_calls
from app.agents.salon.orchestrator.middleware.reply_guard import rejected_reply
from app.agents.salon.orchestrator.middleware.turns import (
    OUTCOME_TOOL,
    waiting_for_tools,
)
from app.agents.salon.orchestrator.state import SalonContext, SalonState
from app.agents.salon.subagents.dispatch import is_content_filter
from app.core.clock import now_utc
from app.core.logging import get_logger
from app.repositories.appointment import AppointmentRepository
from app.repositories.proposal import ProposalRepository

logger = get_logger(__name__)


class TurnCommitMiddleware(AgentMiddleware[SalonState, SalonContext]):
    def __init__(self, db, user, holder):
        self.db = db
        self.user = user
        self.holder = holder

    @hook_config(can_jump_to=["end"])
    async def abefore_model(self, state, runtime):
        for message in reversed(state["messages"]):
            if not isinstance(message, ToolMessage):
                break
            artifact = message.artifact
            if (message.status == "error" and isinstance(artifact, dict)
                    and artifact.get("turn_id") == runtime.context.turn_id
                    and artifact.get("error") == "content_filter"):
                return await rejected_reply(state, runtime.context, self.db, self.holder, [], force_end=True)
        return None

    async def awrap_model_call(self, request, handler):
        try:
            response = await handler(request)
        except Exception as exc:
            if not is_content_filter(exc):
                raise
            response = None
        if response is None or any(m.response_metadata.get("finish_reason") == "content_filter"
                                   for m in response.result if isinstance(m, AIMessage)):
            logger.warning("model_filtered", extra={"category": "content_filter",
                                                    "model": getattr(request.model, "model_name", None)})
            return ModelResponse(result=[AIMessage(content="", response_metadata={"finish_reason": "content_filter"})])

        messages = []
        deferred = set()
        for message in response.result:
            if isinstance(message, AIMessage):
                calls = [*message.tool_calls, *message.invalid_tool_calls]
                if any(c["name"] != OUTCOME_TOOL for c in calls):
                    deferred.update(c["id"] for c in calls if c["name"] == OUTCOME_TOOL)
                if deferred:
                    message = message.model_copy(update={
                        "tool_calls": [c for c in message.tool_calls if c["id"] not in deferred],
                        "invalid_tool_calls": [c for c in message.invalid_tool_calls if c["id"] not in deferred],
                        # Provider raw calls can contain the pre-filtered draft.
                        "additional_kwargs": {k: v for k, v in message.additional_kwargs.items() if k != "tool_calls"},
                    })
            if not isinstance(message, ToolMessage) or message.tool_call_id not in deferred:
                messages.append(message)
        return ModelResponse(result=messages) if deferred else response

    @hook_config(can_jump_to=["model", "end"])
    async def aafter_model(self, state, runtime):
        if waiting_for_tools(state):
            return None
        context = runtime.context
        outcome = state.get("structured_response")
        if outcome is None:
            last = state["messages"][-1]
            filtered = last.response_metadata.get("finish_reason") == "content_filter"
            code = "bad_tool_call" if getattr(last, "invalid_tool_calls", []) else "missing_outcome"
            return await rejected_reply(state, context, self.db, self.holder, [code], force_end=filtered)

        if state.get("booking_committed_turn_id") == context.turn_id:
            return None
        intent = state.get("booking_intent")
        baseline = None
        if intent and intent.get("target_id") and any(m["transition"] == "continue" and m["service_action"] == "add"
                                                      for m in outcome["booking"]["mutations"]):
            baseline = await AppointmentRepository(self.db).get_by_id(intent["target_id"])
        artifacts = list(current_artifacts(state["messages"], context.turn_id))
        failed_calls = list(failed_turn_calls(state["messages"], context.turn_id))
        pending = await ProposalRepository(self.db).outstanding(context.user_id, thread_id=context.thread_id)
        if pending and pending.status == "pending" and pending.expires_at <= now_utc():
            pending = None
        patch = BookingIntentController(target_baseline=baseline).commit(
            intent, outcome, artifacts, failed_calls=failed_calls,
            user_id=context.user_id, thread_id=context.thread_id, turn_id=context.turn_id,
            asked_at=context.asked_at, pending_id=str(pending.id) if pending else None,
        )
        status = patch["booking_commit_result"]["status"]
        if status == "committed":
            patch.update(await prepare_proposal(patch["booking_intent"], db=self.db, user=self.user,
                                                thread_id=context.thread_id, holder=self.holder,
                                                asked_at=context.asked_at, previous_intent=intent))
        if patch["booking_commit_result"]["status"] in {"committed", "cleared", "noop_keep"}:
            patch["booking_committed_turn_id"] = context.turn_id
        if status == "noop_keep" and (state.get("booking_commit_result") or {}).get("status") == "committed":
            # A decision may have created a successor or recorded the fields that failed its recheck.
            del patch["booking_commit_result"]
        return patch
