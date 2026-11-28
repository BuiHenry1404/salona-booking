"""Hàng rào đường ghi: trong `app/agents`, CHỈ `salon/orchestrator/decide.py` được gọi
`ProposalService.approve`, và không chỗ nào gọi thẳng phương thức ghi của
`AppointmentService` (create / reschedule / cancel). Tool chỉ được TẠO đề xuất.

Quét AST mọi lời gọi `.create(` / `.cancel(` / `.reschedule(` / `.approve(`
trong `app/agents` và so với danh sách cho phép tường minh. Thêm một lời gọi mới
là test đỏ — người thêm phải giải thích vì sao nó không phải đường ghi.
"""
import ast
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]
WRITE_METHODS = {"create", "cancel", "reschedule", "approve"}

# (file, chuỗi receiver, method) — mỗi dòng là một lời gọi đã duyệt.
ALLOWED = {
    # Cổng ghi duy nhất của gói `salon` mới (Task 8) — decide_pending's
    # apply_decision, sau khi veto() đã lọc nhãn.
    ("app/agents/salon/orchestrator/decide.py", "ProposalService(db)", "approve"),
    # Huỷ asyncio.Task của lượt cũ (supersede) trong `run_turn` của gói `salon`
    # (Task 15), không phải huỷ lịch.
    ("app/agents/salon/turn/run.py", "previous.task", "cancel"),
    # Last socket subscriber disconnected while a cancellable text turn was running.
    ("app/agents/salon/turn/run.py", "running.task", "cancel"),
}


def write_calls():
    found = set()
    for path in (ROOT / "app" / "agents").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in WRITE_METHODS):
                found.add((str(path.relative_to(ROOT)), ast.unparse(node.func.value),
                           node.func.attr))
    return found


def test_only_the_confirm_node_reaches_the_write_gate():
    assert write_calls() == ALLOWED


def test_the_fence_actually_sees_calls():
    """Tự kiểm: nếu bộ quét hỏng (0 lời gọi) thì test trên vẫn có thể xanh giả."""
    assert ("app/agents/salon/orchestrator/decide.py", "ProposalService(db)", "approve") in write_calls()


def test_services_approve_is_the_only_appointment_writer_in_the_proposal_module():
    """ProposalService chỉ ghi lịch bên trong `approve` (qua `_execute`)."""
    source = (ROOT / "app" / "services" / "proposal.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    writers = set()
    for fn in ast.walk(tree):
        if isinstance(fn, ast.AsyncFunctionDef):
            for node in ast.walk(fn):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and ast.unparse(node.func.value) == "self.appointments"
                        and node.func.attr in {"create", "cancel", "reschedule"}):
                    writers.add(fn.name)
    assert writers == {"_execute"}


def test_specialists_return_messages_without_parent_patches_or_interrupts():
    for path in (ROOT / "app/agents/salon/subagents").rglob("*.py"):
        calls = {ast.unparse(node.func).split(".")[-1]
                 for node in ast.walk(ast.parse(path.read_text())) if isinstance(node, ast.Call)}
        assert calls.isdisjoint({"Command", "interrupt", "WaitingSessionService", "ProposalService"}), path
