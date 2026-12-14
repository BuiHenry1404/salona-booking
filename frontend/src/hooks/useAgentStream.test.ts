import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createElement } from "react";
import { StrictMode } from "react";
import type { ReactNode } from "react";
import { useAgentStream } from "./useAgentStream";

/** Socket giả: giữ handler trong Map để test tự bắn sự kiện. */
class FakeSocket {
  handlers = new Map<string, Set<(data?: unknown) => void>>();
  emitted: Array<{ event: string; data: unknown }> = [];
  opens: Array<{ data: unknown; ack: (scope: unknown) => void }> = [];
  connected = true;

  on(event: string, handler: (data?: unknown) => void) {
    const set = this.handlers.get(event) ?? new Set();
    set.add(handler);
    this.handlers.set(event, set);
  }
  /** Semantics socket.io-client: có handler → chỉ gỡ đúng handler đó. */
  off(event: string, handler?: (data?: unknown) => void) {
    if (!handler) {
      this.handlers.delete(event);
      return;
    }
    this.handlers.get(event)?.delete(handler);
  }
  emit(event: string, data: unknown, ack?: (scope: unknown) => void) {
    if (event === "open_thread" && ack) {
      this.opens.push({ data, ack });
      return;
    }
    this.emitted.push({ event, data });
  }
  fire(event: string, data?: unknown) {
    for (const h of this.handlers.get(event) ?? []) h(data);
  }
}

let socket: FakeSocket;
let released = 0;

vi.mock("../lib/socket", () => ({
  acquireSocket: () => socket,
  releaseSocket: () => {
    released += 1;
  },
}));

beforeEach(() => {
  socket = new FakeSocket();
  released = 0;
});

afterEach(() => vi.useRealTimers());

function messageId(index = -1) {
  const sent = socket.emitted.at(index);
  if (!sent) throw new Error("Expected an emitted request");
  return (sent.data as { message_id: string }).message_id;
}

const booking = {
  type: "booking_proposal",
  proposal_id: "proposal-1",
  kind: "book",
  summary: "Đặt lịch 3 giờ chiều mai",
  expires_at: "2030-01-01T00:00:00+07:00",
  actions: [
    { action: "approve", label: "Đồng ý" },
    { action: "change_time", label: "Chọn giờ khác" },
    { action: "reject", label: "Không đặt" },
  ],
};

function complete(
  answer: string,
  {
    interrupt = null, clientId = messageId(), turnId = `turn-${clientId}`, threadId = "thread-1",
    threadDay = new Date(Date.now() + 7 * 3_600_000).toISOString().slice(0, 10),
  }: {
    interrupt?: { id: string; value: typeof booking } | null;
    clientId?: string;
    turnId?: string;
    threadId?: string;
    threadDay?: string | null;
  } = {},
) {
  act(() => socket.fire("complete", {
    answer, client_message_id: clientId, turn_id: turnId, thread_id: threadId, interrupt,
    proposal: null,
    ...(threadDay !== null && { thread_day: threadDay }),
  }));
}

function startApproval() {
  const view = renderHook(() => useAgentStream());
  act(() => view.result.current.send("cho cô đặt lịch chiều mai"));
  complete("Dạ anh chị xem đề xuất giúp em ạ.", { interrupt: { id: "I1", value: booking } });
  return view;
}

function disconnect() {
  socket.connected = false;
  act(() => socket.fire("disconnect"));
}

function reconnect() {
  socket.connected = true;
  act(() => socket.fire("connect"));
}

