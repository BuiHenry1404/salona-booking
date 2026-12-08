# Salona Booking — Full UI Refactor Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Refactor the entire Salona Booking frontend (all 9 screens + 11 UI components + tokens) into a Facebook Messenger–inspired **Soft Cloud Blue** Light Mode interface with framed LLM response bubbles, Messenger Business confirmation cards (docking as a Mobile Bottom Sheet during Composer Lock), Single-DOM responsive Desktop/Mobile shells, custom thin scrollbars, and a clean text-only composer (removing voice/mic input).

**Architecture:** Replace ad-hoc `.screen` wrappers with two pure presentational Single-DOM CSS Grid Areas shells (`CustomerShell` and `AdminShell`, breakpoint `960px`) backed by soft non-glaring Light Mode design tokens (`tokens.css` + `frontend/DESIGN.md`) and a lightweight internal `Icons.tsx` SVG library. Zero backend changes, zero business-logic hook/auth/socket rewrites, and zero third-party UI/icon/chart packages.

**Tech Stack:** React 18, TypeScript 6, React Router 7, Vite 8, Vitest 4 + Testing Library, `oxlint`, Node `v24.23.0`.

## Global Constraints

- **Spec authority:** `docs/superpowers/specs/2026-12-07-full-ui-refactor-design.md` (v2.0, `c3a53a1`).
- **Light Mode only (NO dark mode):** Committed Soft Cloud Blue palette (`#E9EDF2` bg, `#ECEFF3` canvas, `#F7F8FA` surface, `#FAFBFD` bot bubble, `#E3E7EE` pill bg, `#1D4E89` primary, `#1E6F43` accent, `#9A3412` warn, `#B42318` danger, `#111827` fg, `#4B5563` fg-muted, `#D4DBE3` border, `#BCC6D2` border-strong).
- **NO voice / mic input:** Remove mic button and `useSpeechInput` from `ChatScreen.tsx`; delete dead `frontend/src/hooks/useSpeechInput.ts` and `frontend/src/hooks/useSpeechInput.test.ts`.
- **Single-DOM CSS Grid Areas:** `CustomerShell` and `AdminShell` render ONE DOM instance per landmark/component (zero duplicated `ShopStatusCard`, `BottomNav`, or `<nav>` links) and accept explicit optional props (no internal `useAuth()` calls that crash isolated screen tests, no surprise `fetch()` calls that collide with `mockFetch` stubs).
- **WCAG AA/AAA & Elderly Accessibility (`tokens.test.ts`):** All core colors `>= 4.5:1` on `#FFFFFF` and on their paired weak surfaces; base `body` `font-size: 19px`; `--tap: 56px`; visible `<label>` on inputs; visible `:focus-visible`; `prefers-reduced-motion`; fixed wall-clock milestones (`"Xong lúc ..."`, `"Giữ đến ..."`) — NEVER minute countdowns; NO hidden mobile hamburger menus.
- **Zero backend changes:** Never touch `app/**` or `evals/**`. `BookingInterrupt.value` remains `{ type, proposal_id, kind, summary, expires_at, actions }`.
- **Node runtime:** Always run frontend commands with `PATH="$HOME/.nvm/versions/node/v24.23.0/bin:$PATH"`.
- **Workspace hygiene:** Never stage unrelated pre-existing uncommitted docs/scripts (`CONTEXT.md`, `README.md`, `docs/brand/README.md`, etc.).

---

## File Structure

