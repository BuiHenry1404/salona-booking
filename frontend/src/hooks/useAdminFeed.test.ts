import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { todayInVn, useAdminFeed } from "./useAdminFeed";

/** Test implementation THẬT của useAdminFeed — chỉ mock ranh giới: socket
 * (lib/socket), auth (AuthContext) và fetch toàn cục. Pattern theo
 * useShopStatus.test.ts. */

/** Socket giả theo semantics socket.io-client: off(event, handler) chỉ gỡ
 * đúng handler đó; offs ghi lại mọi lượt off để assert cleanup. */
class FakeSocket {
  connected = false;
  handlers = new Map<string, Set<(data?: unknown) => void>>();
  offs: Array<{ event: string; handler?: (data?: unknown) => void }> = [];

  on(event: string, handler: (data?: unknown) => void) {
    const set = this.handlers.get(event) ?? new Set();
    set.add(handler);
    this.handlers.set(event, set);
  }

  off(event: string, handler?: (data?: unknown) => void) {
    this.offs.push({ event, handler });
    if (!handler) {
      this.handlers.delete(event);
      return;
    }
    this.handlers.get(event)?.delete(handler);
  }

  fire(event: string, data?: unknown) {
    for (const h of this.handlers.get(event) ?? []) h(data);
  }
}

let socket: FakeSocket;
let released = 0;
let token = "tok";

vi.mock("../lib/socket", () => ({
  acquireSocket: () => socket,
  releaseSocket: () => {
    released += 1;
  },
}));

vi.mock("../auth/AuthContext", () => ({ useAuth: () => ({ token }) }));

/** Lịch hẹn mẫu — đúng payload 5 field của appointment_created. start_at phải
 * rơi vào NGÀY HÔM NAY theo giờ VN (day mặc định của hook là hôm nay thật,
 * chạy vào ngày nào test cũng phải xanh). */
const APPT_A1 = {
  id: "a1",
  start_at: `${todayInVn()}T08:00:00Z`, // 8:00Z = 15:00 VN, cùng ngày
  user_name: "Cô Lan",
  phone: "0912345678",
  note: "làm tóc",
};

/** Ngày chắc chắn KHÁC hôm nay VN (30 ngày sau) cho test bỏ-sai-ngày. */
function wrongDay(): string {
  return new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Ho_Chi_Minh" }).format(
    new Date(Date.now() + 30 * 86_400_000),
  );
}

function respond(body: unknown) {
  return { ok: true, status: 200, json: async () => body };
}

/** GET /api/v1/appointments/day/{day} trả bare array; các lượt sau fallback []. */
function mockFetch(...bodies: unknown[]) {
  const fn = vi.fn();
  for (const body of bodies) fn.mockResolvedValueOnce(respond(body));
  fn.mockResolvedValue(respond([]));
  vi.stubGlobal("fetch", fn);
  return fn;
}

/** Xả hết microtask đang treo (chuỗi promise của api.get) trong act. */
async function flush() {
  await act(async () => {});
}

