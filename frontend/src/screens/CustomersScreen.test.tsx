import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { CustomersScreen } from "./CustomersScreen";

/**
 * Màn danh sách khách của chủ tiệm — route `/chu-tiem/khach`.
 *
 * API thật (backend đã có sẵn):
 *   GET /api/v1/auth/users → bare array UserResponse[]
 *     { id, phone, full_name: string|null, role: "user"|"admin", is_active }
 *   POST /api/v1/auth/users → 201 UserResponse
 *     body CreateUserRequest { phone, password (>=4), full_name?, role }
 *
 * Stub `fetch` toàn cục theo pattern test_api_flow — không mock module `api`
 * để còn phủ cả đường refresh 401 bên trong.
 */

vi.mock("../auth/AuthContext", () => ({
  useAuth: () => ({ token: "tok", role: "admin" as const, fullName: "Chủ tiệm", logout: vi.fn() }),
}));

/** role lọc: màn khách hàng không liệt kê tài khoản admin. */
const users = [
  { id: "u1", phone: "0912345678", full_name: "Cô Lan", role: "user", is_active: true },
  { id: "u2", phone: "0987654321", full_name: "Cô Hoa", role: "user", is_active: true },
  { id: "a1", phone: "0900000000", full_name: "Chủ tiệm", role: "admin", is_active: true },
];

const CREATED = { id: "u3", phone: "0900111222", full_name: "Cô Mai", role: "user", is_active: true };

function mockApi(onPost?: (body: unknown) => unknown) {
  const fn = vi.fn().mockImplementation(async (_url: string, init?: { method?: string; body?: string }) => {
    if (init?.method === "POST") {
      const created = onPost?.(JSON.parse(init.body ?? "{}")) ?? CREATED;
      return { ok: true, status: 201, json: async () => created };
    }
    return { ok: true, status: 200, json: async () => users };
  });
  vi.stubGlobal("fetch", fn);
  return fn;
}

afterEach(() => vi.unstubAllGlobals());

const renderScreen = () =>
  render(
    <MemoryRouter initialEntries={["/chu-tiem/khach"]}>
      <CustomersScreen />
    </MemoryRouter>,
  );

