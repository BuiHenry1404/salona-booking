import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ConfirmButtons } from "./ConfirmButtons";
import type { BookingInterrupt } from "../hooks/useAgentStream";

const booking: BookingInterrupt = {
  id: "I1",
  value: {
    type: "booking_proposal",
    proposal_id: "p1",
    kind: "book",
    expires_at: "2030-01-01T00:00:00+07:00",
    summary: "Đặt lịch 3 giờ chiều mai",
    actions: [
      { action: "approve", label: "Đồng ý" },
      { action: "change_time", label: "Chọn giờ khác" },
      { action: "reject", label: "Không đặt" },
    ],
  },
};

function buttons() {
  return within(screen.getByRole("group", { name: "Xác nhận đề xuất" })).getAllByRole("button");
}

describe("ConfirmButtons", () => {
  it.each([
    ["book", ["Đồng ý", "Chọn giờ khác", "Không đặt"]],
    ["move", ["Đồng ý", "Chọn giờ khác", "Không đổi"]],
  ] as const)("renders the server labels in order for %s", (kind, labels) => {
    const interrupt: BookingInterrupt = {
      ...booking,
      value: {
        ...booking.value,
        kind,
        actions: [
          { action: "approve", label: labels[0] },
          { action: "change_time", label: labels[1] },
          { action: "reject", label: labels[2] },
        ],
      },
    };
    render(<ConfirmButtons interrupt={interrupt} onConfirm={vi.fn()} expired={false} />);
    expect(buttons().map((button) => button.textContent)).toEqual(labels);
  });

  it("renders only Hủy lịch and Không hủy for cancellation", () => {
    const interrupt: BookingInterrupt = {
      ...booking,
      value: {
        ...booking.value,
        kind: "cancel",
        summary: "Hủy lịch 3 giờ chiều mai",
        actions: [
          { action: "approve", label: "Hủy lịch" },
          { action: "reject", label: "Không hủy" },
        ],
      },
    };
    render(<ConfirmButtons interrupt={interrupt} onConfirm={vi.fn()} expired={false} />);
    expect(buttons().map((button) => button.textContent)).toEqual(["Hủy lịch", "Không hủy"]);
    expect(screen.getByText("Hủy lịch 3 giờ chiều mai")).toBeInTheDocument();
  });

  it("passes the selected native action to onConfirm", async () => {
    const onConfirm = vi.fn();
    const interrupt: BookingInterrupt = {
      ...booking,
      value: {
        ...booking.value,
        actions: [{ action: "change_time", label: "Chọn khung giờ khác" }],
      },
    };
    render(<ConfirmButtons interrupt={interrupt} onConfirm={onConfirm} expired={false} />);
    await userEvent.setup().click(screen.getByRole("button", { name: "Chọn khung giờ khác" }));
    expect(onConfirm).toHaveBeenCalledWith("change_time");
  });

  it("disables all actions on expiry and announces it", () => {
    render(<ConfirmButtons interrupt={booking} onConfirm={vi.fn()} expired />);
    for (const button of buttons()) expect(button).toBeDisabled();
    expect(screen.getByRole("status")).toHaveTextContent("Đề xuất đã hết hạn");
  });

  it("keeps each action full width", () => {
    render(<ConfirmButtons interrupt={booking} onConfirm={vi.fn()} expired={false} />);
    for (const button of buttons()) expect(button).toHaveClass("btn--full");
  });

  it("disables all actions during a disconnect and announces the issue", () => {
    render(<ConfirmButtons interrupt={booking} onConfirm={vi.fn()} expired={false} offline />);
    for (const button of buttons()) expect(button).toBeDisabled();
    expect(screen.getByRole("status")).toHaveTextContent("Đang mất mạng");
  });
});
