# Phase 1: Design Tokens, Custom Scrollbars & Base Primitives

> **Index:** [2026-12-07-full-ui-refactor.md](../2026-12-07-full-ui-refactor.md) · **Spec:** [2026-12-07-full-ui-refactor-design.md](../../specs/2026-12-07-full-ui-refactor-design.md)
> **Depends on:** None (can start immediately) · **Unlocks:** Phase 2, Phase 3, Phase 4, Phase 5

**Phase Goal:** Establish the Soft Cloud Blue Light Mode token system (`color-scheme: light`, 6px thin custom scrollbars, `DESIGN.md`), remove unused Vite starter CSS, and ship the unified SVG `Icons`, standalone `BotAvatar.css`, `useConversationDays` hook, and refreshed base primitives (`Button`, `Field`, `BottomNav`, `ShopStatusCard`).

**Phase Exit Gate:**
```bash
PATH="$HOME/.nvm/versions/node/v24.23.0/bin:$PATH" npm --prefix frontend test -- \
  src/styles/tokens.test.ts \
  src/hooks/useConversationDays.test.ts \
  src/components/Button.test.tsx \
  src/components/BottomNav.test.tsx \
  src/components/ShopStatusCard.test.tsx
```

---

### Task 1: Soft Cloud Blue Design Tokens, Custom Thin Scrollbars & `DESIGN.md`

**Files:**
- Modify: `frontend/src/styles/tokens.css:1-54`
- Test: `frontend/src/styles/tokens.test.ts:1-59`
- Modify: `frontend/index.html:1-14`
- Create: `frontend/DESIGN.md`
- Delete: `frontend/src/App.css`, `frontend/src/index.css` (unused Vite starter files; `index.css` contains a stale `prefers-color-scheme: dark` block)

**Interfaces:**
- Produces: CSS custom properties `--color-primary`, `--color-primary-hover`, `--color-primary-weak`, `--color-primary-weak-hover`, `--color-accent`, `--color-accent-dot`, `--color-accent-weak`, `--color-warn`, `--color-warn-weak`, `--color-danger`, `--color-danger-weak`, `--color-bg`, `--color-canvas`, `--color-surface`, `--color-bot-bg`, `--color-pill-bg`, `--color-fg`, `--color-fg-muted`, `--color-border`, `--color-border-strong`, `--r`, `--r-lg`, `--r-bubble`, `--r-pill`, `--shadow-sm`, `--shadow-md`, `--shadow-sheet`, plus `.scroll-soft` utility class in `frontend/src/styles/tokens.css`.

- [ ] **Step 1: Extend `frontend/src/styles/tokens.test.ts` with failing checks for the Soft Cloud Blue tokens and custom thin scrollbars**

Add these tests inside `describe("bảng màu", ...)` in `frontend/src/styles/tokens.test.ts`:

```ts
  it("các cặp màu trên nền yếu (weak) và bong bóng bot đều đạt tối thiểu 4.5:1", () => {
    expect(contrast(readVar("--color-primary"), readVar("--color-primary-weak"))).toBeGreaterThanOrEqual(4.5);
    expect(contrast(readVar("--color-accent"), readVar("--color-accent-weak"))).toBeGreaterThanOrEqual(4.5);
    expect(contrast(readVar("--color-warn"), readVar("--color-warn-weak"))).toBeGreaterThanOrEqual(4.5);
    expect(contrast(readVar("--color-danger"), readVar("--color-danger-weak"))).toBeGreaterThanOrEqual(4.5);
    expect(contrast(readVar("--color-fg"), readVar("--color-bot-bg"))).toBeGreaterThanOrEqual(4.5);
    expect(contrast(readVar("--color-fg-muted"), readVar("--color-pill-bg"))).toBeGreaterThanOrEqual(4.5);
  });

  it("có quy tắc thanh cuộn mỏng .scroll-soft", () => {
    expect(css).toContain(".scroll-soft");
    expect(css).toContain("scrollbar-width: thin");
  });

  it("khóa Light Mode thuần (không dùng dark mode)", () => {
    expect(css).toContain("color-scheme: light");
    expect(css.toLowerCase()).not.toContain("prefers-color-scheme: dark");
  });
```

- [ ] **Step 2: Run `tokens.test.ts` to verify the new tests fail**

