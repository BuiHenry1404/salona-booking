from typing import Literal

from bson import ObjectId
from pydantic import Field, model_validator

from app.core.slots import SLOT_MINUTES
from app.models.base import BaseDocument

ServiceCategory = Literal["nail", "toc"]


def canonical_service_id(sid: str) -> str:
    """Chuẩn hoá 24-hex ObjectId sang dạng chữ thường chuẩn; giữ nguyên chuỗi khác."""
    return str(ObjectId(sid)) if isinstance(sid, str) and ObjectId.is_valid(sid) else sid


class Service(BaseDocument):
    """Một dòng trong danh mục dịch vụ. Khoá chính là `_id` (`ObjectId` từ
    `BaseDocument`) để Admin đổi tên / thêm / xoá mềm dịch vụ mà không vỡ
    tham chiếu lịch cũ."""

    category: ServiceCategory
    name: str
    aliases: list[str] = Field(default_factory=list)
    price_min: int
    price_max: int
    duration_minutes: int
    active: bool = True

    @model_validator(mode="after")
    def _validate_ranges(self) -> "Service":
        if self.duration_minutes <= 0 or self.duration_minutes % SLOT_MINUTES:
            raise ValueError(f"duration_minutes phải là bội số dương của {SLOT_MINUTES}")
        if not (0 < self.price_min <= self.price_max):
            raise ValueError("price_min phải dương và không lớn hơn price_max")
        return self