describe("useAgentStream", () => {
  it("opens an owned proposal card without sending a customer message", () => {
    const { result } = renderHook(() => useAgentStream());
    const gate = { id: "opened-gate", value: booking };
    expect(socket.opens[0].data).toEqual({});
    act(() => socket.opens[0].ack({ thread_id: "owned", thread_day: "2026-11-28", interrupt: gate }));
    expect(result.current.interrupt).toEqual(gate);
    expect(result.current.messages).toEqual([]);
    expect(socket.emitted).toEqual([]);
    act(() => result.current.confirm("reject", gate.id));
    expect(socket.emitted[0]).toMatchObject({event: "confirm_proposal", data: {
      thread_id: "owned", interrupt_id: "opened-gate", action: "reject",
    }});
  });

  it("ignores a delayed open reply when a newer input has already completed", () => {
    const { result } = renderHook(() => useAgentStream());
    const open = socket.opens[0];
    act(() => result.current.send("chào"));
    complete("Chào chị", { interrupt: { id: "new", value: booking } });
    act(() => open.ack({ thread_id: "owned", interrupt: { id: "old", value: booking } }));
    expect(result.current.interrupt?.id).toBe("new");
  });

  it("A. send online: thêm bong bóng khách, emit đúng payload, phase thinking", () => {
    const { result } = renderHook(() => useAgentStream());
    act(() => result.current.send("mai 3h được không con"));

    expect(result.current.messages.at(-1)).toMatchObject({
      role: "user",
      text: "mai 3h được không con",
    });
    expect(socket.emitted).toEqual([
      {
        event: "send_message",
        data: { message: "mai 3h được không con", message_id: expect.any(String) },
      },
    ]);
    expect(result.current.phase).toBe("thinking");
  });

  it("B. chuỗi rỗng/whitespace: không bubble, không emit", () => {
    const { result } = renderHook(() => useAgentStream());
    act(() => result.current.send("   "));
    expect(result.current.messages).toEqual([]);
    expect(socket.emitted).toEqual([]);
  });

  it("C. gửi lúc mất mạng: bubble pending, chưa emit, không mất câu", () => {
    const { result } = renderHook(() => useAgentStream());
    socket.connected = false;
    act(() => result.current.send("hủy giùm cô lịch mai"));

    expect(result.current.messages.at(-1)).toMatchObject({
      role: "user",
      text: "hủy giùm cô lịch mai",
      pending: true,
    });
    expect(socket.emitted).toEqual([]);
  });

  it("reconnect sends all offline text in order", () => {
    const { result } = renderHook(() => useAgentStream());
    socket.connected = false;
    act(() => result.current.send("câu một"));
    act(() => result.current.send("câu hai"));

    reconnect();
    expect(socket.emitted).toHaveLength(1);
    expect(result.current.messages[1]?.pending).toBe(true);
    complete("câu trả lời một");

    expect(socket.emitted).toEqual([
      { event: "send_message", data: { message: "câu một", message_id: expect.any(String) } },
      { event: "send_message", data: { message: "câu hai", message_id: expect.any(String), thread_id: "thread-1" } },
    ]);
    expect(result.current.messages.every((m) => !m.pending)).toBe(true);
    expect(result.current.messages.filter((m) => m.role === "user")).toHaveLength(2);
  });

  it("E. MẤT MẠNG GIỮA CHỪNG: câu đã hiện giữ nguyên, offline=true", () => {
    const { result } = renderHook(() => useAgentStream());
    act(() => result.current.send("mai 3h được không em"));
    complete("Dạ mai 3 giờ còn trống ạ");
    disconnect();

    expect(result.current.offline).toBe(true);
    expect(result.current.messages.at(-1)?.text).toBe("Dạ mai 3 giờ còn trống ạ");
    expect(result.current.messages.filter((m) => m.role === "bot")).toHaveLength(1);
  });

  it("F. reconnect: connected=true, offline=false", () => {
    const { result } = renderHook(() => useAgentStream());
    act(() => socket.fire("disconnect"));
    act(() => socket.fire("connect"));
    expect(result.current.offline).toBe(false);
    expect(result.current.connected).toBe(true);
  });

  it("G. turn_started: phase thinking, failed=false", () => {
    const { result } = renderHook(() => useAgentStream());
    act(() => result.current.send("gì đó"));
    act(() => socket.fire("error", { message: "lỗi cũ" }));
    act(() => result.current.send("câu mới"));
    act(() => socket.fire("turn_started"));
    expect(result.current.phase).toBe("thinking");
    expect(result.current.failed).toBe(false);
  });

  it("tool_started hiện label, không hiện tên tool", () => {
    const { result } = renderHook(() => useAgentStream());
    act(() => result.current.send("mai 3h được không em"));
    // Nhãn do server gửi (`TOOL_LABELS` của gói salon) — kể cả tool frontend
    // chưa từng biết tên.
    act(() =>
      socket.fire("tool_started", { name: "appointment_task", label: "Đang xem lịch hẹn…" }),
    );

    expect(result.current.phase).toBe("tool");
    expect(result.current.steps).toEqual([
      { name: "appointment_task", label: "Đang xem lịch hẹn…", done: false, ok: true },
    ]);
    expect(result.current.steps[0].label).not.toContain("appointment_task");
  });

  it("I. tool_started thiếu label: câu chung, không lộ tên thô/dấu gạch dưới", () => {
    const { result } = renderHook(() => useAgentStream());
    act(() => result.current.send("mai 3h được không em"));
    act(() => socket.fire("tool_started", { name: "some_new_internal_tool_v2" }));
    act(() => socket.fire("tool_started", { name: "other_tool", label: "" }));

    expect(result.current.steps.map((s) => s.label)).toEqual(["Đang xử lý…", "Đang xử lý…"]);
    for (const step of result.current.steps) expect(step.label).not.toMatch(/_/);
  });

  it("J. tool_finished: GIỮ LẠI dòng đã xong chứ không xoá, vẫn là label của server", () => {
    const { result } = renderHook(() => useAgentStream());
    act(() => result.current.send("mai 3h được không em"));
    act(() =>
      socket.fire("tool_started", { name: "find_free_slots", label: "Đang xem lịch trống…" }),
    );
    act(() =>
      socket.fire("tool_finished", {
        name: "find_free_slots",
        label: "Đang xem lịch trống…",
        ok: true,
      }),
    );

    expect(result.current.steps).toEqual([
      { name: "find_free_slots", label: "Đang xem lịch trống…", done: true, ok: true },
    ]);
  });

  it("không có token: turn_started → thinking, non-streamed complete → một bubble với animateReveal; có token → stream vào streamingText", () => {
    const { result } = renderHook(() => useAgentStream());
    act(() => result.current.send("mai 3h được không em"));
    act(() => socket.fire("turn_started"));
    expect(result.current.phase).toBe("thinking");

    expect(socket.handlers.get("token")?.size).toBe(1);
    complete("Dạ mai 3 giờ chiều còn trống ạ");

    const botAfterFirst = result.current.messages.filter((m) => m.role === "bot");
    expect(botAfterFirst).toHaveLength(1);
    expect(botAfterFirst[0]).toMatchObject({
      role: "bot",
      text: "Dạ mai 3 giờ chiều còn trống ạ",
      animateReveal: true,
    });
    expect(result.current.phase).toBe("idle");

    act(() => result.current.send("còn giờ khác không em"));
    act(() => socket.fire("token", { text: "Dạ " }));
    expect(result.current.messages.filter((m) => m.role === "bot")).toHaveLength(1);
    expect(result.current.phase).toBe("streaming");
    expect(result.current.streamingText).toBe("Dạ ");
  });

  it("M. complete sau tool: clear steps, phase idle", () => {
    const { result } = renderHook(() => useAgentStream());
    act(() => result.current.send("mai 3h được không em"));
    act(() => socket.fire("turn_started"));
    act(() => socket.fire("tool_started", { name: "parse_time", label: "Đang xem lịch…" }));
    complete("Dạ mai 3 giờ chiều còn trống ạ");

    const bot = result.current.messages.filter((m) => m.role === "bot");
    expect(bot).toHaveLength(1);
    expect(bot[0].text).toBe("Dạ mai 3 giờ chiều còn trống ạ");
    expect(result.current.steps).toEqual([]);
    expect(result.current.phase).toBe("idle");
  });

  it("N. complete khi chưa có token: vẫn tạo assistant bubble final", () => {
    const { result } = renderHook(() => useAgentStream());
    act(() => result.current.send("mai 3h được không em"));
    act(() => socket.fire("turn_started"));
    complete("Dạ chủ tiệm đang rảnh ạ");

    expect(result.current.messages.at(-1)).toMatchObject({
      role: "bot",
      text: "Dạ chủ tiệm đang rảnh ạ",
    });
  });

  it("O. DUPLICATE complete cùng turn: chỉ finalize MỘT lần, không bubble thứ hai", () => {
    const { result } = renderHook(() => useAgentStream());
    act(() => result.current.send("mai 3h được không em"));
    act(() => socket.fire("turn_started"));
    complete("Dạ được ạ");
    complete("Dạ được ạ");

    const bot = result.current.messages.filter((m) => m.role === "bot");
    expect(bot).toHaveLength(1);
    expect(bot[0].text).toBe("Dạ được ạ");
  });

  it("P. turn mới sau complete: guard reset, complete của turn mới hoạt động", () => {
    const { result } = renderHook(() => useAgentStream());
    act(() => result.current.send("câu hỏi một"));
    complete("câu trả lời một");

    act(() => result.current.send("câu hỏi hai"));
    act(() => socket.fire("turn_started"));
    complete("câu trả lời hai");

    const bot = result.current.messages.filter((m) => m.role === "bot");
    expect(bot.map((m) => m.text)).toEqual(["câu trả lời một", "câu trả lời hai"]);
  });

  it("Q. error: failed=true, phase idle, clear steps, bot bubble xin lỗi, không kẹt", () => {
    const { result } = renderHook(() => useAgentStream());
    act(() => result.current.send("hỏi gì đó"));
    act(() => socket.fire("tool_started", { name: "parse_time", label: "Đang xem lịch…" }));
    act(() => socket.fire("error", { message: "Máy đang bận chút xíu ạ" }));

    expect(result.current.phase).toBe("idle");
    expect(result.current.failed).toBe(true);
    expect(result.current.steps).toEqual([]);
    expect(result.current.messages.at(-1)).toMatchObject({
      role: "bot",
      text: "Máy đang bận chút xíu ạ",
    });
    // Câu của khách vẫn còn.
    expect(result.current.messages[0]).toMatchObject({ role: "user", text: "hỏi gì đó" });
  });

  it("Q2. sau error, lượt sau vẫn ra bubble MỚI bằng complete", () => {
    const { result } = renderHook(() => useAgentStream());
    act(() => result.current.send("hỏi gì đó"));
    act(() => socket.fire("error", { message: "Máy đang bận chút xíu ạ" }));
    act(() => result.current.send("câu hỏi mới"));
    act(() => socket.fire("turn_started"));
    complete("Dạ chị cần gì ạ?");

    expect(result.current.messages.filter((m) => m.role === "bot").map((m) => m.text))
      .toEqual(["Máy đang bận chút xíu ạ", "Dạ chị cần gì ạ?"]);
  });

  it("R. unmount: off ĐÚNG từng exact handler, release đúng 1 lần", () => {
    const { unmount } = renderHook(() => useAgentStream());
    unmount();

    // Không gỡ thì mỗi lần vào lại màn hình chat sẽ có thêm một bộ handler.
    const owned = ["connect", "disconnect", "turn_started", "status", "tool_started",
      "tool_finished", "token", "stream_reset", "complete", "error"];
    for (const event of owned) expect(socket.handlers.get(event)?.size ?? 0).toBe(0);
    expect(released).toBe(1);
  });

  it("S. StrictMode mount→unmount→mount: complete chỉ xử lý MỘT lần", () => {
    const first = renderHook(() => useAgentStream());
    first.unmount();
    const second = renderHook(() => useAgentStream());

    act(() => second.result.current.send("chào em"));
    complete("Xin chào");

    const bot = second.result.current.messages.filter((m) => m.role === "bot");
    expect(bot).toHaveLength(1);
    expect(bot[0].text).toBe("Xin chào");
    expect(released).toBe(1); // đúng một release cho mỗi chu kỳ mount
  });

  it("does not retry a request already completed before disconnect", () => {
    const { result } = renderHook(() => useAgentStream());
    act(() => result.current.send("câu đã gửi rồi"));
    complete("Dạ vâng ạ");

    disconnect();
    reconnect();

    expect(socket.emitted).toHaveLength(1);
    expect(result.current.messages.filter((m) => m.role === "user")).toHaveLength(1);
  });

  it("a replay can complete an active request without turn_started", () => {
    const { result } = renderHook(() => useAgentStream());

    act(() => result.current.send("hỏi gì đó"));
    act(() => socket.fire("error", { message: "Máy đang bận chút xíu ạ" }));
    expect(result.current.failed).toBe(true);

    act(() => result.current.send("câu hỏi mới"));
    complete("Đã ổn ạ");

    expect(result.current.failed).toBe(false);
    expect(result.current.phase).toBe("idle");
    expect(result.current.messages.filter((m) => m.role === "bot").map((m) => m.text))
      .toEqual(["Máy đang bận chút xíu ạ", "Đã ổn ạ"]);
  });

  it("V. REGRESSION: cùng tool chạy 2 lần — tool_finished chỉ đích MỘT invocation gần nhất", () => {
    const { result } = renderHook(() => useAgentStream());
    act(() => result.current.send("mai 3h được không em"));
    const label = "Đang xem lịch trống…";
    act(() => socket.fire("tool_started", { name: "find_free_slots", label }));
    act(() => socket.fire("tool_started", { name: "find_free_slots", label }));

    expect(result.current.steps).toHaveLength(2);
    expect(result.current.steps.every((s) => !s.done)).toBe(true);

    act(() => socket.fire("tool_finished", { name: "find_free_slots", label, ok: true }));

    expect(result.current.steps).toHaveLength(2); // không xóa step
    const done = result.current.steps.filter((s) => s.done);
    const pending = result.current.steps.filter((s) => !s.done);
    expect(done).toHaveLength(1); // chỉ MỘT invocation được đánh dấu xong
    expect(pending).toHaveLength(1);
    expect(result.current.steps[1].done).toBe(true); // invocation GẦN NHẤT
    expect(result.current.steps.every((s) => !s.label.includes("find_free_slots"))).toBe(true);

    act(() => socket.fire("tool_finished", { name: "find_free_slots", label, ok: true }));
    expect(result.current.steps.every((s) => s.done)).toBe(true); // cả hai mới xong
  });

  /** TRÌNH DUYỆT THẬT chạy trong <StrictMode> (main.tsx) — StrictMode gọi updater
   * của setState HAI LẦN cùng một `prev` để lộ updater không thuần. Chuỗi sự
   * kiện của một lượt thật (không còn `token`) phải ra đúng MỘT bong bóng. */
  it("W. REGRESSION live sequence dưới StrictMode: câu trả lời phải hiện sau complete", () => {
    const wrapper = ({ children }: { children: ReactNode }) =>
      createElement(StrictMode, null, children);
    const { result } = renderHook(() => useAgentStream(), { wrapper });

    act(() => result.current.send("Xin chào, hôm nay tiệm còn giờ trống không?"));
    act(() => socket.fire("turn_started"));
    // Thinking xuất hiện ngay khi lượt bắt đầu.
    expect(result.current.phase).toBe("thinking");

    const label = "Đang xem lịch trống…";
    act(() => socket.fire("tool_started", { name: "find_free_slots", label }));
    // Trạng thái tool ĐANG CHẠY phải hiện.
    expect(result.current.phase).toBe("tool");
    expect(result.current.steps).toEqual([
      { name: "find_free_slots", label, done: false, ok: true },
    ]);

    act(() => socket.fire("tool_finished", { name: "find_free_slots", label, ok: true }));
    // Trạng thái tool ĐÃ XONG phải hiện (và giữ lại trên màn hình).
    expect(result.current.steps).toEqual([
      { name: "find_free_slots", label, done: true, ok: true },
    ]);

    complete("Dạ chào cô, hôm nay tiệm còn trống buổi sáng ạ.");

    // Câu của khách phải còn.
    expect(result.current.messages[0]).toMatchObject({ role: "user" });
    const bot = result.current.messages.filter((m) => m.role === "bot");
    expect(bot).toHaveLength(1);
    expect(bot[0].text).toBe("Dạ chào cô, hôm nay tiệm còn trống buổi sáng ạ.");
    expect(result.current.steps).toEqual([]);
    expect(result.current.phase).toBe("idle");
    expect(result.current.failed).toBe(false);
  });

  it("inquiry replaces buttons with the new interrupt", () => {
    const { result } = startApproval();
    expect(result.current.interrupt).toMatchObject({ id: "I1", value: booking });

    act(() => result.current.send("tiệm mở tới mấy giờ?"));

    expect(result.current.interrupt?.id).toBe("I1");
    expect(result.current.phase).toBe("thinking");
    expect(socket.emitted.at(-1)).toEqual({
      event: "send_message",
      data: {
        message: "tiệm mở tới mấy giờ?",
        message_id: expect.any(String),
        thread_id: "thread-1",
        interrupt_id: "I1",
      },
    });

    const next = { ...booking, summary: "Đặt lịch 4 giờ chiều mai" };
    complete("Dạ tới 7 giờ ạ", { interrupt: { id: "I2", value: next } });
    expect(result.current.phase).toBe("idle");
    expect(result.current.interrupt).toEqual({ id: "I2", value: next });
  });

  it("ignores an older complete both during and after a newer inquiry", () => {
    const { result } = startApproval();
    const previous = messageId();
    act(() => result.current.send("hỏi chen"));
    complete("câu trả lời cũ đến trễ", { clientId: previous, turnId: "late-turn" });
    expect(result.current.phase).toBe("thinking");
    expect(result.current.interrupt?.id).toBe("I1");

    const newest = { id: "I2", value: booking };
    complete("câu trả lời mới", { interrupt: newest });
    complete("câu trả lời cũ đến trễ", {
      clientId: previous, turnId: "late-turn", interrupt: { id: "I1", value: booking },
      threadId: "obsolete-thread",
    });
    expect(result.current.interrupt).toEqual(newest);
    expect(result.current.messages.filter((m) => m.role === "bot").map((m) => m.text))
      .toEqual(["Dạ anh chị xem đề xuất giúp em ạ.", "câu trả lời mới"]);
    act(() => result.current.send("hỏi tiếp"));
    expect(socket.emitted.at(-1)?.data).toMatchObject({ thread_id: "thread-1", interrupt_id: "I2" });
  });

  it("ordinary text releases yesterday's thread without changing a reconnect retry", () => {
    vi.useFakeTimers({ now: new Date("2026-11-28T16:40:00Z") }); // 23:40 in Vietnam
    const { result } = renderHook(() => useAgentStream());
    act(() => result.current.send("câu hỏi một"));
    complete("câu trả lời một", { threadId: "yesterday", threadDay: "2026-11-28" });

    vi.setSystemTime(new Date("2026-11-28T16:48:00Z"));
    act(() => result.current.send("câu hỏi hai"));
    const preMidnight = socket.emitted.at(-1);
    expect(preMidnight?.data).toEqual({
      message: "câu hỏi hai", message_id: expect.any(String), thread_id: "yesterday",
    });
    disconnect();

    vi.setSystemTime(new Date("2026-11-28T17:20:00Z")); // 00:20 in Vietnam
    reconnect();
    expect(socket.emitted.at(-1)).toEqual(preMidnight);
    complete("câu trả lời hai", { threadId: "yesterday", threadDay: "2026-11-28" });

    act(() => result.current.send("câu hỏi ba"));
    expect(socket.emitted.at(-1)?.data).toEqual({
      message: "câu hỏi ba", message_id: expect.any(String),
    });
    complete("Dạ vâng ạ", { threadId: "today" });

    act(() => result.current.send("câu hỏi bốn"));
    expect(socket.emitted.at(-1)?.data).toMatchObject({ thread_id: "today" });
  });

  it("a first response replayed after midnight keeps its stored thread day", () => {
    vi.useFakeTimers({ now: new Date("2026-11-28T16:40:00Z") });
    const { result } = renderHook(() => useAgentStream());
    act(() => result.current.send("câu hỏi đầu tiên"));
    const original = socket.emitted.at(-1);
    disconnect();

    vi.setSystemTime(new Date("2026-11-28T17:20:00Z"));
    reconnect();
    expect(socket.emitted.at(-1)).toEqual(original);
    complete("câu trả lời đầu tiên", { threadId: "yesterday", threadDay: "2026-11-28" });

    act(() => result.current.send("câu hỏi mới"));
    expect(socket.emitted.at(-1)?.data).not.toHaveProperty("thread_id");
  });

  it("lets the server select again when a carry-over still returns yesterday's thread", () => {
    vi.useFakeTimers({ now: new Date("2026-11-28T16:55:00Z") });
    const { result } = renderHook(() => useAgentStream());
    act(() => result.current.send("câu hỏi một"));
    complete("câu trả lời một", { threadId: "yesterday", threadDay: "2026-11-28" });

    vi.setSystemTime(new Date("2026-11-28T17:05:00Z"));
    act(() => result.current.send("câu hỏi hai"));
    expect(socket.emitted.at(-1)?.data).not.toHaveProperty("thread_id");
    complete("câu trả lời hai", { threadId: "yesterday", threadDay: "2026-11-28" });

    vi.setSystemTime(new Date("2026-11-28T17:45:00Z"));
    act(() => result.current.send("câu hỏi ba"));
    expect(socket.emitted.at(-1)?.data).not.toHaveProperty("thread_id");
  });

  it("a remounted chat uses the server day for a thread carried over after midnight", () => {
    vi.useFakeTimers({ now: new Date("2026-11-28T16:55:00Z") });
    const previous = renderHook(() => useAgentStream());
    act(() => previous.result.current.send("câu hỏi trước nửa đêm"));
    complete("Dạ", { threadId: "yesterday", threadDay: "2026-11-28" });
    previous.unmount();

    vi.setSystemTime(new Date("2026-11-28T17:05:00Z"));
    const { result } = renderHook(() => useAgentStream());
    act(() => result.current.send("câu hỏi đầu tiên sau nửa đêm"));
    expect(socket.emitted.at(-1)?.data).not.toHaveProperty("thread_id");
    complete("Dạ", { threadId: "yesterday", threadDay: "2026-11-28" });

    vi.setSystemTime(new Date("2026-11-28T17:45:00Z"));
    act(() => result.current.send("câu hỏi sau 40 phút"));
    expect(socket.emitted.at(-1)?.data).not.toHaveProperty("thread_id");
    complete("Dạ", { threadId: "today", threadDay: "2026-11-29" });
    act(() => result.current.send("câu hỏi tiếp theo hôm nay"));
    expect(socket.emitted.at(-1)?.data).toMatchObject({ thread_id: "today" });
  });

  it("a legacy complete without a known thread day leaves ordinary text unscoped", () => {
    vi.useFakeTimers({ now: new Date("2026-11-28T17:05:00Z") });
    const { result } = renderHook(() => useAgentStream());
    act(() => result.current.send("câu hỏi đầu tiên"));
    complete("Dạ", { threadId: "legacy", threadDay: null });

    vi.setSystemTime(new Date("2026-11-28T17:45:00Z"));
    act(() => result.current.send("câu hỏi tiếp theo"));
    expect(socket.emitted.at(-1)?.data).not.toHaveProperty("thread_id");
  });

  it.each(["send", "reconnect"])("releases an expired overnight card on %s", (operation) => {
    vi.useFakeTimers({ now: new Date("2026-11-28T16:55:00Z") });
    const { result } = renderHook(() => useAgentStream());
    const gate = { id: "I1", value: { ...booking, expires_at: "2026-11-28T17:05:00Z" } };
    act(() => socket.opens[0].ack({ thread_id: "yesterday", thread_day: "2026-11-28", interrupt: gate }));
    vi.setSystemTime(new Date(gate.value.expires_at));

    if (operation === "reconnect") {
      disconnect();
      reconnect();
      expect(socket.opens.at(-1)?.data).toEqual({});
    } else {
      act(() => result.current.send("Chào buổi sáng"));
      expect(socket.emitted.at(-1)?.data).toEqual({ message: "Chào buổi sáng", message_id: expect.any(String) });
    }
  });

  it("keeps a same-day expired inquiry and replays its exact envelope after midnight", () => {
    vi.useFakeTimers({ now: new Date("2026-11-28T16:55:00Z") });
    const { result } = renderHook(() => useAgentStream());
    const gate = { id: "I1", value: { ...booking, expires_at: "2026-11-28T16:57:00Z" } };
    act(() => socket.opens[0].ack({ thread_id: "yesterday", thread_day: "2026-11-28", interrupt: gate }));
    vi.setSystemTime(new Date(gate.value.expires_at));
    act(() => result.current.send("Còn lịch khác không?"));
    const request = socket.emitted.at(-1);
    expect(request?.data).toMatchObject({ thread_id: "yesterday", interrupt_id: "I1" });
    disconnect();
    vi.setSystemTime(new Date("2026-11-28T17:05:00Z"));
    reconnect();
    expect(socket.emitted.at(-1)).toEqual(request);
  });

  it("preserves a native inquiry, button, and stale reconciliation across midnight", () => {
    vi.useFakeTimers({ now: new Date("2026-11-28T16:55:00Z") });
    const { result } = startApproval();
    vi.setSystemTime(new Date("2026-11-28T17:30:00Z"));

    act(() => result.current.send("hỏi chen"));
    expect(socket.emitted.at(-1)?.data).toMatchObject({ thread_id: "thread-1", interrupt_id: "I1" });
    complete("Dạ em trả lời rồi ạ", {
      threadDay: "2026-11-28", interrupt: { id: "I2", value: booking },
    });

    act(() => result.current.confirm("approve", "I2"));
    expect(socket.emitted.at(-1)?.data).toMatchObject({ thread_id: "thread-1", interrupt_id: "I2" });
    act(() => socket.fire("error", { code: "stale", client_message_id: messageId() }));

    act(() => result.current.send("giờ còn lịch nào không?"));
    expect(socket.emitted.at(-1)?.data).toEqual({
      message: "giờ còn lịch nào không?", message_id: expect.any(String), thread_id: "thread-1",
    });
    complete("Dạ em trả lời rồi ạ", { threadDay: "2026-11-28" });

    act(() => result.current.send("câu hỏi mới"));
    expect(socket.emitted.at(-1)?.data).not.toHaveProperty("thread_id");
  });

  it("a second live ordinary question still supersedes the first", () => {
    const { result } = renderHook(() => useAgentStream());
    act(() => result.current.send("câu hỏi một"));
    const first = messageId();
    act(() => result.current.send("câu hỏi hai"));
    expect(socket.emitted).toHaveLength(2);

    complete("câu trả lời một", { clientId: first });
    expect(result.current.phase).toBe("thinking");
    complete("câu trả lời hai");

    expect(result.current.messages.filter((m) => m.role === "bot").map((m) => m.text))
      .toEqual(["câu trả lời hai"]);
  });

  it("ignores superseded progress and errors while the latest ordinary request completes", () => {
    const { result } = renderHook(() => useAgentStream());
    act(() => result.current.send("câu hỏi một"));
    const first = messageId();
    act(() => result.current.send("câu hỏi hai"));
    const second = messageId();
    act(() => socket.fire("tool_started", {
      name: "find_free_slots", label: "Đang xem lịch…", client_message_id: second,
    }));

    act(() => {
      socket.fire("turn_started", { client_message_id: first });
      socket.fire("tool_finished", { name: "find_free_slots", client_message_id: first });
      socket.fire("tool_started", { name: "unrelated", client_message_id: first });
      socket.fire("error", { message: "Lỗi của câu đầu", client_message_id: first });
    });
    expect(result.current.failed).toBe(false);
    expect(result.current.phase).toBe("tool");
    expect(result.current.steps).toMatchObject([{ name: "find_free_slots", done: false }]);

    complete("Dạ em trả lời câu hai ạ");
    expect(result.current.messages.filter((m) => m.role === "bot").map((m) => m.text))
      .toEqual(["Dạ em trả lời câu hai ạ"]);
  });

  it("an active superseded response releases queued text and ignores the late older complete", () => {
    const { result } = renderHook(() => useAgentStream());
    act(() => result.current.send("câu hỏi một"));
    const older = messageId();
    act(() => result.current.send("câu hỏi hai"));
    const newer = messageId();
    disconnect();
    act(() => result.current.send("câu hỏi ba"));
    reconnect();

    act(() => socket.fire("error", {
      code: "superseded", message: "Anh chị nhắn lại giúp em nhé.", client_message_id: newer,
    }));
    expect(socket.emitted.at(-1)?.data).toMatchObject({ message: "câu hỏi ba" });
    complete("câu trả lời cũ", { clientId: older });
    expect(result.current.phase).toBe("thinking");

    complete("câu trả lời mới");
    expect(result.current.phase).toBe("idle");
    expect(result.current.messages.filter((m) => m.role === "bot").map((m) => m.text))
      .toEqual(["Anh chị nhắn lại giúp em nhé.", "câu trả lời mới"]);
  });

  it("an unsolicited complete with no client message ID cannot open an approval", () => {
    const { result } = renderHook(() => useAgentStream());
    act(() => socket.fire("complete", {
      answer: "lượt chưa yêu cầu", turn_id: "unscoped", thread_id: "thread-1",
      interrupt: { id: "I1", value: booking },
    }));
    expect(result.current.messages).toEqual([]);
    expect(result.current.interrupt).toBeNull();
  });

  it("a stale reconnect retry preserves its envelope and the next text rediscovers the gate", () => {
    const { result } = startApproval();
    act(() => result.current.confirm("approve", "I1"));
    const firstAction = socket.emitted.at(-1);
    const actionId = messageId();

    disconnect();
    reconnect();
    expect(socket.emitted.at(-1)).toEqual(firstAction);
    act(() => socket.fire("error", { code: "stale", client_message_id: actionId }));
    expect(result.current.interrupt?.id).toBe("I1");
    expect(result.current.interruptStale).toBe(true);
    act(() => result.current.confirm("approve", "I1"));
    expect(socket.emitted).toHaveLength(3);

    act(() => result.current.send("giờ còn lịch nào không?"));
    expect(socket.emitted.at(-1)?.data).toEqual({
      message: "giờ còn lịch nào không?", message_id: expect.any(String), thread_id: "thread-1",
    });
    complete("Dạ em có đề xuất này ạ", { interrupt: { id: "I2", value: booking } });
    expect(result.current.interrupt?.id).toBe("I2");
    expect(result.current.interruptStale).toBe(false);
  });

  it("a previously processed turn cannot finalize another active message", () => {
    const { result } = renderHook(() => useAgentStream());
    act(() => result.current.send("câu hỏi một"));
    complete("câu trả lời một", { turnId: "original-turn" });
    act(() => result.current.send("câu hỏi hai"));

    complete("câu trả lời bị replay", { turnId: "original-turn" });
    expect(result.current.phase).toBe("thinking");
    complete("câu trả lời hai");
    expect(result.current.messages.filter((m) => m.role === "bot").map((m) => m.text))
      .toEqual(["câu trả lời một", "câu trả lời hai"]);
  });

  it("a complete with interrupt null clears the card", () => {
    const { result } = startApproval();
    act(() => result.current.send("thôi để lần khác"));
    complete("Dạ vâng ạ");
    expect(result.current.interrupt).toBeNull();
  });

  it("retry retains original interrupt and message ids", () => {
    const { result } = startApproval();
    act(() => result.current.confirm("change_time", "I1"));
    const original = socket.emitted.at(-1);
    expect(original).toEqual({
      event: "confirm_proposal",
      data: {
        action: "change_time",
        thread_id: "thread-1",
        interrupt_id: "I1",
        message_id: expect.any(String),
      },
    });

    disconnect();
    reconnect();
    expect(socket.emitted.slice(1)).toEqual([original, original]);
    expect(result.current.messages.filter((m) => m.text === "Chọn giờ khác")).toHaveLength(1);
    complete("Dạ anh chị muốn chọn khung giờ nào ạ?");
    expect(result.current.phase).toBe("idle");
  });

  it("retries a typed inquiry before sending offline text against the next interrupt", () => {
    const { result } = startApproval();
    act(() => result.current.send("tiệm mở tới mấy giờ?"));
    const original = socket.emitted.at(-1);
    expect(original?.data).toMatchObject({ thread_id: "thread-1", interrupt_id: "I1" });

    disconnect();
    act(() => result.current.send("có chỗ để xe không?"));
    act(() => result.current.send("giá bao nhiêu?"));
    reconnect();
    expect(socket.emitted.slice(1)).toEqual([original, original]);

    complete("Dạ tới 7 giờ ạ", { interrupt: { id: "I2", value: booking } });
    expect(socket.emitted.at(-1)).toEqual({
      event: "send_message",
      data: {
        message: "có chỗ để xe không?",
        message_id: expect.any(String),
        thread_id: "thread-1",
        interrupt_id: "I2",
      },
    });

    complete("Dạ có ạ", { interrupt: { id: "I3", value: booking } });
    expect(socket.emitted.at(-1)?.data).toMatchObject({
      message: "giá bao nhiêu?", interrupt_id: "I3",
    });
    expect(result.current.messages.every((m) => !m.pending)).toBe(true);
  });

  it("queues live text behind an approval already sent", () => {
    const { result } = startApproval();
    act(() => result.current.confirm("approve", "I1"));
    act(() => result.current.send("có chỗ để xe không?"));
    expect(socket.emitted).toHaveLength(2);

    complete("Dạ em đã đặt lịch ạ");
    expect(socket.emitted.at(-1)).toEqual({
      event: "send_message",
      data: { message: "có chỗ để xe không?", message_id: expect.any(String), thread_id: "thread-1" },
    });
  });

  it("two button presses before the next render send one action", () => {
    const { result } = startApproval();
    act(() => {
      result.current.confirm("approve", "I1");
      result.current.confirm("reject", "I1");
    });

    expect(socket.emitted.slice(1)).toEqual([
      { event: "confirm_proposal", data: expect.objectContaining({ action: "approve" }) },
    ]);
    expect(result.current.messages.at(-1)?.text).toBe("Đồng ý");
    expect(result.current.interrupt?.id).toBe("I1");
  });

  it("blocks an action from an older card and actions during a side inquiry", () => {
    const { result } = startApproval();
    act(() => result.current.send("hỏi chen"));
    act(() => result.current.confirm("approve", "I1"));
    expect(socket.emitted).toHaveLength(2);
    complete("Dạ em trả lời rồi ạ", { interrupt: { id: "I2", value: booking } });

    act(() => result.current.confirm("approve", "I1"));
    expect(socket.emitted).toHaveLength(2);

    act(() => result.current.confirm("approve", "I2"));
    expect(socket.emitted.at(-1)?.data).toMatchObject({ action: "approve", interrupt_id: "I2" });
  });

  it("blocks approval at the expiry boundary", () => {
    vi.useFakeTimers({ now: Date.parse(booking.expires_at) });
    try {
      const { result } = startApproval();
      act(() => result.current.confirm("approve", "I1"));
      expect(socket.emitted).toHaveLength(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it("does not queue or send an action clicked offline", () => {
    const { result } = startApproval();
    disconnect();
    act(() => result.current.confirm("approve", "I1"));
    reconnect();

    expect(socket.emitted).toHaveLength(1);
    expect(result.current.messages.some((m) => m.text === "Đồng ý")).toBe(false);
    expect(result.current.interrupt?.id).toBe("I1");
  });

  it("streams tokens into streamingText, ignores stale status during streaming via phaseRef, and commits without animateReveal on complete", () => {
    const { result } = renderHook(() => useAgentStream());
    act(() => result.current.send("xin chào"));
    expect(result.current.phase).toBe("thinking");
    expect(result.current.statusLabel).toBe("Đang đọc tin nhắn…");

    act(() => socket.fire("status", { label: "Đang đối chiếu dữ liệu…" }));
    expect(result.current.statusLabel).toBe("Đang đối chiếu dữ liệu…");

    act(() => socket.fire("token", { text: "Dạ " }));
    act(() => socket.fire("token", { text: "chào" }));
    act(() => socket.fire("status", { label: "ignored" }));

    expect(result.current.phase).toBe("streaming");
    expect(result.current.streamingText).toBe("Dạ chào");
    expect(result.current.statusLabel).toBeNull();

    complete("Dạ chào");

    const bot = result.current.messages.filter((m) => m.role === "bot");
    expect(bot).toEqual([{ id: expect.any(String), role: "bot", text: "Dạ chào" }]);
    expect(bot[0].animateReveal).toBeUndefined();
    expect(result.current.streamingText).toBe("");
    expect(result.current.statusLabel).toBeNull();
    expect(result.current.phase).toBe("idle");
  });

  it("resets streamingText and hadLiveStream on stream_reset so fallback complete gets animateReveal=true", () => {
    const { result } = renderHook(() => useAgentStream());
    act(() => result.current.send("đặt lịch giúp cô"));
    act(() => socket.fire("token", { text: "Dạ nửa chừng" }));
    expect(result.current.phase).toBe("streaming");
    expect(result.current.streamingText).toBe("Dạ nửa chừng");

    act(() => socket.fire("stream_reset", {}));
    expect(result.current.streamingText).toBe("");
    expect(result.current.phase).toBe("thinking");
    expect(result.current.statusLabel).toBe("Đang chuẩn bị câu trả lời…");

    complete("Fallback");

    expect(result.current.messages.at(-1)).toMatchObject({
      role: "bot",
      text: "Fallback",
      animateReveal: true,
    });
    expect(result.current.streamingText).toBe("");
    expect(result.current.statusLabel).toBeNull();
    expect(result.current.phase).toBe("idle");
  });

  it("does not switch to thinking or set statusLabel when stream_reset arrives during tool phase", () => {
    const { result } = renderHook(() => useAgentStream());
    act(() => result.current.send("mai 3h còn trống không"));
    act(() => socket.fire("tool_started", { name: "find_free_slots", label: "Đang xem lịch trống…" }));
    expect(result.current.phase).toBe("tool");
    expect(result.current.statusLabel).toBeNull();

    act(() => socket.fire("stream_reset", {}));
    expect(result.current.phase).toBe("tool");
    expect(result.current.statusLabel).toBeNull();
    expect(result.current.streamingText).toBe("");
  });

  it("sets statusLabel='Đang xử lý…' on button confirm and animateReveal=true on non-streamed button complete", () => {
    const { result } = startApproval();
    act(() => result.current.confirm("approve", "I1"));
    expect(result.current.phase).toBe("thinking");
    expect(result.current.statusLabel).toBe("Đang xử lý…");

    act(() => socket.fire("turn_started", { client_message_id: messageId() }));
    expect(result.current.statusLabel).toBe("Đang xử lý…");

    complete("Dạ em đã đặt xong lịch cho anh chị rồi ạ.");
    expect(result.current.messages.at(-1)).toMatchObject({
      role: "bot",
      text: "Dạ em đã đặt xong lịch cho anh chị rồi ạ.",
      animateReveal: true,
    });
    expect(result.current.statusLabel).toBeNull();
    expect(result.current.phase).toBe("idle");
  });

  it("clears streamingText defensively when tool_started arrives after preamble token", () => {
    const { result } = renderHook(() => useAgentStream());
    act(() => result.current.send("xem lịch giúp cô"));
    act(() => socket.fire("token", { text: "Để em xem" }));
    expect(result.current.streamingText).toBe("Để em xem");
    expect(result.current.phase).toBe("streaming");

    act(() => socket.fire("tool_started", { name: "find_free_slots", label: "Đang xem lịch trống…" }));
    expect(result.current.streamingText).toBe("");
    expect(result.current.phase).toBe("tool");
    expect(result.current.statusLabel).toBeNull();

    complete("Dạ mai còn 3 giờ chiều ạ.");
    expect(result.current.messages.at(-1)).toMatchObject({
      role: "bot",
      text: "Dạ mai còn 3 giờ chiều ạ.",
      animateReveal: true,
    });
  });

  it("clears streamingText and statusLabel on error and ignores superseded stream events", () => {
    const { result } = renderHook(() => useAgentStream());
    act(() => result.current.send("câu hỏi một"));
    const firstId = messageId();
    act(() => result.current.send("câu hỏi hai"));
    const secondId = messageId();

    act(() => {
      socket.fire("status", { label: "Cũ", client_message_id: firstId });
      socket.fire("token", { text: "Cũ", client_message_id: firstId });
    });
    expect(result.current.streamingText).toBe("");
    expect(result.current.statusLabel).toBe("Đang đọc tin nhắn…");

    act(() => socket.fire("token", { text: "Dạ ", client_message_id: secondId }));
    expect(result.current.streamingText).toBe("Dạ ");
    act(() => socket.fire("stream_reset", { client_message_id: firstId }));
    expect(result.current.streamingText).toBe("Dạ ");

    act(() => socket.fire("error", { message: "Máy đang bận", client_message_id: secondId }));
    expect(result.current.streamingText).toBe("");
    expect(result.current.statusLabel).toBeNull();
    expect(result.current.phase).toBe("idle");
    expect(result.current.failed).toBe(true);
  });
});
