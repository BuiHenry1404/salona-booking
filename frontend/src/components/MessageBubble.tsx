import { useEffect, useMemo, useState } from "react";
import { BotAvatar } from "./BotAvatar";
import "./MessageBubble.css";

export interface MessageBubbleProps {
  role: "user" | "bot";
  text: string;
  /** Câu của khách gõ lúc mất mạng, còn nằm trong hàng đợi chưa gửi được. */
  pending?: boolean;
  /** Bot đang stream từng chữ trực tiếp từ server. */
  streaming?: boolean;
  /** Tin nhắn mẫu/code hiện dần mượt từng cụm từ ở frontend. */
  animateReveal?: boolean;
}

const REVEAL_TICK_MS = 28;

function prefersReducedMotion(): boolean {
  return (
    typeof window !== "undefined" &&
    Boolean(window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches)
  );
}

/**
 * MỘT bong bóng chat, tách riêng để màn hình chat hôm nay và màn xem lại
 * ngày cũ (task 4b) vẽ giống hệt nhau — khách không phải học lại cách đọc.
 *
 * Chỉ vẽ — không tự xử lý sự kiện/hàng đợi, việc đó của `useAgentStream`.
 */
export function MessageBubble({
  role,
  text,
  pending,
  streaming,
  animateReveal,
}: MessageBubbleProps) {
  const chunks = useMemo(() => text.match(/\S+\s*|\s+/g) ?? [text], [text]);
  const shouldReveal =
    role === "bot" && Boolean(animateReveal) && chunks.length > 1 && !prefersReducedMotion();
  const revealKey = shouldReveal ? text : "";

  const [reveal, setReveal] = useState(() => ({
    key: revealKey,
    count: shouldReveal ? 1 : chunks.length,
  }));

  useEffect(() => {
    if (!shouldReveal) return;
    let count = 1;
    const id = window.setInterval(() => {
      count += 1;
      setReveal({ key: revealKey, count });
      if (count >= chunks.length) {
        window.clearInterval(id);
      }
    }, REVEAL_TICK_MS);
    return () => window.clearInterval(id);
  }, [shouldReveal, revealKey, chunks.length]);

  const effectiveCount = !shouldReveal
    ? chunks.length
    : reveal.key === revealKey
      ? reveal.count
      : 1;

  const revealing = shouldReveal && effectiveCount < chunks.length;
  const displayedText = revealing ? chunks.slice(0, effectiveCount).join("") : text;
  const showCaret = Boolean(streaming) || revealing;

  return (
    <div className={role === "bot" ? "bubble__wrap bubble__wrap--bot" : "bubble__wrap"}>
      {/* Ảnh đại diện Salona đứng cạnh bong bóng bot; phía khách không có
          ảnh — bên phải đã đủ tín hiệu "câu này của mình". */}
      {role === "bot" && <BotAvatar />}
      <p
        className={role === "user" ? "bubble bubble--me" : "bubble bubble--bot"}
        aria-label={revealing ? text : undefined}
      >
        {displayedText}
        {showCaret && <span className="bubble__caret" aria-hidden="true" />}
      </p>
      {/* Câu gõ lúc mất mạng: giữ nguyên trên màn hình, nói rõ là chưa gửi
          được và máy đang tự lo. Khách không phải gõ lại. */}
      {pending && <p className="bubble__pending">Đang gửi lại…</p>}
    </div>
  );
}
