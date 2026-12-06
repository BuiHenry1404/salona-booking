"""Count business tools against one budget, including parallel tool calls."""
from langchain.agents.middleware import ToolCallLimitMiddleware


class DomainToolCallLimitMiddleware(ToolCallLimitMiddleware):
    pass
