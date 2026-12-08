# Phase 5: Admin Screens Refactor & Full Verification Gate

> **Index:** [2026-12-07-full-ui-refactor.md](../2026-12-07-full-ui-refactor.md) · **Spec:** [2026-12-07-full-ui-refactor-design.md](../../specs/2026-12-07-full-ui-refactor-design.md)
> **Depends on:** [Phase 2](./phase-2-responsive-shells.md), [Phase 4](./phase-4-customer-screens.md) · **Unlocks:** Production-ready Full UI Refactor

**Phase Goal:** Unify all 4 Admin screens (`AdminDashboard`, `CustomersScreen`, `BookForCustomer`, `ShopHoursScreen`) in `AdminShell` + `AdminShellProvider`, polish all 5 Admin CSS modules (including tactile `56px` weekday toggle rows and shift-free slot buttons), and pass the full Vitest + `oxlint` + `tsc -b && vite build` + real browser (`1280×800` & `390×844`) verification gate.

**Phase Exit Gate:** Full frontend test suite, lint, TypeScript build, clean `git diff --stat`, and live browser visual inspection pass.

---

### Task 7: Admin Screens Refactor, `AdminShellProvider` Wiring & Full Verification Gate

**Files:**
- Modify: `frontend/src/screens/AdminDashboard.tsx`
- Modify: `frontend/src/components/BusySwitch.css` (DO NOT alter `BusySwitch.tsx` copy — `AdminDashboard.test.tsx:189` strictly asserts `/^đang bận$/i`)
- Modify: `frontend/src/components/MonthlyCustomerStats.css`
- Modify: `frontend/src/screens/CustomersScreen.tsx`, `frontend/src/screens/CustomersScreen.css`
- Modify: `frontend/src/screens/BookForCustomer.tsx`, `frontend/src/screens/BookForCustomer.css`
- Modify: `frontend/src/screens/ShopHoursScreen.tsx`, `frontend/src/screens/ShopHoursScreen.css`
- Modify: `frontend/src/App.tsx`

> **Workspace hygiene note:** `docs/superpowers/specs/2026-11-26-booking-nail-toc/08-ui-design-tokens.md` currently lives inside an unrelated pre-existing untracked folder rename, so we deliberately do NOT modify or stage it here; `frontend/DESIGN.md` (created in Task 1) is the committed design-system authority.

**Interfaces:**
- Consumes: `AdminShell`, `AdminShellProvider`, `BusySwitch`, `MonthlyCustomerStats`, `AppointmentCard`, `Button`, `Field`.
- Produces: All 4 Admin screens unified inside `AdminShell` (with zero double `.screen` padding, zero unused `Link` imports, and `AdminShellProvider` wired in `App.tsx` so `Đăng xuất` works on every admin route), Soft Cloud Blue admin cards/charts/tactile `56px` weekday rows/slots, and full Vitest + `oxlint` + `vite build` + live browser visual verification.

- [ ] **Step 1: Refactor `AdminDashboard.tsx`, `CustomersScreen.tsx`, `BookForCustomer.tsx`, `ShopHoursScreen.tsx`, and wire `AdminShellProvider` in `App.tsx`**

Replace `frontend/src/screens/AdminDashboard.tsx` (removing unused `Link` import so `tsc -b` `noUnusedLocals` passes, replacing `<div className="screen">` with `<AdminShell onLogout={() => void logout()}>` so `.ashell__inner` is not double-padded, and removing redundant bottom links/button now owned by `AdminShell`):