beforeEach(() => {
  socket = new FakeSocket();
  released = 0;
  token = "tok";
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("useAdminFeed", () => {
  it("1. mount: GET /api/v1/appointments/day/{day} với day YYYY-MM-DD hôm nay VN", async () => {
    const fn = mockFetch([APPT_A1]);
    const { result } = renderHook(() => useAdminFeed());

    await flush();

    const url = String(fn.mock.calls[0]?.[0]);
    const day = url.replace(/^.*\/day\//, "");
    expect(url).toContain("/api/v1/appointments/day/");
    expect(day).toMatch(/^\d{4}-\d{2}-\d{2}$/);
    expect(day).toBe(todayInVn());
    expect(result.current.appointments).toEqual([APPT_A1]);
    expect(result.current.error).toBeNull();
  });

  it("2. todayInVn: 2026-08-20T17:30:00Z (0:30 hôm sau ở VN) → 2026-08-21", () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.setSystemTime(new Date("2026-08-20T17:30:00Z"));

    expect(todayInVn()).toBe("2026-08-21");
  });
});

describe("useAdminFeed — realtime", () => {
  /** Mount với initial GET đã xong, trả tiện thể đối số day mặc định. */
  async function mountFeed(initial: unknown[] = []) {
    mockFetch(initial);
    const view = renderHook(() => useAdminFeed());
    await flush();
    return view;
  }

  it("3. appointment_created ĐÚNG ngày VN: thêm vào appointments", async () => {
    const { result } = await mountFeed();

    act(() => socket.fire("appointment_created", APPT_A1));

    expect(result.current.appointments.map((a) => a.id)).toEqual(["a1"]);
  });

  it("4. appointment_created SAI ngày VN: bỏ qua, không thêm", async () => {
    const { result } = await mountFeed();

    act(() =>
      socket.fire("appointment_created", {
        ...APPT_A1,
        id: "a2",
        start_at: `${wrongDay()}T08:00:00Z`, // ngày khác ngày đang xem
      }),
    );

    expect(result.current.appointments).toEqual([]);
  });

  it("5. duplicate id: initial có a1, created lại a1 → vẫn chỉ 1 item", async () => {
    const { result } = await mountFeed([APPT_A1]);

    act(() => socket.fire("appointment_created", APPT_A1));

    expect(result.current.appointments.filter((a) => a.id === "a1")).toHaveLength(1);
  });

  it("6. created hợp lệ: id được đánh dấu vào newIds", async () => {
    const { result } = await mountFeed();

    act(() => socket.fire("appointment_created", APPT_A1));

    expect(result.current.newIds.has("a1")).toBe(true);
  });

  it("7. appointment_cancelled: bỏ khỏi appointments VÀ newIds", async () => {
    const { result } = await mountFeed();

    act(() => socket.fire("appointment_created", APPT_A1));
    expect(result.current.newIds.has("a1")).toBe(true);

    act(() => socket.fire("appointment_cancelled", { id: "a1", start_at: APPT_A1.start_at }));

    expect(result.current.appointments.map((a) => a.id)).not.toContain("a1");
    expect(result.current.newIds.has("a1")).toBe(false);
  });

  it("8. cleanup: off ĐÚNG 2 handler đã on + releaseSocket đúng 1 lần", async () => {
    const view = await mountFeed();

    // Chụp lại handler đã đăng ký TRƯỚC khi unmount (off sẽ gỡ nó khỏi map).
    const createdHandlers = [...(socket.handlers.get("appointment_created") ?? [])];
    const cancelledHandlers = [...(socket.handlers.get("appointment_cancelled") ?? [])];
    expect(createdHandlers).toHaveLength(1);
    expect(cancelledHandlers).toHaveLength(1);

    view.unmount();

    // Mỗi event: đúng MỘT lượt off, và handler truyền vào CHÍNH LÀ handler
    // đã on — không phải wildcard off(event) sẽ gỡ cả listener của hook khác.
    expect(socket.offs).toContainEqual({
      event: "appointment_created",
      handler: createdHandlers[0],
    });
    expect(socket.offs).toContainEqual({
      event: "appointment_cancelled",
      handler: cancelledHandlers[0],
    });
    expect(socket.offs.filter((o) => o.handler === undefined)).toHaveLength(0);
    // Handler thật sự bị gỡ — fire sau unmount không còn tác dụng.
    expect(socket.handlers.get("appointment_created")?.size ?? 0).toBe(0);
    expect(socket.handlers.get("appointment_cancelled")?.size ?? 0).toBe(0);
    expect(released).toBe(1);
  });
});

describe("useAdminFeed — lỗi", () => {
  it("9. GET lỗi: error là câu thân thiện, không raw lỗi kỹ thuật, appointments []", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));

    const { result } = renderHook(() => useAdminFeed());
    await flush();

    expect(result.current.error).toBeTruthy();
    expect(result.current.error).not.toMatch(/TypeError|Failed to fetch|internal error/i);
    expect(result.current.appointments).toEqual([]);
  });
});

