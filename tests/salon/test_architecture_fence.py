"""Architecture fence for `app/agents/salon/`: 0 import cycles & 0 repository bypasses."""
from __future__ import annotations

import ast
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]
SALON_ROOT = ROOT / "app" / "agents" / "salon"

FORBIDDEN_REPOS = frozenset({
    "ProposalRepository",
    "ConversationThreadRepository",
    "AppointmentRepository",
    "ServiceRepository",
})

LOWER_LAYERS = frozenset({"booking", "subagents", "memory", "shared"})
UPPER_LAYERS = frozenset({"orchestrator", "turn"})


def _salon_package_edges() -> set[tuple[str, str, str]]:
    edges: set[tuple[str, str, str]] = set()
    for path in sorted(SALON_ROOT.rglob("*.py")):
        src_pkg = path.relative_to(SALON_ROOT).parts[0]
        if src_pkg.endswith(".py"):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("app.agents.salon."):
                dst_pkg = node.module.split(".")[3]
                if dst_pkg != src_pkg:
                    edges.add((src_pkg, dst_pkg, str(path.relative_to(ROOT))))
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith("app.agents.salon."):
                        dst_pkg = alias.name.split(".")[3]
                        if dst_pkg != src_pkg:
                            edges.add((src_pkg, dst_pkg, str(path.relative_to(ROOT))))
    return edges


def test_salon_packages_form_strict_one_way_dag():
    """No circular dependencies between salon subpackages (`turn -> orchestrator -> booking/subagents/guard/memory -> shared`)."""
    edges = _salon_package_edges()
    # Explicit layer direction rules
    for src, dst, file_path in edges:
        if src in LOWER_LAYERS:
            assert dst not in UPPER_LAYERS, f"Upward import {src} -> {dst} in {file_path}"
        if src == "orchestrator":
            assert dst != "turn", f"Upward import orchestrator -> turn in {file_path}"
        if src == "shared":
            assert False, f"shared must not import sibling salon package {dst} in {file_path}"

    # General cycle check across all subpackages
    adj: dict[str, set[str]] = {}
    nodes: set[str] = set()
    for src, dst, _ in edges:
        adj.setdefault(src, set()).add(dst)
        nodes.update((src, dst))

    visited: set[str] = set()
    in_stack: set[str] = set()

    def dfs(u: str) -> None:
        visited.add(u)
        in_stack.add(u)
        for v in adj.get(u, ()):
            assert v not in in_stack, f"Circular package dependency detected: {u} -> {v}"
            if v not in visited:
                dfs(v)
        in_stack.remove(u)

    for node in sorted(nodes):
        if node not in visited:
            dfs(node)


def test_salon_agents_do_not_bypass_services_via_repositories():
    """No `.repo.` / `.repository.` attribute access or forbidden `*Repository` usage in `app/agents/salon/`."""
    violations: list[str] = []
    for path in sorted(SALON_ROOT.rglob("*.py")):
        rel = str(path.relative_to(ROOT))
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in {"repo", "repository"}:
                violations.append(f"{rel}:{node.lineno} .{node.attr}")
            elif isinstance(node, ast.Name) and node.id in FORBIDDEN_REPOS:
                violations.append(f"{rel}:{node.lineno} {node.id}")
            elif isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("app.repositories."):
                imported = [alias.name for alias in node.names if alias.name in FORBIDDEN_REPOS]
                if imported:
                    violations.append(f"{rel}:{node.lineno} import {imported}")
    assert violations == [], f"Repository bypasses found: {violations}"


def test_services_layer_does_not_import_agents():
    """Business services (`app/services/`) must never import upward into `app/agents/`."""
    services_root = ROOT / "app" / "services"
    violations: list[str] = []
    for path in sorted(services_root.rglob("*.py")):
        rel = str(path.relative_to(ROOT))
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("app.agents"):
                violations.append(f"{rel}:{node.lineno} from {node.module}")
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith("app.agents"):
                        violations.append(f"{rel}:{node.lineno} import {alias.name}")
    assert violations == [], f"Services layer imports app.agents: {violations}"
