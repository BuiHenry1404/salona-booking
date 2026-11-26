from app.agents.salon.subagents.dispatch import SubagentSpec
from app.agents.salon.subagents.service.prompt import SERVICE_PROMPT
from app.agents.salon.subagents.service.tools import make_service_tools

SERVICE = SubagentSpec("service", SERVICE_PROMPT, make_service_tools)
