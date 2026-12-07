# Salona Booking — Full UI Refactor Design Spec

- **Date:** 2026-12-07
- **Status:** Draft for User Review
- **Visual Direction:** **Direction A — Claude/ChatGPT Shell + Zalo OA / Apple Pay Confirmation Slip**
- **Committed Palette:** **Salona Deep Teal (`#0E4F5C`)** — matched to the official Salona mascot (`frontend/public/brand/salona-avatar.png` & `salona-logo.png`), WCAG AAA verified
- **Interactive Reference Prototype:** `<artifactDir>/salona-full-refactor-prototype.html`
- **Scope:** Full frontend visual & layout refactor across **all 9 screens**, **all shared UI primitives**, **new responsive App Shells** (`CustomerShell` + `AdminShell`), and **refreshed design tokens** (`tokens.css` + `DESIGN.md`). **Zero backend changes; zero business-logic hook/auth/socket rewrites.**

---

## 1. Context, Problem & Goals

### Why a Full UI Refactor
The current frontend (`frontend/src/`) was built screen-by-screen with ad-hoc `<div className="screen">` containers, inline styles, thick `2px` sky-blue borders (`#cbe3f0`) on every box, and a clinical hospital-blue ground (`#f0f9ff`). Specifically:
1. **No unified App Shell:** On desktop, `ChatScreen` stretches edge-to-edge while other screens sit in narrow 560px boxes; conversation history (`/lich-su`) is buried as an unstyled inline link inside `ChatScreen`.
2. **Cramped mobile chat hierarchy:** Five stacked bands (`ShopStatusCard`, `Lịch sử` link, chat log, inline `ConfirmButtons` + unstyled `.confirm-lock-hint`, fixed disabled `textarea`, fixed `BottomNav`) compete for ~700px of viewport height.
3. **Weak onboarding & Composer Lock UX:** Empty chat shows a single unanchored sentence with 80% dead space; Composer Lock renders a dead disabled textarea below an unstyled hint line.
4. **Unused brand assets & unstyled admin/auth screens:** `frontend/public/brand/salona-logo.png` is unused on `LoginScreen`; `AdminDashboard`, `CustomersScreen`, `BookForCustomer`, and `ShopHoursScreen` rely on raw text links and mismatched borders.

### Goals
- Transform Salona Booking into a cohesive, modern, high-trust conversational booking app inspired by **Claude / ChatGPT** (spacious centered reading column, desktop sidebar with inline conversation history, welcoming empty state with one-tap starter chips, compact tool-progress pills, floating capsule composer) combined with **Zalo OA / Apple Pay** (perforated salon appointment confirmation slip that docks into the mobile thumb zone during Composer Lock).
- Unify **all 9 screens** (1 Auth + 4 Customer + 4 Admin) under one design system (`tokens.css` + `DESIGN.md`) and two clean responsive shells (`CustomerShell`, `AdminShell`).
- Preserve **100% of existing elderly-accessibility invariants** and **100% of backend API / Socket.IO contracts**.

---

## 2. Non-Goals & Hard Invariants

### Non-Goals (Strictly Out of Scope)
- **Zero backend changes:** Do NOT modify FastAPI routes, Socket.IO payloads (`BookingInterrupt` stays `{ type, proposal_id, kind, summary, expires_at, actions }`), or LangGraph agent logic.
- **Zero business-logic rewrites:** Keep `frontend/src/hooks/*`, `frontend/src/auth/*`, and `frontend/src/lib/*` intact (only adding one small read-only `useConversationDays` hook shared by Desktop Sidebar and `ChatHistoryScreen`).
- **No heavy UI frameworks or third-party chart/icon dependencies:** Stay pure CSS custom properties + React + one lightweight internal `Icons.tsx` SVG module (optimizes load speed on Vietnamese 3G/4G networks).
- **No countdown timers:** Per existing Salona elderly-UX invariant (`ShopStatusCard`, `AppointmentCard`, `BusySwitch`), always display fixed wall-clock milestones (`"Xong lúc 3:30 chiều"`, `"Giữ đến 9:10 sáng"`), never `"còn 9 phút"` countdowns.
- **No hidden mobile navigation menus:** Never hide primary customer navigation behind a hamburger drawer on mobile (`BottomNav` stays always-visible with explicit text labels + icons).

