# Phase 2: Single-DOM Responsive App Shells (`CustomerShell` & `AdminShell`)

> **Index:** [2026-12-07-full-ui-refactor.md](../2026-12-07-full-ui-refactor.md) · **Spec:** [2026-12-07-full-ui-refactor-design.md](../../specs/2026-12-07-full-ui-refactor-design.md)
> **Depends on:** [Phase 1](./phase-1-tokens-primitives.md) · **Unlocks:** Phase 3, Phase 4, Phase 5

**Phase Goal:** Build the two pure Single-DOM CSS Grid Areas shells (`CustomerShell` and `AdminShell`, breakpoint `960px`) plus their optional context providers (`CustomerShellProvider`, `AdminShellProvider`) so production routes share a seamless Desktop sidebar while isolated screen unit tests remain completely independent.

**Phase Exit Gate:**
```bash
PATH="$HOME/.nvm/versions/node/v24.23.0/bin:$PATH" npm --prefix frontend test -- \
  src/components/CustomerShell.test.tsx \
  src/components/AdminShell.test.tsx
```

---

### Task 3: Single-DOM Responsive App Shells (`CustomerShell` & `AdminShell`)

**Files:**
- Create: `frontend/src/components/CustomerShell.tsx`
- Create: `frontend/src/components/CustomerShell.css`
- Test: `frontend/src/components/CustomerShell.test.tsx`
- Create: `frontend/src/components/AdminShell.tsx`
- Create: `frontend/src/components/AdminShell.css`
- Test: `frontend/src/components/AdminShell.test.tsx`

**Interfaces:**
- Consumes: `BotAvatar`, `BottomNav`, `ShopStatusCard`, `Icons`, `useConversationDays`, `useShopStatus`, `useAuth`, `formatViDate` & `vnDay` from `../lib/viDate`.
- Produces:
  - `CustomerShell({ children, status, statusLoading, days, activeDay, fullName, onLogout, hideBottomNav, showHistoryLink })`: Single-DOM Messenger shell reading optional defaults from `CustomerShellContext` (default `{}` → zero internal `useAuth` or `fetch` calls when rendered standalone in screen tests).
  - `CustomerShellProvider`: optional React Router layout wrapper (`<Outlet />`) providing live `status`, `days`, `fullName`, and `onLogout` to secondary customer screens (`/lich-cua-toi`, `/lich-su`, `/lich-su/:day`).
  - `AdminShell({ children, onLogout })`: Single-DOM 4-area grid (`head`, `nav`, `foot`, `main`) Admin shell reading optional default `onLogout` from `AdminShellContext` (default `{}`).
  - `AdminShellProvider`: optional React Router layout wrapper (`<Outlet />`) providing `onLogout` from `useAuth()` across all `/chu-tiem*` screens.

- [ ] **Step 1: Write failing tests for `CustomerShell` and `AdminShell`**

Create `frontend/src/components/CustomerShell.test.tsx`:

