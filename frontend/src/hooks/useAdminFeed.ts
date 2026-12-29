import { useCallback, useEffect, useRef, useState } from "react";
import { acquireSocket, releaseSocket } from "../lib/socket";
import { useAuth } from "../auth/AuthContext";
import { api } from "../lib/api";
import { vnDay } from "../lib/viDate";
import type { AppointmentResponse, ServiceRef } from "../lib/api";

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

export function todayInVn(): string {
  return vnDay(new Date());
}

/**
 * Lịch hôm nay của chủ tiệm: nạp bằng REST rồi để Socket.IO đẩy thêm/bớt;
 * socket nối lại thì nạp lại, vì sự kiện phát lúc mất kết nối không được gửi
 * bù. Socket dùng chung qua acquireSocket()/releaseSocket() — phải gỡ ĐÚNG
 * handler của mình khi dọn để không đụng listener của hook khác.
 */
export function useAdminFeed(day: string = todayInVn()) {
  const { token } = useAuth();
  const [appointments, setAppointments] = useState<AdminFeedItem[]>([]);
  const [newIds, setNewIds] = useState<Set<string>>(new Set());
  const [error, setError] = useState<string | null>(null);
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
      setAppointments(list);
      setError(null);
    } catch (err) {
      if (mine !== latest.current) return;
      reloadOnConnect.current = true;
      // Lỗi đã được api client dịch sẵn sang câu tiếng Việt thân thiện.
      setError(err instanceof Error ? err.message : "Không xem được lịch ạ.");
    }
  }, [day]);

  useEffect(() => {
    void reload();
  }, [reload]);

  useEffect(() => {
    if (!token) return;
    const socket = acquireSocket();
    if (socket.connected) reloadOnConnect.current = true;

    const onConnect = () => {
      if (reloadOnConnect.current) void reload();
      reloadOnConnect.current = true;
    };

    // Nối trục trặc: sự kiện có thể đã lỡ từ sau lượt nạp lúc mount.
    const onConnectError = () => {
      reloadOnConnect.current = true;
    };

    const onCreated = (data: AdminFeedItem) => {
      // Chỉ nhận lịch của đúng ngày đang xem — khách đặt cho tuần sau không
      // được nhảy vào danh sách hôm nay.
      if (vnDay(data.start_at) !== day) return;

      changes.current += 1;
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
      setAppointments((prev) => prev.filter((a) => a.id !== data.id));
      setNewIds((prev) => {
        const next = new Set(prev);
        next.delete(data.id);
        return next;
      });
    };

    socket.on("connect", onConnect);
    socket.on("connect_error", onConnectError);
    socket.on("appointment_created", onCreated);
    socket.on("appointment_cancelled", onCancelled);

    return () => {
      // Gỡ ĐÚNG handler rồi mới trả socket — socket dùng chung với
      // `useShopStatus`/`useAgentStream`.
      socket.off("connect", onConnect);
      socket.off("connect_error", onConnectError);
      socket.off("appointment_created", onCreated);
      socket.off("appointment_cancelled", onCancelled);
      releaseSocket();
    };
  }, [token, day, reload]);

  return { appointments, newIds, error, reload };
}