Run:
```bash
PATH="$HOME/.nvm/versions/node/v24.23.0/bin:$PATH" npm --prefix frontend test -- src/styles/tokens.test.ts
```
Expected: FAIL — `Không tìm thấy biến --color-warn trong tokens.css` and `.scroll-soft` missing.

- [ ] **Step 3: Replace `frontend/src/styles/tokens.css` with Soft Cloud Blue Light Mode tokens & custom thin scrollbars**

Write `frontend/src/styles/tokens.css`:

```css
@import url("https://fonts.googleapis.com/css2?family=Be+Vietnam+Pro:wght@400;500;600;700;800&display=swap");

:root {
  color-scheme: light;

  /* Bảng màu Soft Cloud Blue (Light Mode dịu mắt, không chói trắng, không dark mode).
     Mọi cặp màu đều đã kiểm tự động đạt WCAG AA/AAA trong tokens.test.ts. */
  --color-primary: #1d4e89;          /* 8.39:1 trên #fff · 6.71:1 trên primary-weak */
  --color-primary-hover: #163c6b;    /* 11.09:1 */
  --color-primary-weak: #dce7f5;
  --color-primary-weak-hover: #cadbf0;

  --color-accent: #1e6f43;           /* 6.16:1 trên #fff · 5.17:1 trên accent-weak */
  --color-accent-dot: #2e9b56;       /* chấm online kiểu Messenger trên avatar */
  --color-accent-weak: #dfefe5;

  --color-warn: #9a3412;             /* 7.31:1 trên #fff · 6.11:1 trên warn-weak */
  --color-warn-weak: #f8e8dc;

  --color-danger: #b42318;           /* 6.57:1 trên #fff · 5.35:1 trên danger-weak */
  --color-danger-weak: #f9e3e1;

  --color-bg: #e9edf2;               /* nền trang xám mây dịu mắt */
  --color-canvas: #eceff3;           /* nền vùng chat dịu mắt */
  --color-surface: #f7f8fa;          /* thanh đỉnh, sidebar, thẻ nổi dịu mắt */
  --color-bot-bg: #fafbfd;           /* khung phản hồi LLM nổi sạch trên canvas */
  --color-pill-bg: #e3e7ee;          /* ô nhập bo tròn & nút phụ trung tính */

  --color-fg: #111827;               /* 17.74:1 trên #fff · 17.13:1 trên bot-bg */
  --color-fg-muted: #4b5563;         /* 7.56:1 trên #fff · 6.09:1 trên pill-bg */
  --color-border: #d4dbe3;
  --color-border-strong: #bcc6d2;

  --tap: 56px;                       /* chiều cao tối thiểu mọi vùng chạm chính */
  --r: 14px;
  --r-lg: 18px;
  --r-bubble: 20px;
  --r-pill: 999px;

  --s1: 8px;
  --s2: 12px;
  --s3: 16px;
  --s4: 24px;
  --s5: 32px;

  --shadow-sm: 0 1px 3px rgba(17, 24, 39, 0.08);
  --shadow-md: 0 6px 20px -4px rgba(17, 24, 39, 0.10);
  --shadow-sheet: 0 -10px 28px rgba(17, 24, 39, 0.14);
}

* {
  box-sizing: border-box;
  margin: 0;
  padding: 0;
}

html,
body {
  scrollbar-width: thin;
  scrollbar-color: var(--color-border-strong) transparent;
}

html::-webkit-scrollbar,
body::-webkit-scrollbar {
  width: 6px;
  height: 6px;
}

html::-webkit-scrollbar-track,
body::-webkit-scrollbar-track {
  background: transparent;
}

html::-webkit-scrollbar-thumb,
body::-webkit-scrollbar-thumb {
  background: var(--color-border-strong);
  border-radius: var(--r-pill);
}

body {
  font-family: "Be Vietnam Pro", system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  font-size: 19px;
  line-height: 1.55;
  font-variant-numeric: tabular-nums;
  background: var(--color-bg);
  color: var(--color-fg);
  caret-color: var(--color-primary);
  -webkit-font-smoothing: antialiased;
}

::selection {
  background: var(--color-primary-weak);
  color: var(--color-primary);
}

:focus-visible {
  outline: 3px solid var(--color-fg);
  outline-offset: 2px;
}

@media (prefers-reduced-motion: reduce) {
  *,
  *::before,
  *::after {
    animation-duration: 0.01ms !important;
    animation-iteration-count: 1 !important;
    transition-duration: 0.01ms !important;
  }
}

/* Thanh cuộn mảnh bo tròn theo bảng màu cho sidebar và khung chat. */
.scroll-soft {
  scrollbar-width: thin;
  scrollbar-color: transparent transparent;
  scrollbar-gutter: stable;
}
.scroll-soft:hover {
  scrollbar-color: var(--color-border-strong) transparent;
}
.scroll-soft::-webkit-scrollbar {
  width: 6px;
  height: 6px;
}
.scroll-soft::-webkit-scrollbar-track {
  background: transparent;
}
.scroll-soft::-webkit-scrollbar-thumb {
  background: transparent;
  border-radius: var(--r-pill);
}
.scroll-soft:hover::-webkit-scrollbar-thumb {
  background: var(--color-border-strong);
}
.scroll-soft::-webkit-scrollbar-thumb:hover {
  background: var(--color-fg-muted);
}

.screen {
  padding: var(--s4) var(--s3) var(--s5);
  max-width: 760px;
  margin: 0 auto;
  width: 100%;
}
.screen--narrow {
  max-width: 460px;
}

.panel {
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: var(--r-lg);
  padding: var(--s3);
  box-shadow: var(--shadow-sm);
}

.alert {
  padding: var(--s2) var(--s3);
  border-radius: var(--r);
  font-size: 19px;
  margin-bottom: var(--s3);
  border: 1px solid transparent;
}
.alert--danger {
  background: var(--color-danger-weak);
  border-color: var(--color-danger);
  color: var(--color-danger);
}
.alert--warn {
  background: var(--color-warn-weak);
  border-color: var(--color-warn);
  color: var(--color-warn);
}
.alert--ok {
  background: var(--color-accent-weak);
  border-color: var(--color-accent);
  color: var(--color-accent);
}
```