```tsx
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { CustomerShell } from "./CustomerShell";

describe("CustomerShell", () => {
  it("renders single-DOM navigation, status, history link, and children without duplicates", () => {
    render(
      <MemoryRouter initialEntries={["/"]}>
        <CustomerShell
          status={{ is_busy: false, busy_until: null, minutes_left: null }}
          statusLoading={false}
          days={[{ day: "2026-12-02", message_count: 3, preview: "hỏi giá sơn gel" }]}
          fullName="Cô Lan"
          onLogout={vi.fn()}
        >
          <p>Nội dung chính</p>
        </CustomerShell>
      </MemoryRouter>,
    );

    expect(screen.getAllByRole("navigation")).toHaveLength(1);
    expect(screen.getAllByText(/chủ tiệm đang rảnh/i)).toHaveLength(1);
    expect(screen.getByRole("link", { name: /xem các cuộc trò chuyện trước/i })).toHaveAttribute(
      "href",
      "/lich-su",
    );
    expect(screen.getByRole("link", { name: /thứ tư, 2 tháng 12/i })).toHaveAttribute(
      "href",
      "/lich-su/2026-12-02",
    );
    expect(screen.getByText("Nội dung chính")).toBeInTheDocument();
  });

  it("marks mobile nav hidden without unmounting Desktop sidebar nav, and triggers onLogout", async () => {
    const onLogout = vi.fn();
    const { container } = render(
      <MemoryRouter initialEntries={["/"]}>
        <CustomerShell fullName="Cô Lan" onLogout={onLogout} hideBottomNav>
          <p>Khóa</p>
        </CustomerShell>
      </MemoryRouter>,
    );

    expect(container.querySelector(".cshell--hide-mobile-nav")).toBeInTheDocument();
    expect(screen.getAllByRole("navigation")).toHaveLength(1);
    await userEvent.setup().click(screen.getByRole("button", { name: /đăng xuất/i }));
    expect(onLogout).toHaveBeenCalledTimes(1);
  });

  it("does not highlight today's thread on /lich-cua-toi and filters today from past days", () => {
    const todayIso = new Intl.DateTimeFormat("en-CA", {
      timeZone: "Asia/Ho_Chi_Minh",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
    }).format(new Date());

    render(
      <MemoryRouter initialEntries={["/lich-cua-toi"]}>
        <CustomerShell
          days={[
            { day: todayIso, message_count: 2, preview: "tin hôm nay" },
            { day: "2026-12-02", message_count: 3, preview: "tin hôm trước" },
          ]}
        >
          <p>Lịch</p>
        </CustomerShell>
      </MemoryRouter>,
    );

    expect(screen.getByRole("link", { name: /salona · hôm nay/i })).not.toHaveClass(
      "cshell__thread--on",
    );
    expect(screen.queryByText("tin hôm nay")).not.toBeInTheDocument();
    expect(screen.getByText("tin hôm trước")).toBeInTheDocument();
  });
});
```

Create `frontend/src/components/AdminShell.test.tsx`:

```tsx
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { AdminShell } from "./AdminShell";

describe("AdminShell", () => {
  it("renders single-DOM admin navigation links and calls onLogout", async () => {
    const onLogout = vi.fn();
    render(
      <MemoryRouter initialEntries={["/chu-tiem"]}>
        <AdminShell onLogout={onLogout}>
          <h1>Tiệm của tôi</h1>
        </AdminShell>
      </MemoryRouter>,
    );

    expect(screen.getAllByRole("navigation")).toHaveLength(1);
    expect(screen.getByRole("link", { name: /tiệm của tôi/i })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("link", { name: /khách hàng/i })).toHaveAttribute("href", "/chu-tiem/khach");
    expect(screen.getByRole("link", { name: /giờ mở cửa/i })).toHaveAttribute("href", "/chu-tiem/gio-mo-cua");
    await userEvent.setup().click(screen.getByRole("button", { name: /đăng xuất/i }));
    expect(onLogout).toHaveBeenCalledTimes(1);
  });
});
```

- [ ] **Step 2: Run the shell tests to verify they fail**

Run:
```bash
PATH="$HOME/.nvm/versions/node/v24.23.0/bin:$PATH" npm --prefix frontend test -- src/components/CustomerShell.test.tsx src/components/AdminShell.test.tsx
```
Expected: FAIL — cannot resolve `./CustomerShell` and `./AdminShell`.

- [ ] **Step 3: Implement `CustomerShell.{tsx,css}` and `AdminShell.{tsx,css}`**

Write `frontend/src/components/CustomerShell.tsx`:

