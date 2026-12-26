# Phase 4: Auth & Customer Screens (`Login`, `MyAppointments`, `ChatHistory`, `PastChat`)

> **Index:** [2026-12-07-full-ui-refactor.md](../2026-12-07-full-ui-refactor.md) · **Spec:** [2026-12-07-full-ui-refactor-design.md](../../specs/2026-12-07-full-ui-refactor-design.md)
> **Depends on:** [Phase 2](./phase-2-responsive-shells.md) · **Unlocks:** 100% unified Customer & Auth UI

**Phase Goal:** Redesign `LoginScreen` with the official circular Salona logo, refresh `AppointmentCard`, wrap `MyAppointmentsScreen`, `ChatHistoryScreen`, and `PastChatScreen` inside `CustomerShell`, and wire `CustomerShellProvider` in `App.tsx` for continuous Desktop sidebar + live shop status across all customer routes.

**Phase Exit Gate:**
```bash
PATH="$HOME/.nvm/versions/node/v24.23.0/bin:$PATH" npm --prefix frontend test -- \
  src/screens/LoginScreen.test.tsx \
  src/components/AppointmentCard.test.tsx \
  src/screens/MyAppointmentsScreen.test.tsx \
  src/screens/ChatHistoryScreen.test.tsx \
  src/screens/PastChatScreen.test.tsx
```

---

### Task 6: Auth & Customer Screens (`LoginScreen`, `MyAppointmentsScreen`, `ChatHistoryScreen`, `PastChatScreen`, `AppointmentCard`)

**Files:**
- Modify: `frontend/src/screens/LoginScreen.tsx`, `frontend/src/screens/LoginScreen.test.tsx`
- Create: `frontend/src/screens/LoginScreen.css`
- Modify: `frontend/src/components/AppointmentCard.css`
- Modify: `frontend/src/screens/MyAppointmentsScreen.tsx`
- Modify: `frontend/src/screens/ChatHistoryScreen.tsx`
- Modify: `frontend/src/screens/PastChatScreen.tsx`
- Modify: `frontend/src/App.tsx`

**Interfaces:**
- Consumes: `CustomerShell`, `CustomerShellProvider`, `AppointmentCard`, `MessageBubble`, `Button`, `Field`, `/brand/salona-logo.png`.
- Produces: Unified Facebook-style centered Login card with official Salona logo, Soft Cloud Blue `AppointmentCard`, and Customer screens wrapped cleanly in `CustomerShell` (passing `showHistoryLink={false}` on `ChatHistoryScreen` and `activeDay={day}` on `PastChatScreen`), wired with `CustomerShellProvider` in `App.tsx` so secondary routes keep a live Desktop sidebar in production while isolated screen tests remain untouched.

- [ ] **Step 1: Add a failing test in `LoginScreen.test.tsx` asserting the official Salona brand logo renders on `/dang-nhap`**

Add inside `describe("LoginScreen", ...)` in `frontend/src/screens/LoginScreen.test.tsx`:

```tsx
  it("renders the official Salona circular logo on the login card", () => {
    renderScreen();
    const logo = screen.getByRole("img", { name: "Salona" });
    expect(logo).toHaveAttribute("src", "/brand/salona-logo.png");
  });
```

- [ ] **Step 2: Run `LoginScreen.test.tsx` to verify the new test fails**

Run:
```bash
PATH="$HOME/.nvm/versions/node/v24.23.0/bin:$PATH" npm --prefix frontend test -- src/screens/LoginScreen.test.tsx
```
Expected: FAIL — `Unable to find an accessible element with the role "img" and name "Salona"`.

- [ ] **Step 3: Refactor `LoginScreen.{tsx,css}`, `AppointmentCard.css`, `MyAppointmentsScreen.tsx`, `ChatHistoryScreen.tsx`, `PastChatScreen.tsx`**

Create `frontend/src/screens/LoginScreen.css`:

```css
.login-page {
  min-height: 100dvh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: var(--s4) var(--s3);
  background: var(--color-bg);
}

.login-card {
  width: 100%;
  max-width: 420px;
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: var(--r-lg);
  padding: var(--s4);
  box-shadow: var(--shadow-md);
}

.login-card__head {
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  gap: var(--s2);
  margin-bottom: var(--s4);
}

.login-card__logo {
  width: 84px;
  height: 84px;
  border-radius: 50%;
  object-fit: cover;
  border: 2px solid var(--color-border);
  box-shadow: var(--shadow-sm);
}

.login-card__title {
  font-size: 26px;
  font-weight: 800;
  letter-spacing: -0.02em;
  color: var(--color-primary);
}

.login-card__help {
  margin-top: var(--s4);
  font-size: 16.5px;
  color: var(--color-fg-muted);
  text-align: center;
}
```