```tsx
import { useAuth } from "../auth/AuthContext";
import { AdminShell } from "../components/AdminShell";
import { AppointmentCard } from "../components/AppointmentCard";
import { BusySwitch } from "../components/BusySwitch";
import { MonthlyCustomerStats } from "../components/MonthlyCustomerStats";
import { useAdminFeed } from "../hooks/useAdminFeed";
import { useMonthlyCustomerStats } from "../hooks/useMonthlyCustomerStats";
import { useShopStatus } from "../hooks/useShopStatus";

/**
 * Bảng điều khiển chủ tiệm — route `/chu-tiem` (RequireAuth role="admin").
 *
 * Nửa trên là nút bận/rảnh khổng lồ (thứ bấm nhiều nhất trong ngày), nửa
 * dưới là lịch hôm nay realtime. Không nút hủy lịch của khách ở đây — khách
 * tự hủy ở màn "Lịch của tôi".
 */
export function AdminDashboard() {
  const { status, loading, apply } = useShopStatus();
  const { appointments, newIds, error } = useAdminFeed();
  const { logout } = useAuth();
  const monthlyStats = useMonthlyCustomerStats();

  return (
    <AdminShell onLogout={() => void logout()}>
      <h1 style={{ fontSize: 28, fontWeight: 800, marginBottom: "var(--s3)" }}>Tiệm của tôi</h1>

      {loading ? <p style={{ fontSize: 19 }}>Đang xem…</p> : <BusySwitch status={status} onApplied={apply} />}

      {monthlyStats.error && (
        <p role="alert" className="alert alert--danger">
          {monthlyStats.error}
        </p>
      )}

      {monthlyStats.loading && <p style={{ fontSize: 19 }}>Đang xem thống kê…</p>}

      {!monthlyStats.loading && !monthlyStats.error && monthlyStats.data && (
        <MonthlyCustomerStats data={monthlyStats.data} />
      )}

      <h2 style={{ fontSize: 24, fontWeight: 800, marginBottom: "var(--s3)" }}>Lịch hôm nay</h2>

      {error && (
        <p role="alert" className="alert alert--danger">
          {error}
        </p>
      )}

      {appointments.length === 0 && !error && (
        <p style={{ fontSize: 20, color: "var(--color-fg-muted)" }}>Hôm nay chưa có lịch nào ạ.</p>
      )}

      {appointments.map((appointment) => (
        <AppointmentCard
          key={appointment.id}
          appointment={appointment}
          showCustomer
          isNew={newIds.has(appointment.id)}
        />
      ))}
    </AdminShell>
  );
}
```

Replace `frontend/src/screens/CustomersScreen.tsx` (replacing `<div className="screen">` with `<AdminShell>` and removing the redundant top-level `"← Về bảng điều khiển"` link since `AdminShell` renders persistent navigation):