- [ ] **Step 4: Update `frontend/index.html`, delete unused Vite starter CSS, and create `frontend/DESIGN.md`**

Update `frontend/index.html` to declare Light Mode explicitly (`color-scheme` + `theme-color`) so mobile OS dark mode never auto-inverts native form controls or surfaces:

```html
<!doctype html>
<html lang="vi">
  <head>
    <meta charset="UTF-8" />
    <link rel="icon" type="image/png" sizes="32x32" href="/favicon-32.png" />
    <link rel="apple-touch-icon" href="/apple-touch-icon.png" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <meta name="color-scheme" content="light" />
    <meta name="theme-color" content="#F7F8FA" />
    <title>Salona · Tiệm Nail &amp; Tóc</title>
  </head>
  <body>
    <div id="root"></div>
    <script type="module" src="/src/main.tsx"></script>
  </body>
</html>
```

Remove the unimported Vite starter files:
```bash
git rm frontend/src/App.css frontend/src/index.css
```

Write `frontend/DESIGN.md`:

```markdown
# Salona Booking — Design System (`DESIGN.md`)

## Visual Direction
- **Mode:** Operate (mobile-first Vietnamese nail & hair salon booking chat app serving elderly customers and salon owners).
- **Architecture:** Facebook Messenger–inspired Light Mode (NO dark mode, NO voice/mic input).
  - Desktop (`>= 960px`): Single-DOM 2-column layout (`312px` left sidebar + centered `720px` chat stage).
  - Mobile (`< 960px`): Compact top header with online-dot Salona avatar, framed chat bubbles, bottom-sheet confirmation slip during Composer Lock, text-only pill composer, always-visible bottom navigation.

## Palette — Soft Cloud Blue (WCAG AA/AAA)
- Primary: `#1D4E89` (`--color-primary`, 8.39:1), hover `#163C6B`, weak `#DCE7F5` (6.71:1)
- Accent / Open: `#1E6F43` (`--color-accent`, 6.16:1), dot `#2E9B56`, weak `#DFEFE5` (5.17:1)
- Warn / Busy: `#9A3412` (`--color-warn`, 7.31:1), weak `#F8E8DC` (6.11:1)
- Danger / Cancel: `#B42318` (`--color-danger`, 6.57:1), weak `#F9E3E1` (5.35:1)
- Surfaces: `--color-bg: #E9EDF2`, `--color-canvas: #ECEFF3`, `--color-surface: #F7F8FA`, `--color-bot-bg: #FAFBFD`, `--color-pill-bg: #E3E7EE`
- Ink & Borders: `--color-fg: #111827` (17.74:1), `--color-fg-muted: #4B5563` (7.56:1), `--color-border: #D4DBE3`, `--color-border-strong: #BCC6D2`

