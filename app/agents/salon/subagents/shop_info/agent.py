from app.agents.salon.subagents.dispatch import SubagentSpec
from app.agents.salon.subagents.shop_info.prompt import SHOP_INFO_PROMPT
from app.agents.salon.subagents.shop_info.tools import make_shop_info_tools

SHOP_INFO = SubagentSpec("shop_info", SHOP_INFO_PROMPT, make_shop_info_tools)
