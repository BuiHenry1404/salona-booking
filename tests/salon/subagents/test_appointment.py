import json
from datetime import timedelta

from app.agents.salon.subagents.time_tool import parse_time
from app.core.clock import now_utc, to_local
from tests.salon.subagents import default_hours, moment, tomorrow_at


async def test_parse_time_resolves_offsets_and_weekdays(test_db):
    await default_hours(test_db)
    today = to_local(now_utc()).date()

    tomorrow = json.loads(await parse_time.ainvoke(
        {"day_offset": 1, "hour": 3, "part_of_day": "chieu"}))
    assert tomorrow == moment(tomorrow_at(15))

    # Thứ của tuần sau (0 = Thứ Hai), nói rõ tuần sau → không hỏi lại.
    target = today + timedelta(days=7 - today.weekday())          # Thứ Hai tuần sau
    next_monday = json.loads(await parse_time.ainvoke(
        {"weekday": 0, "next_week": True, "hour": 9, "part_of_day": "sang"}))
    assert next_monday["iso"].startswith(target.isoformat())

    # Thiếu buổi → hỏi đúng phần thiếu, mã tiếng Anh.
    missing = json.loads(await parse_time.ainvoke({"day_offset": 1, "hour": 3}))
    assert missing["missing"] == ["part_of_day"]
    assert missing["day"] == (today + timedelta(days=1)).isoformat()
