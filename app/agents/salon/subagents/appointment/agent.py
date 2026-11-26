from app.agents.salon.subagents.appointment.prompt import APPOINTMENT_PROMPT
from app.agents.salon.subagents.appointment.tools import make_appointment_tools
from app.agents.salon.subagents.dispatch import SubagentSpec

APPOINTMENT = SubagentSpec("appointment", APPOINTMENT_PROMPT, make_appointment_tools)