```tsx
import { createContext, useContext, useMemo } from "react";
import type { ReactNode } from "react";
import { Link, Outlet, useLocation } from "react-router-dom";
import { useAuth } from "../auth/AuthContext";
import { useConversationDays } from "../hooks/useConversationDays";
import type { DaySummary } from "../hooks/useConversationDays";
import { useShopStatus } from "../hooks/useShopStatus";
import type { ShopStatus } from "../hooks/useShopStatus";
import { formatViDate, vnDay } from "../lib/viDate";
import { BotAvatar } from "./BotAvatar";
import { BottomNav } from "./BottomNav";
import { HistoryIcon, LogoutIcon } from "./Icons";
import { ShopStatusCard } from "./ShopStatusCard";
import "./CustomerShell.css";

interface CustomerShellShared {
  status?: ShopStatus | null;
  statusLoading?: boolean;
  days?: DaySummary[];
  fullName?: string | null;
  onLogout?: () => void;
}

const CustomerShellContext = createContext<CustomerShellShared>({});

/**
 * Route layout provider cho các màn phụ của khách (`/lich-cua-toi`, `/lich-su`,
 * `/lich-su/:day`) để thanh bên Desktop & trạng thái tiệm luôn liền mạch.
 * Test đơn vị render màn hình lẻ không bọc provider này → context rỗng `{}` nên
 * không phát sinh `useAuth()` hay `fetch()` ngoài dự kiến.
 */
export function CustomerShellProvider() {
  const { status, loading } = useShopStatus();
  const { days } = useConversationDays(true);
  const { fullName, logout } = useAuth();
  const value = useMemo<CustomerShellShared>(
    () => ({
      status,
      statusLoading: loading,
      days,
      fullName,
      onLogout: () => void logout(),
    }),
    [status, loading, days, fullName, logout],
  );
  return (
    <CustomerShellContext.Provider value={value}>
      <Outlet />
    </CustomerShellContext.Provider>
  );
}

export interface CustomerShellProps extends CustomerShellShared {
  children: ReactNode;
  activeDay?: string;
  hideBottomNav?: boolean;
  showHistoryLink?: boolean;
}

export function CustomerShell({
  children,
  status,
  statusLoading,
  days,
  activeDay,
  fullName,
  onLogout,
  hideBottomNav = false,
  showHistoryLink = true,
}: CustomerShellProps) {
  const shared = useContext(CustomerShellContext);
  const { pathname } = useLocation();

  const resolvedStatus = status !== undefined ? status : shared.status;
  const resolvedLoading = statusLoading !== undefined ? statusLoading : (shared.statusLoading ?? false);
  const resolvedDays = days !== undefined ? days : (shared.days ?? []);
  const resolvedName = fullName !== undefined ? fullName : shared.fullName;
  const resolvedLogout = onLogout !== undefined ? onLogout : shared.onLogout;

  const showStatus = resolvedStatus !== undefined || resolvedLoading;
  const dotState = resolvedStatus ? (resolvedStatus.is_busy ? "busy" : "free") : null;
  const todayKey = vnDay(new Date());
  const pastDays = resolvedDays.filter((d) => d.day !== todayKey);
  const isTodayActive = pathname === "/" && !activeDay;

  return (
    <div className={`cshell${hideBottomNav ? " cshell--hide-mobile-nav" : ""}`}>
      <header className="cshell__head">
        <div className="cshell__brand">
          <BotAvatar size={40} statusDot={dotState} />
          <div className="cshell__meta">
            <span className="cshell__name">Salona</span>
            {showStatus && (
              <ShopStatusCard status={resolvedStatus ?? null} loading={resolvedLoading} compact />
            )}
          </div>
        </div>
        {showHistoryLink && (
          <Link
            to="/lich-su"
            className="cshell__histlink"
            aria-label="Xem các cuộc trò chuyện trước"
          >
            <HistoryIcon size={17} />
            <span>Lịch sử</span>
          </Link>
        )}
      </header>

      <aside className="cshell__threads scroll-soft" aria-label="Cuộc trò chuyện">
        <div className="cshell__sidetitle">Đoạn chat</div>
        <Link
          to="/"
          className={`cshell__thread${isTodayActive ? " cshell__thread--on" : ""}`}
        >
          <BotAvatar size={44} statusDot={dotState} />
          <span className="cshell__threadinfo">
            <span className="cshell__threadname">Salona · Hôm nay</span>
            <span className="cshell__threadsub">Nhắn đặt lịch trực tiếp</span>
          </span>
        </Link>

        {pastDays.length > 0 && (
          <div className="cshell__past">
            <p className="cshell__pastlabel">Các ngày trước</p>
            {pastDays.map((d) => (
              <Link
                key={d.day}
                to={`/lich-su/${d.day}`}
                className={`cshell__thread${activeDay === d.day ? " cshell__thread--on" : ""}`}
              >
                <span className="cshell__threadinfo">
                  <span className="cshell__threadname">{formatViDate(d.day)}</span>
                  <span className="cshell__threadsub">{d.preview}</span>
                </span>
              </Link>
            ))}
          </div>
        )}

        {(resolvedName || resolvedLogout) && (
          <div className="cshell__account">
            <span className="cshell__user">{resolvedName || "Khách hàng"}</span>
            {resolvedLogout && (
              <button type="button" className="cshell__logout" onClick={resolvedLogout}>
                <LogoutIcon size={16} />
                <span>Đăng xuất</span>
              </button>
            )}
          </div>
        )}
      </aside>

      <div className="cshell__nav">
        <BottomNav />
      </div>

      <div className="cshell__main">{children}</div>
    </div>
  );
}
```