```tsx
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { AdminShell } from "../components/AdminShell";
import { Button } from "../components/Button";
import { Field } from "../components/Field";
import { api } from "../lib/api";
import type { CreateUserRequest, UserResponse } from "../lib/api";
import "./CustomersScreen.css";

export function CustomersScreen() {
  const [users, setUsers] = useState<UserResponse[] | null>(null);
  const [query, setQuery] = useState("");
  const [creating, setCreating] = useState(false);
  const [form, setForm] = useState({ phone: "", full_name: "", password: "" });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setUsers(await api.get<UserResponse[]>("/api/v1/auth/users"));
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Không xem được danh sách ạ.");
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const shown = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return (users ?? [])
      .filter((u) => u.role === "user")
      .filter(
        (u) =>
          !needle ||
          u.phone.includes(needle) ||
          (u.full_name ?? "").toLowerCase().includes(needle),
      );
  }, [users, query]);

  async function createUser() {
    if (!form.phone.trim() || !form.password) {
      setError("Anh chị nhập số điện thoại và mật khẩu ban đầu giúp em ạ.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const created = await api.post<UserResponse>("/api/v1/auth/users", {
        phone: form.phone.trim(),
        full_name: form.full_name.trim() || null,
        password: form.password,
        role: "user",
      } satisfies CreateUserRequest);
      setUsers((prev) => (prev ? [...prev, created] : [created]));
      setNote(
        `Đã tạo tài khoản cho ${created.full_name ?? created.phone}. Mật khẩu ban đầu là ${form.password} — anh chị đọc cho khách ghi nhớ ngay ạ.`,
      );
      setForm({ phone: "", full_name: "", password: "" });
      setCreating(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Tạo tài khoản không được ạ.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <AdminShell>
      <h1 className="cust__title">Khách hàng</h1>

      {error && (
        <p role="alert" className="alert alert--danger">
          {error}
        </p>
      )}
      {note && <p className="cust__note">{note}</p>}

      {users === null && !error && <p className="cust__loading">Đang xem danh sách…</p>}

      {creating ? (
        <section className="cust__form panel">
          <Field
            label="Số điện thoại"
            inputMode="numeric"
            value={form.phone}
            onChange={(e) => setForm({ ...form, phone: e.target.value })}
          />
          <Field
            label="Tên khách"
            value={form.full_name}
            onChange={(e) => setForm({ ...form, full_name: e.target.value })}
          />
          <Field
            label="Mật khẩu ban đầu"
            hint="Đọc mật khẩu này cho khách ngay — hệ thống không gửi tin nhắn được."
            value={form.password}
            onChange={(e) => setForm({ ...form, password: e.target.value })}
          />
          <Button loading={busy} onClick={() => void createUser()}>
            Lưu khách mới
          </Button>
          <div className="cust__gap" />
          <Button variant="ghost" onClick={() => setCreating(false)}>
            Thôi, để sau
          </Button>
        </section>
      ) : (
        <Button onClick={() => setCreating(true)}>Tạo tài khoản</Button>
      )}

      <div className="cust__search">
        <Field
          label="Tìm theo số điện thoại"
          hint="Gõ vài số cuối cũng được, hoặc gõ tên khách."
          inputMode="numeric"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
      </div>

      {users !== null && shown.length === 0 && (
        <p className="cust__empty">Không tìm thấy khách nào ạ.</p>
      )}

      {shown.map((user) => (
        <article key={user.id} className="cust__card">
          <p className="cust__name">{user.full_name ?? "Khách"}</p>
          <p className="cust__phone">{user.phone}</p>
          <Link
            to={`/chu-tiem/khach/${user.id}/dat-lich`}
            className="btn btn--soft btn--full cust__book"
          >
            Đặt lịch hộ
          </Link>
        </article>
      ))}
    </AdminShell>
  );
}
```

Replace `frontend/src/screens/BookForCustomer.tsx` (replacing `<div className="screen">` with `<AdminShell>` while keeping the sub-route `"← Về danh sách khách"` link):

```tsx
import { useCallback, useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { AdminShell } from "../components/AdminShell";
import { Button } from "../components/Button";
import { Field } from "../components/Field";
import { api, ApiError } from "../lib/api";
import type { AppointmentCreateRequest, AppointmentResponse } from "../lib/api";
import { todayInVn } from "../hooks/useAdminFeed";
import { formatViTime } from "../lib/viDate";
import "./BookForCustomer.css";

interface FreeSlotsResponse {
  slots: string[];
}

export function BookForCustomer() {
  const { userId = "" } = useParams();
  const [day, setDay] = useState(todayInVn());
  const [slots, setSlots] = useState<string[] | null>(null);
  const [selectedSlot, setSelectedSlot] = useState<string | null>(null);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);

  const loadSlots = useCallback(async (whichDay: string) => {
    try {
      const data = await api.get<FreeSlotsResponse>(
        `/api/v1/appointments/free-slots/${whichDay}`,
      );
      setSlots(data.slots);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Không xem được giờ trống ạ.");
      setSlots([]);
    }
  }, []);

  useEffect(() => {
    void loadSlots(day);
  }, [day, loadSlots]);

  function changeDay(value: string) {
    setDay(value);
    setSelectedSlot(null);
    setSuccess(null);
    setError(null);
  }

  async function submit() {
    if (!selectedSlot) return;
    setBusy(true);
    setError(null);
    setSuccess(null);
    try {
      const body: AppointmentCreateRequest = {
        start_at: selectedSlot,
        note: note.trim() || null,
        for_user_id: userId,
      };
      const created = await api.post<AppointmentResponse>(
        "/api/v1/appointments",
        body,
      );
      setSuccess(`Đã đặt lịch lúc ${formatViTime(created.start_at)}.`);
      setSelectedSlot(null);
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        setError(err.message);
        setSelectedSlot(null);
        setSlots(null);
        void loadSlots(day);
      } else {
        setError(err instanceof Error ? err.message : "Đặt lịch không được ạ.");
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <AdminShell>
      <Link to="/chu-tiem/khach" className="book__back">
        ← Về danh sách khách
      </Link>
      <h1 className="book__title">Đặt lịch hộ</h1>

      {error && (
        <p role="alert" className="alert alert--danger">
          {error}
        </p>
      )}
      {success && <p className="book__success">{success}</p>}

      <Field
        label="Ngày"
        type="date"
        value={day}
        onChange={(e) => changeDay(e.target.value)}
      />

      <p className="book__section">Giờ trống</p>
      {slots === null && <p className="book__loading">Đang xem giờ trống…</p>}
      {slots !== null && slots.length === 0 && (
        <p className="book__empty">Hôm đó không còn giờ trống ạ.</p>
      )}
      {slots !== null && slots.length > 0 && (
        <div className="book__slots">
          {slots.map((slot) => (
            <button
              key={slot}
              type="button"
              className={`book__slot${selectedSlot === slot ? " book__slot--selected" : ""}`}
              aria-pressed={selectedSlot === slot}
              onClick={() => setSelectedSlot(slot)}
            >
              {formatViTime(slot)}
            </button>
          ))}
        </div>
      )}

      <Field
        label="Làm gì"
        hint="Vd: làm nail, gội đầu, uốn tóc…"
        value={note}
        onChange={(e) => setNote(e.target.value)}
      />

      <Button loading={busy} disabled={!selectedSlot} onClick={() => void submit()}>
        Đặt lịch
      </Button>
    </AdminShell>
  );
}
```

