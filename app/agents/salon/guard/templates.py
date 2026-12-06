"""Câu mẫu tiếng Việt (spec guard rebuild, mục "Câu mẫu (templates.py)"): các
câu CỐ ĐỊNH trong code, không phải prompt. `compose(plan, address)` là câu trả
lời khi model thất bại hai lần (`taken_sentence` + `body`, hoặc
`GENERIC_FALLBACK` khi kế hoạch rỗng); `taken_sentence` là câu báo giờ kín
code tự biết (model không nhắc); `button_reply` là câu của lượt bấm nút
(không gọi model).

Giữ nguyên giọng các câu mẫu cũ (`guard/fallback.py`, đã xoá ở Task 8). Mọi
câu `taken_sentence` / `body` / `compose` / `button_reply` trả đều viết hoa
chữ đầu mỗi câu (`{address}` có thể mở câu: "Chị Lan ơi, …").

`{at}` / các nhãn giờ trong `body` là nhãn nói đã có sẵn trong trường của
`PlanAct` (`short_label`, hoặc `Moment.spoken` với ngày khác hôm nay / mai) —
module này không tự tính nhãn giờ cho `body`, chỉ cho `button_reply` (đọc
thẳng `PendingOutcome`, không qua kế hoạch).

Chỉ import `results.py` và `planner.py` trong `guard/`.
"""
from __future__ import annotations

import unicodedata
from collections.abc import Sequence
from datetime import date, datetime, timedelta

from app.agents.salon.guard.planner import PlanAct, ReplyFacts
from app.agents.salon.guard.results import TurnResults
from app.agents.salon.shared.schemas import Moment, PendingOutcome
from app.agents.salon.shared.text_scan import digits_in, split_sentences
from app.core.clock import to_local
from app.core.vi_format import format_vi_datetime, format_vi_hhmm
from app.models.proposal import Proposal

GENERIC_FALLBACK = "Dạ {address} nói lại giúp em được không ạ?"
BUTTON_STALE_REPLY = "Đề xuất lúc nãy hết hạn rồi, {address} nhắn lại giờ giúp em nhé."

FAILED_REPLY = "{address} ơi, {at} em chưa ghi được, {address} gọi giúp em số {shop_phone} nhé ạ."
# `.env` chưa có số điện thoại tiệm (bắt buộc trước khi chạy thật) — không bịa số.
FAILED_NO_PHONE_REPLY = "Dạ {at} em chưa ghi được, {address} nhắn lại giờ khác giúp em nhé."
FAILED_NEAREST_LEAD = "Dạ {at} vừa có người đặt mất rồi ạ."
# Phần sau của `FAILED_NEAREST_REPLY` — cũng là câu "mời giờ trống" của kế hoạch
# khi lượt gõ chữ duyệt thất bại có `nearest`.
NEAREST_OFFER = "Còn trống {nearest}, {address} nhắn em giờ muốn đặt nhé."
FAILED_NEAREST_REPLY = f"{FAILED_NEAREST_LEAD} {NEAREST_OFFER}"
# R0 thất bại khi lượt này CŨNG thất bại: câu trước đã có số điện thoại.
REJECTED_REPLY = "Dạ vâng, em bỏ lịch {at} rồi ạ. {address} muốn giờ khác thì nhắn em nhé."
# Từ chối một đề xuất HUỶ = lịch vẫn còn nguyên — "em bỏ lịch …" sẽ làm khách
# tưởng lịch đã mất.
REJECTED_CANCEL_REPLY = "Dạ vâng, em giữ nguyên lịch {at} cho {address} ạ."
DONE_REPLY = {
    "book": "Dạ em đã đặt xong {what} cho {address} ạ.",
    "move": "Dạ em đã dời lịch sang {what} cho {address} ạ.",
    "cancel": "Dạ em đã huỷ lịch {what} cho {address} ạ.",
}
# Dời lịch có tên dịch vụ: "dời lịch {dịch vụ} sang {giờ}" — `{what}` ("… lúc
# {giờ}") sau "sang" sẽ thành "dời lịch sang cắt tóc nữ lúc …" (sai nghĩa).
DONE_MOVE_SERVICES_REPLY = "Dạ em đã dời lịch {services} sang {at} cho {address} ạ."
PROPOSAL_REPLY = "Dạ em đã tạo đề xuất {action} {what} để {address} xác nhận ạ."
# Giờ khách hỏi bị kín trong lượt (mục F3): câu mẫu báo trước rồi mới hỏi.
TAKEN_REPLY = "Dạ {at} đã có khách rồi ạ."
# Phiên hỏi giờ vừa mở có giờ trống (review cuối 11/11): nêu luôn các giờ đó.
TIME_OPTIONS_QUESTION = "Dạ còn trống {options}, {address} chọn giờ nào ạ?"
# Đề xuất huỷ: không có "chỗ" nào để giữ — hỏi khách có đồng ý huỷ không.
CANCEL_PROPOSAL_REPLY = "Dạ em đã tạo đề xuất huỷ lịch {at} để {address} xác nhận ạ."
# Báo giá một dịch vụ khách chọn / nêu; `{price}` đã là chuỗi nói (`spoken_price`).
PRICE_REPLY = "Dạ {service} giá {price} ạ."
# Kể các lịch hẹn agent Đặt lịch trả trong lượt; `{times}` = nhãn ngắn nối "và".
APPOINTMENTS_REPLY = "Dạ {address} có lịch hẹn {times} ạ."
# Giờ mở / đóng cửa, đọc bằng `format_vi_hhmm` ("8 giờ sáng").
HOURS_REPLY = "Dạ tiệm mở cửa từ {open} đến {close} ạ."
BUSY_REPLY = "Dạ tiệm đang bận tới {at} ạ."

