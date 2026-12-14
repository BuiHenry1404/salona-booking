import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent, KeyboardEvent } from "react";
import { Link } from "react-router-dom";
import { BottomNav } from "../components/BottomNav";
import { BotAvatar } from "../components/BotAvatar";
import { ConfirmButtons } from "../components/ConfirmButtons";
import { MessageBubble } from "../components/MessageBubble";
import { ShopStatusCard } from "../components/ShopStatusCard";
import { ToolProgress } from "../components/ToolProgress";
import { useAuth } from "../auth/AuthContext";
import { useAgentStream } from "../hooks/useAgentStream";
import { useShopStatus } from "../hooks/useShopStatus";
import { useSpeechInput } from "../hooks/useSpeechInput";
import "./ChatScreen.css";

/**
 * Màn hình chính: thẻ trạng thái tiệm, khung chat, ô nhập có mic.
 * `useAgentStream` quản lý các lượt chat, hàng đợi và đề xuất mới nhất.
 */
export function ChatScreen() {
  // Đọc TRONG component chứ không phải hằng số module: hằng số bị đóng băng
  // lúc import, `vi.stubEnv` trong test sẽ không tác dụng.
  const shopPhone = import.meta.env.VITE_SHOP_PHONE ?? "";
  const {
    messages,
    steps,
    phase,
    streamingText,
    statusLabel,
    connected,
    offline,
    failed,
    interrupt,
    interruptStale,
    send,
    confirm,
  } = useAgentStream();
  const { status, loading } = useShopStatus();
  const { fullName } = useAuth();
  const [draft, setDraft] = useState("");
  const logRef = useRef<HTMLElement>(null);
  const bottomRef = useRef<HTMLDivElement>(null);
  const prevScrollRef = useRef<{ el: Element; height: number } | null>(null);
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
  // Transcript NỐI THÊM vào ô nhập (không gửi ngay) — khách muốn xem lại và
  // sửa trước khi gửi. Nối tại ranh giới bằng đúng MỘT khoảng trắng: bỏ
  // whitespace thừa ở đuôi draft, trim transcript phòng thủ, draft toàn
  // whitespace thì transcript thành nội dung duy nhất. Nội dung/newline ở
  // GIỮA draft không đụng.
  const speech = useSpeechInput((text) =>
    setDraft((prev) => {
      const piece = text.trim();
      if (!piece) return prev;
      const base = prev.replace(/\s+$/, "");
      return base ? `${base} ${piece}` : piece;
    }),
  );

  useEffect(() => {
    if (composerLocked && speech.listening) {
      speech.stop();
    }
  }, [composerLocked, speech.listening, speech.stop]);

  useEffect(() => {
    const el = logRef.current;
    const scroller = el && el.scrollHeight > el.clientHeight ? el : document.documentElement;
    const prev = prevScrollRef.current;
    // Measure against pre-growth height so >120px insertions (e.g. ConfirmButtons)
    // do not look like the user scrolled up.
    const referenceHeight =
      prev && prev.el === scroller
        ? Math.min(prev.height, scroller.scrollHeight)
        : scroller.scrollHeight;
    const scrolledUp =
      referenceHeight > 0 && referenceHeight - scroller.scrollTop - scroller.clientHeight > 120;
    prevScrollRef.current = { el: scroller, height: scroller.scrollHeight };
    if (scrolledUp) {
      return;
    }
    // CSS reduced-motion không kiểm soát được behavior JS — hỏi trực tiếp.
    const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches;
    bottomRef.current?.scrollIntoView({
      behavior: reduce || phase === "streaming" ? "auto" : "smooth",
    });
  }, [messages, steps, phase, statusLabel, streamingText, interrupt]);

  const sendDraft = useCallback(() => {
    if (composerLocked) return;
    const text = draft.trim();
    if (!text) return;
    send(text); // offline thì hook tự xếp hàng đợi — UI không chặn
    setDraft("");
  }, [composerLocked, draft, send]);

  // Enter = gửi, Shift+Enter = xuống dòng, đang gõ IME = không gửi (Enter
  // lúc này là chọn chữ gợi ý). Form submit và Enter dùng CHUNG sendDraft.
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

  return (
    <div className="chat">
      <header className="chat__head">
        <ShopStatusCard status={status} loading={loading} />
        <Link
          to="/lich-su"
          style={{
            display: "flex",
            alignItems: "center",
            minHeight: "var(--tap)",
            marginTop: "var(--s2)",
            fontSize: 19,
            fontWeight: 600,
            color: "var(--color-primary)",
          }}
        >
          Xem các cuộc trò chuyện trước
        </Link>
      </header>

      <main className="chat__log" ref={logRef}>
        {messages.length === 0 && (
          // Empty state thuần UI — không push vào useAgentStream để thành
          // một "message": nó sẽ bị trộn lẫn logic dòng chở.
          <div className="chat__hellorow">
            <BotAvatar />
            <p className="chat__hello">
              Dạ chào {fullName || "anh chị"}. Anh chị muốn đặt lịch giờ nào thì nhắn cho em ạ.
            </p>
          </div>
        )}

        {messages.map((m) => (
          <MessageBubble
            key={m.id}
            role={m.role}
            text={m.text}
            pending={m.pending}
            animateReveal={m.animateReveal}
          />
        ))}

        <ToolProgress steps={steps} />

        {(phase === "thinking" || (phase === "tool" && Boolean(statusLabel))) && (
          <div className="thinking" role="status">
            <BotAvatar />
            <span className="thinking__text">{statusLabel ?? "Đang đọc tin nhắn…"}</span>
            <span className="thinking__dots" aria-hidden="true">
              <span className="dot" />
              <span className="dot" />
              <span className="dot" />
            </span>
          </div>
        )}

        {phase === "streaming" && Boolean(streamingText) && (
          <MessageBubble role="bot" text={streamingText} streaming />
        )}

        {interrupt && (
          <>
            <ConfirmButtons
              interrupt={interrupt}
              onConfirm={(action) => confirm(action, interrupt.id)}
              expired={proposalExpired}
              offline={!connected}
              disabled={phase !== "idle" || interruptStale}
            />
            {composerLocked && (
              <p className="confirm-lock-hint" role="status">
                Anh chị bấm một nút trên thẻ để tiếp tục ạ.
              </p>
            )}
          </>
        )}

        {offline && <p className="alert alert--warn">Mất mạng, đang thử lại…</p>}

        {/* AI hỏng thì vẫn phải còn một đường đi tiếp. Người lớn tuổi gọi
            điện thoải mái hơn gõ lại câu hỏi, nên nút này to bằng nút gửi.
            Không có số điện thoại thì không render link chết. */}
        {failed && shopPhone.trim() !== "" && (
          <a className="callbtn" href={`tel:${shopPhone}`}>
            Gọi cho tiệm: {shopPhone}
          </a>
        )}
        <div ref={bottomRef} />
      </main>

      <form className="chat__bar" onSubmit={onSubmit}>
        <label className="sr-only" htmlFor="draft">
          Nhắn cho tiệm
        </label>
        <textarea
          id="draft"
          className="chat__input"
          rows={2}
          value={draft}
          disabled={composerLocked}
          placeholder="Anh chị nhắn ở đây…"
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={onKeyDown}
        />
        {speech.supported && (
          // type="button" để bấm mic không submit form.
          <button
            type="button"
            className={speech.listening ? "iconbtn iconbtn--on" : "iconbtn"}
            disabled={composerLocked}
            onClick={speech.toggle}
            aria-label={speech.listening ? "Dừng nói" : "Nói thay vì gõ"}
          >
            <svg width="26" height="26" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
              <path d="M12 15a3 3 0 0 0 3-3V6a3 3 0 1 0-6 0v6a3 3 0 0 0 3 3z" />
              <path d="M19 11a1 1 0 1 0-2 0 5 5 0 0 1-10 0 1 1 0 1 0-2 0 7 7 0 0 0 6 6.92V21h2v-3.08A7 7 0 0 0 19 11z" />
            </svg>
          </button>
        )}
        <button type="submit" className="iconbtn iconbtn--send" disabled={composerLocked || !draft.trim()}>
          Gửi
        </button>
      </form>

      <BottomNav />
    </div>
  );
}