describe("useAdminFeed — nối lại socket", () => {
  /** Socket nối (lại) xong: connected bật trước rồi mới phát "connect". */
  function connect() {
    socket.connected = true;
    act(() => socket.fire("connect"));
  }

  function disconnect() {
    socket.connected = false;
    act(() => socket.fire("disconnect", "io server disconnect"));
  }

  it("10. connect đầu tiên quanh lúc mount: không nạp lần hai", async () => {
    const fn = mockFetch([APPT_A1]);
    renderHook(() => useAdminFeed());

    connect();
    await flush();

    expect(fn).toHaveBeenCalledTimes(1);
  });

  it("11. nối lại: nạp đúng một lần, lịch bị lỡ hiện ra, lịch đã hủy biến mất", async () => {
    const missed = { ...APPT_A1, id: "a2" };
    const fn = mockFetch([APPT_A1], [missed]);
    const { result } = renderHook(() => useAdminFeed());
    connect();
    await flush();
    expect(result.current.appointments).toEqual([APPT_A1]);

    disconnect();
    connect();
    await flush();

    expect(fn).toHaveBeenCalledTimes(2);
    expect(result.current.appointments).toEqual([missed]);
  });

  it("12. mount khi socket dùng chung đã nối sẵn: connect kế tiếp là nối lại", async () => {
    socket.connected = true;
    const fn = mockFetch([], [APPT_A1]);
    const { result } = renderHook(() => useAdminFeed());
    await flush();
    expect(fn).toHaveBeenCalledTimes(1);

    disconnect();
    connect();
    await flush();

    expect(fn).toHaveBeenCalledTimes(2);
    expect(result.current.appointments).toEqual([APPT_A1]);
  });

  it("13. đổi ngày rồi nối lại: nạp ngày ĐANG xem, không phải ngày cũ", async () => {
    socket.connected = true;
    const fn = mockFetch();
    const { rerender } = renderHook(({ day }) => useAdminFeed(day), {
      initialProps: { day: todayInVn() },
    });
    await flush();
    const nextDay = wrongDay();
    rerender({ day: nextDay });
    await flush();
    expect(fn).toHaveBeenCalledTimes(2);

    disconnect();
    connect();
    await flush();

    expect(fn).toHaveBeenCalledTimes(3);
    expect(String(fn.mock.calls[2]?.[0])).toContain(`/appointments/day/${nextDay}`);
  });

  it("14. nối lại bằng token mới (socket bị thay): vẫn nạp lại đúng một lần", async () => {
    const fn = mockFetch([], [APPT_A1]);
    const { result, rerender } = renderHook(() => useAdminFeed());
    connect();
    await flush();
    disconnect();

    // Hết hạn token: refresh đổi token → effect chạy lại, consumer cuối trả
    // socket cũ nên acquireSocket() dựng socket MỚI, chưa từng "connect".
    socket = new FakeSocket();
    token = "tok-moi";
    rerender();
    await flush();
    expect(fn).toHaveBeenCalledTimes(1);

    connect();
    await flush();

    expect(fn).toHaveBeenCalledTimes(2);
    expect(result.current.appointments).toEqual([APPT_A1]);
  });

  it("15. unmount: gỡ đúng handler connect của mình, connect sau đó không nạp", async () => {
    const other = vi.fn();
    socket.on("connect", other);
    const fn = mockFetch();
    const view = renderHook(() => useAdminFeed());
    connect();
    await flush();
    const own = [...(socket.handlers.get("connect") ?? [])].filter((h) => h !== other);
    expect(own).toHaveLength(1);

    view.unmount();

    expect(socket.offs.filter((o) => o.event === "connect")).toEqual([
      { event: "connect", handler: own[0] },
    ]);
    expect([...(socket.handlers.get("connect") ?? [])]).toEqual([other]);
    connect();
    await flush();
    expect(fn).toHaveBeenCalledTimes(1);
  });
});

