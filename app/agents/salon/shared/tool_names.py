"""Technical tool names shared across orchestrator rules and subagent checks."""

# Tool điều khiển của Orchestrator — luật tool và bộ lọc chữ dùng chung một tập.
CONTROL_TOOLS = frozenset({
    "appointment_task",
    "shop_info_task",
    "service_task",
    "propose_book",
    "propose_move",
    "propose_cancel",
    "remember_address",
})

SUBAGENT_TOOLS = frozenset({
    # dùng chung (subagents/time_tool.py)
    "parse_time",
    # agent Đặt lịch
    "find_free_slots", "list_my_appointments",
    "hold_slot", "resolve_target",
    # agent Thông tin tiệm
    "get_shop_hours", "get_shop_status", "is_open_at",
    # agent Dịch vụ & giá
    "search_services", "get_service", "list_services",
})
