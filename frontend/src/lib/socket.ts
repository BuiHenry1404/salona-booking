import { io } from "socket.io-client";
import type { Socket } from "socket.io-client";
import { api, ApiError } from "./api";
import { session } from "../auth/session";

const BASE = import.meta.env.VITE_API_BASE ?? "";

let shared: Socket | null = null;
let refCount = 0;
let disposeAuthRecovery: (() => void) | null = null;

/** Chờ bao lâu trước lần thử lại thứ n; hết bảng thì giữ mốc cuối. */
const RECOVERY_DELAYS_MS = [1000, 2000, 5000, 15_000];

/**
 * Gắn cơ chế phục hồi auth cho RIÊNG một socket instance.
 *
 * socket.io-client: `connect_error` mà socket còn `active` là lỗi tạm thời và
 * nó tự reconnect — can thiệp lúc đó chỉ thêm vòng lặp. Chỉ khi `active`
 * === false (server trả lỗi ngay lúc handshake, ví dụ JWT chết) mới cần
 * xoay token rồi chủ động connect lại.
 *
 * Đi qua /auth/me thay vì gọi /auth/refresh trực tiếp: token Bearer chết →
 * api.ts tự refresh bằng cookie HttpOnly → session.save(token mới) → retry.
 * Hết phiên thật (401, hoặc api.ts đã xóa session) thì dừng — api/AuthContext
 * quản lý session, ở đây không tự clear. Lỗi khác (mất mạng, 5xx) thì thử lại,
 * giãn dần: sau "io server disconnect" socket.io KHÔNG tự nối lại, bỏ cuộc là
 * màn hình ngừng cập nhật mà không ai biết.
 *
 * /auth/me được mà handshake vẫn bị từ chối (ví dụ database chập chờn) thì lần
 * đầu xin lại ngay, từ lần thứ hai cũng giãn dần; nối được là đếm lại từ đầu.
 *
 * `recovering` (đang hỏi hoặc đang chờ thử lại) nằm trong closure của TỪNG
 * socket: socket cũ bị release giữa lúc recovery còn treo không được chặn
 * recovery của socket mới. Dùng chung cho cả hai đường vào recovery: `connect_error` (handshake bị từ chối)
 * và `disconnect` lý do "io server disconnect" (server chủ động disconnect(sid)
 * vì phiên hết hạn — xem app/realtime/socketio_service.py).
 *
 * Trả về hàm gỡ mọi handler nội bộ và hủy lượt thử lại đang chờ, để caller
 * gọi đúng một lần khi release.
 */
function installAuthRecovery(socket: Socket): () => void {
  let recovering = false;
  let refusals = 0; // số lần bị từ chối liên tiếp kể từ lần nối được gần nhất
  let retryTimer: ReturnType<typeof setTimeout> | undefined;

  // Chỉ socket đã khởi tạo recovery này được connect — và chỉ khi nó vẫn còn
  // là shared hiện tại (chưa bị release thay bằng socket khác), chưa tự nối lại.
  const needsRecovery = (): boolean => shared === socket && !socket.connected;

  const attempt = (failures: number): void => {
    api.get("/api/v1/auth/me").then(
      () => {
        recovering = false;
        // Auth callback của lần connect kế tiếp sẽ đọc token mới từ session.
        if (needsRecovery()) socket.connect();
      },
      (err: unknown) => {
        const unauthorized = err instanceof ApiError && err.status === 401;
        if (unauthorized || !session.load().token || !needsRecovery()) {
          recovering = false;
          return;
        }
        attemptLater(failures);
      },
    );
  };

  const attemptLater = (failures: number): void => {
    const delay = RECOVERY_DELAYS_MS[Math.min(failures, RECOVERY_DELAYS_MS.length - 1)];
    retryTimer = setTimeout(() => {
      // Trong lúc chờ, khách có thể đã đăng xuất hoặc socket đã tự nối lại.
      if (session.load().token && needsRecovery()) attempt(failures + 1);
      else recovering = false;
    }, delay);
  };

  const recover = (): void => {
    if (recovering) return;
    recovering = true;
    if (refusals > 1) attemptLater(refusals - 2);
    else attempt(0);
  };

  const onConnectError = (): void => {
    if (socket.active) return; // Socket.IO đang tự lo phần reconnect
    if (!recovering) refusals += 1;
    recover();
  };

  const onConnect = (): void => {
    refusals = 0;
  };

  const onDisconnect = (reason: string): void => {
    // Mọi lý do khác ("transport close", "ping timeout", ...) đã nằm trong
    // phạm vi reconnection tự động của Socket.IO.
    if (reason !== "io server disconnect") return;
    recover();
  };

  socket.on("connect", onConnect);
  socket.on("connect_error", onConnectError);
  socket.on("disconnect", onDisconnect);

  return () => {
    clearTimeout(retryTimer);
    socket.off("connect", onConnect);
    socket.off("connect_error", onConnectError);
    socket.off("disconnect", onDisconnect);
  };
}

/**
 * MỘT kết nối duy nhất cho cả app, đếm tham chiếu — app CHỦ ĐỘNG giữ
 * singleton bằng chính mình, không dựa vào việc socket.io-client gộp kết nối
 * theo URL. Mục tiêu: không tạo nhiều connection thừa, và không để một
 * consumer `disconnect()` cái socket mà consumer khác vẫn đang dùng.
 *
 * Đổi lại, mỗi hook PHẢI tự `socket.off(event, handler)` handler của mình khi
 * dọn dẹp, nếu không handler chồng lên nhau sau vài lần chuyển màn hình.
 */
export function acquireSocket(): Socket {
  if (!shared) {
    shared = io(BASE, {
      // KHÔNG pin token: hàm này được gọi lại mỗi lần (re)connect, nên
      // socket không bao giờ xin kết nối bằng JWT đã bị api.ts xoay thay.
      auth: (cb: (payload: { token: string | null }) => void) => {
        cb({ token: session.load().token });
      },
      transports: ["websocket", "polling"],
      reconnection: true,
      reconnectionDelay: 1000,
      reconnectionDelayMax: 5000,
    });
    disposeAuthRecovery = installAuthRecovery(shared);
  }
  refCount += 1;
  return shared;
}

export function releaseSocket(): void {
  refCount -= 1;
  if (refCount <= 0 && shared) {
    const s = shared;
    // Gỡ ĐÚNG các handler nội bộ mình đã đăng ký — không wildcard off(event),
    // để không vô tình gỡ listener của consumer khác cùng nghe sự kiện này.
    if (disposeAuthRecovery) {
      disposeAuthRecovery();
      disposeAuthRecovery = null;
    }
    s.disconnect();
    shared = null;
    refCount = 0;
  }
}

export type { Socket };
