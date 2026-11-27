"""Thread-scoped booking proposals and the approval gate for chat appointments.

Only validated booking facts can be assembled. Decisions claim a previously
created proposal, recheck its target and write the appointment plus ledger in
the caller's Mongo transaction. The caller sends notices after commit.
"""
import asyncio
import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import List, Literal, Optional, Tuple

from motor.motor_asyncio import AsyncIOMotorDatabase
from pymongo.errors import DuplicateKeyError

from app.core.clock import now_utc
from app.core.errors import AppError, NotFoundError
from app.core.logging import get_logger
from app.models.appointment import Appointment
from app.models.proposal import Proposal
from app.models.user import User
from app.repositories.proposal import ProposalRepository
from app.services.appointment import AppointmentService

logger = get_logger(__name__)

# Như cờ pending của A: quá 10 phút thì "ừ" nhiều khả năng là chuyện khác.
PROPOSAL_MAX_AGE_MINUTES = 10
APPROVING_STALE_SECONDS = 60
# Lần thứ hai liên tiếp không rõ ý → bỏ đề xuất, không hỏi lại mãi.
UNCLEAR_LIMIT = 2

TARGET_CHANGED = "Lịch này vừa thay đổi"

# Lần duyệt đang chạy nền sau khi lượt gọi nó bị huỷ (shield). Giữ tham chiếu
# mạnh: event loop chỉ giữ weak-ref, task không ai giữ có thể bị GC giữa chừng.
_INFLIGHT_APPROVALS: set = set()


@dataclass
class ApprovalResult:
    """`approved`: đã ghi (hoặc đã ghi từ lần trước). `failed`: ghi không được
    (`error` là câu tiếng Việt của AppError). `not_approvable`: không đụng gì —
    `reason` là trạng thái chặn (expired/rejected/superseded/failed/approving/
    same_turn/not_found)."""

    outcome: Literal["approved", "failed", "not_approvable"]
    kind: Optional[str] = None
    proposal: Optional[Proposal] = None
    appointment: Optional[Appointment] = None
    error: Optional[str] = None
    reason: Optional[str] = None
    # Chỉ có khi duyệt trong transaction: báo tin chủ tiệm đã HOÃN, caller gửi
    # bằng `app.services.appointment.send_notices` sau khi commit.
    notices: List[Tuple[str, Appointment]] = field(default_factory=list)


class ApprovalFailed(Exception):
    """Chỉ dùng khi `approve` chạy trong transaction (`session`): lỗi nghiệp
    vụ lúc ghi (giờ vừa bị lấy, lịch đích đổi, quá hạn mức...).

    Không thể ghi `failed` ngay trong transaction đó: DuplicateKeyError làm
    Mongo abort transaction phía server, mọi lệnh sau lỗi NoSuchTransaction
    (nhãn TransientTransactionError — `with_transaction` sẽ chạy lại mãi).
    Nên `approve` NÉM lỗi này ra để transaction abort sạch (claim cũng mất, đề
    xuất về `pending`); caller ghi `mark_failed` + outcome trong một
    transaction RIÊNG. `result` là ApprovalResult("failed") để báo khách."""

    def __init__(self, result: ApprovalResult) -> None:
        super().__init__(result.error)
        self.result = result


def _checked_instant(value: str) -> datetime:
    instant = datetime.fromisoformat(value)
    if instant.utcoffset() is None:
        raise ValueError("Validated timestamps must include the salon offset")
    return instant.astimezone(timezone.utc)


def assembly_key(user_id: str, thread_id: str, intent_id: str, kind: str,
                 start: datetime | None, service_ids: list[str] | None,
                 target: str | None, previous: datetime | None) -> str:
    identity = [user_id, thread_id, intent_id, kind,
                start.astimezone(timezone.utc).isoformat() if start and kind != "cancel" else None,
                sorted(set(service_ids or [])), target,
                previous.astimezone(timezone.utc).isoformat() if previous else None]
    return hashlib.sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()


class PendingProposalConflict(AppError):
    status_code = 409
    message = "Đã có đề xuất đang chờ xác nhận trong cuộc trò chuyện này"