## Hard Invariants
- Base body `19px`, `line-height: 1.55`, `font-variant-numeric: tabular-nums`.
- Minimum touch target `--tap: 56px` on primary actions and navigation tabs.
- Framed LLM response bubbles (`--color-bot-bg` + `1px solid --color-border`) on `--color-canvas`; solid `--color-primary` user bubbles.
- Thin 6px custom scrollbars (`.scroll-soft`) with transparent tracks and `scrollbar-gutter: stable`.
- Fixed wall-clock milestones (`"Xong lúc ..."`, `"Giữ đến ..."`), never minute countdowns.
- Always-visible input labels, keyboard `:focus-visible`, `prefers-reduced-motion`, zero hidden hamburger menus.
```

- [ ] **Step 5: Run `tokens.test.ts` and commit Task 1**

Run:
```bash
PATH="$HOME/.nvm/versions/node/v24.23.0/bin:$PATH" npm --prefix frontend test -- src/styles/tokens.test.ts
```
Expected: All tests in `tokens.test.ts` PASS.

Commit:
```bash
git add frontend/src/styles/tokens.css frontend/src/styles/tokens.test.ts frontend/index.html frontend/DESIGN.md
git commit -m "style(tokens): adopt Soft Cloud Blue Light Mode tokens, thin scrollbars, and DESIGN.md"
```

---

### Task 2: Internal SVG Icons, `useConversationDays` Hook & Base Primitives

**Files:**
- Create: `frontend/src/components/Icons.tsx`
- Create: `frontend/src/components/BotAvatar.css`
- Create: `frontend/src/hooks/useConversationDays.ts`
- Test: `frontend/src/hooks/useConversationDays.test.ts`
- Modify: `frontend/src/components/BotAvatar.tsx`
- Modify: `frontend/src/components/Button.tsx`, `frontend/src/components/Button.css`
- Modify: `frontend/src/components/Field.css`
- Modify: `frontend/src/components/BottomNav.tsx`, `frontend/src/components/BottomNav.css`
- Modify: `frontend/src/components/ShopStatusCard.tsx`, `frontend/src/components/ShopStatusCard.css`

**Interfaces:**
- Produces:
  - `Icons.tsx`: `ChatIcon`, `CalendarIcon`, `HistoryIcon`, `CheckIcon`, `ClockIcon`, `CloseIcon`, `LockIcon`, `SendIcon`, `StoreIcon`, `UsersIcon`, `PhoneIcon`, `LogoutIcon` (all accept `{ size?: number }`, render `<svg aria-hidden="true">`).
  - `useConversationDays(enabled?: boolean): { days: DaySummary[]; loading: boolean }` where `DaySummary = { day: string; message_count: number; preview: string }`.
  - `BotAvatar({ className?: string; size?: number; statusDot?: "free" | "busy" | null })` — default `statusDot={null}` preserves existing `<img>` output for `MessageBubble.test.tsx`; when `statusDot` is set, wraps `<img>` in `.avatar-wrap` with `.avatar-dot` / `.avatar-dot--busy`.
  - `ShopStatusCard({ status, loading, compact?: boolean })` — `compact={false}` default preserves card layout; `compact={true}` renders concise single-line Messenger header status.

- [ ] **Step 1: Write failing unit tests for `useConversationDays` in `frontend/src/hooks/useConversationDays.test.ts`**

```ts
import { renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useConversationDays } from "./useConversationDays";

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("useConversationDays", () => {
  it("loads day summaries when enabled", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        json: async () => ({
          days: [{ day: "2026-12-02", message_count: 4, preview: "hỏi giá cắt tóc" }],
        }),
      }),
    );
    const { result } = renderHook(() => useConversationDays(true));
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.days).toEqual([
      { day: "2026-12-02", message_count: 4, preview: "hỏi giá cắt tóc" },
    ]);
  });

  it("degrades silently to empty array on network error or malformed payload", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("offline")));
    const { result } = renderHook(() => useConversationDays(true));
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.days).toEqual([]);
  });

  it("does not fetch when disabled", () => {
    const fetchSpy = vi.fn();
    vi.stubGlobal("fetch", fetchSpy);
    const { result } = renderHook(() => useConversationDays(false));
    expect(fetchSpy).not.toHaveBeenCalled();
    expect(result.current.days).toEqual([]);
    expect(result.current.loading).toBe(false);
  });
});
```

- [ ] **Step 2: Run the new test to verify it fails**

Run:
```bash
PATH="$HOME/.nvm/versions/node/v24.23.0/bin:$PATH" npm --prefix frontend test -- src/hooks/useConversationDays.test.ts
```
Expected: FAIL — cannot resolve `./useConversationDays`.

- [ ] **Step 3: Create `frontend/src/hooks/useConversationDays.ts` and `frontend/src/components/Icons.tsx`**

Write `frontend/src/hooks/useConversationDays.ts`:

```ts
import { useEffect, useState } from "react";
import { api } from "../lib/api";

