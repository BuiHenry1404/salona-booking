"""Validator câu trả lời của Orchestrator (spec guard rebuild, mục "Validator
(validator.py)"): kiểm CHỮ của model (hoặc `templates.body`) CHỈ trên dữ kiện
trích được — giờ, giá, tên dịch vụ trong danh mục, chữ số điện thoại, dấu `?`,
loại ký tự, tool call. Không danh sách từ ngữ pháp: không bao giờ đoán nghĩa
từ hư từ tiếng Việt. Bộ từ con số (buổi, đơn vị tiền, "tới / đến") nằm trong
`text_scan.py` / `clocks.py`, không ở đây.

Câu báo kín do code ghép vào SAU khi kiểm, nên không bao giờ qua đây.

Chỉ import `clocks.py`, `results.py`, `planner.py` trong `guard/`. Không regex.
"""
from __future__ import annotations

import unicodedata
from difflib import SequenceMatcher
from typing import Optional, Sequence

from pydantic import BaseModel

from app.agents.salon.guard.clocks import Reading, clocks_in_text, is_known
from app.agents.salon.guard.planner import PlanAct, ReplyPlan
from app.agents.salon.guard.results import TurnResults
from app.agents.salon.shared.text_scan import (
    digits_in,
    is_money_unit,
    is_range_word,
    scan_money,
    split_sentences,
    words,
)
from app.agents.salon.shared.tool_names import CONTROL_TOOLS, SUBAGENT_TOOLS
from app.core.text import normalize_for_match

# Mọi mã vi phạm — thứ tự cố định dùng để sắp `Verdict.codes`.
CODES = ("bad_tool_call", "pending_undecided", "plan_missing", "unknown_time", "unknown_price",
         "wrong_service", "taken_mentioned", "machine_time", "machine_price", "missing_question",
         "missing_phone", "phone_not_allowed", "empty", "foreign_script", "repeat")

REPEAT_RATIO = 0.85
REPEAT_MIN_WORDS = 6
REPEAT_LOOKBACK = 2


class Verdict(BaseModel):
    text: str                  # câu sau `strip_tool_text`
    codes: list[str]           # theo thứ tự `CODES`
    missing: list[dict]        # hành động còn thiếu (JSON như trong plan); `ask` -> {"ask": {...}}


# ---------------------------------------------------------------------------
# helper dữ kiện
# ---------------------------------------------------------------------------


def _match_words(text: str) -> list[str]:
    return words(normalize_for_match(text))


def _word_spans(haystack: Sequence[str], needle: Sequence[str]) -> list[tuple[int, int]]:
    """Mọi vị trí `[start, end)` mà `needle` nằm liên tiếp trong `haystack` —
    khớp tên dịch vụ theo dãy từ, không theo chuỗi con ("Uốn" không khớp bên
    trong "muốn")."""
    n = len(needle)
    if not n:
        return []
    return [(i, i + n) for i in range(len(haystack) - n + 1)
            if list(haystack[i:i + n]) == list(needle)]


def _names_word(text_words: list[str], name: str) -> bool:
    return bool(_word_spans(text_words, _match_words(name)))


def _says(said: list[Reading], clock: tuple[int, int]) -> bool:
    return any(clock in reading for reading in said)


def _act_json(act: PlanAct) -> dict:
    return {"act": act.act, **act.fields}


def _turn_names(results: TurnResults) -> list[str]:
    return [results.services[sid].name for sid in results.turn_service_ids
            if sid in results.services]


def _turn_prices(plan: ReplyPlan, results: TurnResults) -> list[tuple[int, int]]:
    ranges = [(results.services[sid].price_min, results.services[sid].price_max)
              for sid in results.turn_service_ids if sid in results.services]
    return ranges + [price for act in plan.acts for price in act.prices]


# ---------------------------------------------------------------------------
# các phép kiểm
# ---------------------------------------------------------------------------


def _missing_acts(said: list[Reading], amounts: list[int], text_words: list[str],
                  plan: ReplyPlan) -> list[dict]:
    """Hành động còn thiếu: một giờ của nó không có trong câu (giờ:phút có trong
    một cách đọc của giờ nào đó trong câu), một khoảng giá không có số tiền nào
    nằm trong, hay một tên dịch vụ (`proposal` / `done` / `price`) không có."""
    missing: list[dict] = []
    for act in plan.acts:
        lacks_clock = any(not _says(said, clock) for clock in act.clocks)
        lacks_price = any(not any(low <= amount <= high for amount in amounts)
                          for low, high in act.prices)
        lacks_name = any(not _names_word(text_words, name) for name in act.service_names)
        if lacks_clock or lacks_price or lacks_name:
            missing.append(_act_json(act))
    return missing


