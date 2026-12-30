import { useCallback, useEffect, useRef, useState } from "react";
import { acquireSocket, releaseSocket } from "../lib/socket";
import { useAuth } from "../auth/AuthContext";
import { api } from "../lib/api";
import { vnDay } from "../lib/viDate";
import type { AppointmentResponse, ServiceRef } from "../lib/api";
import { todayInVn, useTodayInVn } from "./useTodayInVn";

export { todayInVn };

/** Mất kết nối quá ngần này mới báo: xoay phiên cũng ngắt rồi nối lại, nhưng
 * thường xong trong chừng một giây. */
const OFFLINE_NOTICE_MS = 3000;

/** Payload THẬT của sự kiện socket `appointment_created` (SocketNotifier
 * gửi 7 field này, KHÔNG có duration_minutes/status — đừng bịa thêm). */
export interface AdminFeedItem {
  id: string;
  start_at: string;
  end_at: string;
  user_name: string | null;
  phone: string | null;
  note: string | null;
  services: ServiceRef[];
}

/**
 * Lịch hôm nay của chủ tiệm: nạp bằng REST rồi để Socket.IO đẩy thêm/bớt;
 * socket nối lại thì nạp lại, vì sự kiện phát lúc mất kết nối không được gửi
 * bù. Lịch hiện ra nhờ nạp lại cũng được đánh dấu mới. Qua nửa đêm giờ Việt Nam
 * thì tự sang ngày mới. Socket dùng chung qua acquireSocket()/releaseSocket() — phải gỡ ĐÚNG
 * handler của mình khi dọn để không đụng listener của hook khác.
 */
export function useAdminFeed(fixedDay?: string) {
  const today = useTodayInVn();
  const day = fixedDay ?? today;
  const { token } = useAuth();
  const [appointments, setAppointments] = useState<AdminFeedItem[]>([]);
  const [newIds, setNewIds] = useState<Set<string>>(new Set());
  const [error, setError] = useState<string | null>(null);
  const [offline, setOffline] = useState(false);
  // Các lịch đã biết của `day`; null là chưa nạp được lần nào, lúc đó không có
  // gì để so nên không gọi lịch nào là mới.
  const known = useRef<Set<string> | null>(null);
  // Lần "connect" kế tiếp có phải nạp lại không. Chỉ lần nối đầu tiên suôn sẻ
  // là không: lượt nạp lúc mount đã lo. Là ref chứ không phải biến trong effect:
  // phiên hết hạn thì token được xoay, effect chạy lại với socket MỚI và
  // "connect" đầu tiên của socket đó vẫn là một lần nối lại.
  const reloadOnConnect = useRef(false);
  // Số thứ tự của lượt nạp MỚI NHẤT — lượt cũ về muộn (vd của ngày trước) thì bỏ.
  const latest = useRef(0);
  // Đếm sự kiện socket đã áp vào danh sách, để biết phản hồi REST có bị cũ không.
  const changes = useRef(0);

  const reload = useCallback(async () => {
    const mine = ++latest.current;
    try {
      let list: AppointmentResponse[];
      let seen: number;
      // Có sự kiện tới giữa chừng thì không biết phản hồi đã gồm nó hay chưa:
      // áp vào có thể xóa lịch mới hoặc dựng lại lịch đã hủy, nên hỏi lại.
      do {
        seen = changes.current;
        // Bare array AppointmentResponse[] — đủ field cho AdminFeedItem.
        list = await api.get<AppointmentResponse[]>(`/api/v1/appointments/day/${day}`);
        if (mine !== latest.current) return;
      } while (changes.current !== seen);
      const before = known.current;
      const ids = new Set(list.map((a) => a.id));
      known.current = ids;
      setAppointments(list);
      setNewIds(
        (prev) => new Set([...ids].filter((id) => prev.has(id) || (before && !before.has(id)))),
      );
      setError(null);
    } catch (err) {
      if (mine !== latest.current) return;
      reloadOnConnect.current = true;
      // Lỗi đã được api client dịch sẵn sang câu tiếng Việt thân thiện.
      setError(err instanceof Error ? err.message : "Không xem được lịch ạ.");
    }
  }, [day]);

  useEffect(() => {
    // Sang ngày khác: bỏ lịch ngày cũ ngay, lỡ lượt nạp hỏng thì cũng không
    // còn lịch hôm qua nằm dưới chữ "Lịch hôm nay".
    known.current = null;
    setAppointments([]);
    setNewIds(new Set());
    setError(null);
    void reload();
  }, [reload]);

  useEffect(() => {
    if (!token) return;
    const socket = acquireSocket();
    if (socket.connected) reloadOnConnect.current = true;

    let noticeTimer: ReturnType<typeof setTimeout> | undefined;
    const noticeSoon = () => {
      noticeTimer ??= setTimeout(() => setOffline(true), OFFLINE_NOTICE_MS);
    };
    const clearNotice = () => {
      clearTimeout(noticeTimer);
      noticeTimer = undefined;
    };
    // Đếm từ lúc bắt đầu nối chứ không chờ sự kiện lỗi: bắt tay bị treo thì
    // socket im lặng hoàn toàn.
    if (socket.connected) setOffline(false);
    else noticeSoon();

    const onConnect = () => {
      clearNotice();
      setOffline(false);
      if (reloadOnConnect.current) void reload();
      reloadOnConnect.current = true;
    };

    // Nối trục trặc: sự kiện có thể đã lỡ từ sau lượt nạp lúc mount.
    const onConnectError = () => {
      reloadOnConnect.current = true;
    };

    const onDisconnect = () => noticeSoon();

    const onCreated = (data: AdminFeedItem) => {
      // Chỉ nhận lịch của đúng ngày đang xem — khách đặt cho tuần sau không
      // được nhảy vào danh sách hôm nay.
      if (vnDay(data.start_at) !== day) return;

      changes.current += 1;
      known.current?.add(data.id);
      setAppointments((prev) =>
        prev.some((a) => a.id === data.id)
          ? prev
          : [...prev, data].sort((a, b) => a.start_at.localeCompare(b.start_at)),
      );
      setNewIds((prev) => {
        const next = new Set(prev);
        next.add(data.id);
        return next;
      });
    };

    const onCancelled = (data: { id: string; start_at: string }) => {
      changes.current += 1;
      known.current?.delete(data.id);
      setAppointments((prev) => prev.filter((a) => a.id !== data.id));
      setNewIds((prev) => {
        const next = new Set(prev);
        next.delete(data.id);
        return next;
      });
    };

    socket.on("connect", onConnect);
    socket.on("connect_error", onConnectError);
    socket.on("disconnect", onDisconnect);
    socket.on("appointment_created", onCreated);
    socket.on("appointment_cancelled", onCancelled);

    return () => {
      clearNotice();
      // Gỡ ĐÚNG handler rồi mới trả socket — socket dùng chung với
      // `useShopStatus`/`useAgentStream`.
      socket.off("connect", onConnect);
      socket.off("connect_error", onConnectError);
      socket.off("disconnect", onDisconnect);
      socket.off("appointment_created", onCreated);
      socket.off("appointment_cancelled", onCancelled);
      releaseSocket();
    };
  }, [token, day, reload]);

  return { appointments, newIds, error, offline, reload };
}