describe("useAdminFeed — sự kiện chen giữa lượt nạp", () => {
  /** fetch treo: test tự quyết lượt nào trả lời, lúc nào, bằng gì. */
  function deferredFetch() {
    const calls: Array<{ url: string; answer: (body: unknown) => Promise<void> }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(
        (url: string) =>
          new Promise((resolve) => {
            calls.push({
              url,
              answer: async (body) => {
                await act(async () => resolve(respond(body)));
              },
            });
          }),
      ),
    );
    return calls;
  }

  it("16. lịch mới tới giữa lượt nạp: nạp lại, không bị phản hồi cũ xóa mất", async () => {
    const calls = deferredFetch();
    const { result } = renderHook(() => useAdminFeed());

    act(() => socket.fire("appointment_created", APPT_A1));
    await calls[0].answer([]); // ảnh chụp trước khi có a1

    expect(result.current.appointments).toEqual([APPT_A1]);
    expect(calls).toHaveLength(2);

    await calls[1].answer([APPT_A1]);
    expect(result.current.appointments).toEqual([APPT_A1]);
    expect(calls).toHaveLength(2);
  });

  it("17. lịch bị hủy giữa lượt nạp: không bị phản hồi cũ dựng lại", async () => {
    const calls = deferredFetch();
    const { result } = renderHook(() => useAdminFeed());

    act(() => socket.fire("appointment_cancelled", { id: "a1", start_at: APPT_A1.start_at }));
    await calls[0].answer([APPT_A1]); // ảnh chụp trước khi hủy

    expect(result.current.appointments).toEqual([]);
    expect(calls).toHaveLength(2);

    await calls[1].answer([]);
    expect(result.current.appointments).toEqual([]);
    expect(calls).toHaveLength(2);
  });

  it("18. phản hồi của ngày cũ tới sau cùng: không đè lên ngày đang xem", async () => {
    const calls = deferredFetch();
    const nextDay = wrongDay();
    const next = { ...APPT_A1, id: "b1", start_at: `${nextDay}T08:00:00Z` };
    const { result, rerender } = renderHook(({ day }) => useAdminFeed(day), {
      initialProps: { day: todayInVn() },
    });
    rerender({ day: nextDay });
    expect(calls).toHaveLength(2);

    await calls[1].answer([next]);
    await calls[0].answer([APPT_A1]);

    expect(result.current.appointments).toEqual([next]);
    expect(calls).toHaveLength(2);
  });

  it("19. ngày cũ LỖI sau cùng: không hiện lỗi lên ngày đang xem", async () => {
    let failOld: (err: Error) => void = () => {};
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockReturnValueOnce(new Promise((_, reject) => (failOld = reject)))
        .mockResolvedValue(respond([])),
    );
    const { result, rerender } = renderHook(({ day }) => useAdminFeed(day), {
      initialProps: { day: todayInVn() },
    });
    rerender({ day: wrongDay() });
    await flush();

    await act(async () => failOld(new TypeError("Failed to fetch")));

    expect(result.current.error).toBeNull();
  });
});

