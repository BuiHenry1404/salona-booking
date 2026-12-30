import { useEffect, useState } from "react";
import { vnDay } from "../lib/viDate";

const CHECK_MS = 30_000;

export function todayInVn(): string {
  return vnDay(new Date());
}

/**
 * Ngày hôm nay theo giờ tiệm, tự đổi khi qua nửa đêm. So lại đều đặn thay vì
 * hẹn đúng 0 giờ: máy ngủ thì hẹn giờ đứng, nên so thêm lúc màn hình mở lại.
 */
export function useTodayInVn(): string {
  const [day, setDay] = useState(todayInVn);

  useEffect(() => {
    const check = () => setDay(todayInVn());
    const timer = setInterval(check, CHECK_MS);
    document.addEventListener("visibilitychange", check);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", check);
    };
  }, []);

  return day;
}
