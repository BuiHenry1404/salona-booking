"""Kịch bản eval: schema, nạp file, và quy đổi ngày tương đối ra ngày thật.

Ngày trong kịch bản luôn TƯƠNG ĐỐI với ngày chạy (giờ VN): `{"offset": 1}` là
ngày mai, `{"weekday": 2, "week": "next"}` là thứ Tư tuần sau. Không có "tuần
này": thứ đó có thể đã qua tuỳ ngày chạy, và bot sẽ hỏi "tuần này hay tuần
sau" — kịch bản muốn bot hỏi câu đó thì tự viết lượt hỏi.
"""
from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.agents.salon.shared.schemas import QuestionField

DATA_DIR = Path(__file__).parent / "data"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DaySpec(_Strict):
    offset: Optional[int] = Field(default=None, ge=0, le=13)
    weekday: Optional[int] = Field(default=None, ge=0, le=6)   # 0 = thứ Hai
    week: Optional[Literal["next"]] = None

    @model_validator(mode="after")
    def _one_form(self) -> "DaySpec":
        by_offset = self.offset is not None
        by_weekday = self.weekday is not None
        if by_offset == by_weekday:
            raise ValueError("day: dùng đúng một trong `offset` hoặc `weekday`")
        if by_weekday and self.week != "next":
            raise ValueError("day: `weekday` phải đi với `week: \"next\"`")
        if by_offset and self.week is not None:
            raise ValueError("day: `offset` không đi với `week`")
        return self

    def resolve(self, today: date) -> date:
        if self.offset is not None:
            return today + timedelta(days=self.offset)
        next_monday = today + timedelta(days=7 - today.weekday())
        return next_monday + timedelta(days=self.weekday)


def _check_clock(value: Optional[str]) -> Optional[str]:
    if value is None:
        return value
    hour, sep, minute = value.partition(":")
    if not (sep and hour.isdigit() and minute.isdigit() and len(minute) == 2
            and 0 <= int(hour) <= 23 and 0 <= int(minute) <= 59):
        raise ValueError(f"giờ phải dạng HH:MM, nhận {value!r}")
    return f"{int(hour):02d}:{minute}"


class Slot(_Strict):
    """Một mốc lịch: ngày tương đối + giờ VN."""

    day: DaySpec
    time: str

    @field_validator("time")
    @classmethod
    def _time(cls, value: Optional[str]) -> Optional[str]:
        return _check_clock(value)


class OwnAppointment(Slot):
    """Lịch ĐÃ ĐẶT sẵn của chính khách kịch bản (để dời / huỷ / xem)."""

    service: Optional[str] = None                  # tên đúng như danh mục


class ProposalExpect(_Strict):
    kind: Literal["book", "move", "cancel"] = "book"
    day: Optional[DaySpec] = None
    time: Optional[str] = None
    services: Optional[list[str]] = None     # tên đúng như danh mục

    @field_validator("time")
    @classmethod
    def _time(cls, value: Optional[str]) -> Optional[str]:
        return _check_clock(value)


class TurnExpect(_Strict):
    """Điều phải đúng SAU lượt. Mọi mục đều tuỳ chọn; mục nào có mới chấm."""

    proposal: Optional[ProposalExpect] = None       # đề xuất chờ tạo TRONG lượt khớp
    no_proposal: Optional[bool] = None              # lượt không tạo đề xuất nào
    booked: Optional[Slot] = None                   # khách có lịch đã đặt ở mốc này
    not_booked: Optional[Slot] = None               # khách KHÔNG còn lịch ở mốc này
    no_booking: Optional[bool] = None               # khách không có lịch nào
    renewed_interrupt: bool | None = None   # new gate for the same proposal and thread
    no_pending: Optional[bool] = None               # không còn đề xuất nào đang chờ
    booking_ask: Optional[QuestionField] = None
    self_address: Optional[str] = None              # `users.self_address` đã ghi (vd "chú")
    price_of: Optional[list[str]] = None            # câu có một số tiền trong khoảng giá
    asks: Optional[bool] = None                     # câu có / không có dấu "?"


class Turn(_Strict):
    say: Optional[str] = None
    press: Optional[Literal["yes", "no", "change_time"]] = None    # nút trên đề xuất chờ mới nhất
    expect: TurnExpect = Field(default_factory=TurnExpect)

    @model_validator(mode="after")
    def _one_action(self) -> "Turn":
        if (self.say is None) == (self.press is None):
            raise ValueError("turn: dùng đúng một trong `say` hoặc `press`")
        if self.say is not None and not self.say.strip():
            raise ValueError("turn: `say` rỗng")
        return self


class Customer(_Strict):
    full_name: str


class Scenario(_Strict):
    id: str
    title: str
    source: str                                    # lấy từ đâu (live run, bug, tự dựng)
    tags: list[str] = Field(default_factory=list)
    customer: Customer
    blocked: list[Slot] = Field(default_factory=list)   # lịch của KHÁCH KHÁC
    own: list[OwnAppointment] = Field(default_factory=list)   # lịch sẵn của khách
    # Thứ tiệm nghỉ, cùng quy ước với `DaySpec.weekday` (0 = thứ Hai … 6 = Chủ nhật).
    closed_weekdays: list[int] = Field(default_factory=list)
    turns: list[Turn] = Field(min_length=1)

    @field_validator("closed_weekdays")
    @classmethod
    def _weekdays(cls, value: list[int]) -> list[int]:
        if any(not 0 <= day <= 6 for day in value):
            raise ValueError("closed_weekdays: mỗi thứ trong 0..6 (0 = thứ Hai)")
        return value

    @field_validator("id")
    @classmethod
    def _slug(cls, value: str) -> str:
        if not value or not all(ch.isascii() and (ch.isalnum() or ch == "-") for ch in value):
            raise ValueError("id chỉ gồm chữ ASCII, số và '-'")
        return value

    def without_expectations(self) -> dict:
        """Phần `input` của dataset item: kịch bản không kèm điều kỳ vọng."""
        data = self.model_dump(mode="json", exclude_none=True)
        for turn in data["turns"]:
            turn.pop("expect", None)
        return data

    def expectations(self) -> dict:
        """Phần `expected_output` của dataset item."""
        return {"turns": [turn.expect.model_dump(mode="json", exclude_none=True)
                          for turn in self.turns]}

    @classmethod
    def from_item(cls, item_input: dict, expected_output: Optional[dict]) -> "Scenario":
        """Dựng lại kịch bản từ một dataset item Langfuse (ngược của hai hàm trên)."""
        data = json.loads(json.dumps(item_input))
        expects = (expected_output or {}).get("turns") or []
        if expects and len(expects) != len(data.get("turns", [])):
            raise ValueError("expected_output.turns không khớp số lượt")
        for turn, expect in zip(data.get("turns", []), expects):
            turn["expect"] = expect
        return cls.model_validate(data)


def load_scenarios(paths: Optional[list[Path]] = None) -> list[Scenario]:
    """Nạp mọi kịch bản trong `evals/data/*.json` (mỗi file là một danh sách).
    Id trùng là lỗi."""
    files = paths if paths is not None else sorted(DATA_DIR.glob("*.json"))
    scenarios: list[Scenario] = []
    seen: dict[str, Path] = {}
    for path in files:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            raise ValueError(f"{path}: file kịch bản phải là một danh sách")
        for entry in raw:
            scenario = Scenario.model_validate(entry)
            if scenario.id in seen:
                raise ValueError(f"id trùng {scenario.id!r}: {seen[scenario.id]} và {path}")
            seen[scenario.id] = Path(path)
            scenarios.append(scenario)
    return scenarios
