import { act, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { MessageBubble } from "./MessageBubble";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("MessageBubble", () => {
  it("user: bong bóng phía người dùng với class riêng", () => {
    render(<MessageBubble role="user" text="mai 3h được không con" />);
    const el = screen.getByText("mai 3h được không con");
    expect(el.className).toMatch(/bubble--me/);
  });

  it("bot: bong bóng phía bot với class riêng", () => {
    render(<MessageBubble role="bot" text="Dạ mai 3 giờ chiều còn trống ạ" />);
    const el = screen.getByText("Dạ mai 3 giờ chiều còn trống ạ");
    expect(el.className).toMatch(/bubble--bot/);
  });

  it("bot: có ảnh đại diện Salona, và ảnh là trang trí (aria-hidden)", () => {
    render(<MessageBubble role="bot" text="Dạ em nghe ạ" />);
    const img = document.querySelector<HTMLImageElement>(".bubble__wrap--bot .avatar");
    expect(img).not.toBeNull();
    expect(img!.getAttribute("src")).toBe("/brand/salona-avatar.png");
    // alt rỗng + aria-hidden: vai người nói đã nằm ở chữ, đọc thêm chỉ ồn.
    expect(img!.getAttribute("alt")).toBe("");
    expect(img!.getAttribute("aria-hidden")).toBe("true");
  });

  it("user: KHÔNG có ảnh đại diện", () => {
    render(<MessageBubble role="user" text="mai 3h nha con" />);
    expect(document.querySelector(".avatar")).toBeNull();
  });

  it("pending: caption 'Đang gửi lại…' đi kèm bong bóng", () => {
    render(<MessageBubble role="user" text="hủy giùm cô lịch mai" pending />);
    expect(screen.getByText("hủy giùm cô lịch mai")).toBeInTheDocument();
    expect(screen.getByText(/đang gửi lại/i)).toBeInTheDocument();
  });

  it("nhiều dòng: giữ nguyên dấu xuống dòng trong cùng MỘT bong bóng", () => {
    render(
      <MessageBubble
        role="bot"
        text={"Dạ mai 3 giờ chiều còn trống ạ.\nCô muốn làm tóc hay làm nail ạ?"}
      />,
    );
    const el = screen.getByText(/Dạ mai 3 giờ chiều còn trống ạ\./);
    expect(el.textContent).toContain("\n");
    // pre-wrap nằm ở CSS của .bubble — class semantics phải có mặt.
    expect(el.className).toMatch(/bubble/);
  });

  it("progressively reveals words when animateReveal=true and cleans up timer on unmount", () => {
    vi.useFakeTimers();
    const fullText = "Dạ em đã đặt xong lịch rồi ạ.";
    const { rerender, unmount } = render(
      <MessageBubble role="bot" text={fullText} animateReveal />,
    );

    const bubble = document.querySelector(".bubble--bot")!;
    expect(bubble.textContent).not.toBe(fullText);
    expect(bubble.textContent!.length).toBeGreaterThan(0);
    expect(fullText.startsWith(bubble.textContent!)).toBe(true);
    expect(bubble).toHaveAttribute("aria-label", fullText);
    expect(document.querySelector(".bubble__caret")).not.toBeNull();

    act(() => {
      vi.advanceTimersByTime(600);
    });

    expect(bubble.textContent).toBe(fullText);
    expect(bubble).not.toHaveAttribute("aria-label");
    expect(document.querySelector(".bubble__caret")).toBeNull();

    // Verify unmount cleans up active interval mid-reveal without leaving timers.
    rerender(<MessageBubble role="bot" text="Dạ mời anh chị chọn giờ khác giúp em nhé ạ." animateReveal />);
    expect(vi.getTimerCount()).toBeGreaterThan(0);
    unmount();
    expect(vi.getTimerCount()).toBe(0);
  });

  it("renders full text immediately when prefers-reduced-motion is active", () => {
    vi.useFakeTimers();
    vi.stubGlobal(
      "matchMedia",
      vi.fn().mockImplementation((query: string) => ({
        matches: query === "(prefers-reduced-motion: reduce)",
        media: query,
        onchange: null,
        addListener: vi.fn(),
        removeListener: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        dispatchEvent: vi.fn(),
      })),
    );

    const fullText = "Dạ em đã đặt xong lịch rồi ạ.";
    render(<MessageBubble role="bot" text={fullText} animateReveal />);

    const bubble = screen.getByText(fullText);
    expect(bubble).toHaveTextContent(fullText);
    expect(bubble).not.toHaveAttribute("aria-label");
    expect(document.querySelector(".bubble__caret")).toBeNull();
    expect(vi.getTimerCount()).toBe(0);
  });

  it("shows caret only while streaming=true and renders user animateReveal immediately", () => {
    const { rerender } = render(<MessageBubble role="bot" text="Dạ mai" streaming />);
    expect(screen.getByText("Dạ mai")).toBeInTheDocument();
    expect(document.querySelector(".bubble__caret")).toHaveAttribute("aria-hidden", "true");

    rerender(<MessageBubble role="bot" text="Dạ mai 3 giờ ạ" streaming={false} />);
    expect(screen.getByText("Dạ mai 3 giờ ạ")).toBeInTheDocument();
    expect(document.querySelector(".bubble__caret")).toBeNull();

    render(<MessageBubble role="user" text="Chào em nhé" animateReveal />);
    expect(screen.getByText("Chào em nhé")).toBeInTheDocument();
    expect(document.querySelector(".bubble__caret")).toBeNull();
  });
});
