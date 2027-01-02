"""Decision Gate + cổng ghi của gói `salon`.

`apply_decision` là ĐƯỜNG GHI DUY NHẤT cho nút bấm — module DUY NHẤT của gói
`salon` được phép gọi `ProposalService.approve` (`tests/test_write_fence.py`).
"""
from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Literal

from motor.motor_asyncio import AsyncIOMotorDatabase

from app.agents.salon.booking.contracts import DecisionResult, PromotionResult
from app.agents.salon.booking.queue import (
    RETIME_TTL,
    build_retime_revision,
    promote_next_requests,
)
from app.agents.salon.shared.context import SnapshotHolder, pending_view
from app.agents.salon.shared.ledger import TurnLedger
from app.agents.salon.shared.schemas import (
    Moment,
    PendingOutcome,
    PendingView,
)
from app.core.clock import ensure_aware, to_local
from app.core.errors import ServiceUnavailableError, SlotTakenError
from app.core.logging import get_logger
from app.core.vi_format import format_vi_datetime
from app.models.proposal import Proposal
from app.models.user import User
from app.services.appointment import AppointmentService, send_notices
from app.services.proposal import ApprovalFailed, ApprovalResult, ProposalService

logger = get_logger(__name__)

DecideLabel = Literal["approve", "reject", "change"]
Change = Literal["time", "service", "both"]

# Quét cả ngày để tìm 3 mốc gần nhất (giống hằng số WHOLE_DAY của gói cũ) —
# `find_free_slots` không có nghĩa "cả ngày" riêng, chỉ `limit` lớn hơn số mốc
# tối đa trong một ngày mở cửa.
_WHOLE_DAY_SLOTS = 200
_NEAREST_COUNT = 3

# Báo tin chủ tiệm chạy nền sau khi transaction duyệt đã commit (shield). Giữ
# tham chiếu mạnh: event loop chỉ giữ weak-ref, task không ai giữ có thể bị GC
# giữa chừng (cùng mẫu `_INFLIGHT_APPROVALS` của `app/services/proposal.py`).
_INFLIGHT_NOTICES: set = set()


# ---------------------------------------------------------------------------
# apply_decision() — cổng ghi duy nhất, một transaction cho ghi lịch + ledger
# ---------------------------------------------------------------------------


def _outcome(outcome: str, pending: PendingView, *, appointment_id: str | None = None,
             error: str | None = None, reason: str | None = None,
             nearest: list[Moment] | None = None) -> PendingOutcome:
    return PendingOutcome(
        outcome=outcome,  # type: ignore[arg-type]
        proposal_id=pending.id,
        kind=pending.kind,
        at=pending.at,
        appointment_id=appointment_id,
        error=error,
        reason=reason,
        nearest=nearest or [],
        service_ids=list(pending.service_ids),
    )


async def _nearest_free_moments(db: AsyncIOMotorDatabase, proposal: Proposal) -> list[Moment]:
    """3 mốc còn trống GẦN giờ đề xuất nhất, cùng ngày — dùng khi `approve`
    thất bại vì giờ vừa bị người khác lấy mất."""
    ignore_id = proposal.appointment_id if proposal.kind in ("move", "cancel") else None
    appointments = AppointmentService(db)
    free = await appointments.find_free_slots(
        to_local(proposal.start_at).date(), limit=_WHOLE_DAY_SLOTS,
        ignore_appointment_id=ignore_id, duration_minutes=proposal.duration_minutes,
        hours=await appointments.shop.read_current_hours(),
    )
    nearest = sorted(sorted(free, key=lambda s: abs(s - proposal.start_at))[:_NEAREST_COUNT])
    return [Moment(iso=to_local(s).isoformat(), spoken=format_vi_datetime(s)) for s in nearest]


async def _apply_approved(result: ApprovalResult, pending: PendingView) -> PendingOutcome:
    appointment_id = str(result.appointment.id) if result.appointment is not None else None
    return _outcome("approved", pending, appointment_id=appointment_id)


