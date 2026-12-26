from collections.abc import Sequence
from datetime import date, datetime, timedelta
from typing import Dict, List, Literal, Optional, Tuple

from motor.motor_asyncio import AsyncIOMotorDatabase
from pydantic import BaseModel, Field

from app.core.clock import local_day_bounds, now_utc
from app.core.config import settings
from app.core.errors import (
    ForbiddenError,
    NotFoundError,
    OutsideShopHoursError,
    PastTimeError,
    SlotTakenError,
)
from app.core.slots import SLOT_MINUTES, booking_slot_keys, quantize, slot_keys_for
from app.models.appointment import Appointment, CreatedVia
from app.models.service import Service, canonical_service_id
from app.models.shop import ShopHours
from app.models.user import User
from app.repositories.appointment import AppointmentRepository
from app.services.notifications import notifications
from app.services.rate_limit import RateLimitService
from app.services.service_catalog import ServiceCatalogService
from app.services.shop import ShopService, fits_before_closing


class ServiceRef(BaseModel):
    """Dịch vụ tối giản để hiện tên (không giá, không thời lượng riêng) —
    REST, Socket.IO và Telegram đều ghép lịch với dịch vụ qua hình này."""

    id: str
    name: str


class AppointmentDetail(BaseModel):
    """Một lịch đã "dựng" đủ để hiện cho người xem: tên dịch vụ (không chỉ
    id) và giờ xong (`end_at`) — khách lớn tuổi cần MỐC giờ, không phải
    khoảng thời gian còn lại (CONTEXT.md, ràng buộc giao diện). REST router
    dùng `AppointmentService.describe` để dựng hình này thay vì tự tính lại
    (AGENTS.md: logic đặt lịch chỉ ở `app/services/`)."""

    id: str
    start_at: datetime
    end_at: datetime
    duration_minutes: int
    note: Optional[str] = None
    status: Literal["booked", "cancelled"]
    user_name: Optional[str] = None
    phone: Optional[str] = None
    services: List[ServiceRef] = Field(default_factory=list)


async def describe_appointments(
    catalog: Optional[ServiceCatalogService], appointments: Sequence[Appointment]
) -> List[AppointmentDetail]:
    """Hàm dựng DUY NHẤT cho `AppointmentDetail`: REST
    (`AppointmentService.describe`), `SocketNotifier` và `TelegramNotifier`
    đều gọi đây — tên dịch vụ / giờ xong tính đúng MỘT chỗ (AGENTS.md: logic
    đặt lịch chỉ ở `app/services/`).

    `catalog=None`: notifier dựng không có `db` (test cũ, hoặc kênh chưa cấu
    hình) — bỏ qua tra tên, dịch vụ không khớp catalog thì vắng mặt trong
    `services` thay vì lỗi; `end_at` vẫn luôn đúng vì tính thẳng từ
    `duration_minutes`, không cần tra cứu.

    Tra tên MỘT LẦN cho cả danh sách (không N+1 query mỗi lịch)."""
    all_ids = sorted({canonical_service_id(sid) for appt in appointments for sid in (appt.service_ids or [])})
    by_id: Dict[str, Service] = {}
    if all_ids and catalog is not None:
        by_id = await catalog.repo.find_by_ids(all_ids)

    details = []
    for appt in appointments:
        refs = [
            ServiceRef(id=canonical, name=service.name)
            for sid in (appt.service_ids or [])
            if (service := by_id.get(canonical := canonical_service_id(sid))) is not None
        ]
        details.append(AppointmentDetail(
            id=str(appt.id),
            start_at=appt.start_at,
            end_at=appt.start_at + timedelta(minutes=appt.duration_minutes),
            duration_minutes=appt.duration_minutes,
            note=appt.note,
            status=appt.status,
            user_name=appt.user_name,
            phone=appt.phone,
            services=refs,
        ))
    return details