def _foreign_names(text_words: list[str], names: Sequence[str], allowed: Sequence[str]) -> list[str]:
    """Các tên trong `names` (không thuộc `allowed`) có mặt trong `text_words`
    ở một chỗ KHÔNG nằm trong một tên của `allowed` ("cắt tóc" bên trong
    "cắt tóc nữ" của lượt không phải dịch vụ khác)."""
    allowed_words = {tuple(_match_words(name)) for name in allowed}
    covered = [span for name in allowed_words for span in _word_spans(text_words, name)]
    found: list[str] = []
    for name in names:
        name_words = tuple(_match_words(name))
        if not name_words or name_words in allowed_words:
            continue
        if any(not any(start <= s and e <= end for start, end in covered)
               for s, e in _word_spans(text_words, name_words)):
            found.append(name)
    return list(dict.fromkeys(found))


_ASCII_DIGITS = "0123456789"  # `str.isdigit` nhận cả "²", mà `int("²")` lỗi


def _digit_run(text: str, start: int, step: int) -> str:
    """Dãy chữ số liền nhau bắt đầu ở `start`, đi theo `step` (1 sang phải, -1
    sang trái), theo thứ tự đọc."""
    found: list[str] = []
    i = start
    while 0 <= i < len(text) and text[i] in _ASCII_DIGITS:
        found.append(text[i])
        i += step
    return "".join(found if step > 0 else reversed(found))


def _has_machine_time(text: str) -> bool:
    """Giờ viết kiểu máy: 1–2 chữ số, ":", đúng 2 chữ số, giờ 0..23 và phút
    0..59 ("08:00", "15:00", cả phần giờ của ISO "2026-11-15T15:00"). "1:2" (tỉ
    lệ), "3:125", "123:45", "25:00" không phải giờ. Quét ký tự, không regex."""
    for i, ch in enumerate(text):
        if ch != ":":
            continue
        hour, minute = _digit_run(text, i - 1, -1), _digit_run(text, i + 1, 1)
        if 1 <= len(hour) <= 2 and len(minute) == 2 and int(hour) <= 23 and int(minute) <= 59:
            return True
    return False


_RANGE_DASHES = "-–"


def _skip_spaces(text: str, i: int) -> int:
    n = len(text)
    while i < n and text[i].isspace():
        i += 1
    return i


def _alpha_run_at(text: str, i: int) -> str:
    """Chữ cái liên tiếp bắt đầu ĐÚNG ở `i` (rỗng nếu `i` không phải chữ)."""
    j = i
    while j < len(text) and text[j].isalpha():
        j += 1
    return text[i:j]


def _machine_number_at(text: str, start: int) -> Optional[int]:
    """Vị trí kết thúc của một số kiểu máy bắt đầu ở `start` (`text[start]` là
    chữ số, chữ trước `start` không phải chữ số): hoặc ≥ 5 chữ số liền, hoặc
    một nhóm số rồi một hay nhiều nhóm `[.,]` + ĐÚNG 3 chữ số (kiểu dấu ngăn
    hàng nghìn, như số điện thoại viết `0901.234.567`). `None` nếu không phải
    kiểu nào trong hai dạng trên (một số thập phân như "1,5" hay một ngày
    "15.11.2026" không khớp)."""
    n = len(text)
    end = start
    while end < n and text[end].isdigit():
        end += 1
    first_len = end - start
    chained = False
    i = end
    while i < n and text[i] in ".,":
        group_start = i + 1
        group_end = group_start
        while group_end < n and text[group_end].isdigit():
            group_end += 1
        if group_end - group_start != 3:
            break
        chained = True
        end = group_end
        i = end
    if chained or first_len >= 5:
        return end
    return None


def _price_range_connector_end(text: str, end: int) -> Optional[int]:
    """Vị trí ngay sau dấu nối khoảng (`-`, `–`, `đến`, `tới`) bắt đầu ở `end`
    (sau khi bỏ khoảng trắng), hay `None` nếu không có."""
    j = _skip_spaces(text, end)
    if j < len(text) and text[j] in _RANGE_DASHES:
        return j + 1
    word = _alpha_run_at(text, j)
    if is_range_word(word.lower()):
        return j + len(word)
    return None


def _has_valid_unit_after(text: str, end: int) -> bool:
    j = _skip_spaces(text, end)
    return is_money_unit(_alpha_run_at(text, j).lower())