Write `frontend/src/components/CustomerShell.css`:

```css
/* Single-DOM CSS Grid Areas shell:
   < 960px: compact Messenger top bar + full-height main + fixed bottom nav.
   >= 960px: 312px Messenger left sidebar (nav + thread history + account) + right thread bar & main. */
.cshell {
  display: grid;
  grid-template-columns: 1fr;
  grid-template-rows: auto 1fr auto;
  grid-template-areas:
    "head"
    "main"
    "nav";
  min-height: 100dvh;
  height: 100dvh;
  background: var(--color-canvas);
  overflow: hidden;
}

.cshell__head {
  grid-area: head;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--s2);
  min-height: 62px;
  padding: var(--s1) var(--s3);
  background: var(--color-surface);
  border-bottom: 1px solid var(--color-border);
  box-shadow: var(--shadow-sm);
  z-index: 10;
}

.cshell__brand {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.cshell__meta {
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.cshell__name {
  font-size: 18px;
  font-weight: 800;
  line-height: 1.15;
  color: var(--color-fg);
}

.cshell__histlink {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: 48px;
  padding: 0 14px;
  border-radius: var(--r-pill);
  background: var(--color-pill-bg);
  color: var(--color-primary);
  font-size: 15px;
  font-weight: 700;
  text-decoration: none;
  flex-shrink: 0;
  transition: background 0.14s ease;
}
.cshell__histlink:hover {
  background: var(--color-primary-weak);
}

.cshell__threads {
  display: none;
}

.cshell__nav {
  grid-area: nav;
  z-index: 10;
}

.cshell__main {
  grid-area: main;
  display: flex;
  flex-direction: column;
  min-height: 0;
  overflow: hidden;
}

.cshell__scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
}

@media (max-width: 959px) {
  .cshell--hide-mobile-nav {
    grid-template-rows: auto 1fr;
    grid-template-areas:
      "head"
      "main";
  }
  .cshell--hide-mobile-nav .cshell__nav {
    display: none;
  }
}

@media (min-width: 960px) {
  .cshell {
    grid-template-columns: 312px 1fr;
    grid-template-rows: 64px 1fr;
    grid-template-areas:
      "nav head"
      "threads main";
  }

  .cshell__nav {
    background: var(--color-surface);
    border-right: 1px solid var(--color-border);
    border-bottom: 1px solid var(--color-border);
    display: flex;
    align-items: center;
    padding: 0 var(--s2);
  }
  .cshell__nav .bottomnav {
    width: 100%;
    border-top: none;
    padding: 4px;
    background: var(--color-pill-bg);
    border-radius: var(--r-pill);
    gap: 4px;
  }
  .cshell__nav .bn {
    min-height: 44px;
    flex-direction: row;
    gap: 6px;
    border-radius: var(--r-pill);
    font-size: 15px;
  }
  .cshell__nav .bn--on {
    background: var(--color-surface);
    box-shadow: var(--shadow-sm);
  }

  .cshell__threads {
    grid-area: threads;
    display: flex;
    flex-direction: column;
    gap: var(--s1);
    padding: var(--s2) 10px;
    background: var(--color-surface);
    border-right: 1px solid var(--color-border);
    overflow-y: auto;
    min-height: 0;
  }

  .cshell__sidetitle {
    font-size: 21px;
    font-weight: 800;
    letter-spacing: -0.02em;
    padding: 4px 10px 6px;
    color: var(--color-fg);
  }

  .cshell__thread {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 10px;
    border-radius: 12px;
    text-decoration: none;
    color: var(--color-fg);
    transition: background 0.12s ease;
  }
  .cshell__thread:hover {
    background: var(--color-pill-bg);
  }
  .cshell__thread--on {
    background: var(--color-primary-weak);
    color: var(--color-primary);
  }

  .cshell__threadinfo {
    display: flex;
    flex-direction: column;
    min-width: 0;
  }
  .cshell__threadname {
    font-size: 15.5px;
    font-weight: 700;
    line-height: 1.25;
  }
  .cshell__threadsub {
    font-size: 13.5px;
    color: var(--color-fg-muted);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .cshell__past {
    display: flex;
    flex-direction: column;
    gap: 4px;
    margin-top: var(--s1);
  }
  .cshell__pastlabel {
    font-size: 13.5px;
    font-weight: 700;
    color: var(--color-fg-muted);
    padding: 4px 10px;
  }

  .cshell__account {
    margin-top: auto;
    padding: var(--s2) 10px 4px;
    border-top: 1px solid var(--color-border);
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--s2);
  }
  .cshell__user {
    font-size: 15.5px;
    font-weight: 700;
    color: var(--color-fg);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .cshell__logout {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    min-height: 44px;
    padding: 0 10px;
    border: none;
    border-radius: 10px;
    background: transparent;
    color: var(--color-fg-muted);
    font-family: inherit;
    font-size: 14.5px;
    font-weight: 600;
    cursor: pointer;
  }
  .cshell__logout:hover {
    background: var(--color-pill-bg);
    color: var(--color-fg);
  }
}
```

