# Salona Booking — Full UI Refactor Plan (Index)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to execute this plan **phase by phase** (Task 1 → Task 7). Each phase file below is self-contained with complete copy-pasteable code, TDD steps, test commands, and commit messages.

**Goal:** Refactor the entire Salona Booking frontend (all 9 screens + 11 UI components + tokens) into a Facebook Messenger–inspired **Soft Cloud Blue** Light Mode interface with framed LLM response bubbles, Messenger Business confirmation cards (inline Desktop / sticky Mobile Bottom Sheet during Composer Lock), Single-DOM responsive shells, custom thin 6px scrollbars, and a clean text-only composer (removing voice/mic input).

**Architecture:** Replace ad-hoc `.screen` wrappers with two Single-DOM CSS Grid Areas shells (`CustomerShell` and `AdminShell`, breakpoint `960px`) plus optional route-level context providers (`CustomerShellProvider`, `AdminShellProvider`), backed by soft non-glaring Light Mode tokens (`tokens.css` + `frontend/DESIGN.md`) and a lightweight internal `Icons.tsx` SVG library. Zero backend changes, zero business-logic hook/auth/socket rewrites, and zero third-party UI/icon/chart packages.

**Tech Stack:** React 18, TypeScript 6, React Router 7, Vite 8, Vitest 4 + Testing Library, `oxlint`, Node `v24.23.0`.

---

## Global Constraints

- **Spec authority:** [`docs/superpowers/specs/2026-12-07-full-ui-refactor-design.md`](../specs/2026-12-07-full-ui-refactor-design.md) (v2.0, `c3a53a1`).
- **Light Mode only (NO dark mode):** Committed Soft Cloud Blue palette (`#E9EDF2` bg, `#ECEFF3` canvas, `#F7F8FA` surface, `#FAFBFD` bot bubble, `#E3E7EE` pill bg, `#1D4E89` primary, `#1E6F43` accent, `#9A3412` warn, `#B42318` danger, `#111827` fg, `#4B5563` fg-muted, `#D4DBE3` border, `#BCC6D2` border-strong) with explicit `color-scheme: light`.
- **NO voice / mic input:** Remove mic button and `useSpeechInput` from `ChatScreen.tsx`; delete dead `frontend/src/hooks/useSpeechInput.ts` and `frontend/src/hooks/useSpeechInput.test.ts`.
- **Single-DOM CSS Grid Areas:** `CustomerShell` and `AdminShell` render ONE DOM instance per landmark/component and default to empty `{}` contexts so isolated screen unit tests never crash on missing `AuthProvider` or unexpected `fetch` calls.
- **WCAG AA/AAA & Elderly Accessibility:** All core colors `>= 4.5:1` on `#FFFFFF` and paired weak surfaces; solid high-contrast disabled states (no `opacity` hacks); base `body` `19px`; `--tap: 56px`; visible `<label>` and 3px `:focus-visible`; `prefers-reduced-motion`; fixed wall-clock milestones (`"Xong lúc ..."`, `"Giữ đến ..."`) — NEVER minute countdowns; NO hidden mobile hamburger menus.
- **Zero backend changes:** Never touch `app/**` or `evals/**`. `BookingInterrupt.value` remains `{ type, proposal_id, kind, summary, expires_at, actions }`.
- **Node runtime:** Always run frontend commands with `PATH="$HOME/.nvm/versions/node/v24.23.0/bin:$PATH"`.
- **Workspace hygiene:** Never stage unrelated pre-existing uncommitted docs/scripts (`CONTEXT.md`, `README.md`, `docs/brand/README.md`, untracked `docs/superpowers/specs/2026-11-26-booking-nail-toc/`, etc.).

---

## Phase Roadmap

| Phase | Plan File | Tasks | Scope & Milestone | Depends On |
|---|---|---|---|---|
| **Phase 1** | [`phase-1-tokens-primitives.md`](./2026-12-07-full-ui-refactor/phase-1-tokens-primitives.md) | Tasks 1–2 | Soft Cloud Blue tokens, 6px thin scrollbars, `color-scheme: light`, `DESIGN.md`, `Icons.tsx`, `BotAvatar.css`, `useConversationDays`, base primitives (`Button`, `Field`, `BottomNav`, `ShopStatusCard`). | — |
| **Phase 2** | [`phase-2-responsive-shells.md`](./2026-12-07-full-ui-refactor/phase-2-responsive-shells.md) | Task 3 | Single-DOM `CustomerShell` & `AdminShell` (Desktop `>= 960px` sidebar ↔ Mobile `< 960px` top/bottom chrome) + `CustomerShellProvider` & `AdminShellProvider` + unit tests. | Phase 1 |
| **Phase 3** | [`phase-3-messenger-chat.md`](./2026-12-07-full-ui-refactor/phase-3-messenger-chat.md) | Tasks 4–5 | Framed `#FAFBFD` LLM bubbles, pill `ToolProgress` (SVG), Messenger Business `ConfirmButtons` (single DOM: inline Desktop / sticky Bottom Sheet Mobile), `ChatScreen` Quick-Reply empty state & auto-expanding text-only composer, delete `useSpeechInput.{ts,test.ts}`. | Phase 1, Phase 2 |
| **Phase 4** | [`phase-4-customer-screens.md`](./2026-12-07-full-ui-refactor/phase-4-customer-screens.md) | Task 6 | Facebook-style elevated `LoginScreen` with official `salona-logo.png`, soft-cloud `AppointmentCard`, `MyAppointmentsScreen`, `ChatHistoryScreen`, `PastChatScreen`, and `CustomerShellProvider` wiring in `App.tsx`. | Phase 2 |
| **Phase 5** | [`phase-5-admin-and-verify.md`](./2026-12-07-full-ui-refactor/phase-5-admin-and-verify.md) | Task 7 | Unify `AdminDashboard`, `CustomersScreen`, `BookForCustomer`, `ShopHoursScreen` in `AdminShell` + `AdminShellProvider`, polish all 5 Admin CSS modules (including tactile `56px` weekday rows), and run full test/lint/build/browser verification gate. | Phase 2, Phase 4 |

> **Parallelism note:** After **Phase 2** lands, **Phase 3** (`ChatScreen` & chat primitives) and **Phase 4** (`Login` & secondary customer screens) touch disjoint files except `App.tsx` (owned by Phase 4 → Phase 5), so phases can be executed cleanly one-by-one with a user checkpoint after each phase if desired.

---

## Final Release Verification Gate (End of Phase 5)

```bash
PATH="$HOME/.nvm/versions/node/v24.23.0/bin:$PATH" npm --prefix frontend test
PATH="$HOME/.nvm/versions/node/v24.23.0/bin:$PATH" npm --prefix frontend run lint
PATH="$HOME/.nvm/versions/node/v24.23.0/bin:$PATH" npm --prefix frontend run build
! grep -rn "useSpeechInput" frontend/src/
git diff --stat c3a53a1..HEAD
```

Followed by real Chrome browser visual inspection at **Desktop `1280×800`** and **Mobile `390×844`**.
