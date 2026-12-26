"""Hàng rào đường ghi: trong `app/agents`, CHỈ `salon/orchestrator/decide.py` được gọi
`ProposalService.approve`, và không chỗ nào gọi thẳng phương thức ghi của
`AppointmentService` (create / reschedule / cancel). Proposal assembly belongs to the booking lifecycle.

Quét AST mọi lời gọi `.create(` / `.cancel(` / `.reschedule(` / `.approve(`
trong `app/agents` và so với danh sách cho phép tường minh. Thêm một lời gọi mới
là test đỏ — người thêm phải giải thích vì sao nó không phải đường ghi.
"""
import ast
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]
WRITE_METHODS = {"create", "cancel", "reschedule", "approve", "create_from_intent", "append_next_request"}

# (file, chuỗi receiver, method) — mỗi dòng là một lời gọi đã duyệt.
ALLOWED = {
    ("app/agents/salon/booking/submit.py", "proposals", "create_from_intent"),
    ("app/agents/salon/booking/submit.py", "proposals", "append_next_request"),
    ("app/agents/salon/booking/queue.py", "proposals", "create_from_intent"),
    # Cổng ghi duy nhất của gói `salon` (Spec v1.14): nút bấm đi qua
    # `decide_and_advance` -> `apply_decision` -> `ProposalService.approve`.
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


def specialist_violations(source):
    tree = ast.parse(source)
    forbidden = {"Command", "interrupt", "WaitingSessionService", "ProposalService",
                 "create_from_intent", "update_state", "aupdate_state"}
    aliases = {alias.asname for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
               for alias in node.names if alias.name in forbidden and alias.asname}

    mutators = {
        "add", "append", "clear", "difference_update", "discard", "extend", "insert",
        "intersection_update", "pop", "popitem", "remove", "reverse", "setdefault",
        "sort", "symmetric_difference_update", "update",
    }
    found = []

    class Scanner(ast.NodeVisitor):
        def __init__(self):
            self.state_names = {"state"}

        def parent_state(self, node):
            if isinstance(node, ast.Subscript):
                return self.parent_state(node.value)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get":
                return self.parent_state(node.func.value)
            return (isinstance(node, ast.Name) and node.id in self.state_names
                    or isinstance(node, ast.Attribute) and node.attr == "state")

        def visit_FunctionDef(self, node):
            enclosing = self.state_names
            self.state_names = enclosing.copy()
            self.generic_visit(node)
            self.state_names = enclosing

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_Assign(self, node):
            self.generic_visit(node)
            self.bind(node.targets, node.value)

        def visit_AnnAssign(self, node):
            self.generic_visit(node)
            if node.value is not None:
                self.bind([node.target], node.value)

        def bind(self, targets, value):
            shared = self.parent_state(value)
            for target in targets:
                if isinstance(target, ast.Name):
                    if shared:
                        self.state_names.add(target.id)
                    else:
                        self.state_names.discard(target.id)

        def visit_AugAssign(self, node):
            if self.parent_state(node.target):
                found.append(ast.unparse(node))
            self.generic_visit(node)

        def visit_Attribute(self, node):
            if isinstance(node.ctx, (ast.Store, ast.Del)) and self.parent_state(node):
                found.append(ast.unparse(node))
            self.generic_visit(node)

        visit_Subscript = visit_Attribute

        def visit_Call(self, node):
            target = node.func
            name = target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", None)
            if (name in forbidden | aliases or isinstance(target, ast.Attribute)
                    and name in mutators and self.parent_state(target.value)):
                found.append(ast.unparse(node))
            self.generic_visit(node)

    Scanner().visit(tree)
    return found


def test_specialists_return_messages_without_parent_patches_or_interrupts():
    for path in (ROOT / "app/agents/salon/subagents").rglob("*.py"):
        assert not specialist_violations(path.read_text()), path


def test_native_specialist_fence_rejects_proposal_creation_and_parent_state_writes():
    snippets = [
        "await proposals.create_from_intent(user, intent)",
        "await graph.aupdate_state(config, patch)",
        "runtime.state['booking_intent'] = value",
        "runtime.state.update(patch)",
        "runtime.state['booking_intent']['held'] = slot",
        "runtime.state = patch",
        "runtime.state['messages'].append(message)",
        "runtime.state['messages'].insert(0, msg)",
        "booking = runtime.state['booking_intent']; booking['held'] = slot",
        "messages = runtime.state.get('messages'); alias = messages; alias.sort()",
        "refs = runtime.state['refs']; refs.difference_update(other)",
        "refs = runtime.state['refs']; refs |= other",
        "runtime.state.get('booking_intent').update(patch)",
        "return Command(update=patch)",
    ]
    for snippet in snippets:
        assert specialist_violations(snippet), snippet
    for source in (
        "facts = runtime.state.get('messages', []); first = facts[0]",
        "messages = list(runtime.state['messages']); messages.insert(0, msg)",
        "booking = runtime.state['booking_intent']; booking = {}; booking['held'] = slot",
        "local = runtime.state['messages'].copy(); local.clear()",
        "name = runtime.state.get('name'); name = name.strip()",
    ):
        assert not specialist_violations(source), source