def _excluded_as_phone(text: str, start: int, end: int, phone_digits: str) -> bool:
    """Bỏ số nếu toàn bộ chữ số của nó là chuỗi con của SĐT tiệm, hoặc — khi
    đứng ngay sau `+84` — chuỗi con của SĐT tiệm bỏ số `0` đầu (so phần sau mã
    nước, vì chữ số của mã nước dính liền số sau khi không có khoảng trắng)."""
    digits = "".join(ch for ch in text[start:end] if ch.isdigit())
    if not digits:
        return False
    if phone_digits and digits in phone_digits:
        return True
    if start >= 1 and text[start - 1] == "+" and digits[:2] == "84":
        no_zero = phone_digits[1:] if phone_digits.startswith("0") else phone_digits
        if no_zero and digits[2:] in no_zero:
            return True
    return False


def _has_machine_price(text: str, shop_phone_digits: str) -> bool:
    """Giá viết kiểu chữ số máy: một số kiểu máy (`_machine_number_at`) mà sau
    nó (bỏ khoảng trắng, hay sau vế phải của một khoảng nó mượn đơn vị) không
    phải một đơn vị tiền (`_MONEY_UNITS`) — trừ khi toàn bộ chữ số của nó
    thuộc SĐT tiệm (`_excluded_as_phone`)."""
    n = len(text)
    candidates: list[tuple[int, int]] = []
    i = 0
    while i < n:
        if text[i].isdigit() and (i == 0 or not text[i - 1].isdigit()):
            end = _machine_number_at(text, i)
            if end is not None:
                candidates.append((i, end))
                i = end
                continue
        i += 1

    own_ok = [_has_valid_unit_after(text, end) for _, end in candidates]
    for idx, (start, end) in enumerate(candidates):
        valid = own_ok[idx]
        if not valid:
            after = _price_range_connector_end(text, end)
            if after is not None:
                right_at = _skip_spaces(text, after)
                for ridx, (rstart, _) in enumerate(candidates):
                    if rstart == right_at:
                        valid = own_ok[ridx]
                        break
        if not valid and not _excluded_as_phone(text, start, end, shop_phone_digits):
            return True
    return False


def _phone_digits(phone: Optional[str]) -> str:
    return "".join(digits_in(phone or ""))


def _mentions(text: str, phone_digits: str) -> bool:
    return bool(phone_digits) and phone_digits in "".join(digits_in(text))


def _has_foreign_script(text: str) -> bool:
    """Bất kỳ chữ cái nào KHÔNG thuộc chữ Latin (tên Unicode không bắt đầu
    bằng "LATIN") sau khi chuẩn hoá NFC — chữ Việt có dấu luôn là một chữ
    Latin duy nhất ở dạng NFC, nên câu NFD phải chuẩn hoá trước khi so."""
    nfc = unicodedata.normalize("NFC", text)
    return any(ch.isalpha() and not unicodedata.name(ch, "").startswith("LATIN") for ch in nfc)


def _normalized_sentence(sentence: str) -> str:
    return " ".join(_match_words(sentence))


def _repeats(text: str, previous_replies: list[str]) -> bool:
    """Một câu (≥ 6 từ) giống ≥ 0.85 một câu trong 2 câu trả lời gần nhất. Bộ
    chữ số của câu trả lời khác câu trước (giờ / ngày / giá mới) → không phải
    lặp: cùng khung câu nhưng thông tin mới."""
    digits = set(digits_in(text))
    sentences = [_normalized_sentence(s) for s in split_sentences(text)]
    for previous in previous_replies[-REPEAT_LOOKBACK:]:
        if set(digits_in(previous)) != digits:
            continue
        before = [_normalized_sentence(s) for s in split_sentences(previous)]
        for sentence in sentences:
            if len(sentence.split()) >= REPEAT_MIN_WORDS and any(
                SequenceMatcher(None, sentence, old).ratio() >= REPEAT_RATIO for old in before
            ):
                return True
    return False


# ---------------------------------------------------------------------------
# validate
# ---------------------------------------------------------------------------


