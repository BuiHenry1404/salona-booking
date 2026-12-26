import { act, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ChatScreen } from "./ChatScreen";
import type {
  BookingInterrupt,
  ChatMessage,
  Phase,
  ProposalAction,
  ToolStep,
} from "../hooks/useAgentStream";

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

/** Tất cả mock đều là object mutate được — test gán giá trị rồi rerender.
 * Factory chỉ trả closure đọc biến lúc GỌI nên không dính TDZ khi hoisted. */

const stream: {
  messages: ChatMessage[];
  steps: ToolStep[];
  phase: Phase;
  streamingText?: string;
  statusLabel?: string | null;
  connected: boolean;
  offline: boolean;
  failed: boolean;
  interrupt: BookingInterrupt | null;
  interruptStale: boolean;
  send: ReturnType<typeof vi.fn<(text: string) => void>>;
  confirm: ReturnType<typeof vi.fn<(action: ProposalAction, interruptId: string) => void>>;
} = {
  messages: [],
  steps: [],
  phase: "idle",
  streamingText: "",
  statusLabel: null,
  connected: true,
  offline: false,
  failed: false,
  interrupt: null,
  interruptStale: false,
  send: vi.fn<(text: string) => void>(),
  confirm: vi.fn<(action: ProposalAction, interruptId: string) => void>(),
};

const shop = {
  status: {
    is_busy: false,
    busy_until: null,
    minutes_left: null,
  } as { is_busy: boolean; busy_until: string | null; minutes_left: number | null },
  loading: false,
};

const speech = {
  supported: true,
  listening: false,
  start: vi.fn(),
  stop: vi.fn(),
  toggle: vi.fn(),
};

/** Hook mock捕获 callback để test bắn transcript vào — giống thật nhất có thể. */
let speechOnTranscript: ((text: string) => void) | null = null;
let authFullName: string | null = "Cô Lan";

vi.mock("../hooks/useAgentStream", () => ({ useAgentStream: () => stream }));
vi.mock("../hooks/useShopStatus", () => ({ useShopStatus: () => shop }));
vi.mock("../hooks/useSpeechInput", () => ({
  useSpeechInput: (onTranscript: (text: string) => void) => {
    speechOnTranscript = onTranscript;
    return speech;
  },
}));
vi.mock("../auth/AuthContext", () => ({
  useAuth: () => ({ role: "user" as const, fullName: authFullName, logout: vi.fn() }),
}));

function renderChat() {
  return render(
    <MemoryRouter>
      <ChatScreen />
    </MemoryRouter>,
  );
}

beforeEach(() => {
  stream.messages = [];
  stream.steps = [];
  stream.phase = "idle";
  stream.streamingText = "";
  stream.statusLabel = null;
  stream.connected = true;
  stream.offline = false;
  stream.failed = false;
  stream.interrupt = null;
  stream.interruptStale = false;
  stream.send = vi.fn<(text: string) => void>();
  stream.confirm = vi.fn<(action: ProposalAction, interruptId: string) => void>();
  shop.status = { is_busy: false, busy_until: null, minutes_left: null };
  shop.loading = false;
  speech.supported = true;
  speech.listening = false;
  speech.stop = vi.fn();
  speech.toggle = vi.fn();
  speechOnTranscript = null;
  authFullName = "Cô Lan";
  // jsdom không có scrollIntoView — ChatScreen tự gọi trong effect.
  HTMLElement.prototype.scrollIntoView = vi.fn();
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.useRealTimers();
});