class ProposalService:
    def __init__(self, db: AsyncIOMotorDatabase):
        self.repo = ProposalRepository(db)
        self.appointments = AppointmentService(db)

    async def create_from_intent(self, user: User, *, thread_id: str, intent: dict,
                                 validated: dict, recovery: dict | None = None) -> Proposal:
        """Persist the validator's checked facts and recover only an identical assembly."""
        if validated.get("status") != "valid":
            raise ValueError("A proposal requires valid booking facts")
        intent_id = intent["intent_id"]
        if not isinstance(intent_id, str) or not intent_id.strip():
            raise ValueError("A proposal requires an intent_id")
        kind = validated["kind"]
        target = validated["target_id"]
        previous = validated["previous_at"]
        if kind not in ("book", "move", "cancel") or (kind != "book") != bool(target):
            raise ValueError("Invalid proposal kind or target")
        if bool(target) != bool(previous):
            raise ValueError("Target and previous time must agree")
        start = _checked_instant(validated["start_at"])
        previous_at = _checked_instant(previous) if previous else None
        ids = validated["service_ids"]
        user_id = str(user.id)
        key = assembly_key(user_id, thread_id, intent_id, kind, start, ids, target, previous_at)
        now = now_utc()
        await self.repo.expire_pending(user_id, thread_id=thread_id, now=now)
        data = {
            "intent_id": intent_id, "assembly_key": key, "kind": kind, "start_at": start,
            "duration_minutes": validated["duration_minutes"], "service_ids": ids,
            "appointment_id": target, "note": None, "status": "pending", "unclear_count": 0,
            "target_snapshot": {"status": "booked", "start_at": previous_at} if target else None,
            "expires_at": now + timedelta(minutes=PROPOSAL_MAX_AGE_MINUTES),
        }
        if recovery is not None:
            data["recovery"] = recovery
        try:
            return await self.repo.insert(data, user_id=user_id, thread_id=thread_id, now=now)
        except DuplicateKeyError as exc:
            existing = await self.repo.by_assembly_key(user_id, key, thread_id=thread_id)
            if existing is not None:
                return existing
            raise PendingProposalConflict() from exc

    async def get(self, user: User, proposal_id: str, *, thread_id: str, session=None) -> Optional[Proposal]:
        """Đề xuất của CHÍNH khách, trạng thái đã chuẩn hoá lúc đọc: pending quá
        hạn → expired, approving treo quá 60 giây → failed (ghi lại vào DB)."""
        proposal = await self.repo.get_owned(str(user.id), proposal_id, thread_id=thread_id, session=session)
        if proposal is None:
            return None
        now = now_utc()
        if proposal.status == "pending" and proposal.expires_at <= now:
            await self.repo.transition(proposal.id, "pending", "expired", user_id=str(user.id),
                                       thread_id=thread_id, session=session)
            return await self.repo.get_owned(str(user.id), proposal_id, thread_id=thread_id, session=session)
        if (proposal.status == "approving" and proposal.approving_at is not None
                and now - proposal.approving_at > timedelta(seconds=APPROVING_STALE_SECONDS)):
            await self.repo.transition(proposal.id, "approving", "failed",
                                       {"error": "approving_stale"},
                                       user_id=str(user.id), thread_id=thread_id,
                                       match={"approving_at": proposal.approving_at}, session=session)
            logger.warning("proposal_approving_stale", extra={"proposal_id": proposal_id})
            return await self.repo.get_owned(str(user.id), proposal_id, thread_id=thread_id, session=session)
        return proposal

    async def approve(self, user: User, proposal_id: str, *, thread_id: str, turn_at: datetime,
                      session=None) -> ApprovalResult:
        """Cổng ghi. `turn_at` = mốc câu khách của lượt đang duyệt (`asked_at`):
        đề xuất phải được tạo TRƯỚC mốc đó — đồng ý chỉ đến từ lượt sau.

        Không `session`: chạy trong `asyncio.shield` — lượt chat bị huỷ (lượt
        mới thay) giữa lúc duyệt thì việc duyệt VẪN chạy xong — claim, ghi lịch,
        rồi approved. Không shield thì `CancelledError` lọt qua `except
        Exception`: lịch đã ghi mà đề xuất kẹt `approving` → 60 giây sau thành
        `failed`, và khách không bao giờ nghe câu chốt cho một lịch có thật
        (review M3).

        Có `session` (đang trong transaction của caller, Task 3.6): KHÔNG shield,
        không task nền — huỷ giữa chừng thì transaction abort, không còn gì nửa
        vời. Mọi đọc/ghi Mongo đi qua `session`; báo tin chủ tiệm hoãn vào
        `ApprovalResult.notices`; lỗi nghiệp vụ lúc ghi -> ném `ApprovalFailed`
        (caller ghi `failed` ở transaction riêng). `with_transaction` có thể
        chạy lại cả callback — mọi thứ ở đây chỉ là lệnh Mongo trong session
        (bị rollback cùng), nên chạy lại không ghi đôi.
        """
        if session is not None:
            return await self._approve(user, proposal_id, thread_id=thread_id, turn_at=turn_at, session=session)
        task = asyncio.ensure_future(self._approve(user, proposal_id, thread_id=thread_id, turn_at=turn_at))
        _INFLIGHT_APPROVALS.add(task)
        task.add_done_callback(_INFLIGHT_APPROVALS.discard)
        return await asyncio.shield(task)

    async def _approve(self, user: User, proposal_id: str, *, thread_id: str, turn_at: datetime,
                       session=None) -> ApprovalResult:
        user_id = str(user.id)
        claimed = await self.repo.claim(user_id, proposal_id, thread_id=thread_id, now=now_utc(), turn_at=turn_at,
                                        session=session)
        if claimed is None:
            return await self._not_claimed(user, proposal_id, thread_id=thread_id, session=session)

        try:
            appointment = await self._execute(user, claimed, session=session)
        except AppError as exc:
            failed = ApprovalResult("failed", kind=claimed.kind, proposal=claimed, error=exc.message)
            if session is not None:
                raise ApprovalFailed(failed) from exc
            await self.repo.transition(claimed.id, "approving", "failed", {"error": exc.message},
                                       user_id=user_id, thread_id=thread_id)
            logger.info("proposal_failed", extra={"proposal_id": proposal_id, "error": exc.message})
            return failed
        except Exception as exc:
            # Lỗi hạ tầng: đóng đề xuất (fail-closed), lượt chat báo lỗi như A.
            # Trong transaction thì không ghi gì thêm: abort đưa đề xuất về
            # `pending`, lỗi nổi lên caller (và lỗi tạm thời được chạy lại).
            if session is None:
                await self.repo.transition(claimed.id, "approving", "failed",
                                           {"error": str(exc)[:200]}, user_id=user_id, thread_id=thread_id)
            raise

        flipped = await self.repo.transition(claimed.id, "approving", "approved", {
            "approved_at": now_utc(), "result_appointment_id": str(appointment.id)},
            user_id=user_id, thread_id=thread_id, session=session)
        if not flipped:
            # Ai đó đã đổi trạng thái giữa claim và đây (vd. đọc thấy `approving`
            # quá 60 giây rồi chuyển `failed`). Lịch ĐÃ ghi — báo approved theo
            # sự thật của lịch, và để lại dấu vết.
            logger.warning("proposal_state_race", extra={"proposal_id": proposal_id})
        logger.info("proposal_approved", extra={"proposal_id": proposal_id, "kind": claimed.kind})
        return ApprovalResult("approved", kind=claimed.kind, proposal=claimed,
                              appointment=appointment,
                              notices=list(self.appointments.deferred_notices))

    async def _execute(self, user: User, p: Proposal, *, session=None) -> Appointment:
        if p.kind in ("move", "cancel"):
            current = await self.appointments.repo.get_by_id(p.appointment_id or "",
                                                             session=session)
            snap = p.target_snapshot
            if current is None or current.user_id != str(user.id) or snap is None or current.status != snap.status:
                raise NotFoundError("Không tìm thấy lịch này")
            if current.start_at != snap.start_at:
                raise AppError(TARGET_CHANGED)
            if p.kind == "cancel":
                await self.appointments.cancel(user, p.appointment_id, session=session)
                return current
            return await self.appointments.reschedule(
                user, p.appointment_id, p.start_at, p.note, service_ids=p.service_ids or None,
                checked_duration=p.duration_minutes, session=session)
        return await self.appointments.create(
            user, p.start_at, p.note, service_ids=p.service_ids,
            checked_duration=p.duration_minutes, session=session)

    async def mark_failed(self, user: User, proposal_id: str, error: str, *, thread_id: str,
                          session=None) -> bool:
        """Đóng đề xuất `pending` thành `failed` + `error` — nửa sau của
        `ApprovalFailed`: transaction duyệt đã abort (đề xuất về `pending`), caller
        ghi lỗi này cùng outcome ledger trong một transaction riêng."""
        flipped = await self.repo.transition(proposal_id, "pending", "failed", {"error": error},
                                             user_id=str(user.id), thread_id=thread_id, session=session)
        logger.info("proposal_failed", extra={"proposal_id": proposal_id, "error": error})
        return flipped

    async def _not_claimed(self, user: User, proposal_id: str, *, thread_id: str, session=None) -> ApprovalResult:
        current = await self.get(user, proposal_id, thread_id=thread_id, session=session)
        if current is None:
            return ApprovalResult("not_approvable", reason="not_found")
        if current.status == "approved":
            # Idempotent: lượt bị huỷ sau khi đã ghi rồi resume lại → cùng kết quả.
            appointment = await self.appointments.repo.get_by_id(
                current.result_appointment_id or "", session=session)
            return ApprovalResult("approved", kind=current.kind, proposal=current,
                                  appointment=appointment)
        reason = "same_turn" if current.status == "pending" else current.status
        logger.info("proposal_not_approvable", extra={"proposal_id": proposal_id, "reason": reason})
        return ApprovalResult("not_approvable", kind=current.kind, proposal=current, reason=reason)

    async def latest(self, user: User, *, thread_id: str) -> Optional[Proposal]:
        """Đề xuất mới nhất của khách — trạng thái thô trong DB (không chuẩn hoá
        hạn như `get`): khối bối cảnh chỉ cần biết nó đã bị từ chối hay chưa."""
        return await self.repo.latest_for_user(str(user.id), thread_id=thread_id)

    async def closed_earlier_today(self, user: User, before: datetime, *, thread_id: str) -> List[Proposal]:
        """Task 15 review: đề xuất của khách, CÙNG NGÀY giờ VN, TẠO TRƯỚC
        `before`, đã đóng mà khách KHÔNG chốt (rejected/superseded/expired) —
        `confirm.py` suy `confirm_fact["context"]` từ danh sách này."""
        return await self.repo.closed_earlier_today(str(user.id), before, thread_id=thread_id)

    async def reject(self, user: User, proposal_id: str, *, thread_id: str, session=None) -> bool:
        return await self._close(user, proposal_id, "rejected", thread_id=thread_id, session=session)

    async def supersede(self, user: User, proposal_id: str, *, thread_id: str, session=None) -> bool:
        return await self._close(user, proposal_id, "superseded", thread_id=thread_id, session=session)

    async def _close(self, user: User, proposal_id: str, status: str, *, thread_id: str, session=None) -> bool:
        return await self.repo.transition(proposal_id, "pending", status, user_id=str(user.id),
                                          thread_id=thread_id, match={"expires_at": {"$gt": now_utc()}},
                                          session=session)

    async def mark_unclear(self, user: User, proposal_id: str, *, thread_id: str,
                           session=None) -> Optional[Proposal]:
        """Một lần không rõ ý: vẫn pending (bot hỏi lại một câu). Lần thứ
        `UNCLEAR_LIMIT` liên tiếp: rejected."""
        proposal = await self.repo.increment_unclear(str(user.id), proposal_id, thread_id=thread_id, session=session)
        if proposal is None:
            return None
        if proposal.unclear_count >= UNCLEAR_LIMIT:
            if await self.reject(user, proposal_id, thread_id=thread_id, session=session):
                return proposal.model_copy(update={"status": "rejected"})
            return None
        return proposal