Write `frontend/src/components/AdminShell.tsx` and `frontend/src/components/AdminShell.css` (Single-DOM 4-area grid `"head"`, `"nav"`, `"foot"`, `"main"` so `Đăng xuất` sits cleanly in the Mobile top bar AND as a dedicated sidebar footer on Desktop `>= 960px` with zero overflow in `280px`):

```tsx
import { createContext, useContext, useMemo } from "react";
import type { ReactNode } from "react";
import { NavLink, Outlet } from "react-router-dom";
import { useAuth } from "../auth/AuthContext";
import { BotAvatar } from "./BotAvatar";
import { ClockIcon, LogoutIcon, StoreIcon, UsersIcon } from "./Icons";
import "./AdminShell.css";

interface AdminShellShared {
  onLogout?: () => void;
}

const AdminShellContext = createContext<AdminShellShared>({});

export function AdminShellProvider() {
  const { logout } = useAuth();
  const value = useMemo<AdminShellShared>(
    () => ({ onLogout: () => void logout() }),
    [logout],
  );
  return (
    <AdminShellContext.Provider value={value}>
      <Outlet />
    </AdminShellContext.Provider>
  );
}

interface AdminShellProps {
  children: ReactNode;
  onLogout?: () => void;
}

export function AdminShell({ children, onLogout }: AdminShellProps) {
  const shared = useContext(AdminShellContext);
  const resolvedLogout = onLogout !== undefined ? onLogout : shared.onLogout;

  return (
    <div className="ashell">
      <header className="ashell__head">
        <div className="ashell__brand">
          <BotAvatar size={38} />
          <span className="ashell__title">Quản lý Salona</span>
        </div>
      </header>

      <div className="ashell__foot">
        {resolvedLogout && (
          <button type="button" className="ashell__logout" onClick={resolvedLogout}>
            <LogoutIcon size={17} />
            <span>Đăng xuất</span>
          </button>
        )}
      </div>

      <nav className="ashell__nav" aria-label="Điều hướng chủ tiệm">
        <NavLink to="/chu-tiem" end className={({ isActive }) => (isActive ? "an an--on" : "an")}>
          <StoreIcon size={20} />
          <span>Tiệm của tôi</span>
        </NavLink>
        <NavLink to="/chu-tiem/khach" className={({ isActive }) => (isActive ? "an an--on" : "an")}>
          <UsersIcon size={20} />
          <span>Khách hàng</span>
        </NavLink>
        <NavLink
          to="/chu-tiem/gio-mo-cua"
          className={({ isActive }) => (isActive ? "an an--on" : "an")}
        >
          <ClockIcon size={20} />
          <span>Giờ mở cửa</span>
        </NavLink>
      </nav>

      <main className="ashell__main scroll-soft">
        <div className="ashell__inner">{children}</div>
      </main>
    </div>
  );
}
```

