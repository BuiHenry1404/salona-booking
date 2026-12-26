import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { ToolProgress } from "./ToolProgress";
import type { ToolStep } from "../hooks/useAgentStream";

describe("ToolProgress", () => {
  it("không có step thì không render gì", () => {
    const { container } = render(<ToolProgress steps={[]} />);
    expect(container.innerHTML).toBe("");
  });

  it("đang chạy: câu tiếng Việt + spinner, KHÔNG lộ tên tool raw", () => {
    const steps: ToolStep[] = [
      { name: "find_free_slots", label: "Đang xem lịch trống…", done: false, ok: true },
    ];
    render(<ToolProgress steps={steps} />);

    expect(screen.getByText("Đang xem lịch trống…")).toBeInTheDocument();
    expect(screen.queryByText(/find_free_slots/)).not.toBeInTheDocument();
    expect(document.querySelector(".tool__spin")).not.toBeNull();
  });

  it("xong thành công: dấu tích, dòng GIỮ LẠI trên màn hình", () => {
    const steps: ToolStep[] = [
      { name: "find_free_slots", label: "Đã xem lịch trống", done: true, ok: true },
    ];
    render(<ToolProgress steps={steps} />);

    expect(screen.getByText("Đã xem lịch trống")).toBeInTheDocument();
    expect(screen.getByText("✓")).toBeInTheDocument();
    expect(document.querySelector(".tool__spin")).toBeNull();
  });

  it("xong nhưng lỗi: dấu ✕ chứ không phải dấu tích", () => {
    const steps: ToolStep[] = [
      { name: "find_free_slots", label: "Đã xem lịch trống", done: true, ok: false },
    ];
    render(<ToolProgress steps={steps} />);

    expect(screen.getByText("✕")).toBeInTheDocument();
    expect(screen.queryByText("✓")).not.toBeInTheDocument();
  });

  it("nhiều step: giữ TẤT CẢ các dòng, kể cả dòng đã xong", () => {
    const steps: ToolStep[] = [
      { name: "search_services", label: "Đang tìm dịch vụ…", done: true, ok: true },
      { name: "find_free_slots", label: "Đang xem lịch trống…", done: false, ok: true },
      { name: "propose_book", label: "Đang chuẩn bị đề xuất…", done: false, ok: true },
    ];
    render(<ToolProgress steps={steps} />);

    expect(screen.getByText("Đang tìm dịch vụ…")).toBeInTheDocument();
    expect(screen.getByText("Đang xem lịch trống…")).toBeInTheDocument();
    expect(screen.getByText("Đang chuẩn bị đề xuất…")).toBeInTheDocument();
    expect(
      screen.queryByText(/search_services|find_free_slots|propose_book/),
    ).not.toBeInTheDocument();
  });

  it("aria-live polite để trình đọc màn hình nghe được tiến trình", () => {
    const steps: ToolStep[] = [
      { name: "find_free_slots", label: "Đang xem lịch trống…", done: false, ok: true },
    ];
    render(<ToolProgress steps={steps} />);

    expect(screen.getByRole("list")).toHaveAttribute("aria-live", "polite");
  });

  it("dấu tích/spinner là trang trí, phải aria-hidden", () => {
    const steps: ToolStep[] = [
      { name: "find_free_slots", label: "Đang xem lịch trống…", done: false, ok: true },
    ];
    render(<ToolProgress steps={steps} />);

    const mark = document.querySelector(".tool__mark");
    expect(mark?.getAttribute("aria-hidden")).toBe("true");
  });

  it("omits parse_time and returns null when only parse_time ran", () => {
    const { container, rerender } = render(
      <ToolProgress steps={[{ name: "parse_time", label: "Đang xem lịch…", done: false, ok: true }]} />,
    );
    expect(container.innerHTML).toBe("");
    expect(screen.queryByRole("list")).not.toBeInTheDocument();

    rerender(
      <ToolProgress
        steps={[
          { name: "parse_time", label: "Đang xem lịch…", done: true, ok: true },
          { name: "find_free_slots", label: "Đang xem lịch trống…", done: false, ok: true },
        ]}
      />,
    );
    expect(screen.queryByText("Đang xem lịch…")).not.toBeInTheDocument();
    expect(screen.getByText("Đang xem lịch trống…")).toBeInTheDocument();
  });

  it("hides specialist wrapper only when a leaf from its OWN domain exists (parallel-safe)", () => {
    const steps: ToolStep[] = [
      { name: "service_task", label: "Đang xem dịch vụ và bảng giá…", done: true, ok: true },
      { name: "search_services", label: "Đang tìm dịch vụ…", done: true, ok: true },
      { name: "shop_info_task", label: "Đang xem thông tin tiệm…", done: true, ok: true },
      { name: "get_shop_hours", label: "Đang xem giờ mở cửa…", done: true, ok: true },
      { name: "appointment_task", label: "Đang xem lịch hẹn…", done: false, ok: true },
      { name: "parse_time", label: "Đang xem lịch…", done: false, ok: true },
    ];
    render(<ToolProgress steps={steps} />);

    const serviceLeaf = screen.getByText("Đang tìm dịch vụ…").closest("li");
    const shopLeaf = screen.getByText("Đang xem giờ mở cửa…").closest("li");
    const apptWrapper = screen.getByText("Đang xem lịch hẹn…").closest("li");
    expect(serviceLeaf).toHaveClass("tool--done");
    expect(shopLeaf).toHaveClass("tool--done");
    expect(apptWrapper).not.toHaveClass("tool--done");
    expect(apptWrapper?.querySelector(".tool__spin")).not.toBeNull();
    expect(screen.queryByText("Đang xem dịch vụ và bảng giá…")).not.toBeInTheDocument();
    expect(screen.queryByText("Đang xem thông tin tiệm…")).not.toBeInTheDocument();
    expect(screen.queryByText("Đang xem lịch…")).not.toBeInTheDocument();
  });

  it("never hides a failed specialist wrapper when no leaf in its domain failed", () => {
    const { rerender } = render(
      <ToolProgress
        steps={[
          { name: "appointment_task", label: "Đang xem lịch hẹn…", done: true, ok: false },
          { name: "find_free_slots", label: "Đang xem lịch trống…", done: true, ok: true },
        ]}
      />,
    );

    const wrapper = screen.getByText("Đang xem lịch hẹn…").closest("li");
    const leaf = screen.getByText("Đang xem lịch trống…").closest("li");
    expect(wrapper).toHaveClass("tool--failed");
    expect(leaf).toHaveClass("tool--done");

    rerender(
      <ToolProgress
        steps={[
          { name: "appointment_task", label: "Đang xem lịch hẹn…", done: true, ok: false },
          { name: "find_free_slots", label: "Đang xem lịch trống…", done: true, ok: false },
        ]}
      />,
    );
    expect(screen.queryByText("Đang xem lịch hẹn…")).not.toBeInTheDocument();
    expect(screen.getByText("Đang xem lịch trống…").closest("li")).toHaveClass("tool--failed");
  });

  it("collapses duplicate visible labels into one row done only when all instances finish", () => {
    const { rerender } = render(
      <ToolProgress
        steps={[
          { name: "propose_book", label: "Đang chuẩn bị đề xuất…", done: true, ok: true },
          { name: "propose_move", label: "Đang chuẩn bị đề xuất…", done: false, ok: true },
        ]}
      />,
    );

    let rows = screen.getAllByText("Đang chuẩn bị đề xuất…");
    expect(rows).toHaveLength(1);
    expect(rows[0].closest("li")?.querySelector(".tool__spin")).not.toBeNull();
    expect(screen.queryByText("✓")).not.toBeInTheDocument();

    rerender(
      <ToolProgress
        steps={[
          { name: "propose_book", label: "Đang chuẩn bị đề xuất…", done: true, ok: true },
          { name: "propose_move", label: "Đang chuẩn bị đề xuất…", done: true, ok: true },
        ]}
      />,
    );
    rows = screen.getAllByText("Đang chuẩn bị đề xuất…");
    expect(rows).toHaveLength(1);
    expect(rows[0].closest("li")).toHaveClass("tool--done");

    rerender(
      <ToolProgress
        steps={[
          { name: "propose_book", label: "Đang chuẩn bị đề xuất…", done: true, ok: true },
          { name: "propose_move", label: "Đang chuẩn bị đề xuất…", done: true, ok: false },
        ]}
      />,
    );
    rows = screen.getAllByText("Đang chuẩn bị đề xuất…");
    expect(rows).toHaveLength(1);
    expect(rows[0].closest("li")).toHaveClass("tool--failed");
  });
});
