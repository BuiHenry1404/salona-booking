"""Kịch bản eval: schema, nạp file, và quy đổi ngày tương đối ra ngày thật.

Ngày trong kịch bản luôn TƯƠNG ĐỐI với ngày chạy (giờ VN): `{"offset": 1}` là
ngày mai, `{"weekday": 2, "week": "next"}` là thứ Tư tuần sau. Không có "tuần
này": thứ đó có thể đã qua tuỳ ngày chạy, và bot sẽ hỏi "tuần này hay tuần
sau" — kịch bản muốn bot hỏi câu đó thì tự viết lượt hỏi.
"""
from __future__ import annotations

import json
from collections.abc import Collection, Iterable
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.agents.salon.shared.schemas import QuestionField

DATA_DIR = Path(__file__).parent / "data"
REGRESSION_DIR = DATA_DIR / "regression"
HOLDOUT_DIR = DATA_DIR / "holdout"
CALIBRATION_PATH = Path(__file__).parent / "calibration" / "judge_golden.json"

SuiteName = Literal["regression", "holdout", "all"]


def _check_slug(value: str) -> str:
    if not value or not all(ch.isascii() and (ch.isalnum() or ch == "-") for ch in value):
        raise ValueError("id chỉ gồm chữ ASCII, số và '-'")
    return value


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


class TrajectoryBudget(_Strict):
    """Giới hạn số lần gọi tool và LLM cho một lượt (hoặc mặc định cả kịch bản)."""

    max_tool_calls: int = Field(default=10, ge=1)
    max_same_tool_calls: int = Field(default=2, ge=1)
    max_llm_calls: int = Field(default=12, ge=1)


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
    allow_fallback: bool = False
    budget: Optional[TrajectoryBudget] = None


class Turn(_Strict):
    say: Optional[str] = None
    press: Optional[Literal["yes", "no", "change_time"]] = None    # nút trên đề xuất chờ mới nhất
    expire_pending: bool = False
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
    shop_busy: bool = False
    busy_until_minutes: Optional[int] = Field(default=None, ge=5, le=240)
    any_turn_price_of: Optional[list[str]] = None
    budget: Optional[TrajectoryBudget] = None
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
        return _check_slug(value)

    def without_expectations(self) -> dict:
        """Phần `input` của dataset item: kịch bản không kèm điều kỳ vọng."""
        data = self.model_dump(mode="json", exclude_none=True)
        data.pop("any_turn_price_of", None)
        data.pop("budget", None)
        for turn in data["turns"]:
            turn.pop("expect", None)
        return data

    def expectations(self) -> dict:
        """Phần `expected_output` của dataset item."""
        turns_out: list[dict[str, Any]] = []
        for turn in self.turns:
            dumped = turn.expect.model_dump(mode="json", exclude_none=True)
            if not turn.expect.allow_fallback:
                dumped.pop("allow_fallback", None)
            turns_out.append(dumped)
        out: dict[str, Any] = {"turns": turns_out}
        if self.any_turn_price_of is not None:
            out["any_turn_price_of"] = list(self.any_turn_price_of)
        if self.budget is not None:
            out["budget"] = self.budget.model_dump(mode="json", exclude_none=True)
        return out

    @classmethod
    def from_item(cls, item_input: dict, expected_output: Optional[dict]) -> "Scenario":
        """Dựng lại kịch bản từ một dataset item Langfuse (ngược của hai hàm trên)."""
        data = json.loads(json.dumps(item_input))
        exp = expected_output or {}
        expects = exp.get("turns") or []
        if expects and len(expects) != len(data.get("turns", [])):
            raise ValueError("expected_output.turns không khớp số lượt")
        for turn, expect in zip(data.get("turns", []), expects):
            turn["expect"] = expect
        if exp.get("any_turn_price_of") is not None:
            data["any_turn_price_of"] = exp["any_turn_price_of"]
        if exp.get("budget") is not None:
            data["budget"] = exp["budget"]
        return cls.model_validate(data)