# Grounded fallback for the fields missing from the active intent.
FIELD_QUESTION = {
    "day": "Dạ {address} muốn ngày nào ạ?",
    "time": "Dạ {address} muốn mấy giờ ạ?",
    "part_of_day": "Dạ {address} muốn buổi sáng, buổi chiều hay buổi tối ạ?",
    "service": "Dạ {address} muốn làm dịch vụ gì ạ?",
    "which_appointment": "Dạ {address} nói giúp em là lịch hẹn nào ạ?",
    "week": "Dạ {address} muốn tuần này hay tuần sau ạ?",
    "confirm": "Dạ {address} xác nhận giúp em được không ạ?",
}

def short_label(moment: Moment, today: date) -> str:
    """Short spoken Vietnamese label for today/tomorrow moments."""
    try:
        dt = datetime.fromisoformat(moment.iso)
    except ValueError:
        return moment.spoken
    local = to_local(dt)
    hhmm = format_vi_hhmm(f"{local.hour:02d}:{local.minute:02d}")
    if local.date() == today:
        return f"{hhmm} hôm nay"
    if local.date() == today + timedelta(days=1):
        return f"{hhmm} mai"
    return moment.spoken


def _capitalized(text: str) -> str:
    """Viết hoa chữ đầu mỗi câu ("{address} ơi" -> "Chị Lan ơi")."""
    return " ".join(sentence[:1].upper() + sentence[1:] for sentence in split_sentences(text))


def _phone(shop_phone: str | None) -> str | None:
    return shop_phone if shop_phone and digits_in(shop_phone) else None


def _lower_first(name: str) -> str:
    """"Cắt tóc nữ" -> "cắt tóc nữ": tên dịch vụ đứng giữa câu."""
    return name[:1].lower() + name[1:]


def _services(names: Sequence[str]) -> str:
    return " và ".join(_lower_first(name) for name in names)


def _what(at: str, service_names: Sequence[str]) -> str:
    """"{dịch vụ} lúc {giờ}" khi đề xuất / quyết định có tên dịch vụ, không thì giờ."""
    return f"{_services(service_names)} lúc {at}" if service_names else at


def _spoken_list(labels: Sequence[str], conjunction: str = "hoặc") -> str:
    """"a, b hoặc c" — "hoặc" cho các giờ để khách chọn, "và" cho danh sách
    (các lịch hẹn đang có, các giờ kín code báo)."""
    labels = list(labels)
    if len(labels) == 1:
        return labels[0]
    return f"{', '.join(labels[:-1])} {conjunction} {labels[-1]}"


def _done(kind: str, at: str, *, address: str, service_names: Sequence[str] = ()) -> str:
    if kind == "move" and service_names:
        return DONE_MOVE_SERVICES_REPLY.format(services=_services(service_names), at=at,
                                               address=address)
    template = DONE_REPLY.get(kind, DONE_REPLY["book"])
    return template.format(what=_what(at, service_names), address=address)


def _proposal(kind: str, at: str, *, address: str, service_names: Sequence[str] = ()) -> str:
    if kind == "cancel":
        return CANCEL_PROPOSAL_REPLY.format(at=at, address=address)
    return PROPOSAL_REPLY.format(action="dời lịch" if kind == "move" else "đặt lịch", what=_what(at, service_names), address=address)