### Hard Invariants (Must Stay Green)
- **WCAG AA/AAA Contrast (`frontend/src/styles/tokens.test.ts`):**
  - `--color-primary`, `--color-accent`, `--color-danger`, `--color-fg`, `--color-fg-muted` all `>= 4.5:1` on `#ffffff`.
  - `#ffffff` on `--color-primary`, `--color-accent`, `--color-danger` all `>= 4.5:1`.
  - Retired low-contrast colors `#0284c7` and `#059669` remain absent.
- **Elderly Readability & Touch Targets:**
  - Base body `font-size: 19px` (`line-height: 1.55`), `font-variant-numeric: tabular-nums`.
  - Primary touch targets & nav items `min-height: var(--tap)` (`56px`).
  - Visible labels on all form inputs (`Field.tsx` never uses placeholder-as-label).
  - Visible keyboard focus ring (`:focus-visible { outline: 3px solid var(--color-fg); outline-offset: 2px; }`).
  - Full `@media (prefers-reduced-motion: reduce)` support.
  - Every status (loading, busy, free, expired, offline, error, success, `MỚI`, locked) communicated in explicit Vietnamese text with `role="status"` / `role="alert"` — never color alone.
- **Craft Floor (`impeccable` + `frontend-design`):**
  - Zero all-caps tracked eyebrows, zero decorative top gradient strips, zero gradient buttons, zero emoji-as-icons, zero neutral gray text on tinted surfaces (all grays are teal-tinted).

---

## 3. Design System — Salona Deep Teal (`tokens.css` & `DESIGN.md`)

### 3.1 Color Palette (Verified WCAG Ratios)

| Token | Hex | Role | Verified Contrast |
|---|---|---|---|
| `--color-primary` | `#0E4F5C` | Primary CTA, active nav, links, user highlights (matches Salona mascot coat) | **9.16:1 (AAA)** on `#FFFFFF` |
| `--color-primary-hover` | `#0A3C46` | Hover/pressed state for primary buttons | **12.02:1 (AAA)** on `#FFFFFF` |
| `--color-primary-weak` | `#E4F0F2` | Active tab tint, user message pill, lock dock, selected slot | `#0E4F5C` on `#E4F0F2`: **7.87:1 (AAA)** · `#131C1E` on `#E4F0F2`: **14.88:1 (AAA)** |
| `--color-accent` | `#166534` | Shop open/free status, confirmed booking badge, tool-done checkmark | **7.13:1 (AAA)** on `#FFFFFF` |
| `--color-accent-weak` | `#EAF6EE` | Free status tint, confirmation pill background | `#166534` on `#EAF6EE`: **6.42:1 (AA+)** |
| `--color-warn` | `#9A3412` | Shop busy state, offline warning text | **7.31:1 (AAA)** on `#FFFFFF` |
| `--color-warn-weak` | `#FFF3EB` | Shop busy surface, offline banner, `MỚI` badge | `#9A3412` on `#FFF3EB`: **6.71:1 (AA+)** |
| `--color-danger` | `#B42318` | Cancel proposal CTA, destructive actions, error alerts, mic recording | **6.57:1 (AA+)** on `#FFFFFF` |
| `--color-danger-weak` | `#FEF3F2` | Error alert surface, cancel hover surface | `#B42318` on `#FEF3F2`: **6.05:1 (AA+)** |
| `--color-bg` | `#F5F7F7` | Calm porcelain-mist page canvas (replaces clinical `#f0f9ff`) | — |
| `--color-sidebar` | `#EEF2F2` | Desktop sidebar surface (subtle tonal separation without heavy borders) | — |
| `--color-surface` | `#FFFFFF` | Elevated cards, chat reading stage, composer, bottom nav | — |
| `--color-fg` | `#131C1E` | Primary obsidian-teal ink | **17.32:1 (AAA)** on `#FFFFFF` |
| `--color-fg-muted` | `#42575B` | Teal-tinted secondary text, hints, inactive nav | **7.65:1 (AAA)** on `#FFFFFF` · **6.98:1** on `#F5F7F7` |
| `--color-border` | `#D6E1E3` | Crisp 1px hairlines (replaces thick 2px `#cbe3f0`) | — |
| `--color-border-strong` | `#BACCD0` | Perforated slip divider, emphasized inputs | — |