Replace `frontend/src/screens/ShopHoursScreen.tsx` (removing unused `Link` import, removing redundant `"← Về bảng điều khiển"`, and replacing **BOTH** `<div className="screen">` returns — early loading/error return AND main return — with `<AdminShell>`):

```tsx
import { useEffect, useState } from "react";
import { AdminShell } from "../components/AdminShell";
import { Button } from "../components/Button";
import { Field } from "../components/Field";
import { api } from "../lib/api";
import type { ShopHours } from "../lib/api";
import "./ShopHoursScreen.css";

const DAYS = ["Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy", "Chủ Nhật"];

export function ShopHoursScreen() {
  const [hours, setHours] = useState<ShopHours | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api
      .get<ShopHours>("/api/v1/shop/hours")
      .then((h) => setHours(h))
      .catch((err) => setError(err instanceof Error ? err.message : "Không xem được giờ ạ."));
  }, []);

  function toggleDay(index: number) {
    if (!hours) return;
    const closed = new Set(hours.closed_days);
    if (closed.has(index)) closed.delete(index);
    else closed.add(index);
    setSaved(false);
    setHours({ ...hours, closed_days: [...closed].sort((a, b) => a - b) });
  }

  async function save() {
    if (!hours) return;
    setBusy(true);
    setError(null);
    try {
      setHours(await api.put<ShopHours>("/api/v1/shop/hours", hours));
      setSaved(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Lưu không được ạ.");
    } finally {
      setBusy(false);
    }
  }

  if (!hours) {
    return (
      <AdminShell>
        {error ? (
          <p role="alert" className="alert alert--danger">
            {error}
          </p>
        ) : (
          <p className="shop-hours__loading">Đang xem…</p>
        )}
      </AdminShell>
    );
  }

  return (
    <AdminShell>
      <h1 className="shop-hours__title">Giờ mở cửa</h1>

      {error && (
        <p role="alert" className="alert alert--danger">
          {error}
        </p>
      )}
      {saved && <p className="shop-hours__saved">Đã lưu ạ.</p>}

      <Field
        label="Mở cửa"
        type="time"
        value={hours.open_time}
        onChange={(e) => {
          setSaved(false);
          setHours({ ...hours, open_time: e.target.value });
        }}
      />
      <Field
        label="Đóng cửa"
        type="time"
        value={hours.close_time}
        onChange={(e) => {
          setSaved(false);
          setHours({ ...hours, close_time: e.target.value });
        }}
      />

      <p className="shop-hours__section">Ngày nghỉ</p>
      {DAYS.map((label, index) => (
        <label key={label} className="shop-hours__day">
          <input
            type="checkbox"
            className="shop-hours__checkbox"
            checked={hours.closed_days.includes(index)}
            onChange={() => toggleDay(index)}
          />
          <span>{label}</span>
        </label>
      ))}

      <div className="shop-hours__save">
        <Button loading={busy} onClick={() => void save()}>
          Lưu
        </Button>
      </div>
    </AdminShell>
  );
}
```