def _released(kind: str, at: str, *, address: str) -> str:
    template = REJECTED_CANCEL_REPLY if kind == "cancel" else REJECTED_REPLY
    return template.format(at=at, address=address)


def _failed(at: str, *, address: str, shop_phone: str | None) -> str:
    phone = _phone(shop_phone)
    if phone is None:
        return FAILED_NO_PHONE_REPLY.format(at=at, address=address)
    return FAILED_REPLY.format(at=at, address=address, shop_phone=phone)


# ---------------------------------------------------------------------------
# taken_sentence / body / compose
# ---------------------------------------------------------------------------


def taken_sentence(plan: ReplyFacts, address: str) -> str:
    """Câu báo kín CODE tự biết ("3 giờ chiều mai đã có khách rồi ạ.") — mấy
    giờ kín gộp một câu bằng "và". `""` khi kế hoạch không báo giờ kín nào."""
    if not plan.taken:
        return ""
    return _capitalized(TAKEN_REPLY.format(at=_spoken_list(plan.taken, "và")))


# Tiếng mở đầu câu báo kín ("Dạ") — chữ model mở bằng đúng tiếng này thì bỏ
# đi khi ghép sau câu báo kín (review F9), lấy từ chính câu mẫu, không lặp chữ.
_TAKEN_LEAD = TAKEN_REPLY.split()[0]


def _without_lead(text: str) -> str:
    """Bỏ tiếng `_TAKEN_LEAD` mở đầu `text` (không phân biệt hoa thường, đứng
    riêng một từ) cùng dấu phẩy / khoảng trắng theo sau, viết hoa chữ kế tiếp.
    Không mở bằng tiếng đó, hay bỏ xong không còn chữ nào: giữ nguyên."""
    stripped = unicodedata.normalize("NFC", text.lstrip())
    head = stripped[:len(_TAKEN_LEAD)]
    rest = stripped[len(_TAKEN_LEAD):]
    if head.lower() != _TAKEN_LEAD.lower() or (rest and rest[0].isalnum()):
        return text
    rest = rest.lstrip(" ,")
    if not rest:
        return text
    return rest[:1].upper() + rest[1:]


def with_taken(plan: ReplyFacts, address: str, text: str) -> str:
    """Câu gửi khách khi chữ model đạt: câu báo kín của code + chữ model. Có câu
    báo kín thì tiếng "Dạ" mở đầu chữ model bị bỏ, để không thành "Dạ … ạ.
    Dạ …" (review F9)."""
    taken = taken_sentence(plan, address)
    if not taken:
        return text
    return f"{taken} {_without_lead(text)}".strip()


def _act_sentence(act: PlanAct, *, address: str) -> str:
    fields = act.fields
    if act.act == "failed":
        at, nearest, phone = fields["at"], fields["nearest"], fields.get("phone")
        if nearest:
            return FAILED_NEAREST_REPLY.format(at=at, nearest=_spoken_list(nearest, "hoặc"),
                                               address=address)
        return _failed(at, address=address, shop_phone=phone)
    if act.act == "done":
        return _done(fields["kind"], fields["at"], address=address,
                    service_names=fields.get("services", []))
    if act.act == "released":
        return _released(fields["kind"], fields["at"], address=address)
    if act.act == "proposal":
        return _proposal(fields["kind"], fields["at"], address=address,
                         service_names=fields.get("services", []))
    if act.act == "offer":
        return TIME_OPTIONS_QUESTION.format(options=_spoken_list(fields["times"], "hoặc"),
                                            address=address)
    if act.act == "price":
        return PRICE_REPLY.format(service=_lower_first(fields["service"]), price=fields["price"])
    if act.act == "appointments":
        return APPOINTMENTS_REPLY.format(address=address, times=_spoken_list(fields["times"], "và"))
    if act.act == "hours":
        return HOURS_REPLY.format(open=fields["open"], close=fields["close"])
    if act.act == "busy":
        return BUSY_REPLY.format(at=fields["until"])
    return GENERIC_FALLBACK.format(address=address)


def body(plan: ReplyFacts, address: str) -> str:
    """Render only the actions grounded in the current turn."""
    return _capitalized(" ".join(_act_sentence(act, address=address) for act in plan.acts))


def compose(plan: ReplyFacts, address: str) -> str:
    """Câu trả lời khi model thất bại hai lần: `taken_sentence` + `body`, hay
    `GENERIC_FALLBACK` khi kế hoạch rỗng (không có gì để nói)."""
    if plan.is_empty():
        return _capitalized(GENERIC_FALLBACK.format(address=address))
    return " ".join(part for part in (taken_sentence(plan, address), body(plan, address)) if part)