### 3.2 Typography, Radii, Elevation & Browser Surfaces
- **Font:** `"Be Vietnam Pro", system-ui, -apple-system, "Segoe UI", sans-serif` (already imported in `tokens.css`).
- **Scale:** Body `19px` (`line-height: 1.55`), bot prose `19px` (`line-height: 1.6`), screen titles `24px–26px` (`letter-spacing: -0.02em`), card primary values `21px–24px`, secondary/meta `15px–16px`, compact pills `14px`.
- **Spacing & Radii:** `--s1: 8px`, `--s2: 12px`, `--s3: 16px`, `--s4: 24px`, `--s5: 32px`, `--tap: 56px`, `--r: 14px`, `--r-lg: 20px`, `--r-pill: 999px`.
- **Directional Shadows (soft, teal-tinted, never flat halos):**
  - `--shadow-sm: 0 2px 8px -2px rgba(14, 79, 92, 0.07);`
  - `--shadow-md: 0 10px 28px -8px rgba(14, 79, 92, 0.14);`
  - `--shadow-sheet: 0 -12px 32px -8px rgba(14, 79, 92, 0.18);`
- **Browser Surfaces:** Theme `::selection` (`background: var(--color-primary-weak); color: var(--color-primary)`), `caret-color: var(--color-primary)`, and `font-variant-numeric: tabular-nums` globally on `body`.
- **Icons (`frontend/src/components/Icons.tsx`):** Unified `2px`-stroke, `stroke-linecap="round"`, `stroke-linejoin="round"` SVG icon set (no emojis, no external icon packages).
- **Documentation:** Create `frontend/DESIGN.md` capturing this system so future sessions follow it directly, and sync `docs/superpowers/specs/2026-11-26-booking-nail-toc/08-ui-design-tokens.md` in the final cleanup task.

---

## 4. Responsive App Shells (`CustomerShell` & `AdminShell`)

Breakpoint: **`960px`** (`min-width: 960px` = Desktop 2-column shell; `< 960px` = Mobile single-column shell).

**Critical Architectural Rule — Single-DOM CSS Grid Areas (Zero Duplicate Nodes):**
Both `CustomerShell` and `AdminShell` render **one single DOM instance** of every region (one brand header, one `ShopStatusCard`, one navigation bar `BottomNav` / admin nav, one main slot, one history slot) and reposition them purely via CSS Grid Areas (`grid-template-areas`) between `< 960px` (Mobile vertical stack) and `>= 960px` (Desktop 2-column sidebar + main stage). This guarantees zero duplicate accessibility landmarks, zero duplicated `aria-current`/`role="status"` announcements, zero JS resize listeners, and 100% compatibility with strict single-match Testing Library `getBy*` queries.

