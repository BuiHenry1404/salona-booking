import { useCallback, useEffect, useRef, useState } from "react";
import { acquireSocket, releaseSocket } from "../lib/socket";
import type { Socket } from "../lib/socket";
import { newMessageId } from "../lib/id";
import { vnDay } from "../lib/viDate";

export type Phase = "idle" | "thinking" | "tool" | "streaming";
export type ProposalAction = "approve" | "reject" | "change_time";

const GENERIC_TOOL_LABEL = "Đang xử lý…";

export interface ChatMessage {
  id: string;
  role: "user" | "bot";
  text: string;
  /** Tin nhắn còn nằm trong hàng đợi, chưa gửi lên server. */
  pending?: boolean;
  /** Hiện dần mượt từng cụm từ ở frontend cho câu mẫu/code không stream từ server. */
  animateReveal?: boolean;
}

export interface ToolStep {
  name: string;
  label: string;
  done: boolean;
  ok: boolean;
}

export interface BookingInterrupt {
  id: string;
  value: {
    type: "booking_proposal";
    proposal_id: string;
    kind: "book" | "move" | "cancel";
    summary: string;
    expires_at: string;
    actions: Array<{ action: ProposalAction; label: string }>;
  };
}

interface ScopedEvent {
  client_message_id?: string;
}

interface StatusEvent extends ScopedEvent {
  label?: string;
}

interface TokenEvent extends ScopedEvent {
  text?: string;
}

interface ToolEvent extends ScopedEvent {
  name: string;
  label?: string;
  ok?: boolean;
}

interface CompleteEvent {
  answer: string;
  client_message_id: string;
  turn_id: string;
  thread_id: string;
  thread_day?: string;
  interrupt: BookingInterrupt | null;
}

type Request =
  | {
      event: "send_message";
      payload: { message: string; message_id: string; thread_id?: string; interrupt_id?: string };
    }
  | {
      event: "confirm_proposal";
      payload: { action: ProposalAction; message_id: string; thread_id: string; interrupt_id: string };
    };

type QueuedText = { message: string; messageId: string };

interface ThreadScope {
  threadId: string;
  day?: string;
  interrupt: BookingInterrupt | null;
  needsReconciliation: boolean;
}

function automaticScope(current: ThreadScope | null): ThreadScope | null {
  if (!current) return null;
  const now = new Date();
  if (current.day === vnDay(now) || current.needsReconciliation) return current;
  return current.interrupt && now.getTime() < Date.parse(current.interrupt.value.expires_at) ? current : null;
}

