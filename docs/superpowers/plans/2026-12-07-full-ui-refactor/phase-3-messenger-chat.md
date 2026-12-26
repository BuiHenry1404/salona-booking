# Phase 3: Messenger Chat Experience (Framed Bubbles, Composer Lock & Voice Removal)

> **Index:** [2026-12-07-full-ui-refactor.md](../2026-12-07-full-ui-refactor.md) · **Spec:** [2026-12-07-full-ui-refactor-design.md](../../specs/2026-12-07-full-ui-refactor-design.md)
> **Depends on:** [Phase 1](./phase-1-tokens-primitives.md), [Phase 2](./phase-2-responsive-shells.md) · **Unlocks:** Complete Messenger chat experience on `/`

**Phase Goal:** Refactor `MessageBubble` (framed `#FAFBFD` LLM bubbles + solid `#1D4E89` user bubbles), pill `ToolProgress`, Messenger Business `ConfirmButtons` (single DOM: inline on Desktop, sticky Bottom Sheet on Mobile), and `ChatScreen` (Quick-Reply empty state, auto-expanding 1–4 row text-only composer, zero voice/mic input). Delete dead `useSpeechInput.{ts,test.ts}`.

**Phase Exit Gate:**
```bash
PATH="$HOME/.nvm/versions/node/v24.23.0/bin:$PATH" npm --prefix frontend test -- \
  src/components/MessageBubble.test.tsx \
  src/components/ToolProgress.test.tsx \
  src/components/ConfirmButtons.test.tsx \
  src/screens/ChatScreen.test.tsx
! grep -rn "useSpeechInput" frontend/src/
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
