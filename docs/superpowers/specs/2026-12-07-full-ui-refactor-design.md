# Salona Booking — Full UI Refactor Design Spec (v2.0)

- **Date:** 2026-12-07
- **Status:** Approved by User (ready for Implementation Plan)
- **Visual Architecture:** **Facebook Messenger–Inspired Salon Experience** (Desktop 2-column thread list + Mobile 390px single-DOM responsive shell, framed bot bubbles, Messenger Business confirmation card docking as mobile Bottom Sheet, text-only pill composer)
- **Committed Palette:** **Soft Cloud Blue (`Xám Mây & Xanh Trầm`)** — Light Mode only (**NO dark mode**), soft non-glaring surfaces (`#E9EDF2` / `#ECEFF3` / `#F7F8FA` / `#FAFBFD`) + deep calm Messenger blue (`#1D4E89`, **8.39:1 AAA**)
- **Interactive Reference Prototype:** `<artifactDir>/salona-messenger-prototype.html` (Tone #1: Soft Cloud Blue)
- **Scope:** Full frontend visual & layout refactor across **all 9 screens**, **all shared UI primitives**, **two Single-DOM responsive shells** (`CustomerShell` + `AdminShell`), **text-only composer** (removing voice/mic input), **custom thin scrollbars**, and **refreshed design tokens** (`tokens.css` + `frontend/DESIGN.md`). **Zero backend changes; zero business-logic socket/auth/API rewrites.**

---

## 1. Context, Problem & Goals

### Why a Full UI Refactor
The current frontend (`frontend/src/`) was assembled screen-by-screen with ad-hoc `<div className="screen">` wrappers, inline styles, heavy `2px` sky-blue borders (`#cbe3f0`) on every box, a bright clinical blue ground (`#f0f9ff`), unstyled scrollbars, and unused brand assets:
1. **No cohesive App Shell:** Desktop `ChatScreen` stretches edge-to-edge while other screens sit in narrow boxes; conversation history (`/lich-su`) is buried as a raw inline link on `ChatScreen`.
2. **Unfamiliar & cramped mobile chat:** Five stacked horizontal bands (`ShopStatusCard`, `Lịch sử` link, chat log, inline `ConfirmButtons` + unstyled `.confirm-lock-hint`, disabled textarea + unused mic button, `BottomNav`) compete for ~700px of viewport height.
3. **Glare & harsh chrome:** Pure glaring white `#FFFFFF` + bright cyan/blue borders tire elderly eyes, and default OS scrollbars look heavy inside chat panes.
4. **Unused brand assets & unstyled admin/auth screens:** `frontend/public/brand/salona-logo.png` is unused on `LoginScreen`; the 4 Admin screens rely on raw text links and mismatched boxes.

### Goals
- Deliver a **Facebook Messenger–familiar** interface tailored for Vietnamese salon customers (especially elderly cô, chú, bác who already use Messenger daily): zero learning curve, crisp framed LLM response bubbles (`#FAFBFD` on calm `#ECEFF3` canvas), right-aligned deep blue customer bubbles (`#1D4E89`), green active status dot on Salona's avatar, Messenger Business confirmation card (docking as a Mobile Bottom Sheet during Composer Lock), Quick-Reply chips on empty state, and sleek text-only pill composer (**no voice/mic icon**).
- Unify **all 9 screens** (1 Auth + 4 Customer + 4 Admin) under one Light Mode design system (`tokens.css` + `frontend/DESIGN.md`) and two clean Single-DOM responsive shells (`CustomerShell`, `AdminShell`).
- Add **palette-matched thin custom scrollbars** (`6px` pill, transparent track, `scrollbar-gutter: stable`) across scrollable containers.
- Preserve **100% of backend API / Socket.IO contracts** and **100% of elderly-accessibility guarantees** (`>= 19px` body, `--tap: 56px`, WCAG AA/AAA `>= 4.5:1`, no countdown timers, no hidden hamburger menus).

---

## 2. Non-Goals & Hard Invariants

### Non-Goals
- **No Dark Mode:** Light Mode only (`Soft Cloud Blue` non-glaring palette).
- **No Voice / Mic Input:** Voice capture is explicitly retired — remove mic button & `useSpeechInput` from `ChatScreen.tsx` and delete unused `frontend/src/hooks/useSpeechInput.ts` + `frontend/src/hooks/useSpeechInput.test.ts` so zero dead code remains.
- **Zero Backend Changes:** Do NOT touch `app/**`. `BookingInterrupt.value` stays `{ type, proposal_id, kind, summary, expires_at, actions }`.
- **Zero Business-Logic Rewrites:** Keep `useAgentStream.ts`, `useShopStatus.ts`, `useAdminFeed.ts`, `useMonthlyCustomerStats.ts`, `frontend/src/auth/*`, and `frontend/src/lib/*` intact (adding only one lightweight `useConversationDays.ts` hook shared by `CustomerShell` and `ChatHistoryScreen`).
- **No Heavy UI / Icon / Chart Libraries:** Stay pure CSS custom properties + React + one lightweight internal `Icons.tsx` SVG module (fast load on 3G/4G).
- **No Countdown Timers:** Always display fixed wall-clock milestones (`"Xong lúc 3:30 chiều"`, `"Giữ đến 16:05 chiều"`), never `"còn X phút"` countdowns.
- **No Hidden Mobile Menus:** Never hide customer/admin primary tabs behind a hamburger drawer on mobile.

### Hard Invariants (Must Stay Green)
- **WCAG AA/AAA Contrast (`frontend/src/styles/tokens.test.ts`):**
  - `--color-primary`, `--color-accent`, `--color-danger`, `--color-fg`, `--color-fg-muted` all `>= 4.5:1` on `#ffffff` (and verified `>= 5.1:1` on their actual tinted surfaces below).
  - `#ffffff` on `--color-primary`, `--color-accent`, `--color-danger` all `>= 4.5:1`.
  - Retired low-contrast colors `#0284c7` and `#059669` remain absent.
- **Elderly Readability & Accessibility:**
  - Base `body` `font-size: 19px`, `line-height: 1.55`, `font-variant-numeric: tabular-nums`.
  - Primary touch targets & nav items `min-height: var(--tap)` (`56px`).
  - Always-visible `<label>` on form inputs (`Field.tsx`), visible keyboard `:focus-visible` ring (`3px`), full `@media (prefers-reduced-motion: reduce)` support.
  - Every status (loading, busy, free, expired, offline, error, success, `MỚI`, locked) expressed in clear Vietnamese text with `role="status"` / `role="alert"`.
- **Craft Floor (`impeccable` + `frontend-design`):**
  - Zero all-caps tracked eyebrows, zero decorative gradient strips, zero gradient buttons, zero emoji-as-icons, consistent `2px`-stroke SVG icon set.

---

## 3. Design System — Soft Cloud Blue Messenger (`tokens.css` & `frontend/DESIGN.md`)

### 3.1 Color Palette (Verified WCAG Ratios — Light Mode Only)

| Token | Hex | Role | Verified Contrast |
|---|---|---|---|
| `--color-primary` | `#1D4E89` | Primary CTA, user message bubble, active nav/links, Send button | **8.39:1 (AAA)** on `#FFFFFF` · **7.89:1 (AAA)** on `--color-surface` |
| `--color-primary-hover` | `#163C6B` | Hover/pressed state for primary buttons | **11.09:1 (AAA)** on `#FFFFFF` |
| `--color-primary-weak` | `#DCE7F5` | Active thread/tab tint, lock bar, secondary action pill, selected slot | `#1D4E89` on `#DCE7F5`: **6.71:1 (AA+)** |
| `--color-primary-weak-hover` | `#CADBF0` | Hover state for soft blue pills | — |
| `--color-accent` | `#1E6F43` | Shop open/free text, tool-done pill, positive confirm CTA | **6.16:1 (AA+)** on `#FFFFFF` |
| `--color-accent-dot` | `#2E9B56` | Messenger green online dot on Salona avatar (non-text indicator) | — |
| `--color-accent-weak` | `#DFEFE5` | Free status surface, tool-done pill background | `#1E6F43` on `#DFEFE5`: **5.17:1 (AA)** |
| `--color-warn` | `#9A3412` | Shop busy text, offline warning text | **7.31:1 (AAA)** on `#FFFFFF` |
| `--color-warn-weak` | `#F8E8DC` | Shop busy surface, offline alert, `MỚI` badge | `#9A3412` on `#F8E8DC`: **6.11:1 (AA+)** |
| `--color-danger` | `#B42318` | Cancel proposal CTA, destructive actions, error alert text | **6.57:1 (AA+)** on `#FFFFFF` |
| `--color-danger-weak` | `#F9E3E1` | Error alert surface, cancel hover surface | `#B42318` on `#F9E3E1`: **5.35:1 (AA)** |
| `--color-bg` | `#E9EDF2` | Outer soft cloud page ground (Auth, Appointments, Admin) | — |
| `--color-canvas` | `#ECEFF3` | Non-glaring calm chat reading canvas | — |
| `--color-surface` | `#F7F8FA` | Soft non-glaring ivory-slate surface for sidebars, bars, cards | — |
| `--color-bot-bg` | `#FAFBFD` | Framed LLM response bubble background (stands cleanly off `#ECEFF3`) | `#111827` on `#FAFBFD`: **17.13:1 (AAA)** |
| `--color-pill-bg` | `#E3E7EE` | Messenger pill text input, segmented track, neutral action pill | `#4B5563` on `#E3E7EE`: **6.09:1 (AA+)** |
| `--color-fg` | `#111827` | Primary deep slate ink | **17.74:1 (AAA)** on `#FFFFFF` · **16.69:1 (AAA)** on `#F7F8FA` |
| `--color-fg-muted` | `#4B5563` | Secondary text, timestamps, hints, inactive nav | **7.56:1 (AAA)** on `#FFFFFF` · **7.11:1 (AAA)** on `#F7F8FA` · **6.43:1** on `#E9EDF2` |
| `--color-border` | `#D4DBE3` | Crisp 1px hairlines (sidebar, header, bot bubble, cards) | — |
| `--color-border-strong` | `#BCC6D2` | Input borders, confirmation card frame, scrollbar hover thumb | — |

### 3.2 Typography, Radii, Shadows & Browser Surfaces
- **Font:** `"Be Vietnam Pro", system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif`.
- **Scale:** Body `19px` (`line-height: 1.55`), chat bubbles `19px` (`line-height: 1.5`), screen headings `24px–26px` (`letter-spacing: -0.02em`), card primary values `20px–22px`, secondary/meta `15px–16px`, compact pills `14px`.
- **Spacing & Radii:** `--s1: 8px`, `--s2: 12px`, `--s3: 16px`, `--s4: 24px`, `--s5: 32px`, `--tap: 56px`, `--r: 14px`, `--r-lg: 18px`, `--r-bubble: 20px`, `--r-pill: 999px`.
- **Shadows:**
  - `--shadow-sm: 0 1px 3px rgba(17, 24, 39, 0.08);`
  - `--shadow-md: 0 6px 20px -4px rgba(17, 24, 39, 0.10);`
  - `--shadow-sheet: 0 -10px 28px rgba(17, 24, 39, 0.14);`
- **Custom Thin Scrollbars (global in `tokens.css`):**
  - Applied via `.scroll-soft` utility (used by sidebar, chat scroll container, and screen body) + subtle root defaults:
  - `scrollbar-width: thin; scrollbar-color: transparent transparent; scrollbar-gutter: stable;` revealing `--color-border-strong` on `:hover`.
  - WebKit `::-webkit-scrollbar` `width: 6px; height: 6px`, transparent track, `border-radius: 999px` thumb (`transparent` idle → `--color-border-strong` on container hover → `--color-fg-muted` on thumb hover).
- **Selection & Caret:** `::selection { background: var(--color-primary-weak); color: var(--color-primary); }` and `caret-color: var(--color-primary)`.
- **Icons (`frontend/src/components/Icons.tsx`):** Unified internal SVG set (`ChatIcon`, `CalendarIcon`, `HistoryIcon`, `CheckIcon`, `ClockIcon`, `CloseIcon`, `LockIcon`, `SendIcon`, `StoreIcon`, `UsersIcon`, `PhoneIcon`, `LogoutIcon`), all `aria-hidden="true"`. **No microphone icon.**

---

## 4. Responsive App Shells (`CustomerShell` & `AdminShell`)

Breakpoint: **`960px`** (`min-width: 960px` = Desktop 2-column Messenger shell; `< 960px` = Mobile single-column shell).

**Critical Architectural Rule — Single-DOM CSS Grid Areas (Zero Duplicate Nodes):**
Both `CustomerShell` and `AdminShell` render **one single DOM instance** of every region (brand/status header, primary navigation bar, history block, main content stage) and rearrange them purely via CSS Grid Areas between `< 960px` and `>= 960px`. This guarantees zero duplicate accessibility landmarks, zero duplicated `role="status"` announcements, zero JS resize listeners, and 100% compatibility with strict single-match Testing Library `getBy*` queries.

### 4.1 `CustomerShell` (`frontend/src/components/CustomerShell.tsx`)
Wraps `ChatScreen` (`/`), `MyAppointmentsScreen` (`/lich-cua-toi`), `ChatHistoryScreen` (`/lich-su`), and `PastChatScreen` (`/lich-su/:day`).
- **Regions (single DOM):**
  1. **Brand + Live Status (`area: head`):** `BotAvatar` (`38px` mobile / `40px` desktop) with **Messenger green/amber live status dot** (`.avatar-dot` / `.avatar-dot--busy`) + **Salona** + single `ShopStatusCard` (`compact` variant showing exact text `"Chủ tiệm đang rảnh"` / `"Chủ tiệm đang bận"` + `"Xong lúc ..."` or `"Đang xem tiệm…"`).
  2. **Primary Navigation (`area: nav`):** Single `<BottomNav />` (`Nhắn tin` `/` + `Lịch của tôi` `/lich-cua-toi`, `aria-current="page"`, crisp SVG icons) — fixed bottom bar (`56px` height) on Mobile; clean Messenger segmented/list switcher inside the `312px` left sidebar on Desktop. Hidden on Mobile (`hideBottomNav` prop) while a Mobile Bottom Sheet confirmation card occupies the bottom edge.
  3. **Thread History & Account (`area: threads`):**
     - On Mobile: compact `"Lịch sử"` link button in the top bar linking to `/lich-su` (with accessible name matching `"Xem các cuộc trò chuyện trước"` via `aria-label` or visible text on `/lich-su`).
     - On Desktop (`>= 960px`): full Messenger-style **Đoạn chat** list in the `312px` left panel — pinned `"Salona · Hôm nay"` row (`to="/"`) + past days fetched via shared `useConversationDays()` (`GET /api/v1/conversations/days`, clicking any day opens `/lich-su/:day`; fetch errors degrade silently to the `/lich-su` link so chat/appointments screens are never blocked) + bottom customer footer (`fullName` + `Đăng xuất`).
  4. **Main Stage (`area: main`, `--color-canvas`):** Active screen content centered at `max-width: 720px` (chat) or `max-width: 760px` (appointments/history) inside `.scroll-soft`.

### 4.2 `AdminShell` (`frontend/src/components/AdminShell.tsx`)
Wraps `AdminDashboard` (`/chu-tiem`), `CustomersScreen` (`/chu-tiem/khach`), `BookForCustomer` (`/chu-tiem/khach/:userId/dat-lich`), and `ShopHoursScreen` (`/chu-tiem/gio-mo-cua`) using the same Single-DOM CSS Grid Areas pattern:
- **Desktop (`>= 960px`):** `280px` left sidebar (`Quản lý Salona` header + single `<nav>` with `Tiệm của tôi`, `Khách hàng`, `Giờ mở cửa` + `Đăng xuất` footer); right main stage (`max-width: 820px` centered on `--color-bg`).
- **Mobile (`< 960px`):** Sticky top header (`Chủ tiệm Salona` + `Đăng xuất`) + fixed 3-tab bottom bar (`Tiệm của tôi`, `Khách hàng`, `Giờ mở cửa`, each `min-height: 56px` with SVG icon + label). Sub-route `BookForCustomer` retains its explicit `"← Về danh sách khách"` link.

---

## 5. Screen-by-Screen & Component Specifications

### 5.1 `ChatScreen` (`/`) — Messenger Chat Experience (Text-Only)
- **Empty State (`messages.length === 0`):**
  - Centered Messenger-style contact header inside the 720px stage: `BotAvatar` (`72px`) with live active dot, `"Salona · Tiệm Nail & Tóc"`, welcoming copy (`"Dạ chào {fullName || 'anh chị'}."` + `"Anh chị muốn đặt lịch giờ nào thì nhắn cho em ạ."`), and **4 Messenger Quick-Reply pill buttons** (`min-height: 48px`, `border: 1.5px solid var(--color-primary)`, `color: var(--color-primary)`, `background: var(--color-surface)`):
    1. `"Đặt sơn gel 9h sáng mai"` → calls `send(...)`
    2. `"Sơn gel giá bao nhiêu?"` → calls `send(...)`
    3. `"Tiệm mở cửa đến mấy giờ?"` → calls `send(...)`
    4. `"Xem lịch của tôi"` → navigates to `/lich-cua-toi`
- **Framed Message Bubbles (`MessageBubble.tsx`):**
  - **Customer bubble (`role="user"`):** Right-aligned solid deep blue (`background: var(--color-primary)`, `color: #FFFFFF`, `border-radius: 20px 20px 6px 20px`, `padding: 12px 16px`, `max-width: 80%`). Queued offline messages retain `"Đang gửi lại…"` below.
  - **Salona / LLM bubble (`role="bot"`):** **Clearly framed** rounded bubble (`background: var(--color-bot-bg)` `#FAFBFD`, `border: 1px solid var(--color-border)`, `box-shadow: var(--shadow-sm)`, `border-radius: 20px 20px 20px 6px`, `padding: 12px 16px`, `color: var(--color-fg)` **17.13:1 AAA**) paired with bottom-aligned `36px` `BotAvatar`! Stands cleanly off the soft `#ECEFF3` chat canvas.
- **Compact `ToolProgress`:**
  - Sleek horizontal/stacked pills (`border-radius: 999px`, `14px`, `--color-accent-weak` / `--color-pill-bg` with crisp SVG check/x/spinner) rendering every `step.label` (never `step.name`), `aria-live="polite"`.
- **Messenger Business Confirmation Card (`ConfirmButtons.tsx`):**
  - Uses ONLY real `BookingInterrupt.value` fields (`kind`, `summary`, `expires_at`, `actions`).
  - **Structure:**
    - Header strip (`background: var(--color-bot-bg)`, `border-bottom: 1px solid var(--color-border)`): sentence-case kind title (`"Đề xuất đặt lịch"` / `"Đề xuất dời lịch"` / `"Đề xuất huỷ lịch"`) + wall-clock expiry milestone (`"Giữ đến {formatViTime(expires_at)}"` guarded by `Number.isFinite(Date.parse(expires_at))`, or expired/offline notice with `role="status"`).
    - Body: prominent `20px` bold `interrupt.value.summary`.
    - Actions: Primary button (`action === "approve"`, full-width `56px`, `primary` or `danger` for cancel, with `CheckIcon`) stacked above secondary actions (`change_time`, `reject` in a `1fr 1fr` `52px` pair using `--color-primary-weak` and `--color-pill-bg`, preserving exact backend action labels).
  - **Responsive Placement & Composer Lock (Single Unified DOM, Text-Only):**
    - When `composerLocked === true`:
      - The interactive `<form className="chat__bar">` is replaced by the calm `.confirm-lock-hint` pill bar (`role="status"`, `--color-primary-weak` `#DCE7F5` fill, `--color-primary` `#1D4E89` **6.71:1 AA+** text + `LockIcon`: `"Anh chị bấm một nút trên thẻ để tiếp tục ạ."`). `sendDraft` remains guarded.
      - **Desktop (`>= 960px`):** `ConfirmButtons` renders inline in the 720px chat column right under Salona's bubble, with `.confirm-lock-hint` docked cleanly in the bottom bar.
      - **Mobile (`< 960px`):** CSS positions `.confirm-dock` as an elevated Bottom Sheet (`border-radius: 24px 24px 0 0`, `--shadow-sheet`, subtle grab handle) anchored directly in the thumb zone (hiding `BottomNav` while locked).
      - On expiry or `interruptStale === true`, `composerLocked` flips to `false`, the sheet releases inline showing the expired notice, and the text-only pill composer immediately returns enabled preserving any in-progress `draft`.
- **Text-Only Messenger Pill Composer (`composerLocked === false`):**
  - **No microphone / voice button.**
  - Clean full-rounded pill input (`background: var(--color-pill-bg)` `#E3E7EE` → `--color-bot-bg` + `--color-primary` border on focus, `border-radius: 26px`, auto-expanding `textarea` 1–4 rows with `<label className="sr-only" htmlFor="draft">Nhắn cho tiệm</label>`, `placeholder="Nhắn cho Salona…"`) + circular `50px` solid `#1D4E89` Send button (`aria-label="Gửi"`, `SendIcon`, disabled when empty).
- **Thinking, Offline & Call-Shop Fallback:**
  - `thinking`: `BotAvatar` + 3 calm dots inside a compact bot bubble frame + `.sr-only` text preserved.
  - `offline`: crisp `--color-warn-weak` banner (`"Mất mạng, đang thử lại…"`).
  - `failed && shopPhone`: full-width `56px` accent link with `PhoneIcon` (`"Gọi cho tiệm: {shopPhone}"`).

### 5.2 `MyAppointmentsScreen`, `ChatHistoryScreen`, `PastChatScreen`
- Wrapped in `CustomerShell` on `--color-canvas` / `--color-bg`.
- **`MyAppointmentsScreen` (`/lich-cua-toi`):** Elevated `.fb-panel` (`--color-surface`, `1px solid var(--color-border)`, `--shadow-sm`) cards for `AppointmentCard` with bold `20px` `formatViDateTime(start_at)` in `--color-primary`, service list, `"Xong lúc ..."` milestone, `"MỚI"` badge in `--color-warn-weak`, and in-place safe cancel confirmation (no modal).
- **`ChatHistoryScreen` (`/lich-su`):** Clean Messenger-style list of date cards (`formatViDate(d.day)` bold + 1-line `d.preview` in `--color-fg-muted`) + `"Quay về hôm nay"` button.
- **`PastChatScreen` (`/lich-su/:day`):** Reuses the exact framed `MessageBubble` style, structurally read-only (zero input composer), with bottom banner (`"Đây là cuộc trò chuyện ngày {formatViDayMonth(data.day)}. Anh chị muốn nhắn thì quay về hôm nay."` + `"Quay về hôm nay"` button).

### 5.3 `LoginScreen` (`/dang-nhap`)
- Clean Facebook-style centered elevated card (`max-width: 420px`, `--color-surface`, `1px solid var(--color-border)`, `--shadow-md`) on calm `--color-bg` (`#E9EDF2`).
- Displays official **`/brand/salona-logo.png`** (`84px` circular badge, `alt="Salona"`), heading `"Tiệm Nail & Tóc"` in `--color-primary`, clean `Field` inputs (`56px`, visible `<label>` + hint), `role="alert"` error banner, primary `56px` `"Đăng nhập"` button, and forgot-password note.

### 5.4 Admin Screens (`AdminDashboard`, `CustomersScreen`, `BookForCustomer`, `ShopHoursScreen`)
- All 4 wrapped in `AdminShell`.
- **`BusySwitch`:** Prominent elevated card with crisp `"Chủ tiệm đang rảnh"` / `"Chủ tiệm đang bận"` state, `"Xong lúc ..."` milestone, one-hand `56px` primary/danger toggle, and 2×2 duration selector (`15 phút`, `30 phút`, `1 tiếng`, `2 tiếng`).
- **`MonthlyCustomerStats`:** Pure HTML/CSS horizontal bar chart using `--color-primary` bars on `--color-primary-weak` tracks inside an elevated `.fb-panel`.
- **`CustomersScreen`, `BookForCustomer`, `ShopHoursScreen`:** Unified soft cloud card surfaces, `56px` slot chips (`BookForCustomer`) with crisp `--color-primary` selected state, tactile `56px` weekday toggle rows (`ShopHoursScreen`), and consistent text banners (`role="alert"` / `role="status"`).

---

## 6. File Impact Map

| Layer | Files |
|---|---|
| **Design System & Docs** | Modify: `frontend/src/styles/tokens.css`, `frontend/src/styles/tokens.test.ts`. Create: `frontend/DESIGN.md`. Sync: `docs/superpowers/specs/2026-11-26-booking-nail-toc/08-ui-design-tokens.md`. |
| **Icons, Hook & Shells** | Create: `frontend/src/components/Icons.tsx`, `frontend/src/hooks/useConversationDays.ts` (+ test), `frontend/src/components/CustomerShell.{tsx,css}` (+ test), `frontend/src/components/AdminShell.{tsx,css}` (+ test). |
| **Core Primitives** | Modify: `BotAvatar.tsx`, `Button.{tsx,css}`, `Field.{tsx,css}`, `BottomNav.{tsx,css}`, `ShopStatusCard.{tsx,css}`, `MessageBubble.{tsx,css}`, `ToolProgress.{tsx,css}`, `ConfirmButtons.{tsx,css}`, `AppointmentCard.{tsx,css}`, `BusySwitch.{tsx,css}`, `MonthlyCustomerStats.{tsx,css}` (+ affected tests). |
| **Auth & Customer Screens** | Modify: `LoginScreen.{tsx,css}`, `ChatScreen.{tsx,css}` (text-only, no voice), `MyAppointmentsScreen.tsx`, `ChatHistoryScreen.tsx`, `PastChatScreen.tsx` (+ affected tests). Delete: `frontend/src/hooks/useSpeechInput.ts`, `frontend/src/hooks/useSpeechInput.test.ts`. |
| **Admin Screens** | Modify: `AdminDashboard.tsx`, `CustomersScreen.{tsx,css}`, `BookForCustomer.{tsx,css}`, `ShopHoursScreen.{tsx,css}` (+ affected tests). |
| **Untouched** | `app/**` (backend), `evals/**`, `frontend/src/hooks/{useAgentStream,useShopStatus,useAdminFeed,useMonthlyCustomerStats}.ts`, `frontend/src/auth/*`, `frontend/src/lib/*`. |

---

## 7. Verification & Acceptance Plan

1. **Automated Test, Lint & Build Gate (Node `v24.23.0`):**
   - `PATH="$HOME/.nvm/versions/node/v24.23.0/bin:$PATH" npm --prefix frontend test` → 100% PASS (incl. `tokens.test.ts` contrast/19px/56px/reduced-motion invariants, zero voice tests/dead hooks, updated `ChatScreen.test.tsx`, new Shell & `useConversationDays` tests).
   - `PATH="$HOME/.nvm/versions/node/v24.23.0/bin:$PATH" npm --prefix frontend run lint` → 0 oxlint errors.
   - `PATH="$HOME/.nvm/versions/node/v24.23.0/bin:$PATH" npm --prefix frontend run build` → `tsc -b && vite build` clean.
2. **Real Browser Visual Inspection (Desktop `1280×800` & Mobile `390×844`):**
   - Start Vite locally and visually inspect Login, Chat (empty state + framed LLM bubbles + Messenger confirmation card + Composer Lock Bottom Sheet), My Appointments, Chat History, Past Chat, and Admin Dashboard — checking scrollbar smoothness, soft non-glaring Light Mode palette, zero voice icon, zero horizontal overflow, focus rings, and 56px touch targets.
3. **Zero Backend Churn:**
   - Verify `git diff --stat` touches ONLY `frontend/` and spec/design docs.