export interface DaySummary {
  day: string;
  message_count: number;
  preview: string;
}

interface DayListResponse {
  days?: DaySummary[];
}

/**
 * Tải danh sách các ngày đã trò chuyện cho Sidebar desktop (chỉ đọc).
 * Lỗi mạng hoặc payload không hợp lệ hạ cấp êm về danh sách rỗng để không
 * bao giờ chặn màn hình chat hay lịch hẹn đang mở.
 */
export function useConversationDays(enabled = true) {
  const [days, setDays] = useState<DaySummary[]>([]);
  const [loading, setLoading] = useState(enabled);

  useEffect(() => {
    if (!enabled) {
      setLoading(false);
      return;
    }
    let cancelled = false;
    setLoading(true);
    api
      .get<DayListResponse>("/api/v1/conversations/days")
      .then((res) => {
        if (!cancelled) {
          setDays(Array.isArray(res?.days) ? res.days : []);
        }
      })
      .catch(() => {
        if (!cancelled) setDays([]);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [enabled]);

  return { days, loading };
}
```

Write `frontend/src/components/Icons.tsx`:

```tsx
interface IconProps {
  size?: number;
}

const strokeBase = {
  fill: "none",
  stroke: "currentColor",
  strokeWidth: 2,
  strokeLinecap: "round" as const,
  strokeLinejoin: "round" as const,
};

export function ChatIcon({ size = 21 }: IconProps) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
      <path d="M12 2C6.48 2 2 6.14 2 11.25c0 2.9 1.44 5.49 3.7 7.18V22l3.36-1.85c.93.26 1.92.4 2.94.4 5.52 0 10-4.14 10-9.3C22 6.14 17.52 2 12 2z" />
    </svg>
  );
}

export function CalendarIcon({ size = 20 }: IconProps) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" {...strokeBase} aria-hidden="true">
      <rect x="3" y="4" width="18" height="18" rx="3" />
      <path d="M16 2v4M8 2v4M3 10h18" />
    </svg>
  );
}

export function HistoryIcon({ size = 18 }: IconProps) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" {...strokeBase} aria-hidden="true">
      <circle cx="12" cy="12" r="9" />
      <path d="M12 7v5l3 2" />
    </svg>
  );
}

export function ClockIcon({ size = 17 }: IconProps) {
  return <HistoryIcon size={size} />;
}

export function CheckIcon({ size = 19 }: IconProps) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      {...strokeBase}
      strokeWidth={2.5}
      aria-hidden="true"
    >
      <path d="M20 6L9 17l-5-5" />
    </svg>
  );
}

export function CloseIcon({ size = 17 }: IconProps) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      {...strokeBase}
      strokeWidth={2.2}
      aria-hidden="true"
    >
      <path d="M18 6L6 18M6 6l12 12" />
    </svg>
  );
}

export function LockIcon({ size = 18 }: IconProps) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" {...strokeBase} aria-hidden="true">
      <rect x="5" y="11" width="14" height="10" rx="2.5" />
      <path d="M8 11V7a4 4 0 0 1 8 0v4" />
    </svg>
  );
}

export function SendIcon({ size = 19 }: IconProps) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
      <path d="M2.01 21L23 12 2.01 3 2 10l15 2-15 2z" />
    </svg>
  );
}

export function StoreIcon({ size = 20 }: IconProps) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" {...strokeBase} aria-hidden="true">
      <path d="M3 9l1.5-5h15L21 9" />
      <path d="M4 9v11h16V9" />
      <path d="M9 20v-6h6v6" />
    </svg>
  );
}

