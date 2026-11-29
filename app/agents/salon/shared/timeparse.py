"""Pure-Python 12h/24h period conversion helper."""
from __future__ import annotations

from typing import Literal, Optional

PartOfDay = Literal["sang", "trua", "chieu", "toi"]

_PART_OF_DAY_LABEL = {
    "sang": "sáng",
    "trua": "trưa",
    "chieu": "chiều",
    "toi": "tối",
}


def _to_24h(hour: int, part_of_day: Optional[str]) -> Optional[int]:
    """Convert a 12h/24h hour with optional Vietnamese part_of_day to 24h (0..23).
    Returns None when ambiguous (1..12 without part_of_day) or invalid."""
    norm = _PART_OF_DAY_LABEL.get(part_of_day) if part_of_day else None
    if norm is None:
        if hour == 0:
            return 0
        return hour if 13 <= hour <= 23 else None
    if norm == "sáng":
        return hour if 1 <= hour <= 11 else None
    if norm == "trưa":
        if hour == 12:
            return 12
        if hour == 1:
            return 13
        return hour if 11 <= hour <= 13 else None
    if norm == "chiều":
        if hour == 12:
            return 12
        if 1 <= hour <= 6:
            return hour + 12
        return hour if 13 <= hour <= 18 else None
    if norm == "tối":
        if 6 <= hour <= 11:
            return hour + 12
        return hour if 18 <= hour <= 23 else None
    return None