describe("ChatScreen", () => {
  it("1. trống tin nhắn: lời chào kèm tên từ AuthContext", () => {
    renderChat();
    expect(screen.getByText(/dạ chào cô lan\./i)).toBeInTheDocument();
    expect(
      screen.getByText(/anh chị muốn đặt lịch giờ nào thì nhắn cho em ạ\./i),
    ).toBeInTheDocument();
  });

  it("2. không có tên: chào chung 'anh chị'", () => {
    authFullName = null;
    renderChat();
    expect(screen.getByText(/dạ chào anh chị\./i)).toBeInTheDocument();
    expect(screen.queryByText(/cô lan/i)).not.toBeInTheDocument();
  });

  it("3. thẻ trạng thái rảnh hiện đúng chữ", () => {
    renderChat();
    expect(screen.getByText(/chủ tiệm đang rảnh/i)).toBeInTheDocument();
  });

  it("4. bận: hiện chữ bận + giờ xong đúng (08:30Z = 3:30 chiều)", () => {
    shop.status = { is_busy: true, busy_until: "2026-08-07T08:30:00Z", minutes_left: 30 };
    renderChat();
    expect(screen.getByText(/chủ tiệm đang bận/i)).toBeInTheDocument();
    expect(screen.getByText("3:30 chiều")).toBeInTheDocument();
  });

  it("5. TUYỆT ĐỐI KHÔNG hiện minutes_left/countdown", () => {
    shop.status = { is_busy: true, busy_until: "2026-08-07T08:30:00Z", minutes_left: 30 };
    renderChat();
    expect(screen.queryByText(/30 phút/)).not.toBeInTheDocument();
    expect(screen.queryByText(/còn .* phút/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/nữa xong/i)).not.toBeInTheDocument();
  });

  it("6. hiện đúng text bubble user và bot", () => {
    stream.messages = [
      { id: "1", role: "user", text: "mai 3h làm tóc được không con" },
      { id: "2", role: "bot", text: "Dạ mai 3 giờ chiều còn trống ạ" },
    ];
    renderChat();
    expect(screen.getByText("mai 3h làm tóc được không con")).toBeInTheDocument();
    expect(screen.getByText("Dạ mai 3 giờ chiều còn trống ạ")).toBeInTheDocument();
  });

  it("8. thinking: role=status, hiện chữ tiếng Việt rõ ràng không dùng 'Con'", () => {
    stream.phase = "thinking";
    renderChat();
    const status = screen.getByRole("status");
    expect(status).toHaveTextContent(/đang đọc tin nhắn…/i);
    expect(status).not.toHaveTextContent(/\bcon\b/i);
    expect(status.querySelector(".sr-only")).toBeNull();
  });

  it("9. tool: label tiếng Việt xuất hiện, tên raw KHÔNG xuất hiện", () => {
    stream.steps = [
      { name: "find_free_slots", label: "Đang xem lịch trống…", done: false, ok: true },
    ];
    renderChat();
    expect(screen.getByText("Đang xem lịch trống…")).toBeInTheDocument();
    expect(screen.queryByText(/find_free_slots/)).not.toBeInTheDocument();
  });

  it("10. tool đã xong vẫn còn trên màn hình", () => {
    stream.steps = [
      { name: "find_free_slots", label: "Đã xem lịch trống", done: true, ok: true },
    ];
    renderChat();
    expect(screen.getByText("Đã xem lịch trống")).toBeInTheDocument();
  });

  it("11. offline: dòng 'Mất mạng, đang thử lại…', messages cũ còn nguyên", () => {
    stream.messages = [{ id: "1", role: "bot", text: "Dạ mai 3 giờ" }];
    stream.offline = true;
    renderChat();
    expect(screen.getByText(/mất mạng, đang thử lại/i)).toBeInTheDocument();
    expect(screen.getByText("Dạ mai 3 giờ")).toBeInTheDocument();
  });

  it("12. câu chưa gửi được: 'Đang gửi lại…'", () => {
    stream.messages = [{ id: "1", role: "user", text: "hủy giùm cô lịch mai", pending: true }];
    renderChat();
    expect(screen.getByText("hủy giùm cô lịch mai")).toBeInTheDocument();
    expect(screen.getByText(/đang gửi lại/i)).toBeInTheDocument();
  });

  it("13. AI lỗi: link gọi thẳng cho tiệm với đúng số", () => {
    vi.stubEnv("VITE_SHOP_PHONE", "0287654321");
    stream.failed = true;
    renderChat();
    const call = screen.getByRole("link", { name: /gọi cho tiệm/i });
    expect(call).toHaveAttribute("href", "tel:0287654321");
  });

  it("14. lượt bình thường: KHÔNG có nút gọi", () => {
    vi.stubEnv("VITE_SHOP_PHONE", "0287654321");
    renderChat();
    expect(screen.queryByRole("link", { name: /gọi cho tiệm/i })).not.toBeInTheDocument();
  });

  it("15. lỗi mà không có số điện thoại: không render link chết", () => {
    vi.stubEnv("VITE_SHOP_PHONE", "");
    stream.failed = true;
    renderChat();
    expect(screen.queryByRole("link", { name: /gọi cho tiệm/i })).not.toBeInTheDocument();
  });

  it("16. KHÔNG có nút dừng AI", () => {
    stream.phase = "tool";
    renderChat();
    expect(screen.queryByRole("button", { name: /dừng/i })).not.toBeInTheDocument();
  });

  it("17. ô nhập rỗng: nút Gửi bị vô hiệu hóa", () => {
    renderChat();
    expect(screen.getByRole("button", { name: "Gửi" })).toBeDisabled();
  });

  it("18. submit form: send nhận text đã trim, ô nhập sạch", async () => {
    renderChat();
    const user = userEvent.setup();
    const box = screen.getByLabelText(/nhắn cho tiệm/i);
    await user.type(box, "  mai 3 giờ  ");
    await user.click(screen.getByRole("button", { name: "Gửi" }));

    expect(stream.send).toHaveBeenCalledWith("mai 3 giờ");
    expect(stream.send).toHaveBeenCalledTimes(1);
    expect(box).toHaveValue("");
  });

  it("19. offline vẫn submit được — UI không chặn, hook tự xếp hàng đợi", async () => {
    stream.offline = true;
    renderChat();
    const user = userEvent.setup();
    await user.type(screen.getByLabelText(/nhắn cho tiệm/i), "hủy giùm cô lịch mai");
    await user.click(screen.getByRole("button", { name: "Gửi" }));
    expect(stream.send).toHaveBeenCalledWith("hủy giùm cô lịch mai");
  });

  it("20. Enter: gửi luôn", async () => {
    renderChat();
    const user = userEvent.setup();
    await user.type(screen.getByLabelText(/nhắn cho tiệm/i), "mai 3 giờ{Enter}");
    expect(stream.send).toHaveBeenCalledWith("mai 3 giờ");
  });

  it("21. Shift+Enter: xuống dòng, KHÔNG gửi", async () => {
    renderChat();
    const user = userEvent.setup();
    const box = screen.getByLabelText(/nhắn cho tiệm/i);
    await user.type(box, "dòng một{Shift>}{Enter}{/Shift}dòng hai");
    expect(stream.send).not.toHaveBeenCalled();
    expect(box).toHaveValue("dòng một\ndòng hai");
  });

  it("22. IME composing + Enter: KHÔNG gửi", async () => {
    renderChat();
    const user = userEvent.setup();
    const box = screen.getByLabelText(/nhắn cho tiệm/i);
    await user.type(box, "đang gõ tiếng việt");
    fireEvent.keyDown(box, { key: "Enter", isComposing: true });
    expect(stream.send).not.toHaveBeenCalled();
    expect(box).toHaveValue("đang gõ tiếng việt");
  });

  it("23. trình duyệt không có mic: KHÔNG render nút mic", () => {
    speech.supported = false;
    renderChat();
    expect(
      screen.queryByRole("button", { name: /nói thay vì gõ|dừng nói/i }),
    ).not.toBeInTheDocument();
  });

  it("24. có mic, đang idle: aria-label 'Nói thay vì gõ'", () => {
    renderChat();
    expect(screen.getByRole("button", { name: "Nói thay vì gõ" })).toBeInTheDocument();
  });

  it("25. đang nghe: aria-label đổi thành 'Dừng nói'", () => {
    speech.listening = true;
    renderChat();
    expect(screen.getByRole("button", { name: "Dừng nói" })).toBeInTheDocument();
  });

  it("26. bấm mic: gọi toggle, KHÔNG submit send", async () => {
    renderChat();
    const user = userEvent.setup();
    await user.type(screen.getByLabelText(/nhắn cho tiệm/i), "chưa gửi đâu");
    await user.click(screen.getByRole("button", { name: "Nói thay vì gõ" }));
    expect(speech.toggle).toHaveBeenCalledTimes(1);
    expect(stream.send).not.toHaveBeenCalled();
  });

  it("27. transcript khi draft rỗng: thành chính nó, không dư khoảng trắng", () => {
    renderChat();
    act(() => speechOnTranscript?.("làm tóc"));
    expect(screen.getByLabelText(/nhắn cho tiệm/i)).toHaveValue("làm tóc");
  });

  it("28. transcript append vào draft đang có, nối bằng MỘT khoảng trắng", async () => {
    renderChat();
    const user = userEvent.setup();
    await user.type(screen.getByLabelText(/nhắn cho tiệm/i), "mai 3 giờ");
    act(() => speechOnTranscript?.("làm tóc"));
    expect(screen.getByLabelText(/nhắn cho tiệm/i)).toHaveValue("mai 3 giờ làm tóc");
  });

  it("29. auto-scroll: mount + mỗi lần messages/steps/phase đổi", () => {
    const view = renderChat();
    const scrollIntoView = HTMLElement.prototype.scrollIntoView as ReturnType<typeof vi.fn>;
    expect(scrollIntoView).toHaveBeenCalledTimes(1); // mount

    stream.messages = [{ id: "1", role: "user", text: "chào" }];
    view.rerender(
      <MemoryRouter>
        <ChatScreen />
      </MemoryRouter>,
    );
    expect(scrollIntoView).toHaveBeenCalledTimes(2);

    stream.phase = "thinking";
    view.rerender(
      <MemoryRouter>
        <ChatScreen />
      </MemoryRouter>,
    );
    expect(scrollIntoView).toHaveBeenCalledTimes(3);
  });

  it("30. BottomNav: có Nhắn tin và Lịch của tôi trỏ đúng chỗ", () => {
    renderChat();
    expect(screen.getByRole("link", { name: /nhắn tin/i })).toHaveAttribute("href", "/");
    expect(screen.getByRole("link", { name: /lịch của tôi/i })).toHaveAttribute(
      "href",
      "/lich-cua-toi",
    );
  });

  it("32. append transcript: draft dư whitespace đuôi + transcript thừa khoảng trắng → nối đúng MỘT khoảng trắng", async () => {
    renderChat();
    fireEvent.change(screen.getByLabelText(/nhắn cho tiệm/i), {
      target: { value: "mai 3 giờ " },
    });
    act(() => speechOnTranscript?.(" làm tóc "));
    expect(screen.getByLabelText(/nhắn cho tiệm/i)).toHaveValue("mai 3 giờ làm tóc");
  });

  it("33. append transcript: draft chỉ toàn whitespace → transcript là nội dung duy nhất", () => {
    renderChat();
    fireEvent.change(screen.getByLabelText(/nhắn cho tiệm/i), {
      target: { value: "   " },
    });
    act(() => speechOnTranscript?.("làm tóc"));
    expect(screen.getByLabelText(/nhắn cho tiệm/i)).toHaveValue("làm tóc");
  });

  it("34. append transcript: newline ở GIỮA draft không bị phá", () => {
    renderChat();
    fireEvent.change(screen.getByLabelText(/nhắn cho tiệm/i), {
      target: { value: "dòng một\ndòng hai" },
    });
    act(() => speechOnTranscript?.("nữa nè"));
    expect(screen.getByLabelText(/nhắn cho tiệm/i)).toHaveValue("dòng một\ndòng hai nữa nè");
  });

  it("35. có đường vào lịch sử: link 'Xem các cuộc trò chuyện trước' trỏ /lich-su", () => {
    renderChat();
    const link = screen.getByRole("link", { name: /xem các cuộc trò chuyện trước/i });
    expect(link).toHaveAttribute("href", "/lich-su");
  });

  it("shows the current card while idle", () => {
    stream.interrupt = booking;
    renderChat();
    const card = screen.getByRole("group", { name: "Xác nhận đề xuất" });
    expect(card).toHaveTextContent("Đặt lịch 3 giờ chiều mai");
    expect(screen.getByRole("button", { name: "Chọn giờ khác" })).toBeEnabled();
  });

  it("removes the action card when a complete clears the interrupt", () => {
    stream.interrupt = booking;
    const view = renderChat();
    expect(screen.getByRole("button", { name: "Đồng ý" })).toBeInTheDocument();

    stream.interrupt = null;
    view.rerender(<MemoryRouter><ChatScreen /></MemoryRouter>);

    expect(screen.queryByRole("group", { name: "Xác nhận đề xuất" })).not.toBeInTheDocument();
  });

  it.each(["thinking", "tool"] as const)(
    "keeps the current card visible and disabled during %s without a network warning",
    (phase) => {
      stream.interrupt = booking;
      stream.phase = phase;
      renderChat();
      expect(screen.getByText("Đặt lịch 3 giờ chiều mai")).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Đồng ý" })).toBeDisabled();
      expect(screen.getByRole("button", { name: "Chọn giờ khác" })).toBeDisabled();
      expect(screen.getByRole("button", { name: "Không đặt" })).toBeDisabled();
      expect(screen.queryByText(/mất mạng/i)).not.toBeInTheDocument();
    },
  );

  it("keeps a stale card disabled until the next complete", () => {
    stream.interrupt = booking;
    stream.interruptStale = true;
    renderChat();
    expect(screen.getByRole("button", { name: "Đồng ý" })).toBeDisabled();
    expect(screen.queryByText(/mất mạng/i)).not.toBeInTheDocument();
  });

  it("confirms the selected action against the shown interrupt", async () => {
    stream.interrupt = booking;
    renderChat();
    await userEvent.setup().click(screen.getByRole("button", { name: "Chọn giờ khác" }));
    expect(stream.confirm).toHaveBeenCalledWith("change_time", "I1");
  });

  it("disables actions as soon as the proposal expires", () => {
    const start = Date.now();
    vi.useFakeTimers({ now: start });
    stream.interrupt = {
      ...booking,
      value: { ...booking.value, expires_at: new Date(start + 5000).toISOString() },
    };
    renderChat();
    expect(screen.getByRole("button", { name: "Đồng ý" })).toBeEnabled();

    act(() => vi.advanceTimersByTime(5000));

    expect(screen.getByRole("button", { name: "Đồng ý" })).toBeDisabled();
    expect(screen.getByText(/đề xuất đã hết hạn/i)).toBeInTheDocument();
  });

  it("disables actions offline even while no turn is pending", () => {
    stream.interrupt = booking;
    stream.offline = true;
    stream.connected = false;
    renderChat();
    expect(screen.getByRole("button", { name: "Đồng ý" })).toBeDisabled();
    expect(screen.getByText(/chờ chút rồi bấm lại/i)).toBeInTheDocument();
  });

  it("locks textarea, mic, and send buttons while a pending card is unexpired, unlocks on stale or expiry", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-04T09:00:00+07:00"));
    stream.interrupt = {
      ...booking,
      value: { ...booking.value, expires_at: "2026-12-04T09:00:05+07:00" },
    };
    const view = renderChat();
    const input = screen.getByRole("textbox") as HTMLTextAreaElement;
    const micBtn = screen.getByRole("button", { name: "Nói thay vì gõ" }) as HTMLButtonElement;
    const sendBtn = screen.getByRole("button", { name: "Gửi" }) as HTMLButtonElement;

    act(() => speechOnTranscript?.("đổi giờ"));
    expect(input).toHaveValue("đổi giờ");
    expect(input.disabled).toBe(true);
    expect(micBtn.disabled).toBe(true);
    expect(sendBtn.disabled).toBe(true);
    expect(screen.getByText(/bấm một nút trên thẻ/i)).toBeInTheDocument();

    fireEvent.keyDown(input, { key: "Enter" });
    fireEvent.submit(input.closest("form")!);
    expect(stream.send).not.toHaveBeenCalled();

    act(() => {
      vi.advanceTimersByTime(6000);
    });
    expect(input.disabled).toBe(false);
    expect(micBtn.disabled).toBe(false);
    expect(sendBtn.disabled).toBe(false);
    expect(screen.queryByText(/bấm một nút trên thẻ/i)).not.toBeInTheDocument();

    vi.setSystemTime(new Date("2026-12-04T09:00:00+07:00"));
    stream.interrupt = {
      ...booking,
      value: { ...booking.value, expires_at: "2026-12-04T09:00:10+07:00" },
    };
    stream.interruptStale = true;
    view.rerender(<MemoryRouter><ChatScreen /></MemoryRouter>);
    expect(input.disabled).toBe(false);
    expect(micBtn.disabled).toBe(false);
    expect(sendBtn.disabled).toBe(false);
    expect(screen.queryByText(/bấm một nút trên thẻ/i)).not.toBeInTheDocument();
    vi.useRealTimers();
  });

  it("stops active speech capture when composer becomes locked", () => {
    speech.listening = true;
    stream.interrupt = booking;
    renderChat();
    expect(speech.stop).toHaveBeenCalledTimes(1);
  });

  it("renders visible Vietnamese statusLabel without forbidden 'Con' during thinking and post-tool status", () => {
    stream.phase = "thinking";
    stream.statusLabel = "Đang đọc tin nhắn…";
    const view = renderChat();

    const thinking = document.querySelector(".thinking");
    expect(thinking).toHaveAttribute("role", "status");
    expect(screen.getByText("Đang đọc tin nhắn…")).toBeVisible();
    expect(screen.getByText("Đang đọc tin nhắn…")).not.toHaveClass("sr-only");
    expect(thinking?.querySelector(".thinking__dots")).toHaveAttribute("aria-hidden", "true");
    expect(thinking?.querySelectorAll(".thinking__dots .dot")).toHaveLength(3);
    expect(document.body).not.toHaveTextContent(/\bcon đang đọc/i);

    stream.phase = "tool";
    stream.steps = [{ name: "find_free_slots", label: "Đang xem lịch trống…", done: true, ok: true }];
    stream.statusLabel = "Đang đối chiếu dữ liệu…";
    stream.interrupt = booking;
    view.rerender(<MemoryRouter><ChatScreen /></MemoryRouter>);

    const toolEl = screen.getByText("Đang xem lịch trống…");
    const statusEl = screen.getByText("Đang đối chiếu dữ liệu…");
    const confirmEl = screen.getByRole("group", { name: "Xác nhận đề xuất" });
    expect(statusEl).toBeVisible();
    expect(toolEl.compareDocumentPosition(statusEl) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(statusEl.compareDocumentPosition(confirmEl) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    stream.statusLabel = null;
    view.rerender(<MemoryRouter><ChatScreen /></MemoryRouter>);
    expect(document.querySelector(".thinking")).toBeNull();
  });

  it("renders live streaming MessageBubble when phase='streaming' and streamingText is non-empty, disabling ConfirmButtons", () => {
    stream.interrupt = booking;
    stream.phase = "streaming";
    stream.streamingText = "Dạ mai 3 giờ";
    stream.steps = [{ name: "find_free_slots", label: "Đang xem lịch trống…", done: true, ok: true }];
    const view = renderChat();

    const streamingBubble = screen.getByText("Dạ mai 3 giờ");
    expect(streamingBubble).toHaveClass("bubble--bot");
    expect(streamingBubble.querySelector(".bubble__caret")).not.toBeNull();
    expect(document.querySelector(".thinking")).toBeNull();

    const toolEl = screen.getByText("Đang xem lịch trống…");
    const confirmEl = screen.getByRole("group", { name: "Xác nhận đề xuất" });
    expect(toolEl.compareDocumentPosition(streamingBubble) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(streamingBubble.compareDocumentPosition(confirmEl) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    expect(screen.getByRole("button", { name: "Đồng ý" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Chọn giờ khác" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Không đặt" })).toBeDisabled();

    stream.streamingText = "";
    view.rerender(<MemoryRouter><ChatScreen /></MemoryRouter>);
    expect(document.querySelector(".bubble--bot")).toBeNull();
  });

  it("passes animateReveal to committed MessageBubble and tolerates partial mock omitting streamingText", () => {
    vi.useFakeTimers();
    const fullText = "Dạ em đã đặt xong lịch rồi ạ.";
    stream.messages = [{ id: "m1", role: "bot", text: fullText, animateReveal: true }];
    stream.phase = "streaming";
    stream.streamingText = undefined;
    renderChat();

    const bubbles = document.querySelectorAll(".bubble--bot");
    expect(bubbles).toHaveLength(1);
    expect(bubbles[0].textContent).not.toBe(fullText);
    expect(bubbles[0].textContent!.length).toBeGreaterThan(0);

    act(() => {
      vi.advanceTimersByTime(600);
    });
    expect(bubbles[0].textContent).toBe(fullText);
  });

  it("skips forced auto-scroll when user scrolled more than 120px up from bottom", () => {
    const view = renderChat();
    const scrollIntoView = HTMLElement.prototype.scrollIntoView as ReturnType<typeof vi.fn>;
    scrollIntoView.mockClear();

    const logEl = document.querySelector("main.chat__log") as HTMLElement;
    let scrollTopValue = 200;
    Object.defineProperty(logEl, "scrollHeight", { value: 1000, configurable: true });
    Object.defineProperty(logEl, "clientHeight", { value: 500, configurable: true });
    Object.defineProperty(logEl, "scrollTop", {
      get: () => scrollTopValue,
      configurable: true,
    });

    stream.phase = "streaming";
    stream.streamingText = "Dạ";
    view.rerender(<MemoryRouter><ChatScreen /></MemoryRouter>);
    expect(scrollIntoView).not.toHaveBeenCalled();

    scrollTopValue = 400; // 100px from bottom (<= 120px)
    stream.streamingText = "Dạ chào";
    view.rerender(<MemoryRouter><ChatScreen /></MemoryRouter>);
    expect(scrollIntoView).toHaveBeenCalledWith({ behavior: "auto" });

    scrollIntoView.mockClear();
    stream.phase = "idle";
    stream.streamingText = "";
    stream.messages = [{ id: "m1", role: "bot", text: "Dạ chào anh chị" }];
    view.rerender(<MemoryRouter><ChatScreen /></MemoryRouter>);
    expect(scrollIntoView).toHaveBeenCalledWith({ behavior: "smooth" });

    // Also verify document.documentElement fallback when <main> is not scrollable
    Object.defineProperty(logEl, "scrollHeight", { value: 0, configurable: true });
    Object.defineProperty(logEl, "clientHeight", { value: 0, configurable: true });
    const docEl = document.documentElement;
    const origScrollHeight = Object.getOwnPropertyDescriptor(docEl, "scrollHeight");
    const origClientHeight = Object.getOwnPropertyDescriptor(docEl, "clientHeight");
    const origScrollTop = Object.getOwnPropertyDescriptor(docEl, "scrollTop");
    try {
      Object.defineProperty(docEl, "scrollHeight", { value: 1000, configurable: true });
      Object.defineProperty(docEl, "clientHeight", { value: 500, configurable: true });
      Object.defineProperty(docEl, "scrollTop", { value: 100, configurable: true });
      scrollIntoView.mockClear();
      stream.messages = [...stream.messages, { id: "m2", role: "user", text: "tiếp" }];
      view.rerender(<MemoryRouter><ChatScreen /></MemoryRouter>);
      expect(scrollIntoView).not.toHaveBeenCalled();
    } finally {
      for (const [prop, desc] of [
        ["scrollHeight", origScrollHeight],
        ["clientHeight", origClientHeight],
        ["scrollTop", origScrollTop],
      ] as const) {
        if (desc) Object.defineProperty(docEl, prop, desc);
        else delete (docEl as unknown as Record<string, unknown>)[prop];
      }
    }
  });

  it("scrolls into view when user is at bottom and ConfirmButtons or message grows scrollHeight by > 120px", () => {
    const view = renderChat();
    const scrollIntoView = HTMLElement.prototype.scrollIntoView as ReturnType<typeof vi.fn>;

    const logEl = document.querySelector("main.chat__log") as HTMLElement;
    let scrollHeightValue = 1000;
    Object.defineProperty(logEl, "scrollHeight", {
      get: () => scrollHeightValue,
      configurable: true,
    });
    Object.defineProperty(logEl, "clientHeight", { value: 500, configurable: true });
    Object.defineProperty(logEl, "scrollTop", { value: 500, configurable: true });

    // Establish initial baseline height (1000) while user is at the bottom (scrollTop=500).
    stream.messages = [{ id: "m0", role: "user", text: "đặt lịch mai 3h" }];
    view.rerender(<MemoryRouter><ChatScreen /></MemoryRouter>);
    scrollIntoView.mockClear();

    // ConfirmButtons mounts via open_thread / complete, growing scrollHeight by 350px (> 120px)
    // before useEffect measures it.
    scrollHeightValue = 1350;
    stream.interrupt = booking;
    view.rerender(<MemoryRouter><ChatScreen /></MemoryRouter>);
    expect(scrollIntoView).toHaveBeenCalledWith({ behavior: "smooth" });
  });

  it("skips auto-scroll when user scrolled up before a > 120px message grows scrollHeight", () => {
    const view = renderChat();
    const scrollIntoView = HTMLElement.prototype.scrollIntoView as ReturnType<typeof vi.fn>;

    const logEl = document.querySelector("main.chat__log") as HTMLElement;
    let scrollHeightValue = 1000;
    let scrollTopValue = 500;
    Object.defineProperty(logEl, "scrollHeight", {
      get: () => scrollHeightValue,
      configurable: true,
    });
    Object.defineProperty(logEl, "clientHeight", { value: 500, configurable: true });
    Object.defineProperty(logEl, "scrollTop", {
      get: () => scrollTopValue,
      configurable: true,
    });

    // Establish baseline height=1000 at bottom.
    stream.messages = [{ id: "m0", role: "user", text: "đặt lịch mai 3h" }];
    view.rerender(<MemoryRouter><ChatScreen /></MemoryRouter>);
    scrollIntoView.mockClear();

    // User manually scrolls up to scrollTop=200 (300px from bottom), then a multi-line reply grows scrollHeight to 1350.
    scrollTopValue = 200;
    scrollHeightValue = 1350;
    stream.messages = [
      ...stream.messages,
      { id: "m1", role: "bot", text: "Dạ em đã kiểm tra lịch trống.\nCô muốn giữ khung giờ nào ạ?" },
    ];
    view.rerender(<MemoryRouter><ChatScreen /></MemoryRouter>);
    expect(scrollIntoView).not.toHaveBeenCalled();
  });
});