```css
/* frontend/src/components/AdminShell.css */
.ashell {
  display: grid;
  grid-template-columns: 1fr auto;
  grid-template-rows: auto 1fr auto;
  grid-template-areas:
    "head foot"
    "main main"
    "nav nav";
  min-height: 100dvh;
  height: 100dvh;
  background: var(--color-bg);
  overflow: hidden;
}

.ashell__head {
  grid-area: head;
  display: flex;
  align-items: center;
  gap: var(--s2);
  min-height: 60px;
  padding: var(--s1) var(--s3);
  background: var(--color-surface);
  border-bottom: 1px solid var(--color-border);
}

.ashell__brand {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.ashell__title {
  font-size: 18px;
  font-weight: 800;
  color: var(--color-fg);
  white-space: nowrap;
}

.ashell__foot {
  grid-area: foot;
  display: flex;
  align-items: center;
  justify-content: flex-end;
  padding: var(--s1) var(--s3) var(--s1) 0;
  background: var(--color-surface);
  border-bottom: 1px solid var(--color-border);
}

.ashell__logout {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  min-height: 48px;
  padding: 0 14px;
  border: none;
  border-radius: var(--r-pill);
  background: var(--color-pill-bg);
  color: var(--color-fg);
  font-family: inherit;
  font-size: 15px;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
  transition: background 0.14s ease, color 0.14s ease;
}
.ashell__logout:hover {
  background: var(--color-danger-weak);
  color: var(--color-danger);
}

.ashell__nav {
  grid-area: nav;
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 6px;
  padding: 6px var(--s2) calc(6px + env(safe-area-inset-bottom));
  background: var(--color-surface);
  border-top: 1px solid var(--color-border);
}

.an {
  min-height: var(--tap);
  border-radius: 12px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 3px;
  font-size: 14px;
  font-weight: 600;
  text-decoration: none;
  color: var(--color-fg-muted);
  transition: background 0.14s ease, color 0.14s ease;
}
.an:hover {
  background: var(--color-pill-bg);
}
.an--on {
  background: var(--color-primary-weak);
  color: var(--color-primary);
  font-weight: 700;
}

.ashell__main {
  grid-area: main;
  overflow-y: auto;
  min-height: 0;
}

.ashell__inner {
  max-width: 820px;
  width: 100%;
  margin: 0 auto;
  padding: var(--s4) var(--s3) var(--s5);
}

@media (min-width: 960px) {
  .ashell {
    grid-template-columns: 280px 1fr;
    grid-template-rows: 64px 1fr auto;
    grid-template-areas:
      "head main"
      "nav main"
      "foot main";
  }

  .ashell__head {
    border-right: 1px solid var(--color-border);
  }

  .ashell__nav {
    display: flex;
    flex-direction: column;
    align-items: stretch;
    gap: 6px;
    padding: var(--s3) 12px;
    border-top: none;
    border-right: 1px solid var(--color-border);
  }

  .an {
    flex-direction: row;
    justify-content: flex-start;
    padding: 0 14px;
    gap: 10px;
    font-size: 16.5px;
  }

  .ashell__foot {
    padding: var(--s2) 12px var(--s3);
    border-bottom: none;
    border-top: 1px solid var(--color-border);
    border-right: 1px solid var(--color-border);
  }

  .ashell__logout {
    width: 100%;
    border-radius: 12px;
  }
}
```

- [ ] **Step 4: Run shell tests to verify Task 3 passes**

Run:
```bash
PATH="$HOME/.nvm/versions/node/v24.23.0/bin:$PATH" npm --prefix frontend test -- src/components/CustomerShell.test.tsx src/components/AdminShell.test.tsx
```
Expected: All tests PASS.

- [ ] **Step 5: Commit Task 3**

```bash
git add frontend/src/components/CustomerShell.tsx frontend/src/components/CustomerShell.css frontend/src/components/CustomerShell.test.tsx frontend/src/components/AdminShell.tsx frontend/src/components/AdminShell.css frontend/src/components/AdminShell.test.tsx
git commit -m "feat(shell): add Single-DOM responsive CustomerShell and AdminShell"
```
