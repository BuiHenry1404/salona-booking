"""Chấm một lượt bằng code: so `TurnExpect` với dữ kiện sau lượt.

Chỉ dùng dữ kiện: đề xuất / lịch / phiên chờ trong Mongo, số tiền đọc bằng
`scan_money`, dấu "?", dãy chữ số. Không đọc ý nghĩa câu bot (bẫy 21), không
LLM giám khảo (bẫy 20). Hai mục luôn chấm: lượt không lỗi, và câu không có
dãy số máy (≥ 5 chữ số liền, ngoài số điện thoại tiệm).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Optional

from app.agents.salon.shared.text_scan import scan_money
from evals.scenarios import DaySpec, TurnExpect

RAW_NUMBER_MIN_DIGITS = 5


@dataclass
class ProposalSeen:
    kind: str
    start_local: str                 # "YYYY-MM-DDTHH:MM" giờ VN
    service_names: list[str]


@dataclass
class TurnRecord:
    """Những gì runner ghi lại sau một lượt."""

    action: str                      # câu khách, hay "[nút yes]" / "[nút no]"
    answer: str = ""
    source: Optional[str] = None     # "llm" | "code" (ledger `salon_turns`)
    error: Optional[str] = None
    tools: list[str] = field(default_factory=list)
    seconds: float = 0.0
    proposals_created: list[ProposalSeen] = field(default_factory=list)
    booked: list[str] = field(default_factory=list)      # "YYYY-MM-DDTHH:MM"
    booking_asks: list[str] = field(default_factory=list)     # question_fields from this turn's tool artifacts
    renewed_interrupt: bool = False
    pending: int = 0                                     # số đề xuất đang chờ
    self_address: Optional[str] = None                   # `users.self_address`


@dataclass
class Check:
    name: str
    passed: bool
    detail: str = ""


@dataclass
class CheckContext:
    today: date                                  # ngày chạy, giờ VN
    prices: dict[str, tuple[int, int]]           # tên dịch vụ -> (min, max)
    shop_phone_digits: str


def _slot(today: date, day: Optional[DaySpec], time: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    return (day.resolve(today).isoformat() if day is not None else None), time


def _raw_numbers(text: str, phone_digits: str) -> list[str]:
    runs: list[str] = []
    current = ""
    for ch in text + " ":
        if ch.isdigit():
            current += ch
            continue
        if len(current) >= RAW_NUMBER_MIN_DIGITS and current not in phone_digits:
            runs.append(current)
        current = ""
    return runs


def check_turn(record: TurnRecord, expect: TurnExpect, ctx: CheckContext) -> list[Check]:
    checks: list[Check] = []

    ok = record.error is None and bool(record.answer.strip())
    checks.append(Check("no_error", ok, record.error or ("" if ok else "câu trả lời rỗng")))

    raw = _raw_numbers(record.answer, ctx.shop_phone_digits)
    checks.append(Check("no_raw_number", not raw, ", ".join(raw)))

    if expect.proposal is not None:
        want = expect.proposal
        day, time = _slot(ctx.today, want.day, want.time)
        matched = False
        for seen in record.proposals_created:
            seen_day, _, seen_time = seen.start_local.partition("T")
            if (seen.kind == want.kind
                    and (day is None or seen_day == day)
                    and (time is None or seen_time == time)
                    and (want.services is None or sorted(seen.service_names) == sorted(want.services))):
                matched = True
        seen_text = "; ".join(f"{p.kind} {p.start_local} {p.service_names}"
                              for p in record.proposals_created) or "không có đề xuất"
        checks.append(Check("proposal", matched,
                            f"cần {want.kind} {day or '*'} {time or '*'} {want.services or '*'}; "
                            f"thấy {seen_text}"))

    if expect.no_proposal is not None:
        none = not record.proposals_created
        checks.append(Check("no_proposal", none == expect.no_proposal,
                            f"{len(record.proposals_created)} đề xuất trong lượt"))

    if expect.booked is not None:
        day, time = _slot(ctx.today, expect.booked.day, expect.booked.time)
        target = f"{day}T{time}"
        checks.append(Check("booked", target in record.booked,
                            f"cần {target}; thấy {record.booked or 'không có lịch'}"))

    if expect.not_booked is not None:
        day, time = _slot(ctx.today, expect.not_booked.day, expect.not_booked.time)
        target = f"{day}T{time}"
        checks.append(Check("not_booked", target not in record.booked,
                            f"không được còn {target}; thấy {record.booked}"))

    if expect.renewed_interrupt is not None:
        checks.append(Check("renewed_interrupt", record.renewed_interrupt == expect.renewed_interrupt,
                            f"renewed={record.renewed_interrupt}"))

    if expect.no_pending is not None:
        checks.append(Check("no_pending", (record.pending == 0) == expect.no_pending,
                            f"{record.pending} đề xuất đang chờ"))

    if expect.self_address is not None:
        checks.append(Check("self_address", record.self_address == expect.self_address,
                            f"cần {expect.self_address!r}; thấy {record.self_address!r}"))

    if expect.no_booking is not None:
        none = not record.booked
        checks.append(Check("no_booking", none == expect.no_booking, f"thấy {record.booked}"))

    if expect.booking_ask is not None:
        checks.append(Check("booking_ask", expect.booking_ask in record.booking_asks,
                            f"cần trường {expect.booking_ask}; thấy {record.booking_asks}"))

    if expect.price_of is not None:
        amounts = scan_money(record.answer)
        for name in expect.price_of:
            if name not in ctx.prices:
                checks.append(Check("price_of", False, f"dịch vụ {name!r} không có trong danh mục"))
                continue
            low, high = ctx.prices[name]
            hit = any(low <= amount <= high for amount in amounts)
            checks.append(Check("price_of", hit, f"{name} {low}-{high}; đọc được {amounts}"))

    if expect.asks is not None:
        has = "?" in record.answer
        checks.append(Check("asks", has == expect.asks, "có '?'" if has else "không có '?'"))

    return checks