def validate(text: str, plan: ReplyPlan, results: TurnResults, *,
             invalid_tool_call: bool = False) -> Verdict:
    """Kiểm `text` (chữ model, hay `templates.body`) với kế hoạch và dữ kiện của
    lượt. `codes` rỗng = câu được gửi (sau câu báo kín của code)."""
    text = strip_tool_text(text or "")
    said = clocks_in_text(text)
    amounts = scan_money(text)
    text_words = _match_words(text)
    found: set[str] = set()

    if invalid_tool_call:
        found.add("bad_tool_call")
    if results.pending_undecided:
        found.add("pending_undecided")

    missing = _missing_acts(said, amounts, text_words, plan)
    if missing:
        found.add("plan_missing")
    if any(not is_known(reading, results.valid_clocks) for reading in said):
        found.add("unknown_time")
    ranges = _turn_prices(plan, results)
    if any(not any(low <= amount <= high for low, high in ranges) for amount in amounts):
        found.add("unknown_price")
    if _foreign_names(text_words, results.shop_service_names, _turn_names(results)):
        found.add("wrong_service")
    act_clocks = plan.act_clocks()
    if any(_says(said, clock) for clock in plan.taken_clocks if clock not in act_clocks):
        found.add("taken_mentioned")
    if _has_machine_time(text):
        found.add("machine_time")
    if _has_machine_price(text, _phone_digits(results.shop_phone)):
        found.add("machine_price")

    asks = plan.ask is not None or any(act.act in ("proposal", "offer") for act in plan.acts)
    if asks and "?" not in text:
        found.add("missing_question")
        # `ask` không có giờ / giá / tên bắt buộc: nó chỉ thiếu khi câu không hỏi.
        if plan.ask is not None:
            missing.append({"ask": plan.to_json()["ask"]})

    required_phone = _phone_digits(plan.phone)
    if required_phone and not _mentions(text, required_phone):
        found.add("missing_phone")
    if not required_phone and _mentions(text, _phone_digits(results.shop_phone)):
        found.add("phone_not_allowed")

    if not text.strip():
        found.add("empty")
    if _has_foreign_script(text):
        found.add("foreign_script")
    # Chỉ khi kế hoạch rỗng (live try 15/11, L1): câu nói đúng kế hoạch của
    # lượt (vd `done` ngay sau câu đề xuất của lượt trước) mang cùng khung câu
    # và cùng chữ số nhưng là thông tin mới.
    if plan.is_empty() and _repeats(text, results.previous_replies):
        found.add("repeat")

    return Verdict(text=text, codes=[code for code in CODES if code in found], missing=missing)


# ---------------------------------------------------------------------------
# strip_tool_text
# ---------------------------------------------------------------------------

_TOOL_NAMES = sorted(CONTROL_TOOLS | SUBAGENT_TOOLS, key=len, reverse=True)
_BRACKETS = {"(": ")", "[": "]"}
_TIGHT_PUNCT = ".,!?…;:"


def _is_word_char(ch: str) -> bool:
    return ch.isalnum() or ch == "_"


def _drop_json(text: str) -> str:
    """Bỏ mọi khối `{...}` cân bằng (kể cả lồng nhau); `{` không đóng thì giữ."""
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        if text[i] == "{":
            depth, j = 0, i
            while j < n:
                if text[j] == "{":
                    depth += 1
                elif text[j] == "}":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            if j < n:
                i = j + 1
                continue
        out.append(text[i])
        i += 1
    return "".join(out)


def _tool_name_at(text: str, i: int) -> Optional[int]:
    """Vị trí kết thúc của tên tool bắt đầu ĐÚNG ở `i` (đứng riêng một từ)."""
    if i > 0 and _is_word_char(text[i - 1]):
        return None
    for name in _TOOL_NAMES:
        end = i + len(name)
        if text.startswith(name, i) and (end == len(text) or not _is_word_char(text[end])):
            return end
    return None


def _drop_tool_names(text: str) -> str:
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        end = _tool_name_at(text, i)
        if end is None:
            out.append(text[i])
            i += 1
            continue
        if text.startswith("()", end):
            end += 2
        if out and out[-1] == "`" and end < n and text[end] == "`":
            out.pop()
            end += 1
        i = end
    return "".join(out)


def _drop_empty_brackets(text: str) -> str:
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        close = _BRACKETS.get(text[i])
        if close is not None:
            j = i + 1
            while j < n and text[j].isspace():
                j += 1
            if j < n and text[j] == close:
                i = j + 1
                continue
        out.append(text[i])
        i += 1
    return "".join(out)


def _tidy_line(line: str) -> str:
    out: list[str] = []
    for ch in " ".join(line.split()):
        if ch in _TIGHT_PUNCT and out and out[-1] == " ":
            out.pop()
        if ch == "," and out and out[-1] == ",":
            continue
        out.append(ch)
    return "".join(out).strip()


def _drop_markdown(text: str) -> str:
    """Bỏ dấu in đậm Markdown `**` / `__` — khung chat hiện chữ thô."""
    return text.replace("**", "").replace("__", "")


def strip_tool_text(text: str) -> str:
    """Bỏ dấu in đậm Markdown, tên tool kỹ thuật (`CONTROL_TOOLS` + tool agent
    con) và khối JSON `{...}` khỏi câu sắp gửi khách, rồi gộp khoảng trắng. Câu
    sạch trả NGUYÊN VĂN (kể cả xuống dòng)."""
    if not text:
        return text
    cleaned = _drop_empty_brackets(_drop_tool_names(_drop_json(_drop_markdown(text))))
    if cleaned == text:
        return text
    return "\n".join(_tidy_line(line) for line in cleaned.split("\n")).strip()