async def _current_state_outcome(
    db: AsyncIOMotorDatabase, user: User, pending: PendingView, session, *, thread_id: str
) -> PendingOutcome:
    """Đề xuất không còn `pending` (bị đóng ở nơi khác đúng lúc này — nút bấm,
    lượt khác) khi `reject`/`supersede` trả `False`. Đọc lại TRẠNG THẬT trong
    CÙNG session thay vì ghi liều nhãn của `label`."""
    current = await ProposalService(db).get(user, pending.id, thread_id=thread_id, session=session)
    if current is None:
        return _outcome("not_approvable", pending, reason="not_found")
    if current.status == "approved":
        appointment = await AppointmentService(db).get_by_id(
            current.result_appointment_id or "", session=session
        )
        appointment_id = str(appointment.id) if appointment is not None else current.result_appointment_id
        return _outcome("approved", pending, appointment_id=appointment_id)
    return _outcome("not_approvable", pending, reason=current.status)


def _queued_items(proposal: Proposal | None) -> list[dict]:
    if proposal is None or proposal.recovery is None:
        return []
    return list(proposal.recovery.request.get("next_requests") or [])


async def apply_decision(
    db: AsyncIOMotorDatabase, user: User, *, pending: PendingView, label: DecideLabel,
    turn_id: str, asked_at: datetime, ledger: TurnLedger, thread_id: str, change: Change | None = None,
    require_pending: bool = False,
) -> PendingOutcome:
    """Ghi lịch (nếu `approve`), `retime_revision` (nếu `change`/`slot_taken`) và
    quyết định (`salon_turns`) trong CÙNG MỘT transaction Mongo."""
    log_extra = {"user_id": str(user.id), "turn_id": turn_id, "thread_id": thread_id}

    notices: list = []

    async def _write(session) -> PendingOutcome:
        # `with_transaction` có thể chạy lại cả callback (TransientTransactionError)
        # — báo tin của lần bị abort phải bỏ đi.
        notices.clear()
        current: Proposal | None = None
        if require_pending or label == "change":
            current = await ProposalService(db).get(user, pending.id, thread_id=thread_id, session=session)
        if require_pending and (current is None or current.status != "pending"):
            return _outcome("not_approvable", pending, reason=current.status if current else "not_found")

        if label == "approve":
            result = await ProposalService(db).approve(
                user, pending.id, thread_id=thread_id, turn_at=asked_at, session=session
            )
            notices.extend(result.notices)
            if result.outcome == "approved":
                outcome = await _apply_approved(result, pending)
            else:
                outcome = _outcome("not_approvable", pending, reason=result.reason)
        elif label == "reject":
            flipped = await ProposalService(db).reject(user, pending.id, thread_id=thread_id, session=session)
            outcome = (_outcome("rejected", pending) if flipped
                       else await _current_state_outcome(db, user, pending, session, thread_id=thread_id))
        elif label == "change":
            retime_rev = (
                build_retime_revision(
                    current,
                    _queued_items(current),
                    expires_at=ensure_aware(asked_at) + RETIME_TTL,
                )
                if current is not None and current.kind != "cancel"
                else None
            )
            flipped = await ProposalService(db).supersede(
                user, pending.id, thread_id=thread_id, retime_revision=retime_rev, session=session,
            )
            outcome = (_outcome("superseded", pending) if flipped
                       else await _current_state_outcome(db, user, pending, session, thread_id=thread_id))
        else:
            raise ValueError(f"Unsupported decision label: {label!r}")
        if outcome.outcome == "superseded":
            outcome.change = change or "time"
        if not (require_pending and outcome.outcome == "not_approvable"):
            await ledger.set_decision(turn_id, outcome, session=session)
        return outcome

    try:
        async with await db.client.start_session() as session:
            outcome = await session.with_transaction(_write)
    except ApprovalFailed as exc:
        return await _record_failure(
            db, user, pending, exc.result, turn_id=turn_id, thread_id=thread_id, asked_at=asked_at,
            ledger=ledger, log_extra=log_extra,
            cause=exc.__cause__, require_pending=require_pending,
        )

    if notices:
        # Lịch đã COMMIT — gửi sau, ngoài transaction (app/services/appointment.py::send_notices).
        await _send_notices(notices, log_extra=log_extra)
    return outcome