| Task | Files Created / Modified / Deleted | Responsibility |
|---|---|---|
| **Task 1** | Modify: `frontend/src/styles/tokens.css`, `frontend/src/styles/tokens.test.ts`, `frontend/index.html` · Create: `frontend/DESIGN.md` · Delete: `frontend/src/App.css`, `frontend/src/index.css` | Soft Cloud Blue Light Mode tokens (`color-scheme: light`), typography/shadow/radius tokens, `.scroll-soft` & root thin custom scrollbars, WCAG contrast + no-dark-mode tests, `DESIGN.md`, remove unused Vite starter CSS. |
| **Task 2** | Create: `frontend/src/components/Icons.tsx`, `frontend/src/components/BotAvatar.css`, `frontend/src/hooks/useConversationDays.ts`, `frontend/src/hooks/useConversationDays.test.ts` · Modify: `BotAvatar.tsx`, `Button.{tsx,css}`, `Field.css`, `BottomNav.{tsx,css}`, `ShopStatusCard.{tsx,css}` | Unified 2px SVG icons (no mic), safe history-days hook, standalone `BotAvatar` styles + online dot, high-contrast solid disabled buttons, `:focus-visible`-safe `Field`, SVG `BottomNav`, compact `ShopStatusCard`. |
| **Task 3** | Create: `frontend/src/components/CustomerShell.{tsx,css,test.tsx}`, `frontend/src/components/AdminShell.{tsx,css,test.tsx}` | Single-DOM CSS Grid Areas responsive shells (`< 960px` Mobile ↔ `>= 960px` Desktop Messenger 2-column sidebar) + optional `CustomerShellProvider` / `AdminShellProvider` contexts for seamless route continuity without breaking isolated screen tests. |
| **Task 4** | Modify: `MessageBubble.{tsx,css}`, `ToolProgress.{tsx,css,test.tsx}`, `ConfirmButtons.{tsx,css,test.tsx}` | Framed `#FAFBFD` LLM response bubbles, solid `#1D4E89` user bubbles, pill `ToolProgress` with SVG status markers & updated tests, Messenger Business confirmation card with `"Giữ đến ..."` wall-clock expiry. |
| **Task 5** | Modify: `ChatScreen.{tsx,css,test.tsx}` · Delete: `frontend/src/hooks/useSpeechInput.ts`, `frontend/src/hooks/useSpeechInput.test.ts` | Messenger `ChatScreen` in `CustomerShell`, Quick-Reply empty state, single-DOM `ConfirmButtons` (inline Desktop / sticky Bottom Sheet Mobile), auto-expanding 1–4 row text-only pill composer (zero voice/mic). |
| **Task 6** | Modify: `LoginScreen.{tsx,test.tsx}`, `AppointmentCard.css`, `MyAppointmentsScreen.tsx`, `ChatHistoryScreen.tsx`, `PastChatScreen.tsx`, `App.tsx` · Create: `LoginScreen.css` | Facebook-style elevated Login card with official `salona-logo.png`, soft-cloud `AppointmentCard`, Customer screens wrapped in `CustomerShell` + `CustomerShellProvider` in `App.tsx`. |
| **Task 7** | Modify: `AdminDashboard.tsx`, `BusySwitch.css`, `MonthlyCustomerStats.css`, `CustomersScreen.{tsx,css}`, `BookForCustomer.{tsx,css}`, `ShopHoursScreen.{tsx,css}`, `App.tsx` | Admin screens unified in `AdminShell` + `AdminShellProvider` in `App.tsx`, Soft Cloud Blue admin cards/charts/tactile weekday rows/slots, full test/lint/build/browser verification gate. |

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

---

### Task 4: Framed Chat Primitives (`MessageBubble`, `ToolProgress`, `ConfirmButtons`)

**Files:**
- Modify: `frontend/src/components/MessageBubble.tsx`, `frontend/src/components/MessageBubble.css`
- Modify: `frontend/src/components/ToolProgress.tsx`, `frontend/src/components/ToolProgress.css`, `frontend/src/components/ToolProgress.test.tsx`
- Modify: `frontend/src/components/ConfirmButtons.tsx`, `frontend/src/components/ConfirmButtons.css`
- Test: `frontend/src/components/ConfirmButtons.test.tsx`

**Interfaces:**
- Consumes: `BookingInterrupt` (`kind`, `summary`, `expires_at`, `actions`), `formatViTime` from `../lib/viDate`, `Icons` (`CheckIcon`, `ClockIcon`, `CloseIcon`), `Button` (`primary`, `danger`, `soft`, `subtle`), `BotAvatar`.
- Produces:
  - Framed `#FAFBFD` LLM bubble (`1px solid var(--color-border)`, `--shadow-sm`) + solid `#1D4E89` user bubble (`border-radius: 20px 20px 6px 20px`).
  - Compact pill-style `ToolProgress`.
  - Messenger Business Confirmation Card (`ConfirmButtons`) with optional `asSheet?: boolean`, wall-clock `"Giữ đến ..."` note when active, keeping `btn--full` and exact server action labels (`button.textContent === label`).

- [ ] **Step 1: Add failing tests in `ConfirmButtons.test.tsx` and update `ToolProgress.test.tsx` for SVG status icons**

Append inside `describe("ConfirmButtons", ...)` in `frontend/src/components/ConfirmButtons.test.tsx`:

```tsx
  it("shows kind title and wall-clock expiry milestone without countdown minutes", () => {
    render(<ConfirmButtons interrupt={booking} onConfirm={vi.fn()} expired={false} />);
    expect(screen.getByText("Đề xuất đặt lịch")).toBeInTheDocument();
    expect(screen.getByText(/giữ đến/i)).toBeInTheDocument();
    expect(screen.queryByText(/còn .* phút/i)).not.toBeInTheDocument();
  });
```

Update the two icon-assertion tests in `frontend/src/components/ToolProgress.test.tsx` (`lines 23-42`, replacing raw `"✓"` / `"✕"` text checks with SVG marker checks so replacing characters with crisp SVG icons stays strictly tested):

```tsx
  it("xong thành công: dấu tích SVG, dòng GIỮ LẠI trên màn hình", () => {
    const steps: ToolStep[] = [
      { name: "find_free_slots", label: "Đã xem lịch trống", done: true, ok: true },
    ];
    render(<ToolProgress steps={steps} />);

    expect(screen.getByText("Đã xem lịch trống")).toBeInTheDocument();
    expect(document.querySelector(".tool--done")).not.toBeNull();
    expect(document.querySelector('.tool__mark[data-icon="check"] svg')).not.toBeNull();
    expect(document.querySelector(".tool__spin")).toBeNull();
  });

  it("xong nhưng lỗi: dấu ✕ SVG chứ không phải dấu tích", () => {
    const steps: ToolStep[] = [
      { name: "find_free_slots", label: "Đã xem lịch trống", done: true, ok: false },
    ];
    render(<ToolProgress steps={steps} />);

    expect(document.querySelector(".tool--failed")).not.toBeNull();
    expect(document.querySelector('.tool__mark[data-icon="close"] svg')).not.toBeNull();
    expect(document.querySelector('.tool__mark[data-icon="check"]')).toBeNull();
  });
```