### 4.1 `CustomerShell` (`frontend/src/components/CustomerShell.tsx`)
Wraps `ChatScreen` (`/`), `MyAppointmentsScreen` (`/lich-cua-toi`), `ChatHistoryScreen` (`/lich-su`), and `PastChatScreen` (`/lich-su/:day`).
- **Regions (single DOM, rearranged by CSS Grid Areas):**
  1. **Brand + Status region (`area: brand` / `area: status`):** `BotAvatar` + **Salona** + single `ShopStatusCard` (live `useShopStatus()` — exact copy `"Chủ tiệm đang rảnh"` / `"Chủ tiệm đang bận"` + `"Xong lúc ..."`). Renders compact inline in the mobile top header and as an elevated status card inside the `276px` desktop sidebar.
  2. **Primary Navigation (`area: nav`):** Single `<BottomNav />` (`Nhắn tin` `/` + `Lịch của tôi` `/lich-cua-toi`, `aria-current="page"`, crisp 2px SVG icons) — fixed bottom bar (`min-height: 56px`) on Mobile, stacked vertical sidebar nav on Desktop (`>= 960px`). Hidden cleanly on Mobile while a Bottom Sheet confirmation slip occupies the bottom edge.
  3. **History & Account region (`area: history`):** Explicit `Link` to `/lich-su` (`"Xem các cuộc trò chuyện trước"` / `"Lịch sử"` on mobile header) plus desktop sidebar list of recent days populated via shared `useConversationDays()` (`GET /api/v1/conversations/days`, clicking any day opens `/lich-su/:day`). Sidebar fetch failures degrade silently to the `/lich-su` link so chat/appointments screens are never blocked. Desktop sidebar footer shows `fullName` + **Đăng xuất** (`logout()`).
  4. **Main Stage (`area: main`, `--color-surface`):** Hosts active route content centered at `max-width: 720px` (chat) or `max-width: 760px` (appointments/history).

### 4.2 `AdminShell` (`frontend/src/components/AdminShell.tsx`)
Wraps `AdminDashboard` (`/chu-tiem`), `CustomersScreen` (`/chu-tiem/khach`), `BookForCustomer` (`/chu-tiem/khach/:userId/dat-lich`), and `ShopHoursScreen` (`/chu-tiem/gio-mo-cua`) using the same single-DOM CSS Grid Areas pattern:
- **Desktop (`>= 960px`):** Left `264px` sidebar (`Salona Admin` brand + single `<nav>` with `Tiệm của tôi`, `Khách hàng`, `Giờ mở cửa` + `Đăng xuất` button); right main stage (`max-width: 820px` centered on `--color-bg`).
- **Mobile (`< 960px`):** Sticky top header (`Salona Admin` + `Đăng xuất`) + fixed 3-tab bottom bar (`Tiệm của tôi`, `Khách hàng`, `Giờ mở cửa`, each `min-height: 56px` with SVG icon + Vietnamese label). On sub-route `BookForCustomer`, keeps explicit `"← Về danh sách khách"` back link.

---

## 5. Screen-by-Screen & Component Specifications

### 5.1 `ChatScreen` (`/`) — Core Conversational Experience
- **Empty State (`messages.length === 0`):**
  - Centered vertical stack inside the 720px column: `BotAvatar` (68px), warm greeting (`"Dạ chào {fullName || 'anh chị'}."`), welcoming prompt (`"Anh chị muốn đặt lịch giờ nào thì nhắn cho em ạ."` — preserving exact accessible copy for `ChatScreen.test.tsx`), and **4 one-tap Starter Prompt buttons** (`min-height: 56px`):
    1. `"Sơn gel giá bao nhiêu em?"` → calls `send(...)`
    2. `"Đặt lịch sơn gel sáng mai"` → calls `send(...)`
    3. `"Tiệm mở cửa đến mấy giờ?"` → calls `send(...)`
    4. `"Xem lịch hẹn của tôi"` → navigates to `/lich-cua-toi`