Update `frontend/src/screens/LoginScreen.tsx`:

```tsx
import { useState } from "react";
import type { FormEvent } from "react";
import { useNavigate } from "react-router-dom";
import { useAuth } from "../auth/AuthContext";
import { Button } from "../components/Button";
import { Field } from "../components/Field";
import "./LoginScreen.css";

export function LoginScreen() {
  const { login } = useAuth();
  const navigate = useNavigate();
  const [phone, setPhone] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!phone.trim() || !password) {
      setError("Anh chị nhập đủ số điện thoại và mật khẩu giúp em ạ.");
      return;
    }
    setError(null);
    setBusy(true);
    try {
      const role = await login(phone.trim(), password);
      navigate(role === "admin" ? "/chu-tiem" : "/", { replace: true });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Đăng nhập không được ạ.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="login-page">
      <div className="login-card">
        <div className="login-card__head">
          <img
            src="/brand/salona-logo.png"
            alt="Salona"
            width={84}
            height={84}
            className="login-card__logo"
          />
          <h1 className="login-card__title">Tiệm Nail &amp; Tóc</h1>
        </div>

        <form onSubmit={submit} noValidate>
          <Field
            label="Số điện thoại"
            hint="Số anh chị vẫn dùng, ví dụ 0912345678"
            inputMode="numeric"
            autoComplete="tel"
            value={phone}
            onChange={(e) => setPhone(e.target.value)}
          />
          <Field
            label="Mật khẩu"
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />

          {error && (
            <p role="alert" className="alert alert--danger">
              {error}
            </p>
          )}

          <Button type="submit" loading={busy}>
            Đăng nhập
          </Button>
        </form>

        <p className="login-card__help">
          Quên mật khẩu thì anh chị gọi cho tiệm, chủ tiệm đặt lại giúp ạ.
        </p>
      </div>
    </main>
  );
}
```

Update `frontend/src/components/AppointmentCard.css`:

```css
.appt {
  position: relative;
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: var(--r-lg);
  padding: var(--s3);
  margin-bottom: var(--s3);
  box-shadow: var(--shadow-sm);
}

.appt__new {
  position: absolute;
  top: var(--s2);
  right: var(--s2);
  background: var(--color-warn-weak);
  color: var(--color-warn);
  border: 1px solid var(--color-warn);
  font-size: 14px;
  font-weight: 700;
  padding: 3px 10px;
  border-radius: var(--r-pill);
}

.appt__when {
  font-size: 20px;
  font-weight: 800;
  color: var(--color-primary);
}
.appt:has(.appt__new) .appt__when {
  padding-right: 68px;
}
.appt__note,
.appt__services,
.appt__end {
  font-size: 18px;
  margin-top: 6px;
}
.appt__who {
  font-size: 17px;
  color: var(--color-fg-muted);
  margin-top: 6px;
}
.appt__confirm {
  margin-top: var(--s3);
  padding-top: var(--s2);
  border-top: 1px solid var(--color-border);
}
.appt__ask {
  font-size: 18px;
  font-weight: 600;
  margin-bottom: var(--s2);
}
.appt__row {
  display: flex;
  gap: var(--s2);
}
.appt__row > * {
  flex: 1;
}
.appt > .btn {
  margin-top: var(--s3);
}
```

Update `frontend/src/screens/MyAppointmentsScreen.tsx` (wrap in `CustomerShell` with `.scroll-soft`, preserving all API calls, copy, and link text):