- [ ] **Step 2: Run `ConfirmButtons.test.tsx` and `ToolProgress.test.tsx` to verify the new tests fail**

Run:
```bash
PATH="$HOME/.nvm/versions/node/v24.23.0/bin:$PATH" npm --prefix frontend test -- src/components/ConfirmButtons.test.tsx src/components/ToolProgress.test.tsx
```
Expected: FAIL — `Đề xuất đặt lịch` and `[data-icon="check"] svg` not found yet.

- [ ] **Step 3: Update `MessageBubble.{tsx,css}`, `ToolProgress.{tsx,css}`, and `ConfirmButtons.{tsx,css}`**

Update `frontend/src/components/MessageBubble.tsx` (keep exact props & `BotAvatar` at `36px`) and `frontend/src/components/MessageBubble.css`:

```tsx
import { BotAvatar } from "./BotAvatar";
import "./MessageBubble.css";

export interface MessageBubbleProps {
  role: "user" | "bot";
  text: string;
  pending?: boolean;
}

export function MessageBubble({ role, text, pending }: MessageBubbleProps) {
  return (
    <div className={role === "bot" ? "bubble__wrap bubble__wrap--bot" : "bubble__wrap bubble__wrap--me"}>
      {role === "bot" && <BotAvatar size={36} />}
      <p className={role === "user" ? "bubble bubble--me" : "bubble bubble--bot"}>{text}</p>
      {pending && <p className="bubble__pending">Đang gửi lại…</p>}
    </div>
  );
}
```

```css
/* frontend/src/components/MessageBubble.css */
.bubble__wrap {
  display: flex;
  flex-direction: column;
  margin-bottom: var(--s2);
}

.bubble__wrap--me {
  align-items: flex-end;
}

.bubble__wrap--bot {
  display: grid;
  grid-template-columns: 36px minmax(0, 1fr);
  gap: 10px;
  align-items: end;
}

.bubble__wrap--bot .bubble__pending {
  grid-column: 1 / -1;
}

.bubble {
  padding: 12px 16px;
  font-size: 19px;
  line-height: 1.5;
  white-space: pre-wrap;
  overflow-wrap: break-word;
}

/* Khách: xanh Messenger trầm, góc dưới phải bo gọn kiểu Messenger */
.bubble--me {
  max-width: 82%;
  background: var(--color-primary);
  color: #fff;
  border-radius: var(--r-bubble) var(--r-bubble) 6px var(--r-bubble);
}

/* Salona / LLM: khung nổi dịu mắt #FAFBFD với viền mảnh 1px và bóng nhẹ */
.bubble--bot {
  justify-self: start;
  max-width: 100%;
  background: var(--color-bot-bg);
  color: var(--color-fg);
  border: 1px solid var(--color-border);
  border-radius: var(--r-bubble) var(--r-bubble) var(--r-bubble) 6px;
  box-shadow: var(--shadow-sm);
}

.bubble__pending {
  text-align: right;
  font-size: 15.5px;
  color: var(--color-fg-muted);
  margin-top: 4px;
}
```

Update `frontend/src/components/ToolProgress.tsx` and `frontend/src/components/ToolProgress.css`:

```tsx
import type { ToolStep } from "../hooks/useAgentStream";
import { CheckIcon, CloseIcon } from "./Icons";
import "./ToolProgress.css";

export function ToolProgress({ steps }: { steps: ToolStep[] }) {
  if (steps.length === 0) return null;
  return (
    <ul className="tools" aria-live="polite">
      {steps.map((step, index) => (
        <li
          key={`${step.name}-${index}`}
          className={step.done ? (step.ok ? "tool tool--done" : "tool tool--failed") : "tool"}
        >
          <span
            className="tool__mark"
            aria-hidden="true"
            data-icon={step.done ? (step.ok ? "check" : "close") : "spin"}
          >
            {step.done ? (
              step.ok ? <CheckIcon size={15} /> : <CloseIcon size={15} />
            ) : (
              <span className="tool__spin" />
            )}
          </span>
          <span>{step.label}</span>
        </li>
      ))}
    </ul>
  );
}
```