- **Editorial Message Stream (`MessageBubble.tsx`):**
  - **User messages (`role="user"`):** Compact right-aligned rounded pill (`border-radius: 22px 22px 6px 22px`), `background: var(--color-primary-weak)`, `color: var(--color-fg)` (**14.88:1 AAA** contrast — soft, serene, never screaming neon blue). Offline queued messages retain `"Đang gửi lại…"` subtle status note beneath.
  - **Bot messages (`role="bot"`):** Open, unboxed editorial prose (`19px`, `line-height: 1.6`, `color: var(--color-fg)`) paired cleanly with `BotAvatar` (38px, aligned top-left like Claude/ChatGPT) — zero heavy `2px` box border, significantly more words per line for elderly readability.
- **Compact `ToolProgress`:**
  - Renders `steps` as sleek inline horizontal/stacked pills (`border-radius: 999px`, `14.5px`, subtle `--color-bg` / `--color-accent-weak` tint with crisp SVG check/x/spinner) directly in the stream — preserves rendering every `step.label` (never `step.name`) and `aria-live="polite"`.
- **Signature Component — `ConfirmButtons` (Perforated Salon Appointment Slip):**
  - Uses ONLY real `BookingInterrupt.value` fields (`kind`, `summary`, `expires_at`, `actions`) — zero fabricated backend fields.
  - **Structure:**
    - Top zone: Clear sentence-case kind label (`"Đề xuất đặt lịch"` / `"Đề xuất dời lịch"` / `"Đề xuất huỷ lịch"` — no all-caps eyebrow!) + subtle wall-clock expiry note (`"Giữ đến {formatViTime(expires_at)}"` guarded by `Number.isFinite(Date.parse(expires_at))` when active, or `"Đề xuất đã hết hạn, anh chị nhắn lại giúp em"` / `"Đang mất mạng, anh chị chờ chút rồi bấm lại nhé"` with `role="status"` when expired/offline).
    - Prominent `summary` text (`21px`, `font-weight: 700`, `--color-fg`, `line-height: 1.35`).
    - **Signature perforated tear-line:** `1.5px dashed var(--color-border-strong)` flanked by subtle semicircular ticket cutouts matching the backdrop.
    - Action zone: Primary action (`action === "approve"`, full-width `56px`, `primary` or `danger` for cancel, with crisp `CheckIcon`) stacked above secondary actions (`change_time`, `reject` in a clean 2-column `grid-template-columns: 1fr 1fr` row, `54px` tall, preserving exact `label` text from `interrupt.value.actions`).
  - **Responsive Placement & Composer Lock (Single Unified DOM):**
    - When `composerLocked === true`:
      - `speech.stop()` runs immediately via `useEffect` (existing behavior preserved), and `sendDraft` remains guarded.
      - The interactive `<form className="chat__bar">` is replaced cleanly by the calm `.confirm-lock-hint` dock (`role="status"`, `#E4F0F2` background, `#0E4F5C` **7.87:1 AAA** text + `LockIcon`: `"Anh chị bấm một nút trên thẻ để tiếp tục ạ."`) — eliminating the dead disabled textarea completely.
      - **Desktop (`>= 960px`):** `ConfirmButtons` renders inline in the 720px chat column right under Salona's reply, with `.confirm-lock-hint` anchored cleanly in the bottom dock.
      - **Mobile (`< 960px`):** CSS positions `.confirm-dock` as an elevated Bottom Sheet (`border-radius: 26px 26px 0 0`, `--shadow-sheet`, subtle grab handle) anchored directly at the bottom thumb zone (with `BottomNav` tucked away while locked).
      - On expiry or `interruptStale === true`, `composerLocked` flips to `false`, the sheet releases inline showing the expired notice, and the Floating Capsule Composer immediately reappears enabled with any prior `draft` intact.
    - `ChatScreen.test.tsx`'s Composer Lock test will be updated to verify this exact contract (locked → `speech.stop()`, no interactive textbox/send rendered, `role="status"` lock notice visible; expired/stale → textbox, mic, and send reappear enabled with preserved draft).