def grounded_fallback(results: TurnResults, plan: ReplyFacts) -> str:
    if not plan.is_empty():
        return compose(plan, results.address)
    if pending := results.snapshot.pending:
        return f"Dạ đề xuất lúc {pending.at.spoken} vẫn đang chờ {results.address} xác nhận ạ."
    if results.active_asks:
        return FIELD_QUESTION[results.active_asks[0]].format(address=results.address)
    return GENERIC_FALLBACK.format(address=results.address)


# ---------------------------------------------------------------------------
# button_reply (lượt bấm nút — không gọi model)
# ---------------------------------------------------------------------------


def _promotion_failure_sentences(outcome: PendingOutcome, *, address: str, today: date) -> list[str]:
    action_vi = {"book": "đặt lịch", "move": "dời lịch", "cancel": "huỷ lịch"}
    parts: list[str] = []
    for pf in outcome.promotion_failures:
        act = action_vi.get(pf.kind, "đặt lịch")
        at = pf.when
        at_part = f" lúc {at}" if at else ""
        if pf.nearest and pf.kind != "cancel":
            opts = _spoken_list([short_label(m, today) for m in pf.nearest], "hoặc")
            parts.append(f"Yêu cầu {act}{at_part} chưa làm được vì khung giờ đã có khách, còn trống {opts}, {address} chọn giờ khác giúp em nhé.")
        else:
            parts.append(f"Yêu cầu {act}{at_part} chưa làm được, {address} nhắn lại giờ khác giúp em nhé.")
    return parts


def button_reply(outcome: PendingOutcome, *, address: str, shop_phone: str | None,
                 today: date) -> str:
    """Câu báo của lượt nút bấm Đồng ý / Không — code viết, không gọi model."""
    at = short_label(outcome.at, today)
    if outcome.outcome == "approved":
        base = _done(outcome.kind, at, address=address)
    elif outcome.outcome == "rejected":
        base = _released(outcome.kind, at, address=address)
    elif outcome.outcome == "failed" and outcome.nearest and outcome.kind != "cancel":
        nearest = _spoken_list([short_label(moment, today) for moment in outcome.nearest], "hoặc")
        base = FAILED_NEAREST_REPLY.format(at=at, nearest=nearest, address=address)
    elif outcome.outcome == "failed" and outcome.reason == "slot_taken" and outcome.kind != "cancel":
        base = FAILED_NEAREST_LEAD.format(at=at) + f" {address} nhắn em giờ khác nhé."
    elif outcome.outcome in ("failed", "not_approvable"):
        base = _failed(at, address=address, shop_phone=shop_phone)
    else:
        base = GENERIC_FALLBACK.format(address=address)
    parts = [base, *_promotion_failure_sentences(outcome, address=address, today=today)]
    return _capitalized(" ".join(parts))


def card_fallback_reply(
    live: Proposal | None,
    *,
    service_names: Sequence[str],
    address: str,
    today: date,
    queued_summaries: Sequence[str] = (),
    nearest: Sequence[str] = (),
    question_fields: Sequence[str] = (),
    drop_notices: Sequence[str] = (),
) -> str:
    """Deterministic Vietnamese fallback reply when verify_reply fails twice, errors, or content_filter triggers."""
    parts: list[str] = []
    if live is not None:
        moment = Moment(iso=to_local(live.start_at).isoformat(), spoken=format_vi_datetime(to_local(live.start_at)))
        at = short_label(moment, today)
        if live.kind == "cancel":
            parts.append(f"Dạ em đã tạo đề xuất huỷ lịch {at}, {address} bấm nút trên thẻ để xác nhận ạ.")
        else:
            action = "dời lịch" if live.kind == "move" else "đặt lịch"
            parts.append(f"Dạ em đã tạo đề xuất {action} {_what(at, service_names)}, {address} bấm nút trên thẻ để xác nhận ạ.")
        if queued_summaries:
            parts.append(f"Sau khi xác nhận, em sẽ gửi tiếp đề xuất {_spoken_list(queued_summaries, 'và')} ạ.")
    elif nearest:
        parts.append(TIME_OPTIONS_QUESTION.format(options=_spoken_list(nearest, "hoặc"), address=address))
    elif question_fields:
        first = next((q for q in question_fields if q in FIELD_QUESTION), None)
        parts.append(FIELD_QUESTION[first].format(address=address) if first else GENERIC_FALLBACK.format(address=address))
    else:
        parts.append(GENERIC_FALLBACK.format(address=address))
    parts.extend(n for n in drop_notices if n)
    return _capitalized(" ".join(parts))