```css
/* frontend/src/components/ToolProgress.css */
.tools {
  list-style: none;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin: var(--s1) 0 var(--s2);
  padding-left: 46px;
}
.tool {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  font-size: 14.5px;
  font-weight: 600;
  color: var(--color-fg-muted);
  background: var(--color-pill-bg);
  border-radius: var(--r-pill);
  padding: 5px 12px;
}
.tool--done {
  background: var(--color-accent-weak);
  color: var(--color-accent);
}
.tool--failed {
  background: var(--color-danger-weak);
  color: var(--color-danger);
}
.tool__mark {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: none;
}
.tool__spin {
  display: inline-block;
  width: 14px;
  height: 14px;
  border: 2.5px solid var(--color-border-strong);
  border-top-color: var(--color-primary);
  border-radius: 50%;
  animation: tool-spin 0.9s linear infinite;
}
@keyframes tool-spin {
  to {
    transform: rotate(360deg);
  }
}
```

Update `frontend/src/components/ConfirmButtons.tsx` and `frontend/src/components/ConfirmButtons.css`:

```tsx
import type { BookingInterrupt, ProposalAction } from "../hooks/useAgentStream";
import { formatViTime } from "../lib/viDate";
import { Button } from "./Button";
import { CheckIcon, ClockIcon, CloseIcon } from "./Icons";
import "./ConfirmButtons.css";

const KIND_TITLES: Record<BookingInterrupt["value"]["kind"], string> = {
  book: "Đề xuất đặt lịch",
  move: "Đề xuất dời lịch",
  cancel: "Đề xuất huỷ lịch",
};

function actionIcon(action: ProposalAction) {
  if (action === "approve") return <CheckIcon size={19} />;
  if (action === "change_time") return <ClockIcon size={17} />;
  return <CloseIcon size={17} />;
}

export function ConfirmButtons({
  interrupt,
  onConfirm,
  expired,
  offline = false,
  disabled = false,
  asSheet = false,
}: {
  interrupt: BookingInterrupt;
  onConfirm: (action: ProposalAction) => void;
  expired: boolean;
  offline?: boolean;
  disabled?: boolean;
  asSheet?: boolean;
}) {
  const { summary, kind, actions, expires_at } = interrupt.value;
  const blocked = expired || offline || disabled;
  const approveStyle = kind === "cancel" ? "danger" : "primary";
  const hasValidExpiry = Number.isFinite(Date.parse(expires_at));

  const primaryActions = actions.filter((a) => a.action === "approve");
  const secondaryActions = actions.filter((a) => a.action !== "approve");

  return (
    <div
      className={`confirm${asSheet ? " confirm--sheet" : ""}`}
      role="group"
      aria-label="Xác nhận đề xuất"
    >
      {asSheet && <div className="confirm__handle" aria-hidden="true" />}

      <div className="confirm__head">
        <span className="confirm__kind">{KIND_TITLES[kind]}</span>
        {!expired && !offline && hasValidExpiry && (
          <span className="confirm__until">Giữ đến {formatViTime(expires_at)}</span>
        )}
      </div>

      <div className="confirm__body">
        {expired ? (
          <p className="confirm__msg confirm__msg--expired" role="status">
            Đề xuất đã hết hạn, anh chị nhắn lại giúp em
          </p>
        ) : offline ? (
          <p className="confirm__msg confirm__msg--expired" role="status">
            Đang mất mạng, anh chị chờ chút rồi bấm lại nhé
          </p>
        ) : (
          <p className="confirm__msg">{summary}</p>
        )}

        <div className="confirm__col">
          {primaryActions.map(({ action, label }) => (
            <Button
              key={action}
              type="button"
              variant={approveStyle}
              disabled={blocked}
              onClick={() => onConfirm(action)}
            >
              {actionIcon(action)}
              {label}
            </Button>
          ))}

          {secondaryActions.length > 0 && (
            <div className="confirm__pair">
              {secondaryActions.map(({ action, label }) => (
                <Button
                  key={action}
                  type="button"
                  variant={action === "change_time" ? "soft" : "subtle"}
                  disabled={blocked}
                  onClick={() => onConfirm(action)}
                >
                  {actionIcon(action)}
                  {label}
                </Button>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
```

```css
/* frontend/src/components/ConfirmButtons.css */
.confirm {
  margin: var(--s2) 0 var(--s2) 46px;
  max-width: 420px;
  background: var(--color-surface);
  border: 1px solid var(--color-border-strong);
  border-radius: var(--r-lg);
  box-shadow: var(--shadow-md);
  overflow: hidden;
}

.confirm__handle {
  display: none;
}

.confirm__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--s1);
  padding: 10px var(--s3);
  background: var(--color-bot-bg);
  border-bottom: 1px solid var(--color-border);
}

.confirm__kind {
  font-size: 15px;
  font-weight: 700;
  color: var(--color-primary);
}

.confirm__until {
  font-size: 14px;
  font-weight: 600;
  color: var(--color-fg-muted);
}

.confirm__body {
  padding: 14px var(--s3) var(--s3);
  display: flex;
  flex-direction: column;
  gap: var(--s2);
}

.confirm__msg {
  font-size: 20px;
  font-weight: 700;
  line-height: 1.38;
  color: var(--color-fg);
}

.confirm__msg--expired {
  font-size: 18px;
  font-weight: 600;
  color: var(--color-fg-muted);
}

.confirm__col {
  display: flex;
  flex-direction: column;
  gap: var(--s1);
}

.confirm__pair {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(0, 1fr));
  gap: var(--s1);
}
.confirm__pair .btn {
  min-height: 52px;
  padding: 8px 10px;
  font-size: 16.5px;
  line-height: 1.25;
  text-align: center;
}

/* On mobile (< 960px), the single ConfirmButtons instance docks cleanly via sticky bottom as a Messenger Bottom Sheet */
@media (max-width: 959px) {
  .confirm--sheet {
    position: sticky;
    bottom: 0;
    z-index: 8;
    margin: auto calc(-1 * var(--s3)) 0;
    max-width: none;
    border: none;
    border-top: 1px solid var(--color-border-strong);
    border-radius: 24px 24px 0 0;
    box-shadow: var(--shadow-sheet);
  }
  .confirm--sheet .confirm__handle {
    display: block;
    width: 40px;
    height: 4px;
    border-radius: var(--r-pill);
    background: var(--color-border-strong);
    margin: 10px auto 6px;
  }
}
```