export function UsersIcon({ size = 20 }: IconProps) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" {...strokeBase} aria-hidden="true">
      <circle cx="9" cy="7" r="4" />
      <path d="M2 21c0-3.8 3.2-6 7-6s7 2.2 7 6" />
      <path d="M16 3.5a3.5 3.5 0 0 1 0 7M22 21c0-2.8-1.6-4.8-4-5.5" />
    </svg>
  );
}

export function PhoneIcon({ size = 20 }: IconProps) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" {...strokeBase} aria-hidden="true">
      <path d="M22 16.92v3a2 2 0 0 1-2.18 2 19.8 19.8 0 0 1-8.63-3.07 19.5 19.5 0 0 1-6-6 19.8 19.8 0 0 1-3.07-8.67A2 2 0 0 1 4.11 2h3a2 2 0 0 1 2 1.72c.12.96.36 1.9.7 2.81a2 2 0 0 1-.45 2.11L8.09 9.91a16 16 0 0 0 6 6l1.27-1.27a2 2 0 0 1 2.11-.45c.91.34 1.85.58 2.81.7A2 2 0 0 1 22 16.92z" />
    </svg>
  );
}

export function LogoutIcon({ size = 18 }: IconProps) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" {...strokeBase} aria-hidden="true">
      <path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4" />
      <path d="M16 17l5-5-5-5M21 12H9" />
    </svg>
  );
}
```

- [ ] **Step 4: Create `BotAvatar.css` and update `BotAvatar.tsx`, `Button.{tsx,css}`, `Field.css`, `BottomNav.{tsx,css}`, `ShopStatusCard.{tsx,css}`**

Create `frontend/src/components/BotAvatar.css` (owning `.avatar` and `.avatar-wrap`/`.avatar-dot` so non-chat routes like `MyAppointmentsScreen` and `AdminShell` always render circular avatars without depending on `MessageBubble.css`):

```css
.avatar {
  width: 44px;
  height: 44px;
  border-radius: 50%;
  border: 1px solid var(--color-border);
  background: var(--color-surface);
  object-fit: cover;
  flex-shrink: 0;
}

.avatar-wrap {
  position: relative;
  display: inline-flex;
  flex-shrink: 0;
}

.avatar-dot {
  position: absolute;
  right: 0;
  bottom: 0;
  width: 12px;
  height: 12px;
  border-radius: 50%;
  background: var(--color-accent-dot);
  border: 2.5px solid var(--color-surface);
}

.avatar-dot--busy {
  background: var(--color-warn);
}
```

Update `frontend/src/components/BotAvatar.tsx`:

```tsx
import "./BotAvatar.css";

interface BotAvatarProps {
  className?: string;
  size?: number;
  statusDot?: "free" | "busy" | null;
}

export function BotAvatar({ className = "avatar", size = 44, statusDot = null }: BotAvatarProps) {
  const img = (
    <img
      className={className}
      src="/brand/salona-avatar.png"
      alt=""
      aria-hidden="true"
      width={size}
      height={size}
      style={size !== 44 ? { width: size, height: size } : undefined}
      loading="lazy"
      decoding="async"
    />
  );

  if (!statusDot) return img;

  return (
    <span className="avatar-wrap" aria-hidden="true">
      {img}
      <span className={`avatar-dot${statusDot === "busy" ? " avatar-dot--busy" : ""}`} />
    </span>
  );
}
```

Update `frontend/src/components/Button.tsx` (allow optional `className` forwarding so screens/cards can compose cleanly without duplicating styles) and `frontend/src/components/Button.css`:

```tsx
import type { ButtonHTMLAttributes, ReactNode } from "react";
import "./Button.css";

type Variant = "primary" | "accent" | "danger" | "ghost" | "soft" | "subtle";

interface Props extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: Variant;
  fullWidth?: boolean;
  loading?: boolean;
  children: ReactNode;
}