async def _record_failure(
    db: AsyncIOMotorDatabase, user: User, pending: PendingView, result: ApprovalResult, *,
    turn_id: str, thread_id: str, asked_at: datetime, ledger: TurnLedger, log_extra: dict,
    cause: BaseException | None, require_pending: bool,
) -> PendingOutcome:
    """Transaction duyệt đã abort sạch (`ApprovalFailed`, vd giờ vừa bị người
    khác lấy) — đọc 3 mốc trống gần nhất NGOÀI transaction, rồi ghi `failed`
    (+ `retime_revision` nếu `slot_taken`) + quyết định ledger trong một transaction RIÊNG."""
    error = result.error or ""
    proposal = result.proposal
    slot_taken = isinstance(cause, SlotTakenError)
    stopped = isinstance(cause, ServiceUnavailableError)
    nearest = await _nearest_free_moments(db, proposal) if slot_taken and proposal is not None else []
    outcome = _outcome("failed", pending, error=result.error, nearest=nearest,
                       reason="slot_taken" if slot_taken else "service_unavailable" if stopped else None)
    if stopped:
        outcome.unavailable_services = cause.names
    retime_rev = (
        build_retime_revision(
            proposal,
            _queued_items(proposal),
            expires_at=ensure_aware(asked_at) + RETIME_TTL,
        )
        if slot_taken and proposal is not None and proposal.kind != "cancel"
        else None
    )

    async def _write(session) -> PendingOutcome:
        flipped = await ProposalService(db).mark_failed(
            user, pending.id, error, thread_id=thread_id, retime_revision=retime_rev, session=session,
        )
        if not flipped:
            logger.warning(
                "approve_failed_not_recorded",
                extra={**log_extra, "proposal_id": pending.id},
            )
            if require_pending:
                return _outcome("not_approvable", pending, reason="stale")
            actual = await _current_state_outcome(db, user, pending, session, thread_id=thread_id)
            await ledger.set_decision(turn_id, actual, session=session)
            return actual
        await ledger.set_decision(turn_id, outcome, session=session)
        return outcome

    async with await db.client.start_session() as session:
        return await session.with_transaction(_write)


async def decide_and_advance(
    db: AsyncIOMotorDatabase,
    user: User,
    *,
    proposal_id: str | None,
    label: DecideLabel,
    change: Change | None,
    thread_id: str,
    holder: SnapshotHolder,
    asked_at: datetime,
    ledger: TurnLedger,
    turn_id: str,
) -> DecisionResult:
    """Apply a button decision against MongoDB and idempotently promote any next queued card."""
    if not proposal_id:
        return DecisionResult(status="stale")
    proposals = ProposalService(db)
    proposal = await proposals.get(user, proposal_id, thread_id=thread_id)
    holder.mark_stale()
    if (
        proposal is None
        or proposal.status != "pending"
        or ensure_aware(proposal.created_at) >= ensure_aware(asked_at)
    ):
        return DecisionResult(status="stale")
    if label == "change" and proposal.kind == "cancel":
        return DecisionResult(status="invalid_action")

    outcome = await apply_decision(
        db, user, pending=pending_view(proposal), label=label, change=change, turn_id=turn_id,
        asked_at=asked_at, ledger=ledger, thread_id=thread_id, require_pending=True,
    )
    holder.mark_stale()
    if outcome.outcome == "not_approvable":
        return DecisionResult(status="stale")

    closed = await proposals.get(user, proposal_id, thread_id=thread_id)
    if closed is not None:
        promo = await promote_next_requests(
            db,
            user,
            thread_id=thread_id,
            proposal=closed,
            outcome=outcome,
            asked_at=asked_at,
            holder=holder,
            ledger=ledger,
            turn_id=turn_id,
        )
    else:
        promo = PromotionResult(outcome=outcome)
    return DecisionResult(
        status="decided",
        outcome=promo.outcome or outcome,
        next_proposal=promo.next_proposal,
    )


async def _send_notices(notices: list, *, log_extra: dict) -> None:
    """`await` trong `asyncio.shield` — lượt chat bị huỷ (lượt mới thay) đúng
    lúc đang gửi thì việc gửi VẪN chạy xong; lỗi chỉ log, không làm hỏng câu
    trả lời cho khách (lịch đã ghi thật rồi)."""
    task = asyncio.ensure_future(send_notices(notices))
    _INFLIGHT_NOTICES.add(task)
    task.add_done_callback(_INFLIGHT_NOTICES.discard)
    task.add_done_callback(lambda t: _log_notice_failure(t, log_extra=log_extra))
    await asyncio.shield(task)


def _log_notice_failure(task: asyncio.Future, *, log_extra: dict) -> None:
    if task.cancelled() or task.exception() is None:
        return
    logger.warning(
        "owner_notice_failed", extra={**log_extra, "error": type(task.exception()).__name__},
    )