- [ ] **Step 4: Run chat primitive tests to verify Task 4 passes**

Run:
```bash
PATH="$HOME/.nvm/versions/node/v24.23.0/bin:$PATH" npm --prefix frontend test -- src/components/MessageBubble.test.tsx src/components/ToolProgress.test.tsx src/components/ConfirmButtons.test.tsx
```
Expected: All 3 test files PASS.

- [ ] **Step 5: Commit Task 4**

```bash
git add frontend/src/components/MessageBubble.tsx frontend/src/components/MessageBubble.css frontend/src/components/ToolProgress.tsx frontend/src/components/ToolProgress.css frontend/src/components/ToolProgress.test.tsx frontend/src/components/ConfirmButtons.tsx frontend/src/components/ConfirmButtons.css frontend/src/components/ConfirmButtons.test.tsx
git commit -m "feat(chat-ui): add framed LLM bubbles, pill ToolProgress, and Messenger ConfirmButtons card"
```

---

### Task 5: `ChatScreen` Refactor (Messenger Layout, Quick-Reply Empty State, Bottom Sheet Lock, Text-Only Composer — Remove Voice)

**Files:**
- Modify: `frontend/src/screens/ChatScreen.tsx`
- Modify: `frontend/src/screens/ChatScreen.css`
- Test: `frontend/src/screens/ChatScreen.test.tsx`
- Delete: `frontend/src/hooks/useSpeechInput.ts`
- Delete: `frontend/src/hooks/useSpeechInput.test.ts`

**Interfaces:**
- Consumes: `CustomerShell`, `useConversationDays`, `useAgentStream`, `useShopStatus`, `useAuth`, `MessageBubble`, `ToolProgress`, `ConfirmButtons`, `BotAvatar`, `Icons` (`LockIcon`, `SendIcon`, `PhoneIcon`).
- Produces: Text-only `ChatScreen` with Quick-Reply starter pills on empty state, responsive Mobile Bottom Sheet for active `ConfirmButtons` (`composerLocked`), calm `.confirm-lock-hint` pill replacing the composer form while locked (restoring draft cleanly on unlock), and zero voice/mic references.

- [ ] **Step 1: Update `frontend/src/screens/ChatScreen.test.tsx` to remove voice tests and assert the new text-only + quick-reply + Composer Lock dock behavior**

In `frontend/src/screens/ChatScreen.test.tsx`:
1. Delete the voice mock declarations and `useSpeechInput` mock: `lines 54-60` (`const speech = { ... }`), `lines 62-63` (`speechOnTranscript`), and `lines 68-73` (`vi.mock("../hooks/useSpeechInput", ...)`).
2. Delete the `speech` resets inside `beforeEach`: **`lines 99-103`** (`speech.supported`, `speech.listening`, `speech.stop`, `speech.toggle`, `speechOnTranscript = null`).
3. Add `vi.mock("../hooks/useConversationDays", () => ({ useConversationDays: () => ({ days: [], loading: false }) }));` alongside the other hook mocks.
4. Delete ALL voice-specific `it(...)` tests (preserving tests `29`–`30` at `lines 320-349` and tests `35`+ at `lines 378-455`):
   - `lines 278-318` (tests `23`–`28`: mic rendering, toggle, transcript append)
   - `lines 351-376` (tests `32`–`34`: transcript whitespace/newline append)
   - `lines 502-507` (`"stops active speech capture when composer becomes locked"`)
5. Add a test verifying there is NO voice/mic button rendered and that Quick-Reply starter chips on empty state call `stream.send(...)`:

```tsx
  it("does not render any voice/mic button and sends quick-reply starter prompt on click", async () => {
    renderChat();
    expect(screen.queryByRole("button", { name: /nói thay vì gõ|dừng nói/i })).not.toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole("button", { name: "Sơn gel giá bao nhiêu?" }));
    expect(stream.send).toHaveBeenCalledWith("Sơn gel giá bao nhiêu?");
  });
```