Update `frontend/src/App.tsx` to wrap the 4 admin routes in `<Route element={<RequireAuth role="admin"><AdminShellProvider /></RequireAuth>}>`:

```tsx
// Add import in frontend/src/App.tsx:
import { AdminShellProvider } from "./components/AdminShell";

// Replace the four `/chu-tiem*` <Route> blocks with:
          <Route
            element={
              <RequireAuth role="admin">
                <AdminShellProvider />
              </RequireAuth>
            }
          >
            <Route path="/chu-tiem" element={<AdminDashboard />} />
            <Route path="/chu-tiem/khach" element={<CustomersScreen />} />
            <Route path="/chu-tiem/khach/:userId/dat-lich" element={<BookForCustomer />} />
            <Route path="/chu-tiem/gio-mo-cua" element={<ShopHoursScreen />} />
          </Route>
```

- [ ] **Step 2: Update all 5 Admin CSS files (`BusySwitch.css`, `MonthlyCustomerStats.css`, `CustomersScreen.css`, `BookForCustomer.css`, `ShopHoursScreen.css`)**

Write `frontend/src/components/BusySwitch.css`:

```css
.switch {
  padding: var(--s4) var(--s3);
  border-radius: var(--r-lg);
  border: 1px solid var(--color-border);
  background: var(--color-surface);
  box-shadow: var(--shadow-sm);
  margin-bottom: var(--s4);
  text-align: center;
}
.switch--busy {
  background: var(--color-warn-weak);
  border-color: var(--color-warn);
}
.switch--free {
  background: var(--color-accent-weak);
  border-color: var(--color-accent);
}
.switch__state {
  font-size: 30px;
  font-weight: 800;
  margin-bottom: var(--s1);
}
.switch__count {
  font-size: 20px;
  color: var(--color-fg-muted);
  margin-bottom: var(--s3);
}
.switch__ask {
  font-size: 19px;
  font-weight: 600;
  margin-bottom: var(--s2);
}
.switch__grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: var(--s2);
  margin-bottom: var(--s2);
}
```

Write `frontend/src/components/MonthlyCustomerStats.css`:

```css
/* Bar chart thuần CSS cho "Khách theo tháng" */

.stats {
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: var(--r-lg);
  padding: var(--s3);
  margin-bottom: var(--s4);
  box-shadow: var(--shadow-sm);
}

.stats__title {
  font-size: 23px;
  font-weight: 800;
  margin-bottom: var(--s1);
  color: var(--color-fg);
}

.stats__hint {
  font-size: 16.5px;
  color: var(--color-fg-muted);
  margin-bottom: var(--s3);
}

.stats__list {
  list-style: none;
  padding: 0;
  margin: 0;
  display: flex;
  flex-direction: column;
  gap: var(--s2);
}

.stats__row {
  display: grid;
  grid-template-columns: 64px 1fr 44px;
  align-items: center;
  gap: var(--s2);
  min-height: 36px;
}

.stats__month {
  font-size: 16.5px;
  color: var(--color-fg);
  white-space: nowrap;
}

.stats__bar-cell {
  position: relative;
  height: 20px;
  background: var(--color-primary-weak);
  border-radius: var(--r-pill);
  overflow: hidden;
}

.stats__bar {
  display: block;
  height: 100%;
  background: var(--color-primary);
  border-radius: var(--r-pill);
  min-width: 2px;
}

.stats__count {
  font-size: 16.5px;
  font-weight: 700;
  color: var(--color-fg);
  text-align: right;
  white-space: nowrap;
}

@media (max-width: 360px) {
  .stats__row {
    grid-template-columns: 56px 1fr 40px;
  }
}
```