describe("useAdminFeed — lần connect đầu tiên phải nạp bù", () => {
  it("20. nạp lúc mount lỗi: connect đầu tiên nạp một lần và xóa lỗi", async () => {
    const fn = vi
      .fn()
      .mockRejectedValueOnce(new TypeError("Failed to fetch"))
      .mockResolvedValue(respond([APPT_A1]));
    vi.stubGlobal("fetch", fn);
    const { result } = renderHook(() => useAdminFeed());
    await flush();
    expect(result.current.error).toBeTruthy();

    act(() => socket.fire("connect"));
    await flush();

    expect(fn).toHaveBeenCalledTimes(2);
    expect(result.current.error).toBeNull();
    expect(result.current.appointments).toEqual([APPT_A1]);
  });

  it("21. connect_error rồi mới connect lần đầu: nạp thêm đúng một lần", async () => {
    const fn = mockFetch([], [APPT_A1]);
    const { result } = renderHook(() => useAdminFeed());
    await flush();

    act(() => socket.fire("connect_error", new Error("timeout")));
    expect(fn).toHaveBeenCalledTimes(1);
    act(() => socket.fire("connect"));
    await flush();

    expect(fn).toHaveBeenCalledTimes(2);
    expect(result.current.appointments).toEqual([APPT_A1]);
  });

  it("22. unmount: gỡ đúng handler connect_error của mình", async () => {
    const other = vi.fn();
    socket.on("connect_error", other);
    mockFetch();
    const view = renderHook(() => useAdminFeed());
    await flush();
    const own = [...(socket.handlers.get("connect_error") ?? [])].filter((h) => h !== other);
    expect(own).toHaveLength(1);

    view.unmount();

    expect(socket.offs.filter((o) => o.event === "connect_error")).toEqual([
      { event: "connect_error", handler: own[0] },
    ]);
    expect([...(socket.handlers.get("connect_error") ?? [])]).toEqual([other]);
  });
});

describe("useAdminFeed — nhãn MỚI cho lịch hiện ra nhờ nạp lại", () => {
  const A2 = { ...APPT_A1, id: "a2" };

  async function reconnect() {
    act(() => socket.fire("disconnect", "transport close"));
    act(() => socket.fire("connect"));
    await flush();
  }

  it("23. lịch có sẵn lúc mở màn không phải lịch mới; lịch bị lỡ thì có", async () => {
    mockFetch([APPT_A1], [APPT_A1, A2]);
    const { result } = renderHook(() => useAdminFeed());
    act(() => socket.fire("connect"));
    await flush();
    expect([...result.current.newIds]).toEqual([]);

    await reconnect();

    expect([...result.current.newIds]).toEqual(["a2"]);
  });

  it("24. nhãn cũ còn nguyên sau khi nạp lại; lịch đã hủy thì mất nhãn", async () => {
    mockFetch([], [APPT_A1], []);
    const { result } = renderHook(() => useAdminFeed());
    act(() => socket.fire("connect"));
    await flush();
    act(() => socket.fire("appointment_created", APPT_A1));

    await reconnect();
    expect([...result.current.newIds]).toEqual(["a1"]);

    await reconnect();
    expect([...result.current.newIds]).toEqual([]);
  });

  it("25. lượt nạp đầu lỗi: lượt nạp được đầu tiên không gắn nhãn cả danh sách", async () => {
    const fn = vi
      .fn()
      .mockRejectedValueOnce(new TypeError("offline"))
      .mockResolvedValue(respond([APPT_A1, A2]));
    vi.stubGlobal("fetch", fn);
    const { result } = renderHook(() => useAdminFeed());
    await flush();

    act(() => socket.fire("connect"));
    await flush();

    expect(result.current.appointments).toHaveLength(2);
    expect([...result.current.newIds]).toEqual([]);
  });
});