6. Replace **`lines 457-500`** (`"locks textarea, mic, and send buttons..."`) with the Spec §5.1 Composer Lock test using deterministic fake timers (`vi.useFakeTimers()`):

```tsx
  it("replaces composer with lock notice while pending card is unexpired, restores composer with draft on expiry or stale", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-04T09:00:00+07:00"));
    const view = renderChat();

    // Type a draft before a proposal arrives
    fireEvent.change(screen.getByLabelText(/nhắn cho tiệm/i), { target: { value: "đổi giờ" } });

    stream.interrupt = {
      ...booking,
      value: { ...booking.value, expires_at: "2026-12-04T09:00:05+07:00" },
    };
    view.rerender(<MemoryRouter><ChatScreen /></MemoryRouter>);

    expect(screen.queryByLabelText(/nhắn cho tiệm/i)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Gửi" })).not.toBeInTheDocument();
    const lockHint = screen.getByText(/bấm một nút trên thẻ/i);
    expect(lockHint).toBeInTheDocument();
    expect(lockHint.closest("[role='status']")).toBeInTheDocument();

    act(() => {
      vi.advanceTimersByTime(6000);
    });
    const restored = screen.getByLabelText(/nhắn cho tiệm/i) as HTMLTextAreaElement;
    expect(restored).toBeEnabled();
    expect(restored).toHaveValue("đổi giờ");
    expect(screen.getByRole("button", { name: "Gửi" })).toBeEnabled();
    expect(screen.queryByText(/bấm một nút trên thẻ/i)).not.toBeInTheDocument();

    vi.setSystemTime(new Date("2026-12-04T09:00:00+07:00"));
    stream.interrupt = {
      ...booking,
      value: { ...booking.value, expires_at: "2026-12-04T09:00:10+07:00" },
    };
    stream.interruptStale = true;
    view.rerender(<MemoryRouter><ChatScreen /></MemoryRouter>);
    expect(screen.getByLabelText(/nhắn cho tiệm/i)).toBeEnabled();
    expect(screen.queryByText(/bấm một nút trên thẻ/i)).not.toBeInTheDocument();
    vi.useRealTimers();
  });
```

- [ ] **Step 2: Run `ChatScreen.test.tsx` to verify the new tests fail**

Run:
```bash
PATH="$HOME/.nvm/versions/node/v24.23.0/bin:$PATH" npm --prefix frontend test -- src/screens/ChatScreen.test.tsx
```
Expected: FAIL on missing quick-reply starter button and locked composer still rendering textbox/mic.

- [ ] **Step 3: Refactor `frontend/src/screens/ChatScreen.tsx` & `ChatScreen.css`, and delete `useSpeechInput.{ts,test.ts}`**

Write `frontend/src/screens/ChatScreen.tsx`:

```tsx
import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent, KeyboardEvent } from "react";
import { useNavigate } from "react-router-dom";
import { useAuth } from "../auth/AuthContext";
import { BotAvatar } from "../components/BotAvatar";
import { ConfirmButtons } from "../components/ConfirmButtons";
import { CustomerShell } from "../components/CustomerShell";
import { LockIcon, PhoneIcon, SendIcon } from "../components/Icons";
import { MessageBubble } from "../components/MessageBubble";
import { ToolProgress } from "../components/ToolProgress";
import { useAgentStream } from "../hooks/useAgentStream";
import { useConversationDays } from "../hooks/useConversationDays";
import { useShopStatus } from "../hooks/useShopStatus";
import "./ChatScreen.css";

const QUICK_REPLIES = [
  "Đặt sơn gel 9h sáng mai",
  "Sơn gel giá bao nhiêu?",
  "Tiệm mở cửa đến mấy giờ?",
] as const;

export function ChatScreen() {
  const shopPhone = import.meta.env.VITE_SHOP_PHONE ?? "";
  const navigate = useNavigate();
  const {
    messages, steps, phase, connected, offline, failed, interrupt, interruptStale, send, confirm,
  } = useAgentStream();
  const { status, loading } = useShopStatus();
  const { fullName, logout } = useAuth();
  const { days } = useConversationDays(true);
  const [draft, setDraft] = useState("");
  const bottomRef = useRef<HTMLDivElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  const expiresAt = interrupt ? Date.parse(interrupt.value.expires_at) : NaN;
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (!Number.isFinite(expiresAt)) return;
    let timer: ReturnType<typeof setTimeout>;
    const updateExpiry = () => {
      const current = Date.now();
      setNow(current);
      if (current < expiresAt) {
        timer = setTimeout(updateExpiry, Math.min(expiresAt - current, 2_147_483_647));
      }
    };
    updateExpiry();
    return () => clearTimeout(timer);
  }, [expiresAt]);

  const proposalExpired = !(now < expiresAt);
  const composerLocked = Boolean(interrupt) && !proposalExpired && !interruptStale;

  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 112)}px`;
  }, [draft, composerLocked]);

  useEffect(() => {
    const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches;
    bottomRef.current?.scrollIntoView({ behavior: reduce ? "auto" : "smooth" });
  }, [messages, steps, phase, interrupt]);

  const sendDraft = useCallback(() => {
    if (composerLocked) return;
    const text = draft.trim();
    if (!text) return;
    send(text);
    setDraft("");
  }, [composerLocked, draft, send]);

  function onKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      sendDraft();
    }
  }

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    sendDraft();
  }

  const dotState = status ? (status.is_busy ? "busy" : "free") : null;

  return (
    <CustomerShell
      status={status}
      statusLoading={loading}
      days={days}
      fullName={fullName}
      onLogout={() => void logout()}
      hideBottomNav={composerLocked}
    >
      <div className={`chat${composerLocked ? " chat--locked" : ""}`}>
        <main className="chat__log scroll-soft">
          <div className="chat__col">
            {messages.length === 0 && (
              <div className="chat__empty">
                <BotAvatar size={76} statusDot={dotState} />
                <p className="chat__emptytitle">Salona · Tiệm Nail &amp; Tóc</p>
                <p className="chat__hello">
                  Dạ chào {fullName || "anh chị"}. Anh chị muốn đặt lịch giờ nào thì nhắn cho em ạ.
                </p>
                <div className="chat__quick">
                  {QUICK_REPLIES.map((prompt) => (
                    <button
                      key={prompt}
                      type="button"
                      className="chat__qr"
                      onClick={() => send(prompt)}
                    >
                      {prompt}
                    </button>
                  ))}
                  <button
                    type="button"
                    className="chat__qr"
                    onClick={() => navigate("/lich-cua-toi")}
                  >
                    Xem lịch của tôi
                  </button>
                </div>
              </div>
            )}

            {messages.map((m) => (
              <MessageBubble key={m.id} role={m.role} text={m.text} pending={m.pending} />
            ))}

            <ToolProgress steps={steps} />

            {phase === "thinking" && (
              <div className="thinking" role="status">
                <BotAvatar size={36} />
                <span className="thinking__bubble">
                  <span className="sr-only">Con đang đọc tin nhắn ạ</span>
                  <span className="dot" aria-hidden="true" />
                  <span className="dot" aria-hidden="true" />
                  <span className="dot" aria-hidden="true" />
                </span>
              </div>
            )}

            {offline && <p className="alert alert--warn">Mất mạng, đang thử lại…</p>}

            {failed && shopPhone.trim() !== "" && (
              <a className="callbtn" href={`tel:${shopPhone}`}>
                <PhoneIcon size={20} />
                <span>Gọi cho tiệm: {shopPhone}</span>
              </a>
            )}

            {interrupt && (
              <ConfirmButtons
                interrupt={interrupt}
                onConfirm={(action) => confirm(action, interrupt.id)}
                expired={proposalExpired}
                offline={!connected}
                disabled={phase !== "idle" || interruptStale}
                asSheet={composerLocked}
              />
            )}
            <div ref={bottomRef} />
          </div>
        </main>

        <div className={`chat__dock${composerLocked ? " chat__dock--locked" : ""}`}>
          <div className="chat__dockin">
            {composerLocked ? (
              <p className="confirm-lock-hint" role="status">
                <LockIcon size={17} />
                <span>Anh chị bấm một nút trên thẻ để tiếp tục ạ.</span>
              </p>
            ) : (
              <form className="chat__bar" onSubmit={onSubmit}>
                <label className="sr-only" htmlFor="draft">
                  Nhắn cho tiệm
                </label>
                <div className="chat__pill">
                  <textarea
                    ref={textareaRef}
                    id="draft"
                    className="chat__input scroll-soft"
                    rows={1}
                    value={draft}
                    placeholder="Nhắn cho Salona…"
                    onChange={(e) => setDraft(e.target.value)}
                    onKeyDown={onKeyDown}
                  />
                </div>
                <button
                  type="submit"
                  className="chat__send"
                  aria-label="Gửi"
                  disabled={!draft.trim()}
                >
                  <SendIcon size={19} />
                </button>
              </form>
            )}
          </div>
        </div>
      </div>
    </CustomerShell>
  );
}
```

Write `frontend/src/screens/ChatScreen.css`:

```css
.chat {
  display: flex;
  flex-direction: column;
  flex: 1;
  min-height: 0;
  background: var(--color-canvas);
}

.chat__log {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overflow-x: hidden;
  padding: var(--s3) var(--s3) var(--s2);
}

.chat__col {
  max-width: 720px;
  width: 100%;
  min-height: 100%;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
}

/* Empty State kiểu Messenger Profile Header + Quick-Reply Pills */
.chat__empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  padding: var(--s5) var(--s2) var(--s4);
  gap: var(--s2);
}

.chat__emptytitle {
  font-size: 24px;
  font-weight: 800;
  letter-spacing: -0.02em;
  color: var(--color-fg);
}

.chat__hello {
  font-size: 19px;
  color: var(--color-fg-muted);
  max-width: 36ch;
}

.chat__quick {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 10px;
  margin-top: var(--s2);
}