Write `frontend/src/screens/CustomersScreen.css`:

```css
.cust__title {
  font-size: 28px;
  font-weight: 800;
  margin: 0 0 var(--s3);
}
.cust__note {
  font-size: 19px;
  background: var(--color-accent-weak);
  border: 1px solid var(--color-accent);
  color: var(--color-accent);
  border-radius: var(--r);
  padding: var(--s3);
  margin-bottom: var(--s3);
}
.cust__loading {
  font-size: 19px;
  margin-bottom: var(--s3);
}
.cust__form {
  margin-bottom: var(--s4);
  display: grid;
  gap: var(--s2);
}
.cust__gap {
  height: var(--s1);
}
.cust__search {
  margin-top: var(--s4);
}
.cust__empty {
  font-size: 20px;
  color: var(--color-fg-muted);
}
.cust__card {
  position: relative;
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: var(--r-lg);
  padding: var(--s3);
  margin-bottom: var(--s3);
  box-shadow: var(--shadow-sm);
}
.cust__name {
  font-size: 21px;
  font-weight: 700;
}
.cust__phone {
  font-size: 19px;
  color: var(--color-fg-muted);
  margin-top: 4px;
}
.cust__book {
  display: flex;
  align-items: center;
  text-decoration: none;
  margin-top: var(--s2);
}
```

Write `frontend/src/screens/BookForCustomer.css` (using `box-shadow: inset 0 0 0 1px var(--color-primary)` on `.book__slot--selected` so border width stays `1px` with zero 1px layout shift):

```css
.book__back {
  display: inline-flex;
  align-items: center;
  min-height: 48px;
  font-size: 18px;
  font-weight: 700;
  color: var(--color-primary);
  text-decoration: none;
}
.book__back:hover {
  text-decoration: underline;
}
.book__title {
  font-size: 28px;
  font-weight: 800;
  margin: var(--s1) 0 var(--s3);
}
.book__section {
  font-size: 20px;
  font-weight: 700;
  margin: var(--s4) 0 var(--s2);
}
.book__loading {
  font-size: 19px;
}
.book__empty {
  font-size: 20px;
  color: var(--color-fg-muted);
}
.book__slots {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: var(--s2);
  margin-bottom: var(--s4);
}
.book__slot {
  min-height: var(--tap);
  font-family: inherit;
  font-size: 20px;
  font-weight: 600;
  border: 1px solid var(--color-border);
  border-radius: var(--r);
  background: var(--color-surface);
  color: var(--color-fg);
  box-shadow: var(--shadow-sm);
  cursor: pointer;
  transition: background 0.14s ease, border-color 0.14s ease, color 0.14s ease;
}
.book__slot:hover {
  background: var(--color-pill-bg);
}
.book__slot--selected {
  border-color: var(--color-primary);
  box-shadow: inset 0 0 0 1px var(--color-primary);
  background: var(--color-primary-weak);
  color: var(--color-primary);
  font-weight: 700;
}
.book__success {
  font-size: 19px;
  background: var(--color-accent-weak);
  border: 1px solid var(--color-accent);
  color: var(--color-accent);
  border-radius: var(--r);
  padding: var(--s3);
  margin-bottom: var(--s3);
}
```

Write `frontend/src/screens/ShopHoursScreen.css` (tactile `56px` rounded card rows for each weekday checkbox):