```tsx
import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { AppointmentCard } from "../components/AppointmentCard";
import { CustomerShell } from "../components/CustomerShell";
import { api } from "../lib/api";
import type { AppointmentResponse } from "../lib/api";

export function MyAppointmentsScreen() {
  const [appointments, setAppointments] = useState<AppointmentResponse[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setAppointments(await api.get<AppointmentResponse[]>("/api/v1/appointments/mine"));
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Không xem được lịch ạ.");
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  async function cancel(id: string) {
    try {
      await api.del(`/api/v1/appointments/${encodeURIComponent(id)}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Hủy không được ạ.");
      return;
    }
    await load();
  }

  return (
    <CustomerShell>
      <main className="cshell__scroll scroll-soft">
        <div className="screen">
          <h1 style={{ fontSize: 25, fontWeight: 800, marginBottom: "var(--s3)" }}>Lịch của tôi</h1>

          {error && (
            <p role="alert" className="alert alert--danger">
              {error}
            </p>
          )}

          {appointments === null && !error && <p style={{ fontSize: 19 }}>Đang xem lịch…</p>}

          {appointments !== null && appointments.length === 0 && !error && (
            <div className="panel" style={{ textAlign: "center", padding: "var(--s4)" }}>
              <p style={{ fontSize: 19, marginBottom: "var(--s3)" }}>Anh chị chưa có lịch nào ạ.</p>
              <Link to="/" className="btn btn--primary btn--full" style={{ textDecoration: "none" }}>
                Nhắn cho tiệm
              </Link>
            </div>
          )}

          {appointments?.map((appointment) => (
            <AppointmentCard key={appointment.id} appointment={appointment} onCancel={cancel} />
          ))}
        </div>
      </main>
    </CustomerShell>
  );
}
```

Update `frontend/src/screens/ChatHistoryScreen.tsx` (wrap in `CustomerShell` with `showHistoryLink={false}` so there are zero duplicate day strings in DOM):

```tsx
import { useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { Button } from "../components/Button";
import { CustomerShell } from "../components/CustomerShell";
import type { DaySummary } from "../hooks/useConversationDays";
import { api } from "../lib/api";
import { formatViDate } from "../lib/viDate";

interface DayListResponse {
  days: DaySummary[];
}

export function ChatHistoryScreen() {
  const navigate = useNavigate();
  const [days, setDays] = useState<DaySummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    api
      .get<DayListResponse>("/api/v1/conversations/days")
      .then((res) => {
        if (!cancelled) setDays(res.days);
      })
      .catch((err) => {
        if (!cancelled) setError(err instanceof Error ? err.message : "Không mở được lịch sử ạ.");
      });
    return () => {
      cancelled = true;
    };
  }, []);

  return (
    <CustomerShell showHistoryLink={false}>
      <main className="cshell__scroll scroll-soft">
        <div className="screen">
          <h1 style={{ fontSize: 25, fontWeight: 800, marginBottom: "var(--s3)" }}>
            Các lần trò chuyện trước
          </h1>

          <Button variant="soft" onClick={() => navigate("/")}>
            Quay về hôm nay
          </Button>

          {error && (
            <p role="alert" className="alert alert--danger" style={{ marginTop: "var(--s3)" }}>
              {error}
            </p>
          )}

          {!error && days === null && (
            <p role="status" style={{ fontSize: 19, marginTop: "var(--s3)" }}>
              Đang mở lịch sử…
            </p>
          )}

          {!error && days !== null && days.length === 0 && (
            <p style={{ fontSize: 19, marginTop: "var(--s3)" }}>Chưa có cuộc trò chuyện nào.</p>
          )}

          {!error && days !== null && days.length > 0 && (
            <ul
              style={{
                listStyle: "none",
                display: "flex",
                flexDirection: "column",
                gap: "var(--s2)",
                marginTop: "var(--s3)",
              }}
            >
              {days.map((d) => (
                <li key={d.day}>
                  <Link
                    to={`/lich-su/${d.day}`}
                    className="panel"
                    style={{
                      display: "block",
                      minHeight: "var(--tap)",
                      textDecoration: "none",
                      color: "inherit",
                    }}
                  >
                    <span style={{ display: "block", fontSize: 20, fontWeight: 700, color: "var(--color-primary)" }}>
                      {formatViDate(d.day)}
                    </span>
                    <span style={{ display: "block", fontSize: 17, color: "var(--color-fg-muted)", marginTop: 4 }}>
                      {d.preview}
                    </span>
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </div>
      </main>
    </CustomerShell>
  );
}
```

Update `frontend/src/screens/PastChatScreen.tsx` (wrap in `CustomerShell` with `activeDay={day}`, preserving read-only structure with zero input box):

```tsx
import { useEffect, useState } from "react";
import { Navigate, useNavigate, useParams } from "react-router-dom";
import { Button } from "../components/Button";
import { CustomerShell } from "../components/CustomerShell";
import { MessageBubble } from "../components/MessageBubble";
import { api } from "../lib/api";
import { formatViDayMonth } from "../lib/viDate";

interface HistoryMessage {
  role: "user" | "assistant";
  content: string;
  created_at: string;
}

interface DayMessagesResponse {
  day: string;
  is_today: boolean;
  messages: HistoryMessage[];
}

export function PastChatScreen() {
  const navigate = useNavigate();
  const { day } = useParams<"day">();
  const [data, setData] = useState<DayMessagesResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!day) {
      setError("Không biết ngày nào để mở ạ.");
      return;
    }
    let cancelled = false;
    api
      .get<DayMessagesResponse>(`/api/v1/conversations/days/${encodeURIComponent(day)}`)
      .then((res) => {
        if (!cancelled) setData(res);
      })
      .catch((err) => {
        if (!cancelled)
          setError(err instanceof Error ? err.message : "Không mở được cuộc trò chuyện ạ.");
      });
    return () => {
      cancelled = true;
    };
  }, [day]);

  if (data?.is_today) return <Navigate to="/" replace />;

  return (
    <CustomerShell activeDay={day} hideBottomNav>
      <div style={{ display: "flex", flexDirection: "column", flex: 1, minHeight: 0 }}>
        <main className="cshell__scroll scroll-soft" style={{ padding: "var(--s3)" }}>
          <div style={{ maxWidth: 720, margin: "0 auto" }}>
            {error && (
              <p role="alert" className="alert alert--danger">
                {error}
              </p>
            )}

            {!error && data === null && (
              <p role="status" style={{ fontSize: 19, color: "var(--color-fg-muted)" }}>
                Đang mở lại cuộc trò chuyện…
              </p>
            )}

            {data !== null &&
              data.messages.map((m, i) => (
                <MessageBubble
                  key={`${m.created_at}-${i}`}
                  role={m.role === "assistant" ? "bot" : "user"}
                  text={m.content}
                />
              ))}
          </div>
        </main>

        {(data !== null || error !== null) && (
          <div
            style={{
              padding: "var(--s2) var(--s3) calc(var(--s3) + env(safe-area-inset-bottom))",
              background: "var(--color-surface)",
              borderTop: "1px solid var(--color-border)",
            }}
          >
            <div style={{ maxWidth: 720, margin: "0 auto" }}>
              {data !== null && (
                <p style={{ fontSize: 17.5, color: "var(--color-fg-muted)", marginBottom: "var(--s2)" }}>
                  Đây là cuộc trò chuyện ngày {formatViDayMonth(data.day)}. Anh chị muốn nhắn thì
                  quay về hôm nay.
                </p>
              )}
              <Button onClick={() => navigate("/")}>Quay về hôm nay</Button>
            </div>
          </div>
        )}
      </div>
    </CustomerShell>
  );
}
```

Update `frontend/src/App.tsx` to wrap the secondary customer routes (`/lich-cua-toi`, `/lich-su`, `/lich-su/:day`) in `<Route element={<RequireAuth><CustomerShellProvider /></RequireAuth>}>` (leaving `/` directly wrapped in `<RequireAuth><ChatScreen /></RequireAuth>` so `ChatScreen` never double-fetches `useShopStatus`/`useConversationDays`):

```tsx
// Add import in frontend/src/App.tsx:
import { CustomerShellProvider } from "./components/CustomerShell";

// Replace the three secondary customer <Route> blocks with:
          <Route
            element={
              <RequireAuth>
                <CustomerShellProvider />
              </RequireAuth>
            }
          >
            <Route path="/lich-su" element={<ChatHistoryScreen />} />
            <Route path="/lich-su/:day" element={<PastChatScreen />} />
            <Route path="/lich-cua-toi" element={<MyAppointmentsScreen />} />
          </Route>
```

- [ ] **Step 4: Run all Auth & Customer screen tests to verify Task 6 passes**

Run:
```bash
PATH="$HOME/.nvm/versions/node/v24.23.0/bin:$PATH" npm --prefix frontend test -- src/screens/LoginScreen.test.tsx src/components/AppointmentCard.test.tsx src/screens/MyAppointmentsScreen.test.tsx src/screens/ChatHistoryScreen.test.tsx src/screens/PastChatScreen.test.tsx
```
Expected: All 5 test files PASS.

- [ ] **Step 5: Commit Task 6**

```bash
git add frontend/src/screens/LoginScreen.tsx frontend/src/screens/LoginScreen.css frontend/src/screens/LoginScreen.test.tsx frontend/src/components/AppointmentCard.css frontend/src/screens/MyAppointmentsScreen.tsx frontend/src/screens/ChatHistoryScreen.tsx frontend/src/screens/PastChatScreen.tsx frontend/src/App.tsx
git commit -m "feat(customer-ui): wrap auth and customer screens in Soft Cloud Blue Messenger shell"
```