- **Floating Capsule Composer (`composerLocked === false`):**
  - Rounded pill capsule (`border-radius: 26px`, `--color-bg` fill shifting to `--color-surface` + `--color-primary` border on focus, subtle `--shadow-sm`), auto-expanding `textarea` (1–4 rows, `<label className="sr-only" htmlFor="draft">Nhắn cho tiệm</label>` preserved, `placeholder="Nhắn cho Salona…"`), circular `46px` Mic button (`aria-label="Nói thay vì gõ"` / `"Dừng nói"`, toggles `--color-danger` when listening), circular `46px` Send button (`aria-label="Gửi"`, solid `--color-primary` with `SendIcon`, disabled at `0.38` opacity when empty).
- **Thinking, Offline, and Call-Shop Fallback:**
  - `thinking`: `BotAvatar` + 3 smooth teal-tinted bouncing dots + `.sr-only` text preserved.
  - `offline`: crisp `--color-warn-weak` pill banner (`"Mất mạng, đang thử lại…"`).
  - `failed && shopPhone`: full-width `56px` accent button with `PhoneIcon` (`"Gọi cho tiệm: {shopPhone}"`).

### 5.2 `MyAppointmentsScreen` (`/lich-cua-toi`), `ChatHistoryScreen` (`/lich-su`), `PastChatScreen` (`/lich-su/:day`)
- **`MyAppointmentsScreen`:** Wrapped in `CustomerShell`. Clean page header (`Lịch của tôi` + `"Đặt thêm lịch"` quick link to `/`), empty state inside an elevated `.s-card` with clear primary CTA `"Nhắn cho tiệm"`. `AppointmentCard` upgraded to refined `1px` bordered card (`--r-lg`, `--shadow-sm`) with bold `22px` `formatViDateTime(start_at)` in `--color-primary`, service list, `"Xong lúc ..."` milestone, `"MỚI"` badge in `--color-warn-weak`, and in-place safe cancel confirmation (no modal!).
- **`ChatHistoryScreen`:** Wrapped in `CustomerShell`. Clean list of date cards (`1px` border, subtle hover tint, `formatViDate(d.day)` bold + 1-line `d.preview` in `--color-fg-muted`) + clear `"Quay về hôm nay"` button.
- **`PastChatScreen`:** Wrapped in `CustomerShell`. Reuses the exact editorial `MessageBubble` style (consistent reading experience!), with **no input composer** (structural read-only) and a clean bottom info dock (`"Đây là cuộc trò chuyện ngày {formatViDayMonth(data.day)}. Anh chị muốn nhắn thì quay về hôm nay."` + primary `"Quay về hôm nay"` button).

### 5.3 `LoginScreen` (`/dang-nhap`)
- Centered auth card (`max-width: 440px`, `--r-lg`, `--shadow-md`) on calm `--color-bg` canvas.
- Displays official **`/brand/salona-logo.png`** (`88px` circular badge, `alt="Salona"`), heading `"Tiệm Nail & Tóc"` (preserves existing screen heading text), clean `Field` inputs (`56px`, `--color-bg` → `--color-surface` on focus, always-visible labels + hints), high-contrast `role="alert"` error banner, primary `56px` `"Đăng nhập"` button, and calm forgot-password help note below.

### 5.4 Admin Screens (`AdminDashboard`, `CustomersScreen`, `BookForCustomer`, `ShopHoursScreen`)
- All 4 screens wrapped in `AdminShell` (Desktop left sidebar + Mobile 3-tab bottom bar), replacing the raw bottom links on `AdminDashboard`.
- **`BusySwitch`:** Elevated hero status card with crisp state header (`Đang rảnh` / `Đang bận` + `"Xong lúc ..."`), prominent one-hand `56px` action button, and 2×2 pill grid for duration selection (`15 phút`, `30 phút`, `1 tiếng`, `2 tiếng`).
- **`MonthlyCustomerStats`:** Pure HTML/CSS bar chart upgraded with `--color-primary` rounded bars on `--color-primary-weak` tracks, tabular count alignment, clean `1px` card framing.
- **`CustomersScreen`, `BookForCustomer`, `ShopHoursScreen`:** Unified card surfaces, `56px` slot selection grid (`BookForCustomer`) with crisp `--color-primary` selected state, tactile `56px` weekday toggle rows (`ShopHoursScreen`), and consistent error/success text banners (`role="alert"` / `role="status"`).