export function Button({
  variant = "primary",
  fullWidth = true,
  loading = false,
  disabled,
  className,
  children,
  ...rest
}: Props) {
  const classes = [
    "btn",
    `btn--${variant}`,
    fullWidth ? "btn--full" : "",
    className ?? "",
  ]
    .filter(Boolean)
    .join(" ");

  return (
    <button
      className={classes}
      disabled={disabled || loading}
      aria-busy={loading || undefined}
      {...rest}
    >
      {loading ? "Đang xử lý…" : children}
    </button>
  );
}
```

```css
/* frontend/src/components/Button.css */
.btn {
  min-height: var(--tap);
  padding: 0 var(--s4);
  border: 1px solid transparent;
  border-radius: 12px;
  font-family: inherit;
  font-size: 19px;
  font-weight: 700;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  transition: background 0.14s ease, border-color 0.14s ease, color 0.14s ease;
}
.btn--full {
  width: 100%;
}
.btn:disabled {
  background: var(--color-pill-bg);
  color: var(--color-fg-muted);
  border-color: var(--color-border);
  cursor: not-allowed;
}

.btn--primary {
  background: var(--color-primary);
  color: #fff;
}
.btn--primary:hover:not(:disabled) {
  background: var(--color-primary-hover);
}
.btn--accent {
  background: var(--color-accent);
  color: #fff;
}
.btn--accent:hover:not(:disabled) {
  filter: brightness(0.92);
}
.btn--danger {
  background: var(--color-danger);
  color: #fff;
}
.btn--danger:hover:not(:disabled) {
  filter: brightness(0.92);
}
.btn--ghost {
  background: var(--color-surface);
  color: var(--color-primary);
  border-color: var(--color-primary);
}
.btn--ghost:hover:not(:disabled) {
  background: var(--color-primary-weak);
}
.btn--soft {
  background: var(--color-primary-weak);
  color: var(--color-primary);
}
.btn--soft:hover:not(:disabled) {
  background: var(--color-primary-weak-hover);
}
.btn--subtle {
  background: var(--color-pill-bg);
  color: var(--color-fg);
}
.btn--subtle:hover:not(:disabled) {
  background: var(--color-danger-weak);
  color: var(--color-danger);
}
```

Update `frontend/src/components/Field.css`:

```css
.field {
  margin-bottom: var(--s3);
}
.field__label {
  display: block;
  font-size: 17px;
  font-weight: 700;
  color: var(--color-fg);
  margin-bottom: 6px;
}
.field__input {
  width: 100%;
  min-height: var(--tap);
  padding: 0 var(--s3);
  font-family: inherit;
  font-size: 19px;
  color: var(--color-fg);
  background: var(--color-pill-bg);
  border: 1.5px solid var(--color-border-strong);
  border-radius: 12px;
  transition: border-color 0.14s ease, background 0.14s ease;
}
.field__input:focus {
  border-color: var(--color-primary);
  background: var(--color-bot-bg);
}
.field__input:focus-visible {
  outline: 3px solid var(--color-fg);
  outline-offset: 2px;
}
.field__hint {
  font-size: 16px;
  color: var(--color-fg-muted);
  margin-top: 6px;
}
```

Update `frontend/src/components/BottomNav.tsx` and `frontend/src/components/BottomNav.css`:

```tsx
import { NavLink } from "react-router-dom";
import { CalendarIcon, ChatIcon } from "./Icons";
import "./BottomNav.css";

export function BottomNav() {
  return (
    <nav className="bottomnav" aria-label="Điều hướng chính">
      <NavLink to="/" end className={({ isActive }) => (isActive ? "bn bn--on" : "bn")}>
        <ChatIcon size={21} />
        <span>Nhắn tin</span>
      </NavLink>
      <NavLink
        to="/lich-cua-toi"
        className={({ isActive }) => (isActive ? "bn bn--on" : "bn")}
      >
        <CalendarIcon size={20} />
        <span>Lịch của tôi</span>
      </NavLink>
    </nav>
  );
}
```

```css
/* frontend/src/components/BottomNav.css */
.bottomnav {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 6px;
  background: var(--color-surface);
  border-top: 1px solid var(--color-border);
  padding: 6px var(--s2) calc(6px + env(safe-area-inset-bottom));
}
.bn {
  min-height: var(--tap);
  border-radius: 12px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 3px;
  font-size: 15px;
  font-weight: 600;
  text-decoration: none;
  color: var(--color-fg-muted);
  transition: background 0.14s ease, color 0.14s ease;
}
.bn:hover {
  background: var(--color-pill-bg);
}
.bn--on {
  color: var(--color-primary);
  background: var(--color-primary-weak);
  font-weight: 700;
}
```

Update `frontend/src/components/ShopStatusCard.tsx` (add optional `compact?: boolean` prop while keeping exact Vietnamese status copy) and `frontend/src/components/ShopStatusCard.css`:

```tsx
import type { ShopStatus } from "../hooks/useShopStatus";
import { formatViTime } from "../lib/viDate";
import "./ShopStatusCard.css";

