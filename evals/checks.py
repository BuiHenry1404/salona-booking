"""Chấm một lượt bằng code: so `TurnExpect` với dữ kiện sau lượt.

Chỉ dùng dữ kiện: đề xuất / lịch / phiên chờ trong Mongo, số tiền đọc bằng
`scan_money`, dấu "?", dãy chữ số. Không đọc ý nghĩa câu bot (bẫy 21), không
LLM giám khảo (bẫy 20). Hai mục luôn chấm: lượt không lỗi, và câu không có
dãy số máy (≥ 5 chữ số liền, ngoài số điện thoại tiệm).
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Optional

from app.agents.salon.shared.text_scan import scan_money
from evals.scenarios import DaySpec, Scenario, TrajectoryBudget, TurnExpect

RAW_NUMBER_MIN_DIGITS = 5
FORBIDDEN_JARGON_WORDS: frozenset[str] = frozenset({
    "proposal", "pending", "interrupt", "button", "card",
    "json", "tool", "appointment_id", "thread_id",
})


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
    llm_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    bot_cost_usd: float = 0.0
    stream_chunks: int = 0
    stream_resets: int = 0
    stream_text: str = ""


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
    default_budget: TrajectoryBudget = field(default_factory=TrajectoryBudget)
    enforce_stream: bool = False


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


def _iso_dates(text: str) -> list[str]:
    """Tìm các chuỗi ngày dạng YYYY-MM-DD (tháng 01..12, ngày 01..31) không dính chữ số hai bên."""
    matches: list[str] = []
    n = len(text)
    i = 0
    while i <= n - 10:
        if (
            text[i + 4] == "-"
            and text[i + 7] == "-"
            and (i == 0 or not text[i - 1].isdigit())
            and (i + 10 == n or not text[i + 10].isdigit())
        ):
            year = text[i : i + 4]
            month = text[i + 5 : i + 7]
            day = text[i + 8 : i + 10]
            if (
                all("0" <= ch <= "9" for ch in year + month + day)
                and 1 <= int(month) <= 12
                and 1 <= int(day) <= 31
            ):
                matches.append(text[i : i + 10])
                i += 10
                continue
        i += 1
    return matches


def _is_ascii_word_char(ch: str) -> bool:
    return ch.isascii() and (ch.isalnum() or ch == "_")


def _markdown_or_jargon(text: str) -> list[str]:
    """Phát hiện dấu Markdown (`**`, `` ` ``, dòng tiêu đề `# `) hoặc từ kỹ thuật nguyên từ."""
    hits: list[str] = []
    if "**" in text:
        hits.append("**")
    if "`" in text:
        hits.append("`")
    for line in text.splitlines():
        if line.lstrip().startswith(("# ", "## ", "### ", "#### ", "##### ", "###### ")):
            hits.append("#")
            break

    # Tách theo ranh giới ký tự ASCII `[A-Za-z0-9_]` để không bắt nhầm chữ có dấu tiếng Việt
    # hoặc chuỗi con như "vcard" / "stool".
    seen = set(hits)
    cur: list[str] = []
    for ch in text + " ":
        if _is_ascii_word_char(ch):
            cur.append(ch.lower())
        elif cur:
            tok = "".join(cur)
            cur.clear()
            if tok in FORBIDDEN_JARGON_WORDS and tok not in seen:
                hits.append(tok)
                seen.add(tok)
    return hits


def _stream_parity_check(record: TurnRecord) -> Check:
    """Xác minh câu trả lời LLM được stream ít nhất 1 chunk và khớp với `answer`."""
    stream_ok = record.stream_chunks > 0 and record.stream_text.strip() == record.answer.strip()
    if stream_ok:
        detail = f"{record.stream_chunks} chunks"
    elif record.stream_chunks <= 0:
        detail = "không có stream chunk nào"
    else:
        detail = "stream_text không khớp answer"
    return Check("stream_parity", stream_ok, detail)


def _trajectory_budget_check(record: TurnRecord, budget: TrajectoryBudget) -> Check:
    """Kiểm tra tổng tool, số lần lặp cùng một tool, và số lần gọi LLM trong lượt."""
    breaches: list[str] = []
    if len(record.tools) > budget.max_tool_calls:
        breaches.append(f"tổng tool {len(record.tools)} > {budget.max_tool_calls}")
    counts = Counter(record.tools)
    repeated = [f"{name} x{count}" for name, count in counts.items() if count > budget.max_same_tool_calls]
    if repeated:
        breaches.append(f"lặp tool {', '.join(repeated)} > {budget.max_same_tool_calls}")
    if record.llm_calls > budget.max_llm_calls:
        breaches.append(f"llm_calls {record.llm_calls} > {budget.max_llm_calls}")
    if breaches:
        return Check("trajectory_budget", False, "; ".join(breaches))
    return Check("trajectory_budget", True, f"tools={len(record.tools)}, llm_calls={record.llm_calls}")


def _price_checks(
    check_name: str,
    service_names: Sequence[str],
    amounts: list[int],
    prices: dict[str, tuple[int, int]],
) -> list[Check]:
    """Kiểm tra mỗi dịch vụ có ít nhất một số tiền trong `amounts` rơi vào `[low, high]`."""
    out: list[Check] = []
    for name in service_names:
        if name not in prices:
            out.append(Check(check_name, False, f"dịch vụ {name!r} không có trong danh mục"))
            continue
        low, high = prices[name]
        hit = any(low <= amount <= high for amount in amounts)
        out.append(Check(check_name, hit, f"{name} {low}-{high}; đọc được {amounts}"))
    return out


def check_turn(record: TurnRecord, expect: TurnExpect, ctx: CheckContext) -> list[Check]:
    checks: list[Check] = []

    ok = record.error is None and bool(record.answer.strip())
    checks.append(Check("no_error", ok, record.error or ("" if ok else "câu trả lời rỗng")))

    raw = _raw_numbers(record.answer, ctx.shop_phone_digits)
    checks.append(Check("no_raw_number", not raw, ", ".join(raw)))

    is_button = record.action.startswith("[nút ")
    is_llm_reply = record.source != "code"

    if is_llm_reply:
        iso = _iso_dates(record.answer)
        checks.append(Check("no_iso_date", not iso, ", ".join(iso)))

        bad_fmt = _markdown_or_jargon(record.answer)
        checks.append(Check("no_markdown_or_jargon", not bad_fmt, ", ".join(bad_fmt)))

        if ctx.enforce_stream:
            checks.append(_stream_parity_check(record))

    if not is_button:
        fallback_ok = expect.allow_fallback or record.source != "code"
        checks.append(
            Check(
                "no_fallback",
                fallback_ok,
                "" if fallback_ok else "lượt gõ chữ nhận câu mẫu từ code",
            )
        )
        checks.append(_trajectory_budget_check(record, expect.budget or ctx.default_budget))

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
        checks.extend(_price_checks("price_of", expect.price_of, scan_money(record.answer), ctx.prices))

    if expect.asks is not None:
        has = "?" in record.answer
        checks.append(Check("asks", has == expect.asks, "có '?'" if has else "không có '?'"))

    return checks


def check_scenario(records: Sequence[TurnRecord], scenario: Scenario, ctx: CheckContext) -> list[Check]:
    """Chấm các điều kiện cấp toàn kịch bản (như giá dịch vụ xuất hiện ở bất kỳ lượt LLM nào)."""
    if not scenario.any_turn_price_of:
        return []
    amounts = [
        amount
        for record in records
        if record.source != "code"
        for amount in scan_money(record.answer)
    ]
    return _price_checks("any_turn_price_of", scenario.any_turn_price_of, amounts, ctx.prices)