export function useAgentStream() {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [steps, setSteps] = useState<ToolStep[]>([]);
  const [phase, setPhase] = useState<Phase>("idle");
  const [streamingText, setStreamingText] = useState("");
  const [statusLabel, setStatusLabel] = useState<string | null>(null);
  const [connected, setConnected] = useState(false);
  const [offline, setOffline] = useState(false);
  const [failed, setFailed] = useState(false);
  const [interrupt, setInterrupt] = useState<BookingInterrupt | null>(null);
  const [interruptStale, setInterruptStale] = useState(false);
  const socketRef = useRef<Socket | null>(null);
  const scope = useRef<ThreadScope | null>(null);
  const active = useRef<{ request: Request; ordered: boolean } | null>(null);
  const openGeneration = useRef(0);
  const processedTurns = useRef(new Set<string>());
  const queue = useRef<QueuedText[]>([]);
  const phaseRef = useRef<Phase>("idle");
  const hadLiveStreamRef = useRef(false);

  const updatePhase = useCallback((next: Phase) => {
    phaseRef.current = next;
    setPhase(next);
  }, []);

  const beginTurn = useCallback((kind: "message" | "button" = "message") => {
    setSteps([]);
    setStreamingText("");
    hadLiveStreamRef.current = false;
    setFailed(false);
    setStatusLabel(kind === "button" ? "Đang xử lý…" : "Đang đọc tin nhắn…");
    updatePhase("thinking");
  }, [updatePhase]);

  const startRequest = useCallback((socket: Socket, request: Request, ordered: boolean) => {
    // Ghi vào ref trước khi emit để lần bấm thứ hai không chờ React render.
    openGeneration.current++;
    active.current = { request, ordered };
    beginTurn(request.event === "confirm_proposal" ? "button" : "message");
    socket.emit(request.event, request.payload);
  }, [beginTurn]);

  const startText = useCallback((socket: Socket, { message, messageId }: QueuedText, queued: boolean) => {
    const current = automaticScope(scope.current);
    const interruptId = current?.interrupt?.id;
    const threadId = current?.threadId;
    startRequest(socket, {
      event: "send_message",
      payload: {
        message,
        message_id: messageId,
        ...(threadId && { thread_id: threadId }),
        ...(interruptId && { interrupt_id: interruptId }),
      },
    }, queued || Boolean(interruptId));
  }, [startRequest]);

  const sendNext = useCallback(() => {
    const socket = socketRef.current;
    if (!socket?.connected || active.current) return;

    const waiting = queue.current.shift();
    if (!waiting) return;
    setMessages((prev) => prev.map((m) => m.id === waiting.messageId ? { ...m, pending: false } : m));
    // Chỉ bind scope lúc gửi lần đầu. Tin trước có thể đã mở interrupt mới.
    startText(socket, waiting, true);
  }, [startText]);

  useEffect(() => {
    const socket = acquireSocket();
    socketRef.current = socket;
    setConnected(socket.connected);

    let mounted = true;
    const openThread = () => {
      const generation = ++openGeneration.current;
      const current = automaticScope(scope.current);
      socket.emit("open_thread", current ? { thread_id: current.threadId } : {}, (data: {
        error?: string; thread_id: string | null; thread_day?: string; interrupt: BookingInterrupt | null;
      }) => {
        if (!mounted || generation !== openGeneration.current || !data || data.error) return;
        scope.current = data.thread_id ? {
          threadId: data.thread_id, day: data.thread_day, interrupt: data.interrupt, needsReconciliation: false,
        } : null;
        setInterrupt(data.interrupt);
        setInterruptStale(false);
      });
    };

    const onConnect = () => {
      setConnected(true);
      setOffline(false);
      // Retry giữ nguyên cả envelope vì server dùng scope và ID để replay.
      const request = active.current?.request;
      if (request) {
        beginTurn(request.event === "confirm_proposal" ? "button" : "message");
        socket.emit(request.event, request.payload);
      } else if (queue.current.length) {
        sendNext();
      } else {
        openThread();
      }
    };

    const onDisconnect = () => {
      openGeneration.current++;
      setConnected(false);
      setOffline(true);
    };

    const isActive = (data?: ScopedEvent) => {
      const request = active.current?.request;
      return request && (data?.client_message_id === undefined
        || data.client_message_id === request.payload.message_id);
    };

    const onTurnStarted = (data?: ScopedEvent) => {
      if (isActive(data)) {
        beginTurn(active.current?.request.event === "confirm_proposal" ? "button" : "message");
      }
    };

    const onStatus = (data?: StatusEvent) => {
      if (isActive(data) && phaseRef.current !== "streaming") {
        setStatusLabel(data?.label || null);
      }
    };

    const onToolStarted = (data: ToolEvent) => {
      if (!isActive(data)) return;
      updatePhase("tool");
      setStatusLabel(null);
      setStreamingText("");
      hadLiveStreamRef.current = false;
      const label = data.label || GENERIC_TOOL_LABEL;
      setSteps((prev) => [...prev, { name: data.name, label, done: false, ok: true }]);
    };

    const onToolFinished = (data: ToolEvent) => {
      if (!isActive(data)) return;
      setSteps((prev) => {
        let targeted = -1;
        for (let i = prev.length - 1; i >= 0; i -= 1) {
          if (prev[i].name === data.name && !prev[i].done) {
            targeted = i;
            break;
          }
        }
        if (targeted < 0) return prev;
        return prev.map((step, i) =>
          i === targeted ? { ...step, done: true, ok: data.ok ?? true } : step,
        );
      });
    };

    const onToken = (data?: TokenEvent) => {
      const text = data?.text;
      if (!isActive(data) || typeof text !== "string" || text.length === 0) return;
      hadLiveStreamRef.current = true;
      updatePhase("streaming");
      setStatusLabel(null);
      setStreamingText((prev) => prev + text);
    };

    const onStreamReset = (data?: ScopedEvent) => {
      if (!isActive(data)) return;
      hadLiveStreamRef.current = false;
      setStreamingText("");
      if (phaseRef.current === "streaming") {
        setStatusLabel("Đang chuẩn bị câu trả lời…");
        updatePhase("thinking");
      }
    };

    const onComplete = (data: CompleteEvent) => {
      const turn = active.current;
      if (!turn || !data?.turn_id || !data.thread_id
        || data.client_message_id !== turn.request.payload.message_id
        || processedTurns.current.has(data.turn_id)) return;
      processedTurns.current.add(data.turn_id);
      active.current = null;
      const previous = scope.current;
      scope.current = {
        threadId: data.thread_id,
        // Replay cũ có thể thiếu ngày. Chỉ dùng ngày đã biết của đúng thread.
        day: data.thread_day ?? (previous?.threadId === data.thread_id ? previous.day : undefined),
        interrupt: data.interrupt,
        needsReconciliation: false,
      };
      setInterrupt(data.interrupt);
      setInterruptStale(false);

      const shouldAnimateReveal = !hadLiveStreamRef.current;
      hadLiveStreamRef.current = false;
      if (data.answer) {
        const answer: ChatMessage = {
          id: data.turn_id,
          role: "bot",
          text: data.answer,
          ...(shouldAnimateReveal ? { animateReveal: true } : {}),
        };
        setMessages((prev) => [...prev, answer]);
      }
      setStreamingText("");
      setStatusLabel(null);
      setSteps([]);
      updatePhase("idle");
      setFailed(false);
      sendNext();
    };

    const onError = (data: ScopedEvent & { message?: string; code?: string }) => {
      const request = active.current?.request;
      if (!request || !isActive(data)) return;
      active.current = null;
      const current = scope.current;
      if (data?.code === "stale" && current?.interrupt && current.interrupt.id === request.payload.interrupt_id) {
        // Giữ thẻ trên màn hình, ngừng dùng ID cũ cho tới khi server trả đề xuất mới.
        scope.current = { ...current, interrupt: null, needsReconciliation: true };
        setInterruptStale(true);
      }
      hadLiveStreamRef.current = false;
      setStreamingText("");
      setStatusLabel(null);
      setSteps([]);
      updatePhase("idle");
      setFailed(true);
      const answer: ChatMessage = {
        id: newMessageId(),
        role: "bot" as const,
        text: data?.message ?? "Máy đang bận chút xíu, anh chị nhắn lại giúp em nhé.",
      };
      setMessages((prev) => [...prev, answer]);
      sendNext();
    };

    const handlers: Array<[string, (data?: unknown) => void]> = [
      ["connect", onConnect],
      ["disconnect", onDisconnect],
      ["turn_started", onTurnStarted as (data: unknown) => void],
      ["status", onStatus as (data: unknown) => void],
      ["tool_started", onToolStarted as (data: unknown) => void],
      ["tool_finished", onToolFinished as (data: unknown) => void],
      ["token", onToken as (data: unknown) => void],
      ["stream_reset", onStreamReset as (data: unknown) => void],
      ["complete", onComplete as (data: unknown) => void],
      ["error", onError as (data: unknown) => void],
    ];
    handlers.forEach(([event, handler]) => socket.on(event, handler));

    if (socket.connected) onConnect();

    return () => {
      mounted = false;
      // Socket dùng chung với useShopStatus, nên chỉ gỡ đúng handler của mình.
      handlers.forEach(([event, handler]) => socket.off(event, handler));
      socketRef.current = null;
      releaseSocket();
    };
  }, [beginTurn, sendNext, updatePhase]);

  const send = useCallback((text: string) => {
    const message = text.trim();
    if (!message) return;
    const messageId = newMessageId();
    const socket = socketRef.current;
    // Xếp hàng sau lượt resume hoặc lượt vừa lấy từ hàng đợi. Câu hỏi live
    // thông thường vẫn có thể thay lượt live trước đó.
    const pending = !socket?.connected || Boolean(active.current?.ordered);
    setMessages((prev) => [...prev, { id: messageId, role: "user", text: message, pending }]);
    if (pending) {
      queue.current.push({ message, messageId });
    } else {
      startText(socket, { message, messageId }, false);
    }
  }, [startText]);

  const confirm = useCallback((action: ProposalAction, interruptId: string) => {
    const socket = socketRef.current;
    const current = scope.current;
    const gate = current?.interrupt;
    if (!socket?.connected || active.current || !gate || gate.id !== interruptId
      || !(Date.now() < Date.parse(gate.value.expires_at))) return;
    const choice = gate.value.actions.find((item) => item.action === action);
    if (!choice) return;

    const messageId = newMessageId();
    setMessages((prev) => [...prev, { id: messageId, role: "user", text: choice.label }]);
    startRequest(socket, {
      event: "confirm_proposal",
      payload: { action, interrupt_id: gate.id, thread_id: current.threadId, message_id: messageId },
    }, true);
  }, [startRequest]);

  return {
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
  };
}