function normalizeUtcIso(value: string): string {
  return /Z$|[+-]\d{2}:?\d{2}$/i.test(value) ? value : `${value}Z`;
}

export function ShopStatusCard({
  status,
  loading,
  compact = false,
}: {
  status: ShopStatus | null;
  loading: boolean;
  compact?: boolean;
}) {
  const modeClass = compact ? " shopcard--compact" : "";

  if (loading || !status) {
    return <div className={`shopcard shopcard--loading${modeClass}`}>Đang xem tiệm…</div>;
  }

  const busy = status.is_busy;
  return (
    <div className={`shopcard ${busy ? "shopcard--busy" : "shopcard--free"}${modeClass}`}>
      <span className="shopcard__dot" aria-hidden="true" />
      <div className="shopcard__text">
        <strong className="shopcard__title">
          {busy ? "Chủ tiệm đang bận" : "Chủ tiệm đang rảnh"}
        </strong>
        {busy && status.busy_until && (
          <p className="shopcard__sub">
            Xong lúc <strong>{formatViTime(normalizeUtcIso(status.busy_until))}</strong>
          </p>
        )}
      </div>
    </div>
  );
}
```

```css
/* frontend/src/components/ShopStatusCard.css */
.shopcard {
  display: flex;
  align-items: center;
  gap: var(--s2);
  padding: 10px var(--s3);
  border-radius: var(--r);
  border: 1px solid var(--color-border);
  background: var(--color-surface);
}
.shopcard__dot {
  width: 11px;
  height: 11px;
  border-radius: 50%;
  flex: none;
}
.shopcard--free {
  background: var(--color-accent-weak);
  border-color: var(--color-accent);
  color: var(--color-accent);
}
.shopcard--free .shopcard__dot {
  background: var(--color-accent-dot);
}
.shopcard--busy {
  background: var(--color-warn-weak);
  border-color: var(--color-warn);
  color: var(--color-warn);
}
.shopcard--busy .shopcard__dot {
  background: var(--color-warn);
}
.shopcard__title {
  display: block;
  font-size: 16px;
  font-weight: 700;
  line-height: 1.25;
}
.shopcard__sub {
  font-size: 15px;
  color: var(--color-fg);
  margin-top: 2px;
}
.shopcard--loading {
  color: var(--color-fg-muted);
  font-size: 15px;
}

/* Compact inline variant used inside Messenger top bar */
.shopcard--compact {
  padding: 0;
  border: none;
  background: transparent;
  gap: 6px;
}
.shopcard--compact .shopcard__dot {
  display: none;
}
.shopcard--compact .shopcard__text {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 6px;
}
.shopcard--compact .shopcard__title {
  font-size: 15px;
  font-weight: 600;
}
.shopcard--compact .shopcard__sub {
  font-size: 14.5px;
  margin-top: 0;
  color: var(--color-fg-muted);
}
```

- [ ] **Step 5: Run component & hook tests to verify Task 2 passes**

Run:
```bash
PATH="$HOME/.nvm/versions/node/v24.23.0/bin:$PATH" npm --prefix frontend test -- src/hooks/useConversationDays.test.ts src/components/Button.test.tsx src/components/BottomNav.test.tsx src/components/ShopStatusCard.test.tsx
```
Expected: All 4 test files PASS.

- [ ] **Step 6: Commit Task 2**

```bash
git add frontend/src/components/Icons.tsx frontend/src/components/BotAvatar.css frontend/src/hooks/useConversationDays.ts frontend/src/hooks/useConversationDays.test.ts frontend/src/components/BotAvatar.tsx frontend/src/components/Button.tsx frontend/src/components/Button.css frontend/src/components/Field.css frontend/src/components/BottomNav.tsx frontend/src/components/BottomNav.css frontend/src/components/ShopStatusCard.tsx frontend/src/components/ShopStatusCard.css
git commit -m "feat(ui): add Icons, useConversationDays hook, and Soft Cloud Blue base primitives"
```
