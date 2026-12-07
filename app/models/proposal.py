from datetime import datetime, timezone
from typing import Any, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator

from app.models.base import BaseDocument

ProposalKind = Literal["book", "move", "cancel"]
ProposalStatus = Literal[
    "pending", "approving", "approved", "rejected", "expired", "superseded", "failed",
]


class TargetSnapshot(BaseModel):
    """Lịch đích (dời/hủy) LÚC ĐỀ XUẤT. Lúc duyệt mà lịch đã khác — bị hủy, bị
    dời qua REST hay Telegram — thì không duyệt: khách đồng ý với lịch họ đã
    thấy, không phải với lịch hiện tại."""

    status: str
    start_at: datetime

    @field_validator("start_at", mode="before")
    @classmethod
    def _ensure_target_tz(cls, v: Any) -> Any:
        if isinstance(v, datetime) and v.tzinfo is None:
            return v.replace(tzinfo=timezone.utc)
        return v


class AssemblyRecovery(BaseModel):
    """Resolved request and queue captured in the original proposal insert."""

    request: dict
    commit_turn_id: str | None = None
    previous_digest: str | None = None
    dropped_reported: bool = False


class Proposal(BaseDocument):
    """Một đề xuất đặt/dời/hủy đang chờ khách đồng ý.

    Nằm trong DB nghiệp vụ (collection `proposals`), KHÔNG trong checkpoint:
    checkpoint có TTL và chỉ là chỗ cất lịch sử model, không phải nguồn sự thật
    cho việc ghi lịch. Graph chỉ mang `proposal_id`.
    """

    user_id: str
    # Historical documents predate thread-scoped assembly.
    thread_id: Optional[str] = None
    intent_id: Optional[str] = None
    assembly_key: Optional[str] = None
    recovery: Optional[AssemblyRecovery] = None
    kind: ProposalKind
    start_at: datetime
    note: Optional[str] = None
    duration_minutes: int
    service_ids: Optional[List[str]] = Field(default_factory=list)  # None keeps the move target’s services
    appointment_id: Optional[str] = None          # lịch đích của move/cancel
    target_snapshot: Optional[TargetSnapshot] = None
    status: ProposalStatus = "pending"
    unclear_count: int = 0
    expires_at: datetime
    approving_at: Optional[datetime] = None
    approved_at: Optional[datetime] = None
    result_appointment_id: Optional[str] = None
    error: Optional[str] = None

    @field_validator("start_at", "expires_at", "approving_at", "approved_at", mode="before")
    @classmethod
    def _ensure_proposal_tz(cls, v: Any) -> Any:
        if isinstance(v, datetime) and v.tzinfo is None:
            return v.replace(tzinfo=timezone.utc)
        return v
