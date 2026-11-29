import inspect
import re

import pytest

from app.agents.salon.shared import timeparse
from app.agents.salon.shared.timeparse import PartOfDay, _to_24h


class TestTo24h:
    @pytest.mark.parametrize(
        "hour,part_of_day,expected",
        [
            (3, "chieu", 15),
            (15, "chieu", 15),
            (12, "trua", 12),
            (12, "chieu", 12),
            (1, "trua", 13),
            (11, "trua", 11),
            (13, "trua", 13),
            (9, "sang", 9),
            (7, "toi", 19),
            (19, "toi", 19),
            (15, None, 15),
            (0, None, 0),
            (3, None, None),
            (9, None, None),
            (12, "sang", None),
            (8, "chieu", None),
            (3, "toi", None),
        ],
    )
    def test_converts_12h_and_24h_correctly(self, hour, part_of_day: PartOfDay | None, expected):
        assert _to_24h(hour, part_of_day) == expected


def test_timeparse_uses_zero_regex_and_zero_llm():
    source = inspect.getsource(timeparse)
    assert len(re.findall(r"re\.compile\(", source)) == 0
    assert "build_chat_model" not in source
    assert "import re" not in source
