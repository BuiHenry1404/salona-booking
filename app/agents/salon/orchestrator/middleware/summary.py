"""History compaction with a grounded reply when the summary provider filters it."""
from langchain.agents.middleware import SummarizationMiddleware, hook_config
from langchain.agents.middleware._retry import default_retry_on
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda
from openai import ContentFilterFinishReasonError

from app.agents.salon.orchestrator.state import SalonContext
from app.agents.salon.orchestrator.verify import code_fallback_reply
from app.agents.salon.subagents.dispatch import (
    attach_filter_metadata,
    extract_content_filter_info,
    is_content_filter,
)
from app.core.logging import get_logger

logger = get_logger(__name__)


def _checked_summary(message):
    if message.response_metadata.get("finish_reason") == "content_filter":
        raise attach_filter_metadata(ContentFilterFinishReasonError(), message.response_metadata)
    return message


class HistorySummaryMiddleware(SummarizationMiddleware[SalonContext]):
    def __init__(self, *, db, holder=None, **kwargs):
        super().__init__(**kwargs)
        self.db = db
        self.holder = holder
        # The pinned middleware retries its summary model before abefore_model can handle errors.
        self._summary_model = (self.model | RunnableLambda(_checked_summary)).with_retry(
            retry_if_exception_type=lambda exc: not is_content_filter(exc) and default_retry_on(exc)
        )

    @hook_config(can_jump_to=["end"])
    async def abefore_model(self, state, runtime):
        try:
            return await super().abefore_model(state, runtime)
        except Exception as exc:
            if not is_content_filter(exc):
                raise
            info = extract_content_filter_info(exc)
        logger.warning(
            "model_filtered",
            extra={
                "category": "content_filter",
                "model": getattr(self.model, "model_name", None),
                "stage": info.stage,
                "triggers": list(info.triggers),
                "retried": False,
            },
        )
        active_holder = runtime.context.holder or self.holder
        text = await code_fallback_reply(self.db, active_holder, state, runtime.context)
        return {
            "messages": [AIMessage(content=text, id=f"reply-{runtime.context.turn_id}", additional_kwargs={"salon_source": "code"})],
            "jump_to": "end",
        }