describe("CustomersScreen", () => {
  it("1. nạp GET /api/v1/auth/users: liệt kê khách kèm SĐT, KHÔNG liệt kê admin", async () => {
    const fetchMock = mockApi();
    renderScreen();

    expect(await screen.findByText("Cô Lan")).toBeInTheDocument();
    expect(screen.getByText("0987654321")).toBeInTheDocument();
    expect(screen.queryByText("0900000000")).not.toBeInTheDocument();

    const url = String(fetchMock.mock.calls[0]?.[0]);
    expect(url).toContain("/api/v1/auth/users");
  });

  it("2. lọc TẠI CHỖ theo SĐT: gõ vài số là còn đúng khách đó, không gọi API mới", async () => {
    const fetchMock = mockApi();
    renderScreen();
    await screen.findByText("Cô Lan");
    const callsBefore = fetchMock.mock.calls.length;

    await userEvent.type(screen.getByLabelText(/tìm theo số điện thoại/i), "0987");

    expect(screen.queryByText("Cô Lan")).not.toBeInTheDocument();
    expect(screen.getByText("Cô Hoa")).toBeInTheDocument();
    expect(fetchMock.mock.calls.length).toBe(callsBefore); // không thêm request nào
  });

  it("3. lọc được cả theo TÊN, vì chủ tiệm nhớ tên hơn nhớ số", async () => {
    mockApi();
    renderScreen();
    await screen.findByText("Cô Lan");

    await userEvent.type(screen.getByLabelText(/tìm theo số điện thoại/i), "hoa");

    expect(screen.getByText("Cô Hoa")).toBeInTheDocument();
    expect(screen.queryByText("Cô Lan")).not.toBeInTheDocument();
  });

  it("4. form tạo khách: SĐT + tên + mật khẩu ban đầu; POST đúng body schema thật", async () => {
    const seen: unknown[] = [];
    mockApi((body) => {
      seen.push(body);
      return CREATED;
    });
    renderScreen();

    await userEvent.click(await screen.findByRole("button", { name: /tạo tài khoản/i }));
    // Khớp CHÍNH XÁC label: ô tìm "Tìm theo số điện thoại" cũng khớp regex
    // /số điện thoại/i và làm getByLabelText ném lỗi trùng.
    await userEvent.type(screen.getByLabelText("Số điện thoại"), "0900111222");
    await userEvent.type(screen.getByLabelText(/tên khách/i), "Cô Mai");
    await userEvent.type(screen.getByLabelText(/mật khẩu ban đầu/i), "1234");
    await userEvent.click(screen.getByRole("button", { name: /lưu khách mới/i }));

    await waitFor(() => expect(seen).toHaveLength(1));
    expect(seen[0]).toEqual({
      phone: "0900111222",
      full_name: "Cô Mai",
      password: "1234",
      role: "user",
    });
    // Khách mới xuất hiện trong danh sách sau khi tạo.
    expect(await screen.findByText("Cô Mai")).toBeInTheDocument();
  });

  it("5. sau khi tạo: NHẮC ĐỌC MẬT KHẨU cho khách bằng chữ — không có email/SMS để gửi", async () => {
    mockApi();
    renderScreen();

    await userEvent.click(await screen.findByRole("button", { name: /tạo tài khoản/i }));
    await userEvent.type(screen.getByLabelText("Số điện thoại"), "0900111222");
    await userEvent.type(screen.getByLabelText(/tên khách/i), "Cô Mai");
    await userEvent.type(screen.getByLabelText(/mật khẩu ban đầu/i), "1234");
    await userEvent.click(screen.getByRole("button", { name: /lưu khách mới/i }));

    expect(await screen.findByText(/đọc.*cho khách/i)).toBeInTheDocument();
  });

  it("6. mỗi khách có link 'Đặt lịch hộ' trỏ /chu-tiem/khach/{userId}/dat-lich", async () => {
    mockApi();
    renderScreen();

    const links = await screen.findAllByRole("link", { name: /đặt lịch hộ/i });
    expect(links[0]).toHaveAttribute("href", "/chu-tiem/khach/u1/dat-lich");
    expect(links[1]).toHaveAttribute("href", "/chu-tiem/khach/u2/dat-lich");
  });
});

/**
 * Nút "Cấp mật khẩu mới" — mục 1c. API thật:
 *   POST /api/v1/admin/users/{user_id}/reset-password (không body) → 200 { password }
 */
