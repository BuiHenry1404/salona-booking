import type { ToolStep } from "../hooks/useAgentStream";
import "./ToolProgress.css";

const DOMAIN_LEAVES: Record<string, ReadonlySet<string>> = {
  appointment_task: new Set([
    "find_free_slots",
    "list_my_appointments",
    "hold_slot",
    "resolve_target",
  ]),
  service_task: new Set(["search_services", "get_service", "list_services"]),
  shop_info_task: new Set(["get_shop_hours", "get_shop_status", "is_open_at"]),
};

function isVisibleStep(step: ToolStep, allSteps: ToolStep[]): boolean {
  if (step.name === "parse_time") return false;
  const leaves = DOMAIN_LEAVES[step.name];
  if (!leaves) return true;
  const hasDomainLeaf = allSteps.some((s) => leaves.has(s.name));
  if (!hasDomainLeaf) return true;
  const domainHasFailedLeaf = allSteps.some(
    (s) => leaves.has(s.name) && s.done && !s.ok,
  );
  return step.done && !step.ok && !domainHasFailedLeaf;
}

function collapseVisibleSteps(steps: ToolStep[]): ToolStep[] {
  const byLabel = new Map<string, ToolStep>();
  for (const step of steps) {
    if (!isVisibleStep(step, steps)) continue;
    const existing = byLabel.get(step.label);
    if (existing) {
      existing.done = existing.done && step.done;
      existing.ok = existing.ok && step.ok;
    } else {
      byLabel.set(step.label, { ...step });
    }
  }
  return Array.from(byLabel.values());
}

/**
 * Tiến trình gọi tool của AI. Hiện các dòng đã lọc gọn theo từng nhóm chuyên
 * môn và gộp nhãn trùng — dòng đã xong GIỮ LẠI trên màn hình để khách thấy
 * máy đã làm gì thay vì nghi máy tự bịa.
 *
 * `step.label` đã là câu tiếng Việt server gửi kèm `tool_started` — không bao
 * giờ render `step.name` (tên kỹ thuật) ra màn hình.
 */
export function ToolProgress({ steps }: { steps: ToolStep[] }) {
  const visibleSteps = collapseVisibleSteps(steps);
  if (visibleSteps.length === 0) return null;
  return (
    <ul className="tools" aria-live="polite">
      {visibleSteps.map((step) => (
        <li
          key={step.label}
          className={
            step.done ? (step.ok ? "tool tool--done" : "tool tool--failed") : "tool"
          }
        >
          <span className="tool__mark" aria-hidden="true">
            {step.done ? (step.ok ? "✓" : "✕") : <span className="tool__spin" />}
          </span>
          <span>{step.label}</span>
        </li>
      ))}
    </ul>
  );
}
