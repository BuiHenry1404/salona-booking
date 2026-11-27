"""Count business tools against one budget, including parallel tool calls."""
from langchain.agents.middleware import ToolCallLimitMiddleware

from app.agents.salon.orchestrator.middleware.turns import OUTCOME_TOOL


class DomainToolCallLimitMiddleware(ToolCallLimitMiddleware):
    # LangChain 1.4.6 counts structured-output calls unless this hook excludes them.
    def _matches_tool_filter(self, tool_call):
        return tool_call["name"] != OUTCOME_TOOL and super()._matches_tool_filter(tool_call)