```css
.shop-hours__title {
  font-size: 28px;
  font-weight: 800;
  margin: 0 0 var(--s3);
}
.shop-hours__loading {
  font-size: 19px;
}
/* "Đã lưu" là chữ trên nền accent-weak + viền accent — không chỉ đổi màu. */
.shop-hours__saved {
  font-size: 19px;
  background: var(--color-accent-weak);
  border: 1px solid var(--color-accent);
  color: var(--color-accent);
  border-radius: var(--r);
  padding: var(--s3);
  margin-bottom: var(--s3);
}
.shop-hours__section {
  font-size: 20px;
  font-weight: 700;
  margin: var(--s4) 0 var(--s2);
}
.shop-hours__day {
  display: flex;
  align-items: center;
  gap: var(--s2);
  min-height: var(--tap);
  padding: 0 var(--s3);
  margin-bottom: var(--s1);
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: var(--r);
  box-shadow: var(--shadow-sm);
  font-size: 19px;
  font-weight: 600;
  cursor: pointer;
  transition: background 0.14s ease, border-color 0.14s ease;
}
.shop-hours__day:hover {
  background: var(--color-pill-bg);
}
.shop-hours__day:has(.shop-hours__checkbox:checked) {
  background: var(--color-primary-weak);
  border-color: var(--color-primary);
  color: var(--color-primary);
}
.shop-hours__checkbox {
  width: 24px;
  height: 24px;
  accent-color: var(--color-primary);
  cursor: pointer;
}
.shop-hours__save {
  margin-top: var(--s4);
}
```

- [ ] **Step 3: Run ALL Admin tests to verify they pass**

Run:
```bash
PATH="$HOME/.nvm/versions/node/v24.23.0/bin:$PATH" npm --prefix frontend test -- src/screens/AdminDashboard.test.tsx src/screens/CustomersScreen.test.tsx src/screens/BookForCustomer.test.tsx src/screens/ShopHoursScreen.test.tsx src/components/MonthlyCustomerStats.test.tsx
```
Expected: All 5 test files PASS.

- [ ] **Step 4: Commit Task 7**

```bash
git add frontend/src/screens/AdminDashboard.tsx frontend/src/components/BusySwitch.css frontend/src/components/MonthlyCustomerStats.css frontend/src/screens/CustomersScreen.tsx frontend/src/screens/CustomersScreen.css frontend/src/screens/BookForCustomer.tsx frontend/src/screens/BookForCustomer.css frontend/src/screens/ShopHoursScreen.tsx frontend/src/screens/ShopHoursScreen.css frontend/src/App.tsx
git commit -m "feat(admin-ui): unify admin screens in Soft Cloud Blue AdminShell"
```

- [ ] **Step 5: Full Frontend Verification Gate & Clean Diff Check**

Run:
```bash
PATH="$HOME/.nvm/versions/node/v24.23.0/bin:$PATH" npm --prefix frontend test
PATH="$HOME/.nvm/versions/node/v24.23.0/bin:$PATH" npm --prefix frontend run lint
PATH="$HOME/.nvm/versions/node/v24.23.0/bin:$PATH" npm --prefix frontend run build
git diff --stat c3a53a1..HEAD
```
Expected:
- Full Vitest suite: 100% files & tests PASS, 0 failures.
- `oxlint`: 0 errors.
- `tsc -b && vite build`: 0 errors.
- `git diff --stat`: ONLY `frontend/**` and plan/spec docs modified (0 backend `app/**` or `evals/**` changes, 0 unrelated untracked files staged).

- [ ] **Step 6: Real Browser Visual Inspection (Desktop `1280×800` & Mobile `390×844`)**

Start `npm --prefix frontend run dev` (or `vite preview`) locally and visually verify via browser inspection at `1280×800` and `390×844`:
- Soft Cloud Blue Light Mode rendering (no dark mode, no glaring pure white canvas)
- Framed `#FAFBFD` LLM bubbles + `#1D4E89` user bubbles
- Zero voice/mic icon in composer; auto-expanding 1–4 row textarea
- Smooth 6px thin custom scrollbars on sidebar and chat stream
- Single-DOM `ConfirmButtons`: inline on Desktop, sticky Bottom Sheet on Mobile
- Admin Desktop `280px` sidebar with dedicated `Đăng xuất` footer (zero header overflow)
- Zero horizontal overflow, visible 3px `:focus-visible` rings, solid high-contrast disabled states, and 56px touch targets.