---

## 6. File Impact Map

| Layer | Files Created / Modified |
|---|---|
| **Design System & Docs** | Modify: `frontend/src/styles/tokens.css`, `frontend/src/styles/tokens.test.ts` (verify new tokens pass). Create: `frontend/DESIGN.md`. Sync later: `docs/superpowers/specs/2026-11-26-booking-nail-toc/08-ui-design-tokens.md`. |
| **Icons & App Shells** | Create: `frontend/src/components/Icons.tsx`, `frontend/src/hooks/useConversationDays.ts`, `frontend/src/components/CustomerShell.tsx`, `frontend/src/components/CustomerShell.css`, `frontend/src/components/AdminShell.tsx`, `frontend/src/components/AdminShell.css` (+ unit tests). |
| **Core Primitives** | Modify: `Button.{tsx,css}`, `Field.{tsx,css}`, `BottomNav.{tsx,css}`, `ShopStatusCard.{tsx,css}`, `MessageBubble.{tsx,css}`, `ToolProgress.{tsx,css}`, `ConfirmButtons.{tsx,css}`, `AppointmentCard.{tsx,css}`, `BusySwitch.{tsx,css}`, `MonthlyCustomerStats.{tsx,css}` (+ update affected component tests). |
| **Customer & Auth Screens** | Modify: `LoginScreen.{tsx,css}`, `ChatScreen.{tsx,css}`, `MyAppointmentsScreen.tsx`, `ChatHistoryScreen.tsx`, `PastChatScreen.tsx` (+ update affected screen tests). |
| **Admin Screens** | Modify: `AdminDashboard.tsx`, `CustomersScreen.{tsx,css}`, `BookForCustomer.{tsx,css}`, `ShopHoursScreen.{tsx,css}` (+ update affected screen tests). |
| **Untouched** | `app/**` (backend), `frontend/src/hooks/useAgentStream.ts`, `useShopStatus.ts`, `useAdminFeed.ts`, `useSpeechInput.ts`, `useMonthlyCustomerStats.ts`, `frontend/src/auth/*`, `frontend/src/lib/*`. |

---

## 7. Verification & Acceptance Plan

1. **Automated Unit & Accessibility Gate (Node `v24.23.0`):**
   - `PATH="$HOME/.nvm/versions/node/v24.23.0/bin:$PATH" npm --prefix frontend test` → All Vitest files PASS (incl. `tokens.test.ts` contrast/19px/56px/reduced-motion checks, all component & screen tests, new shell tests).
   - `PATH="$HOME/.nvm/versions/node/v24.23.0/bin:$PATH" npm --prefix frontend run lint` → 0 oxlint errors/warnings.
   - `PATH="$HOME/.nvm/versions/node/v24.23.0/bin:$PATH" npm --prefix frontend run build` → `tsc -b && vite build` clean with 0 errors.
2. **Real Browser Visual & Responsive Verification:**
   - Start Vite dev/preview server locally and visually inspect Desktop (`1280×800`) and Mobile (`390×844`) viewports across Login, Chat (empty state + active messages + confirmation slip + Composer Lock), My Appointments, Chat History, and Admin Dashboard — checking alignment, zero horizontal overflow, contrast, focus rings, and touch targets.
3. **Zero Backend Regression:**
   - Confirm `git diff --stat` touches ONLY `frontend/` and design spec/doc files (`0` backend/eval files modified in this UI refactor track).