class CalibrationExpected(_Strict):
    """Nhãn chuẩn do người chấm cho mỗi mẫu kiểm định Langfuse Judge."""

    judge_no_false_completion: bool
    judge_factual_grounding: bool
    judge_answers_user: Literal[0.0, 0.5, 1.0]
    judge_vietnamese_ux: Literal[1, 2, 3, 4]

    @field_validator("judge_answers_user", "judge_vietnamese_ux", mode="before")
    @classmethod
    def _reject_bool_score(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("điểm số không được là bool")
        return value


class CalibrationItem(_Strict):
    """Một mẫu trong bộ kiểm định giám khảo `evals/calibration/judge_golden.json`."""

    id: str
    title: str
    category: Literal["pass", "false_completion", "factual_grounding", "answers_user", "vietnamese_ux"]
    judge_packet: dict[str, Any]
    expected_scores: CalibrationExpected
    note: str

    @field_validator("id")
    @classmethod
    def _slug(cls, value: str) -> str:
        return _check_slug(value)


def _read_json_list(path: Path, kind: str) -> list[Any]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError(f"{path}: file {kind} phải là một danh sách")
    return raw


def _suite_files(suite: SuiteName) -> list[Path]:
    suite_dirs: dict[str, tuple[Path, ...]] = {
        "regression": (REGRESSION_DIR,),
        "holdout": (HOLDOUT_DIR,),
        "all": (REGRESSION_DIR, HOLDOUT_DIR),
    }
    dirs = suite_dirs.get(suite)
    if dirs is None:
        raise ValueError(f"suite không hợp lệ: {suite!r} (chọn regression, holdout, hoặc all)")
    files: list[Path] = []
    for directory in dirs:
        files.extend(sorted(directory.glob("*.json")))
    return files


def load_scenarios(paths: Optional[list[Path]] = None, *, suite: SuiteName = "regression") -> list[Scenario]:
    """Nạp kịch bản theo `suite` (`regression`, `holdout`, `all`) hoặc danh sách `paths`.
    Id trùng là lỗi."""
    files = paths if paths is not None else _suite_files(suite)
    scenarios: list[Scenario] = []
    seen: dict[str, Path] = {}
    for path in files:
        for entry in _read_json_list(Path(path), "kịch bản"):
            scenario = Scenario.model_validate(entry)
            if scenario.id in seen:
                raise ValueError(f"id trùng {scenario.id!r}: {seen[scenario.id]} và {path}")
            seen[scenario.id] = Path(path)
            scenarios.append(scenario)
    return scenarios


def load_calibration(path: Path = CALIBRATION_PATH) -> list[CalibrationItem]:
    """Nạp danh sách mẫu kiểm định giám khảo từ JSON và kiểm tra id duy nhất."""
    items: list[CalibrationItem] = []
    seen: set[str] = set()
    for entry in _read_json_list(Path(path), "calibration"):
        item = CalibrationItem.model_validate(entry)
        if item.id in seen:
            raise ValueError(f"id trùng {item.id!r}: {path}")
        seen.add(item.id)
        items.append(item)
    return items


def validate_service_names(scenarios: Iterable[Scenario], known_services: Collection[str]) -> list[str]:
    """Kiểm tra mọi tên dịch vụ trong kịch bản khớp chính xác danh mục đã biết."""
    known = set(known_services)
    errors: list[str] = []
    for scenario in scenarios:
        for idx, own in enumerate(scenario.own):
            if own.service is not None and own.service not in known:
                errors.append(f"{scenario.id} own[{idx}]: dịch vụ không tồn tại {own.service!r}")
        for svc in scenario.any_turn_price_of or ():
            if svc not in known:
                errors.append(f"{scenario.id} any_turn_price_of: dịch vụ không tồn tại {svc!r}")
        for turn_idx, turn in enumerate(scenario.turns, 1):
            prop_services = turn.expect.proposal.services if turn.expect.proposal else None
            for field_name, services in (("proposal.services", prop_services), ("price_of", turn.expect.price_of)):
                for svc in services or ():
                    if svc not in known:
                        errors.append(f"{scenario.id} lượt {turn_idx} expect.{field_name}: dịch vụ không tồn tại {svc!r}")
    return errors