describe("CustomersScreen — Cấp mật khẩu mới", () => {
  function cardFor(name: string) {
    return screen.getByText(name).closest("article") as HTMLElement;
  }

  /** `resetImpl` quyết định cách POST reset-password trả lời (nhận URL để phân
   * biệt khách nào, khi test cần hai khách trả lời khác nhau); mọi GET trả `listed`. */
  function mockApiWithReset(
    resetImpl: (
      url: string,
    ) => Promise<{ ok: boolean; status: number; json: () => Promise<unknown> }>,
    listed: unknown[] = users,
  ) {
    const fn = vi.fn().mockImplementation(async (url: string, init?: { method?: string }) => {
      if (init?.method === "POST" && String(url).includes("/reset-password")) {
        return resetImpl(String(url));
      }
      return { ok: true, status: 200, json: async () => listed };
    });
    vi.stubGlobal("fetch", fn);
    return fn;
  }

  it("asks before issuing", async () => {
    const fetchMock = mockApiWithReset(async () => ({
      ok: true,
      status: 200,
      json: async () => ({ password: "48291736" }),
    }));
    renderScreen();
    await screen.findByText("Cô Lan");

    await userEvent.click(
      within(cardFor("Cô Lan")).getByRole("button", { name: /cấp mật khẩu mới/i }),
    );

    expect(
      within(cardFor("Cô Lan")).getByText(
        "Cấp mật khẩu mới cho Cô Lan (0912345678)? Mật khẩu cũ sẽ không dùng được nữa.",
      ),
    ).toBeInTheDocument();
    expect(fetchMock.mock.calls.some((c) => String(c[0]).includes("/reset-password"))).toBe(
      false,
    );
  });

  it("cancel issues nothing", async () => {
    const fetchMock = mockApiWithReset(async () => ({
      ok: true,
      status: 200,
      json: async () => ({ password: "48291736" }),
    }));
    renderScreen();
    await screen.findByText("Cô Lan");

    await userEvent.click(
      within(cardFor("Cô Lan")).getByRole("button", { name: /cấp mật khẩu mới/i }),
    );
    await userEvent.click(within(cardFor("Cô Lan")).getByRole("button", { name: /không cấp nữa/i }));

    expect(
      within(cardFor("Cô Lan")).getByRole("button", { name: /cấp mật khẩu mới/i }),
    ).toBeInTheDocument();
    expect(fetchMock.mock.calls.some((c) => String(c[0]).includes("/reset-password"))).toBe(
      false,
    );
  });

  it("shows the password in that customer's card", async () => {
    const fetchMock = mockApiWithReset(async () => ({
      ok: true,
      status: 200,
      json: async () => ({ password: "48291736" }),
    }));
    renderScreen();
    await screen.findByText("Cô Lan");

    await userEvent.click(
      within(cardFor("Cô Lan")).getByRole("button", { name: /cấp mật khẩu mới/i }),
    );
    await userEvent.click(within(cardFor("Cô Lan")).getByRole("button", { name: /đồng ý cấp/i }));

    await waitFor(() =>
      expect(
        within(cardFor("Cô Lan")).getByText(
          "Mật khẩu mới là 48291736 — anh chị đọc cho khách ghi nhớ ngay ạ.",
        ),
      ).toBeInTheDocument(),
    );
    const postCall = fetchMock.mock.calls.find((c) => String(c[0]).includes("/reset-password"));
    expect(String(postCall?.[0])).toContain("/api/v1/admin/users/u1/reset-password");
    expect((postCall?.[1] as { body?: unknown })?.body).toBeUndefined();
    expect(within(cardFor("Cô Hoa")).queryByText(/mật khẩu mới là/i)).not.toBeInTheDocument();
  });

  it("double click issues once", async () => {
    let resolvePending: (() => void) | undefined;
    const pending = new Promise<void>((resolve) => {
      resolvePending = resolve;
    });
    const fetchMock = mockApiWithReset(async () => {
      await pending;
      return { ok: true, status: 200, json: async () => ({ password: "48291736" }) };
    });
    renderScreen();
    await screen.findByText("Cô Lan");

    await userEvent.click(
      within(cardFor("Cô Lan")).getByRole("button", { name: /cấp mật khẩu mới/i }),
    );
    await userEvent.dblClick(within(cardFor("Cô Lan")).getByRole("button", { name: /đồng ý cấp/i }));
    resolvePending?.();
    await waitFor(() =>
      expect(within(cardFor("Cô Lan")).getByText(/mật khẩu mới là/i)).toBeInTheDocument(),
    );

    expect(
      fetchMock.mock.calls.filter((c) => String(c[0]).includes("/reset-password")),
    ).toHaveLength(1);
  });

  it("hides the password", async () => {
    mockApiWithReset(async () => ({
      ok: true,
      status: 200,
      json: async () => ({ password: "48291736" }),
    }));
    renderScreen();
    await screen.findByText("Cô Lan");

    await userEvent.click(
      within(cardFor("Cô Lan")).getByRole("button", { name: /cấp mật khẩu mới/i }),
    );
    await userEvent.click(within(cardFor("Cô Lan")).getByRole("button", { name: /đồng ý cấp/i }));
    await waitFor(() =>
      expect(within(cardFor("Cô Lan")).getByText(/mật khẩu mới là/i)).toBeInTheDocument(),
    );

    await userEvent.click(
      within(cardFor("Cô Lan")).getByRole("button", { name: /đã đọc cho khách/i }),
    );
    expect(within(cardFor("Cô Lan")).queryByText(/mật khẩu mới là/i)).not.toBeInTheDocument();

    await userEvent.click(
      within(cardFor("Cô Lan")).getByRole("button", { name: /cấp mật khẩu mới/i }),
    );
    await userEvent.click(within(cardFor("Cô Lan")).getByRole("button", { name: /đồng ý cấp/i }));
    await waitFor(() =>
      expect(within(cardFor("Cô Lan")).getByText(/mật khẩu mới là/i)).toBeInTheDocument(),
    );
    await userEvent.click(
      within(cardFor("Cô Hoa")).getByRole("button", { name: /cấp mật khẩu mới/i }),
    );
    expect(within(cardFor("Cô Lan")).queryByText(/mật khẩu mới là/i)).not.toBeInTheDocument();
  });

  it("error stays in the card", async () => {
    mockApiWithReset(async () => ({
      ok: false,
      status: 500,
      json: async () => ({ detail: "Lỗi máy chủ" }),
    }));
    renderScreen();
    await screen.findByText("Cô Lan");

    await userEvent.click(
      within(cardFor("Cô Lan")).getByRole("button", { name: /cấp mật khẩu mới/i }),
    );
    await userEvent.click(within(cardFor("Cô Lan")).getByRole("button", { name: /đồng ý cấp/i }));

    await waitFor(() =>
      expect(within(cardFor("Cô Lan")).getByRole("alert")).toHaveTextContent("Lỗi máy chủ"),
    );
    expect(within(cardFor("Cô Hoa")).queryByRole("alert")).not.toBeInTheDocument();
  });

  it("nameless customer", async () => {
    const nameless = [
      { id: "u1", phone: "0912345678", full_name: null, role: "user", is_active: true },
      { id: "u2", phone: "0987654321", full_name: "Cô Hoa", role: "user", is_active: true },
    ];
    mockApiWithReset(
      async () => ({ ok: true, status: 200, json: async () => ({ password: "48291736" }) }),
      nameless,
    );
    renderScreen();
    await screen.findByText("0912345678");

    const card = screen.getByText("0912345678").closest("article") as HTMLElement;
    await userEvent.click(within(card).getByRole("button", { name: /cấp mật khẩu mới/i }));

    expect(
      within(card).getByText(
        "Cấp mật khẩu mới cho khách số 0912345678? Mật khẩu cũ sẽ không dùng được nữa.",
      ),
    ).toBeInTheDocument();
  });

  it("blocks other password reissues while one is pending, then re-enables on success", async () => {
    let resolveA: (() => void) | undefined;
    const pendingA = new Promise<void>((resolve) => {
      resolveA = resolve;
    });
    const fetchMock = mockApiWithReset(async (url) => {
      if (url.includes("/u1/")) {
        await pendingA;
        return { ok: true, status: 200, json: async () => ({ password: "48291736" }) };
      }
      return { ok: true, status: 200, json: async () => ({ password: "99999999" }) };
    });
    renderScreen();
    await screen.findByText("Cô Lan");

    // Cô Lan (A): hỏi rồi đồng ý cấp — request treo.
    await userEvent.click(
      within(cardFor("Cô Lan")).getByRole("button", { name: /cấp mật khẩu mới/i }),
    );
    await userEvent.click(within(cardFor("Cô Lan")).getByRole("button", { name: /đồng ý cấp/i }));

    // Cô Hoa (B): nút mở còn đó nhưng bị khoá trong lúc A còn treo.
    const hoaTrigger = within(cardFor("Cô Hoa")).getByRole("button", {
      name: /cấp mật khẩu mới/i,
    });
    expect(hoaTrigger).toBeDisabled();
    await userEvent.click(hoaTrigger);
    expect(
      within(cardFor("Cô Hoa")).queryByText(/cấp mật khẩu mới cho/i),
    ).not.toBeInTheDocument();
    expect(
      fetchMock.mock.calls.filter((c) => String(c[0]).includes("/reset-password")),
    ).toHaveLength(1);

    resolveA?.();
    await waitFor(() =>
      expect(
        within(cardFor("Cô Lan")).getByText(
          "Mật khẩu mới là 48291736 — anh chị đọc cho khách ghi nhớ ngay ạ.",
        ),
      ).toBeInTheDocument(),
    );

    // B được mở lại và dùng được bình thường sau khi A xong.
    expect(
      within(cardFor("Cô Hoa")).getByRole("button", { name: /cấp mật khẩu mới/i }),
    ).not.toBeDisabled();
    await userEvent.click(
      within(cardFor("Cô Hoa")).getByRole("button", { name: /cấp mật khẩu mới/i }),
    );
    await userEvent.click(within(cardFor("Cô Hoa")).getByRole("button", { name: /đồng ý cấp/i }));
    await waitFor(() =>
      expect(
        within(cardFor("Cô Hoa")).getByText(/mật khẩu mới là 99999999/i),
      ).toBeInTheDocument(),
    );
  });

  it("re-enables other password reissues after a failure", async () => {
    mockApiWithReset(async () => ({
      ok: false,
      status: 500,
      json: async () => ({ detail: "Lỗi máy chủ" }),
    }));
    renderScreen();
    await screen.findByText("Cô Lan");

    await userEvent.click(
      within(cardFor("Cô Lan")).getByRole("button", { name: /cấp mật khẩu mới/i }),
    );
    await userEvent.click(within(cardFor("Cô Lan")).getByRole("button", { name: /đồng ý cấp/i }));

    await waitFor(() =>
      expect(within(cardFor("Cô Lan")).getByRole("alert")).toHaveTextContent("Lỗi máy chủ"),
    );
    expect(
      within(cardFor("Cô Hoa")).getByRole("button", { name: /cấp mật khẩu mới/i }),
    ).not.toBeDisabled();
  });

  it("guards synchronously: a click that lands before any re-render cannot start a second request", async () => {
    let resolveA: (() => void) | undefined;
    const pendingA = new Promise<void>((resolve) => {
      resolveA = resolve;
    });
    const fetchMock = mockApiWithReset(async (url) => {
      if (url.includes("/u1/")) {
        await pendingA;
        return { ok: true, status: 200, json: async () => ({ password: "48291736" }) };
      }
      return { ok: true, status: 200, json: async () => ({ password: "99999999" }) };
    });
    renderScreen();
    await screen.findByText("Cô Lan");

    await userEvent.click(
      within(cardFor("Cô Lan")).getByRole("button", { name: /cấp mật khẩu mới/i }),
    );
    const confirmBtn = within(cardFor("Cô Lan")).getByRole("button", {
      name: /đồng ý cấp/i,
    }) as HTMLButtonElement;
    const hoaTrigger = within(cardFor("Cô Hoa")).getByRole("button", {
      name: /cấp mật khẩu mới/i,
    }) as HTMLButtonElement;

    // Hai click NATIVE trong cùng một act(): B bấm trước khi React kịp
    // render lại (và do đó trước khi `disabled` của nút B kịp bật lên DOM).
    act(() => {
      confirmBtn.click();
      hoaTrigger.click();
    });

    // A vẫn đang "busy"; B KHÔNG mở được khối xác nhận của nó.
    expect(within(cardFor("Cô Lan")).getByText(/đang xử lý/i)).toBeInTheDocument();
    expect(
      within(cardFor("Cô Hoa")).queryByText(/cấp mật khẩu mới cho/i),
    ).not.toBeInTheDocument();
    expect(
      fetchMock.mock.calls.filter((c) => String(c[0]).includes("/reset-password")),
    ).toHaveLength(1);

    resolveA?.();
    await waitFor(() =>
      expect(
        within(cardFor("Cô Lan")).getByText(/mật khẩu mới là 48291736/i),
      ).toBeInTheDocument(),
    );
  });
});