class AppointmentService:
    """Toàn bộ nghiệp vụ đặt lịch. Tool của agent, handler Telegram và REST cho
    React đều gọi lớp này — logic chỉ tồn tại một chỗ."""

    def __init__(self, db: AsyncIOMotorDatabase):
        self.repo = AppointmentRepository(db)
        self.shop = ShopService(db)
        self.rate_limit = RateLimitService(db)
        self.catalog = ServiceCatalogService(db)
        # Báo tin của các lệnh ghi chạy TRONG transaction (`session`): chưa
        # commit thì chưa được báo chủ tiệm — transaction có thể abort (lịch
        # biến mất) hoặc chạy lại callback (báo hai lần). Caller gửi sau commit
        # bằng `send_notices` (Task 3.6). Không có session thì báo ngay như cũ.
        self.deferred_notices: List[Tuple[str, Appointment]] = []

    async def _notify(self, method: str, appointment: Appointment, session) -> None:
        if session is None:
            await getattr(notifications, method)(appointment)
        else:
            self.deferred_notices.append((method, appointment))

    async def create(
        self,
        user: User,
        start_at: datetime,
        note: Optional[str],
        created_via: CreatedVia = "chat",
        *,
        service_ids: Optional[List[str]] = None,
        checked_duration: Optional[int] = None,
        session=None,
    ) -> Appointment:
        """`session`: mọi đọc/ghi Mongo đi trong transaction của caller (chỉ
        `ProposalService.approve` dùng); None = hành vi cũ (REST, Telegram).

        `service_ids`: dịch vụ của lịch này — thời lượng là TỔNG thời lượng
        các dịch vụ (`ServiceCatalogService.duration_for`); không có dịch vụ
        nào (None hoặc rỗng) giữ hành vi cũ: `settings.booking_slot_minutes`.
        """
        normalized_service_ids = (
            [canonical_service_id(s) for s in service_ids] if service_ids is not None else None
        )
        start = quantize(start_at)
        duration = checked_duration
        if duration is None:
            duration = await self.catalog.duration_for(normalized_service_ids or [])
        await self._validate_time(start, session=session)
        if checked_duration is None:
            # Ordinary create retries by the same customer reuse the booking.
            existing = await self.repo.find_active_at(str(user.id), start, session=session)
            if existing:
                return existing
        # Proposal approvals are idempotent at claim. Every distinct proposal
        # must acquire its own slot under the common appointment index.
        return await self._create_booked(user, start, note, created_via, normalized_service_ids, duration, session)

    async def _create_booked(
        self, user: User, start: datetime, note: Optional[str], created_via: CreatedVia,
        service_ids: Optional[list[str]], duration: int, session, *, replaces_id: str | None = None,
    ) -> Appointment:
        user_id = str(user.id)
        await self.rate_limit.check_and_hit(
            f"booking:user:{user_id}", settings.booking_max_per_hour, 3600, session=session
        )

        try:
            appointment = await self.repo.insert_booked(
                user_id=user_id,
                user_name=user.full_name,
                phone=user.phone,
                start_at=start,
                duration_minutes=duration,
                note=note,
                created_via=created_via,
                service_ids=service_ids,
                session=session,
            )
        except SlotTakenError as exc:
            # Index đã chặn xong, việc còn lại chỉ là nói cho đúng người. Lịch
            # 60 phút lúc 9:00 của chính khách làm 9:15 bị trùng: bảo "đã có
            # người đặt" thì khách tưởng người lạ giành mất giờ của mình.
            # CỐ Ý không truyền `session`: DuplicateKeyError đã làm Mongo abort
            # transaction, đọc trong session đó lỗi NoSuchTransaction (nhãn
            # TransientTransactionError -> `with_transaction` chạy lại mãi).
            # Lịch chiếm chỗ là dữ liệu ĐÃ commit nên đọc ngoài session thấy.
            clash = await self.repo.find_conflicting(
                booking_slot_keys(start), user_id=user_id, ignore_id=replaces_id,
            )
            if clash:
                raise SlotTakenError("Giờ này trùng với lịch bạn đã đặt rồi") from exc
            raise
        await self._notify("appointment_created", appointment, session)
        return appointment

    async def _validate_time(self, start: datetime, *, session=None) -> None:
        if start < now_utc():
            raise PastTimeError()
        if not fits_before_closing(await self.shop.read_current_hours(session=session), start, settings.booking_slot_minutes):
            raise OutsideShopHoursError()

    async def get_by_id(self, appointment_id: str, *, session=None) -> Optional[Appointment]:
        """Read an appointment by id without ownership enforcement."""
        return await self.repo.get_by_id(appointment_id, session=session)

    async def own_booked(self, user: User, appointment_id: str, *, session=None) -> Appointment:
        """Lịch còn hiệu lực của chính khách (admin thì của ai cũng được)."""
        appt = await self.repo.get_by_id(appointment_id, session=session)
        if not appt or appt.status != "booked":
            raise NotFoundError("Không tìm thấy lịch này")
        if appt.user_id != str(user.id) and user.role != "admin":
            raise ForbiddenError("Chỉ hủy hay dời được lịch của chính mình")
        return appt

    async def reschedule(
        self,
        user: User,
        appointment_id: str,
        new_start_at: datetime,
        note: Optional[str],
        created_via: CreatedVia = "chat",
        *,
        service_ids: Optional[List[str]] = None,
        checked_duration: Optional[int] = None,
        session=None,
    ) -> Appointment:
        """Dời một lịch sang giờ khác. Kết quả LUÔN là đúng một lịch.

        `service_ids`: `None` giữ nguyên dịch vụ (và thời lượng) của lịch cũ —
        khách không nhắc lại dịch vụ thì không có lý do đổi thời lượng. Khác
        `None` (kể cả `[]` tường minh) tính lại thời lượng từ danh sách MỚI
        (spec §6.2: danh sách này là TOÀN BỘ dịch vụ của lịch sau khi dời, không
        phải phần thêm vào).

        `session`: như `create` — trong transaction thì hai bước đặt/huỷ cùng
        commit hoặc cùng mất.

        Trước đây không có luồng này: "chuyển giùm anh qua 10 giờ" thành
        `create` ở 10 giờ, lịch 9 giờ vẫn nằm đó — hai lịch, bot vẫn "Xong rồi
        ạ" (CONTEXT.md, BUG-1). `create` chỉ chống trùng CÙNG một mốc giờ, nên
        không có gì chặn được.

        Thứ tự cố ý: ĐẶT MỚI TRƯỚC, HỦY CŨ SAU. Đặt mới có thể hỏng vì nhiều
        lẽ (giờ vừa bị người khác lấy, quá hạn mức), hủy cũ thì gần như không.
        Hủy trước rồi đặt hụt là khách mất lịch — tệ hơn không dời được.

        Ngoại lệ duy nhất: giờ mới chồng lên chính lịch cũ (9:00 → 9:15 với
        lịch 60 phút). Index sẽ báo trùng với chính nó, nên phải nhả lịch cũ
        trước. Dùng transaction để nếu bất kỳ mốc mới nào bị chiếm thì lịch cũ
        vẫn còn nguyên. Các thông báo chỉ gửi sau commit.
        """
        old = await self.own_booked(user, appointment_id, session=session)
        start = quantize(new_start_at)
        if start == old.start_at and service_ids is None:
            return old
        overlaps_itself = start == old.start_at or not set(old.slot_keys).isdisjoint(booking_slot_keys(start))
        if overlaps_itself and session is None:
            db = self.repo.db

            async def move_in_transaction(transaction):
                # A retry rereads the target and collects its own post-commit notices.
                attempt = AppointmentService(db)
                moved = await attempt.reschedule(
                    user, appointment_id, new_start_at, note, created_via,
                    service_ids=service_ids, checked_duration=checked_duration, session=transaction,
                )
                return moved, attempt.deferred_notices

            async with await db.client.start_session() as transaction:
                moved, notices = await transaction.with_transaction(move_in_transaction)
            await send_notices(notices)
            return moved

        note = note or old.note   # khách không nhắc lại dịch vụ thì giữ dịch vụ cũ

        if service_ids is None:
            new_service_ids: Optional[List[str]] = old.service_ids or None
            duration = old.duration_minutes
        else:
            new_service_ids = [canonical_service_id(s) for s in service_ids]
            duration = checked_duration
            if duration is None:
                duration = await self.catalog.duration_for(new_service_ids)

        await self._validate_time(start, session=session)
        if overlaps_itself:
            await self.repo.cancel(appointment_id, session=session)
        appointment = await self._create_booked(
            user, start, note, created_via, new_service_ids, duration, session, replaces_id=appointment_id,
        )
        if not overlaps_itself:
            await self.repo.cancel(appointment_id, session=session)

        await self._notify("appointment_cancelled", old, session)
        return appointment

    async def cancel(self, user: User, appointment_id: str, *, session=None) -> None:
        appt = await self.repo.get_by_id(appointment_id, session=session)
        if not appt or appt.status != "booked":
            raise NotFoundError("Không tìm thấy lịch này")
        if appt.user_id != str(user.id) and user.role != "admin":
            raise ForbiddenError("Chỉ hủy được lịch của chính mình")

        # repo.cancel lọc status="booked" ngay trong câu update, nên nếu lịch bị
        # hủy xen vào giữa get_by_id và update_one thì không có gì đổi. Bỏ qua
        # giá trị trả về là báo "đã hủy" cho một thao tác chưa hủy được gì.
        if not await self.repo.cancel(appointment_id, session=session):
            raise NotFoundError("Không tìm thấy lịch này")
        await self._notify("appointment_cancelled", appt, session)

    async def upcoming_for(self, user: User) -> List[Appointment]:
        return await self.repo.upcoming_for_user(str(user.id), now=now_utc())

    async def describe(self, appointments: Sequence[Appointment]) -> List[AppointmentDetail]:
        """Dựng view đầy đủ cho một danh sách lịch — REST router dùng hàm
        này thay vì tự tính. Logic thật nằm ở `describe_appointments` (hàm
        module-level, dùng chung với `SocketNotifier`/`TelegramNotifier`)."""
        return await describe_appointments(self.catalog, appointments)

    async def day_schedule(self, day: date) -> List[Appointment]:
        start, end = local_day_bounds(day)
        return await self.repo.booked_between(start, end)

    async def own_covering(
        self,
        user: User,
        at: datetime,
        *,
        ignore_appointment_id: Optional[str] = None,
        ignore_appointment_ids: Sequence[str] = (),
    ) -> Optional[Appointment]:
        """The customer's active booking overlapping this proposed booking window."""
        return await self.repo.find_conflicting(
            booking_slot_keys(quantize(at)),
            user_id=str(user.id),
            ignore_id=ignore_appointment_id,
            ignore_ids=ignore_appointment_ids,
        )

    async def find_free_slots(
        self,
        day: date,
        limit: int = 12,
        ignore_appointment_id: Optional[str] = None,
        *,
        duration_minutes: Optional[int] = None,
        hours: Optional[ShopHours] = None,
        after: Optional[datetime] = None,
        ignore_appointment_ids: Sequence[str] = (),
    ) -> List[datetime]:
        """Free booking windows on the local day. Keep duration_minutes for existing callers.

        Occupancy is fixed regardless of the service estimate. For a move the
        target's historical keys may be ignored. Validation supplies fresh DB
        hours and the cutoff used to recheck its target.
        """
        start, end = local_day_bounds(day)
        day_keys = slot_keys_for(start, int((end - start).total_seconds() // 60))
        taken = await self.repo.occupied_keys(
            day_keys, ignore_appointment_id, ignore_ids=ignore_appointment_ids,
        )
        cutoff = after if after is not None else now_utc()
        if hours is None:
            hours = await self.shop.get_hours()
        free: List[datetime] = []
        cursor = start
        while cursor < end and len(free) < limit:
            if (cursor > cutoff and fits_before_closing(hours, cursor, settings.booking_slot_minutes)
                    and taken.isdisjoint(booking_slot_keys(cursor))):
                free.append(cursor)
            cursor += timedelta(minutes=SLOT_MINUTES)
        return free


async def send_notices(notices: Sequence[Tuple[str, Appointment]]) -> None:
    """Gửi các báo tin đã hoãn (`AppointmentService.deferred_notices`) — gọi
    SAU khi transaction đã commit, đúng một lần."""
    for method, appointment in notices:
        await getattr(notifications, method)(appointment)
