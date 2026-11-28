"""Check factual claims in the customer-visible reply against verified turn results."""
from __future__ import annotations

import unicodedata
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from typing import Optional, Sequence

from pydantic import BaseModel

from app.agents.salon.guard.clocks import (
    Reading,
    clocks_in_text,
    clocks_of_moment,
    is_known,
)
from app.agents.salon.guard.planner import ReplyFacts
from app.agents.salon.guard.results import TurnResults
from app.agents.salon.shared.schemas import Moment, ProposalFact
from app.agents.salon.shared.text_scan import (
    digits_in,
    is_money_unit,
    is_range_word,
    scan_day_offsets,
    scan_money,
    scan_weekdays,
    split_sentences,
    words,
)
from app.agents.salon.shared.tool_names import CONTROL_TOOLS, SUBAGENT_TOOLS
from app.core.clock import to_local
from app.core.text import normalize_for_match, strip_diacritics

# Mọi mã vi phạm — thứ tự cố định dùng để sắp `Verdict.codes`.
CODES = ("bad_tool_call", "invalid_booking_evidence", "ungrounded_booking_claim", "unknown_time",
         "unknown_price", "wrong_service", "taken_mentioned", "machine_time", "machine_price",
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


def _turn_names(results: TurnResults) -> list[str]:
    return [results.services[sid].name for sid in results.turn_service_ids
            if sid in results.services]


def _turn_prices(plan: ReplyFacts, results: TurnResults) -> list[tuple[int, int]]:
    ranges = [(results.services[sid].price_min, results.services[sid].price_max)
              for sid in results.turn_service_ids if sid in results.services]
    return ranges + [price for act in plan.acts for price in act.prices]


# ---------------------------------------------------------------------------
# các phép kiểm
# ---------------------------------------------------------------------------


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


_ACTIONS = {"dat": "book", "doi": "move", "huy": "cancel", "tao": "proposal",
            "gui": "proposal", "giu": "hold", "chot": "hold"}
_CLAUSE_SUBJECTS = {"em", "chi", "anh", "tiem"}
_COMPLEMENT_MARKERS = {"cho", "cua", "cung", "den", "giup", "o", "tai", "tu", "vao", "voi"}
_SPATIAL_PREPOSITIONS = {"ben", "canh", "duoi", "gan", "giua", "ngoai", "o", "sat", "tai", "tren", "trong"}
_TRAILING_PARTICLES = {"a", "chu", "chua", "khong", "nha", "nhe", "nhi", "oi"}


def _names_booked_service(after: list[str], service_names: list[list[str]]) -> bool:
    # Match the object of "đặt", optionally after a recipient. A service
    # mentioned later in a question or explanation need not be that object.
    if after[0] in {"cho", "giup"}:
        after = after[1:]
        while after and after[0] in {"anh", "chi", "co", "chu", "bac", "em", "minh"}:
            after = after[1:]
    if after[:2] == ["dich", "vu"]:
        after = after[2:]
    return any(after[:len(name)] == name for name in service_names)


def _receptionist_confirms(before: list[str], after: list[str], service_names: list[list[str]]) -> bool:
    # "Em xác nhận" performs the confirmation. In "chị giúp em xác nhận",
    # the receptionist is the beneficiary and the customer is being asked.
    while before and before[-1] in {"da", "vua", "xin"}:
        before = before[:-1]
    if (not before or before[-1] not in {"em", "tiem", "toi"}
            or before[-2:-1] in (["giup"], ["cho"], ["nho"])
            or {"neu", "khi"}.intersection(after) or "duoc khong" in " ".join(after)):
        return False
    if after[:1] == ["lich"]:
        return after[1:3] not in (["mo", "cua"], ["dong", "cua"], ["lam", "viec"])
    return bool(after and _names_booked_service(after, service_names))


def _claim_kinds(clause: str, service_names: list[list[str]]):
    original = words(clause)
    tokens = [strip_diacritics(w) for w in original]
    for i, word in enumerate(tokens):
        kind = _ACTIONS.get(word)
        confirmation = tokens[i:i + 2] == ["xac", "nhan"]
        if not confirmation and (kind is None or original[i] == "đợi"):
            continue
        before, after = original[:i], tokens[i + 1:]
        if confirmation:
            after = tokens[i + 2:]
            if after[:1] == ["lai"]:
                after = after[1:]
            kind = "book"
            if after and after[0] in {"dat", "doi", "huy"}:
                kind, after = _ACTIONS[after[0]], after[1:]
            if not _receptionist_confirms(tokens[:i], after, service_names):
                continue
        if (not after or "chờ" in before or "để" in before
                or {"neu", "khi", "se", "muon", "can", "chua", "khong"}.intersection(tokens[:i])
                or "co the" in " ".join(tokens[:i])):
            continue
        if kind == "proposal" and after[:2] != ["de", "xuat"]:
            continue
        if kind != "proposal" and "de xuat" in " ".join(tokens[:i]):
            continue
        if word == "chot" and after[0] == "lich":
            kind = "book"
        if kind == "hold" and after[0] not in {"cho", "lich", "gio"} and not clocks_in_text(clause):
            continue
        if kind == "book" and after[:2] == ["cau", "hoi"]:
            continue
        if kind in {"book", "move", "cancel"} and not (
                "lich" in after or "xong" in after or after[0] == "sang"
                or kind == "book" and _names_booked_service(after, service_names)):
            continue
        if (confirmation or any(w in {"đã", "da"} for w in before[-2:])
                or "xong" in after or "roi" in after and "em" in before):
            yield kind, after


def _has_subject_predicate(tokens: list[str]) -> bool:
    # A complement owns its head ("cho chị", "tại tiệm") and an optional
    # possessor before a spatial qualifier ("tại tiệm em gần …"). Resume the
    # subject search at the end of that phrase, including a following callback.
    complement_end = 0
    for i, token in enumerate(tokens[:-1]):
        if (token == "ben" and tokens[i + 1:i + 3] == ["em", "goi"]
                and i >= complement_end):
            return True
        if token in _COMPLEMENT_MARKERS or token in _SPATIAL_PREPOSITIONS:
            complement_end = i + 2
            if (i + 3 < len(tokens) and tokens[i + 2] in _CLAUSE_SUBJECTS
                    and tokens[i + 3] in _SPATIAL_PREPOSITIONS):
                complement_end += 1
        elif i >= complement_end and token in _CLAUSE_SUBJECTS:
            if any(word not in _TRAILING_PARTICLES for word in tokens[i + 1:]):
                return True
    return False


def _starts_event_detail(fragment: str, tokens: list[str]) -> bool:
    if tokens and strip_diacritics(tokens[0]) == "vao":
        tokens = tokens[1:]
    if not tokens:
        return False
    head = " ".join(tokens[:2])
    bare = strip_diacritics(head)
    return bool(head[0].isdigit() or bare.startswith(("luc ", "ngay ", "dich vu"))
                or scan_day_offsets(head) or scan_weekdays(head)
                or (bare.split()[0] in {"sang", "trua", "chieu", "toi", "dem"}
                    and clocks_in_text(fragment)))


def _coordinated_clauses(clause: str, service_names: list[list[str]]):
    parts = clause.split()
    tokens = [strip_diacritics(part.strip(",.!?…")) for part in parts]
    scoped = clause.endswith("?") or {"neu", "khi"}.intersection(tokens)
    start = 0
    prefix = ""
    for i, word in enumerate(tokens[:-1]):
        if scoped:
            # Preserve shared question and conditional scope. An asserted action before a
            # contrast with its own subject stays separate from the question that follows it.
            if word == "nhung" and _has_subject_predicate(tokens[i + 1:]):
                left = " ".join(parts[start:i])
                if any(_claim_kinds(left, service_names)):
                    yield left
                    start = i + 1
            continue
        following = tokens[i + 1]
        if word == "de" and (parts[i] == "để" or (parts[i] == "de" and following != "xuat")):
            # Detach details of the purpose, which describes a separate, unrealized action.
            yield prefix + " ".join(parts[start:i])
            start, prefix = i + 1, "để "
            continue
        if word not in {"va", "nhung", "vi", "do", "roi"}:
            continue
        has_subject = following in _CLAUSE_SUBJECTS
        verb_at = i + (2 if has_subject else 1)
        verb = tokens[verb_at] if verb_at < len(tokens) else ""
        left = prefix + " ".join(parts[start:i])
        shared_completion = (word in {"va", "nhung"} and not has_subject and verb in _ACTIONS
                             and any(_claim_kinds(left, service_names)))
        if word == "nhung" or verb == "da" or (word == "va" and has_subject) or shared_completion:
            yield left
            start = i + 1
            prefix = "đã " if shared_completion else ""
    yield prefix + " ".join(parts[start:])


def _claim_clauses(text: str, service_names: list[list[str]]):
    # Preserve question marks and split before normalization can erase line boundaries.
    for punctuation in ".!?…":
        text = text.replace(punctuation, punctuation + "\n")
    for line in text.replace(";", "\n").splitlines():
        line = normalize_for_match(line)
        clause = ""
        question_scope = False
        for fragment in line.split(","):
            fragment = fragment.strip()
            tokens = words(fragment)
            if not tokens:
                continue
            bare = [strip_diacritics(token) for token in tokens]
            lead = bare[1:] if bare[0] == "da" else bare
            if line.endswith("?") and lead[:2] in (["co", "phai"], ["phai", "chang"]):
                if clause:
                    yield from _coordinated_clauses(clause, service_names)
                    clause = ""
                question_scope = True
            if question_scope:
                # A leading interrogative spans repeated subjects and shared
                # predicates up to its local closing particle or sentence end.
                closing = tokens[:-1] if tokens[-1] in {"ạ", "a", "nhé", "nha"} else tokens
                question_scope = not closing or closing[-1] not in {"đâu", "dau", "chưa", "chua", "không", "khong", "hả", "ha"}
                continue
            if clause and _starts_event_detail(fragment, tokens) and not _has_subject_predicate(bare):
                clause += ", " + fragment
            else:
                if clause:
                    yield from _coordinated_clauses(clause, service_names)
                clause = fragment
        if clause:
            yield from _coordinated_clauses(clause, service_names)


def _matches_event(clause: str, moment: Moment, service_ids: list[str], results: TurnResults) -> bool:
    event_day = to_local(datetime.fromisoformat(moment.iso)).date()
    if (any(results.today + timedelta(days=n) != event_day for n in scan_day_offsets(clause))
            or any(day != event_day.weekday() for day in scan_weekdays(clause))):
        return False
    for token in clause.split():
        parts = token.strip(",.?!").split("/")
        if len(parts) in (2, 3) and all(p.isdecimal() for p in parts):
            if [int(p) for p in parts] != [event_day.day, event_day.month, event_day.year][:len(parts)]:
                return False
    names = [strip_diacritics(results.services[sid].name) for sid in service_ids if sid in results.services]
    catalog = [strip_diacritics(name) for name in results.shop_service_names]
    return (not _foreign_names(_match_words(strip_diacritics(clause)), catalog, names)
            and all(is_known(clock, clocks_of_moment(moment)) for clock in clocks_in_text(clause)))


def _unsupported_claim(text: str, results: TurnResults) -> bool:
    service_names = [tokens for name in results.shop_service_names if (tokens := _match_words(strip_diacritics(name)))]
    for clause in _claim_clauses(text, service_names):
        if clause.rstrip().endswith("?"):
            continue
        for kind, after in _claim_kinds(clause, service_names):
            event = results.pending_outcome
            if kind == "proposal":
                proposals = [(f.proposal_kind, f.at, f.service_ids) for f in results.turn_facts
                             if isinstance(f, ProposalFact)]
                if results.snapshot.pending:
                    pending = results.snapshot.pending
                    proposals.append((pending.kind, pending.at, pending.service_ids))
                kinds = {_ACTIONS[w] for w in after if _ACTIONS.get(w) in {"book", "move", "cancel"}}
                events = [(at, ids) for proposal_kind, at, ids in proposals if not kinds or kinds == {proposal_kind}]
            elif event and event.outcome == "approved" and event.kind == kind:
                events = [(event.at, event.service_ids)]
            else:
                return True
            if not any(_matches_event(clause, at, ids, results) for at, ids in events):
                return True
    return False


def validate(text: str, plan: ReplyFacts, results: TurnResults, *,
             invalid_tool_call: bool = False) -> Verdict:
    """Use factual constraints only. An answer can cover any subset of verified results."""
    text = strip_tool_text(text or "")
    said = clocks_in_text(text)
    amounts = scan_money(text)
    text_words = _match_words(text)
    found: set[str] = set()

    if invalid_tool_call:
        found.add("bad_tool_call")
    if _unsupported_claim(text, results):
        found.add("ungrounded_booking_claim")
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

    return Verdict(text=text, codes=[code for code in CODES if code in found], missing=[])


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