.chat__qr {
  min-height: 48px;
  padding: 8px 18px;
  border-radius: var(--r-pill);
  border: 1.5px solid var(--color-primary);
  background: var(--color-surface);
  color: var(--color-primary);
  font-family: inherit;
  font-size: 16.5px;
  font-weight: 600;
  cursor: pointer;
  transition: background 0.14s ease;
}
.chat__qr:hover {
  background: var(--color-primary-weak);
}

/* Thinking indicator inside a framed bot bubble */
.thinking {
  display: flex;
  align-items: flex-end;
  gap: 10px;
  margin: var(--s1) 0 var(--s2);
}

.thinking__bubble {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 14px 18px;
  background: var(--color-bot-bg);
  border: 1px solid var(--color-border);
  border-radius: var(--r-bubble) var(--r-bubble) var(--r-bubble) 6px;
  box-shadow: var(--shadow-sm);
}

.dot {
  width: 9px;
  height: 9px;
  border-radius: 50%;
  background: var(--color-fg-muted);
  animation: dot-bounce 1.2s infinite;
}
.dot:nth-of-type(3) {
  animation-delay: 0.2s;
}
.dot:nth-of-type(4) {
  animation-delay: 0.4s;
}
@keyframes dot-bounce {
  0%,
  60%,
  100% {
    opacity: 0.35;
  }
  30% {
    opacity: 1;
  }
}

@media (prefers-reduced-motion: reduce) {
  .dot {
    animation: none;
    opacity: 0.6;
  }
}

.callbtn {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  min-height: var(--tap);
  margin: var(--s3) 0;
  padding: 0 var(--s3);
  font-size: 19px;
  font-weight: 700;
  border-radius: var(--r);
  background: var(--color-accent);
  color: #fff;
  text-decoration: none;
}

/* Bottom Composer Dock */
.chat__dock {
  flex-shrink: 0;
  padding: 10px var(--s3) calc(12px + env(safe-area-inset-bottom));
  background: var(--color-surface);
  border-top: 1px solid var(--color-border);
}

@media (max-width: 959px) {
  .chat--locked .chat__log {
    padding-bottom: 0;
  }
  .chat__dock--locked {
    border-top: none;
    padding-top: 6px;
  }
}

.chat__dockin {
  max-width: 720px;
  margin: 0 auto;
}

.chat__bar {
  display: flex;
  align-items: flex-end;
  gap: 10px;
}

.chat__pill {
  flex: 1;
  display: flex;
  align-items: center;
  background: var(--color-pill-bg);
  border: 1.5px solid transparent;
  border-radius: 26px;
  padding: 6px 18px;
  min-height: 50px;
  transition: border-color 0.14s ease, background 0.14s ease;
}
.chat__pill:focus-within {
  border-color: var(--color-primary);
  background: var(--color-bot-bg);
}
.chat__pill:has(.chat__input:focus-visible) {
  outline: 3px solid var(--color-fg);
  outline-offset: 2px;
}

.chat__input {
  width: 100%;
  border: none;
  outline: none;
  background: transparent;
  font-family: inherit;
  font-size: 18.5px;
  line-height: 1.4;
  color: var(--color-fg);
  resize: none;
  overflow-y: auto;
  min-height: 36px;
  max-height: 112px;
  padding: 4px 0;
}
.chat__input::placeholder {
  color: var(--color-fg-muted);
  opacity: 1;
}

.chat__send {
  width: 50px;
  height: 50px;
  border-radius: 50%;
  border: none;
  flex: none;
  background: var(--color-primary);
  color: #fff;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  transition: background 0.14s ease, color 0.14s ease;
}
.chat__send:hover:not(:disabled) {
  background: var(--color-primary-hover);
}
.chat__send:disabled {
  background: var(--color-pill-bg);
  color: var(--color-fg-muted);
  cursor: not-allowed;
}

.confirm-lock-hint {
  min-height: 50px;
  padding: 10px var(--s3);
  border-radius: var(--r-pill);
  background: var(--color-primary-weak);
  color: var(--color-primary);
  font-size: 16.5px;
  font-weight: 700;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  text-align: center;
}

.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0 0 0 0);
  white-space: nowrap;
  border: 0;
}
```

Delete unused voice files:
```bash
git rm frontend/src/hooks/useSpeechInput.ts frontend/src/hooks/useSpeechInput.test.ts
```

- [ ] **Step 4: Run `ChatScreen.test.tsx` and grep check for `useSpeechInput`**

Run:
```bash
PATH="$HOME/.nvm/versions/node/v24.23.0/bin:$PATH" npm --prefix frontend test -- src/screens/ChatScreen.test.tsx
! grep -rn "useSpeechInput" frontend/src/
```
Expected: All `ChatScreen.test.tsx` tests PASS and `grep` finds 0 matches.

- [ ] **Step 5: Commit Task 5**

```bash
git add frontend/src/screens/ChatScreen.tsx frontend/src/screens/ChatScreen.css frontend/src/screens/ChatScreen.test.tsx
git commit -m "feat(chat): refactor ChatScreen to Soft Cloud Blue Messenger layout and remove voice input"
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
