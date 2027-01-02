"""Deterministic Vietnamese sentence templates for button replies and verify fallback."""
from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timedelta

from app.agents.salon.shared.schemas import Moment, PendingOutcome
from app.agents.salon.shared.text_scan import digits_in, split_sentences
from app.core.clock import to_local
from app.core.vi_format import format_vi_datetime, format_vi_hhmm
from app.models.proposal import Proposal

GENERIC_FALLBACK = "Dạ {address} nói lại giúp em được không ạ?"
BUTTON_STALE_REPLY = "Đề xuất lúc nãy hết hạn rồi, {address} nhắn lại giờ giúp em nhé."

FAILED_REPLY = "{address} ơi, {at} em chưa ghi được, {address} gọi giúp em số {shop_phone} nhé ạ."
FAILED_NO_PHONE_REPLY = "Dạ {at} em chưa ghi được, {address} nhắn lại giờ khác giúp em nhé."
FAILED_NEAREST_LEAD = "Dạ {at} vừa có người đặt mất rồi ạ."
NEAREST_OFFER = "Còn trống {nearest}, {address} nhắn em giờ muốn đặt nhé."
FAILED_NEAREST_REPLY = f"{FAILED_NEAREST_LEAD} {NEAREST_OFFER}"
SERVICE_STOPPED_REPLY = {
    "book": "Dạ dịch vụ {services} hiện đã tạm ngừng nên em chưa đặt lịch {at} được ạ. {address} chọn giúp em dịch vụ khác nhé.",
    "move": (
        "Dạ dịch vụ {services} hiện đã tạm ngừng nên em chưa dời lịch sang {at} được, lịch cũ vẫn giữ nguyên ạ. "
        "{address} chọn giúp em dịch vụ khác nhé."
    ),
}
REJECTED_REPLY = "Dạ vâng, em bỏ lịch {at} rồi ạ. {address} muốn giờ khác thì nhắn em nhé."
REJECTED_CANCEL_REPLY = "Dạ vâng, em giữ nguyên lịch {at} cho {address} ạ."
DONE_REPLY = {
    "book": "Dạ em đã đặt xong {what} cho {address} ạ.",
    "move": "Dạ em đã dời lịch sang {what} cho {address} ạ.",
    "cancel": "Dạ em đã huỷ lịch {what} cho {address} ạ.",
}
DONE_MOVE_SERVICES_REPLY = "Dạ em đã dời lịch {services} sang {at} cho {address} ạ."
TIME_OPTIONS_QUESTION = "Dạ còn trống {options}, {address} chọn giờ nào ạ?"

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
    """Capitalize the first character of every sentence."""
    return " ".join(sentence[:1].upper() + sentence[1:] for sentence in split_sentences(text))


def _phone(shop_phone: str | None) -> str | None:
    return shop_phone if shop_phone and digits_in(shop_phone) else None


def _lower_first(name: str) -> str:
    return name[:1].lower() + name[1:]


def _services(names: Sequence[str]) -> str:
    return " và ".join(_lower_first(name) for name in names)


def _what(at: str, service_names: Sequence[str]) -> str:
    return f"{_services(service_names)} lúc {at}" if service_names else at


def _spoken_list(labels: Sequence[str], conjunction: str = "hoặc") -> str:
    labels = list(labels)
    if len(labels) == 1:
        return labels[0]
    return f"{', '.join(labels[:-1])} {conjunction} {labels[-1]}"


def _done(kind: str, at: str, *, address: str, service_names: Sequence[str] = ()) -> str:
    if kind == "move" and service_names:
        return DONE_MOVE_SERVICES_REPLY.format(services=_services(service_names), at=at, address=address)
    template = DONE_REPLY.get(kind, DONE_REPLY["book"])
    return template.format(what=_what(at, service_names), address=address)


def _released(kind: str, at: str, *, address: str) -> str:
    template = REJECTED_CANCEL_REPLY if kind == "cancel" else REJECTED_REPLY
    return template.format(at=at, address=address)


def _failed(at: str, *, address: str, shop_phone: str | None) -> str:
    phone = _phone(shop_phone)
    if phone is None:
        return FAILED_NO_PHONE_REPLY.format(at=at, address=address)
    return FAILED_REPLY.format(at=at, address=address, shop_phone=phone)


def _promotion_failure_sentences(outcome: PendingOutcome, *, address: str, today: date) -> list[str]:
    action_vi = {"book": "đặt lịch", "move": "dời lịch", "cancel": "huỷ lịch"}
    parts: list[str] = []
    for pf in outcome.promotion_failures:
        act = action_vi.get(pf.kind, "đặt lịch")
        at = pf.when
        at_part = f" lúc {at}" if at else ""
        if pf.nearest and pf.kind != "cancel":
            opts = _spoken_list([short_label(m, today) for m in pf.nearest], "hoặc")
            why = " vì khung giờ đã có khách" if pf.reason == "slot_taken" else ""
            parts.append(
                f"Yêu cầu {act}{at_part} chưa làm được{why}, còn trống {opts}, {address} chọn giờ khác giúp em nhé."
            )
        elif pf.reason == "service_ids":
            parts.append(
                f"Yêu cầu {act}{at_part} chưa làm được vì dịch vụ đã tạm ngừng, {address} chọn dịch vụ khác giúp em nhé."
            )
        else:
            parts.append(f"Yêu cầu {act}{at_part} chưa làm được, {address} nhắn lại giờ khác giúp em nhé.")
    return parts


def button_reply(outcome: PendingOutcome, *, address: str, shop_phone: str | None, today: date) -> str:
    """Deterministic Vietnamese reply for card button actions."""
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
    elif outcome.outcome == "failed" and outcome.reason == "service_unavailable":
        base = SERVICE_STOPPED_REPLY["move" if outcome.kind == "move" else "book"].format(
            services=_services(outcome.unavailable_services) or "này", at=at, address=address)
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