describe("useAdminFeed — báo mất kết nối", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    mockFetch();
  });

  function mountConnected() {
    socket.connected = true;
    return renderHook(() => useAdminFeed());
  }

  function drop() {
    socket.connected = false;
    act(() => socket.fire("disconnect", "transport close"));
  }

  function connect() {
    socket.connected = true;
    act(() => socket.fire("connect"));
  }

  const wait = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

  it("26. mất quá 3 giây mới báo; nối lại thì hết ngay", async () => {
    const { result } = mountConnected();
    await wait(10_000);
    expect(result.current.offline).toBe(false);

    drop();
    await wait(2_999);
    expect(result.current.offline).toBe(false);
    await wait(1);
    expect(result.current.offline).toBe(true);

    connect();
    expect(result.current.offline).toBe(false);
    await wait(10_000);
    expect(result.current.offline).toBe(false);
  });

  it("27. nối lại trong vòng 3 giây (xoay phiên): không nháy thông báo", async () => {
    const { result } = mountConnected();
    drop();
    await wait(1_000);
    connect();
    await wait(10_000);
    expect(result.current.offline).toBe(false);
  });

  it("28. connect_error dồn dập không đẩy lùi mốc 3 giây", async () => {
    const { result } = mountConnected();
    drop();
    await wait(2_000);
    act(() => socket.fire("connect_error", new Error("x")));
    await wait(1_000);
    expect(result.current.offline).toBe(true);
  });

  it("29. mở màn mà mãi không nối được, kể cả khi socket im lặng: vẫn báo", async () => {
    const { result } = renderHook(() => useAdminFeed());
    await wait(3_000);
    expect(result.current.offline).toBe(true);
  });

  it("30. socket bị thay lúc đang mất kết nối: vẫn báo cho tới khi nối được", async () => {
    const { result, rerender } = mountConnected();
    drop();
    await wait(3_000);
    socket = new FakeSocket();
    token = "tok-moi";
    rerender();
    expect(result.current.offline).toBe(true);
    connect();
    expect(result.current.offline).toBe(false);
  });

  it("31. unmount: gỡ handler disconnect của mình, không còn hẹn giờ nào", async () => {
    const view = mountConnected();
    drop();
    view.unmount();
    expect(socket.handlers.get("disconnect")?.size).toBe(0);
    expect(vi.getTimerCount()).toBe(0);
  });
});

describe("useAdminFeed — qua nửa đêm giờ Việt Nam", () => {
  const LATE = { ...APPT_A1, id: "toi", start_at: "2026-08-20T14:00:00Z" };
  const NEXT = { ...APPT_A1, id: "mai", start_at: "2026-08-21T02:00:00Z" };

  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-08-20T16:59:30Z")); // 23:59:30 ở VN
    socket.connected = true;
  });

  const wait = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

  it("32. tự sang ngày mới, nạp đúng ngày, không gắn nhãn MỚI cả danh sách", async () => {
    const fn = mockFetch([LATE], [NEXT]);
    const { result } = renderHook(() => useAdminFeed());
    await wait(0);
    expect(result.current.appointments).toEqual([LATE]);

    await wait(60_000);

    expect(fn).toHaveBeenCalledTimes(2);
    expect(String(fn.mock.calls[1]?.[0])).toContain("/appointments/day/2026-08-21");
    expect(result.current.appointments).toEqual([NEXT]);
    expect([...result.current.newIds]).toEqual([]);
  });

  it("33. ngày mới nạp lỗi: không để lịch hôm qua dưới chữ Lịch hôm nay", async () => {
    const fn = vi
      .fn()
      .mockResolvedValueOnce(respond([LATE]))
      .mockRejectedValue(new TypeError("offline"));
    vi.stubGlobal("fetch", fn);
    const { result } = renderHook(() => useAdminFeed());
    await wait(60_000);

    expect(result.current.appointments).toEqual([]);
    expect(result.current.error).not.toBeNull();
  });

  it("34. máy ngủ qua đêm, mở lại màn hình: sang ngày mới ngay, không chờ hẹn giờ", async () => {
    const fn = mockFetch([LATE], [NEXT]);
    const { result } = renderHook(() => useAdminFeed());
    await wait(0);

    vi.setSystemTime(new Date("2026-08-21T01:00:00Z"));
    act(() => void document.dispatchEvent(new Event("visibilitychange")));
    await wait(0);

    expect(fn).toHaveBeenCalledTimes(2);
    expect(result.current.appointments).toEqual([NEXT]);
  });

  it("35. chưa qua ngày thì không nạp lại", async () => {
    vi.setSystemTime(new Date("2026-08-20T05:00:00Z"));
    const fn = mockFetch([LATE]);
    renderHook(() => useAdminFeed());
    await wait(3_600_000);
    expect(fn).toHaveBeenCalledTimes(1);
  });
});
