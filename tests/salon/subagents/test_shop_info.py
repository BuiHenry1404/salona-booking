"""TDD cho agent Thông tin tiệm (Task 10, spec §3.1 / §4.1): tool CHỈ ĐỌC,
`is_open_at` từ chối mọi thứ không phải ISO đầy đủ của `parse_time`, giờ mở
cửa / bận-rảnh / mốc đã kiểm trở thành `TimeFact`.

Model là `scripted` (không Azure); Mongo thật.
"""
from __future__ import annotations

import json
from datetime import datetime

from langchain.tools import ToolRuntime

from app.agents.salon.orchestrator.state import SalonContext
from app.agents.salon.subagents.dispatch import RunContext, run_subagent
from app.agents.salon.subagents.shop_info.agent import SHOP_INFO
from app.agents.salon.subagents.shop_info.tools import make_shop_info_tools
from app.core.clock import TZ, now_utc, to_local
from app.services.shop import ShopService
from tests.fakes import scripted, tool_call
from tests.salon.subagents import a_runtime, a_user, default_hours, result, tomorrow_at, use_model


async def _run(db, user, *, question="", request="Shop hours", asked_at: datetime | None = None):
    if asked_at is None:
        runtime = a_runtime(user, question=question)
    else:
        context = SalonContext(
            user_id=str(user.id),
            turn_id="turn-1",
            thread_id="thread-1",
            asked_at=asked_at,
            question=question,
            preset=None,
        )
        runtime = ToolRuntime(
            state={"messages": []},
            context=context,
            config={},
            stream_writer=lambda _: None,
            tool_call_id="call-parent",
            store=None,
        )
    return await run_subagent(SHOP_INFO, request=request, runtime=runtime, db=db, user=user)


async def _ctx(db, user):
    return RunContext(db, user, "Shop hours", domain="shop_info")


async def test_hours_become_time_facts(test_db, monkeypatch):
    await ShopService(test_db).set_hours("08:00", "19:00", [0])
    user = await a_user(test_db)
    model = scripted([
        tool_call("get_shop_hours", {}),
        result(status="ok"),
    ])
    use_model(monkeypatch, model)

    command = await _run(test_db, user, request="What are the opening hours?")

    today = to_local(now_utc()).date().isoformat()
    hours = command.artifact["results"][0]["result"]
    open_moment, close_moment = hours["open"], hours["close"]
    assert open_moment["iso"].startswith(f"{today}T08:00")
    assert close_moment["iso"].startswith(f"{today}T19:00")


async def test_closed_days_are_vietnamese_names_not_raw_ints(test_db):
    # closed_days=[0] -> Chủ Nhật trong quy ước ShopHours (0 = Chủ Nhật);
    # model không bao giờ được thấy số thô (Task 7 review, lặp lại ở Task 10).
    await ShopService(test_db).set_hours("08:00", "19:00", [0])
    user = await a_user(test_db)
    ctx = await _ctx(test_db, user)
    tools = {t.name: t for t in make_shop_info_tools(ctx)}

    payload = json.loads(await tools["get_shop_hours"].ainvoke({}))

    assert payload["closed_days"] == ["Chủ Nhật"]
    assert 0 not in payload["closed_days"]


async def test_busy_status_becomes_time_fact(test_db, monkeypatch):
    await default_hours(test_db)
    await ShopService(test_db).set_busy(30)
    user = await a_user(test_db)
    model = scripted([
        tool_call("get_shop_status", {}),
        result(status="ok"),
    ])
    use_model(monkeypatch, model)

    command = await _run(test_db, user, request="Is the shop busy right now?")

    busy_until = command.artifact["results"][0]["result"]["busy_until"]
    assert busy_until["iso"]


async def test_is_open_at_rejects_hhmm(test_db):
    await default_hours(test_db)
    user = await a_user(test_db)
    ctx = await _ctx(test_db, user)
    tools = {t.name: t for t in make_shop_info_tools(ctx)}

    for bad in ("15:00", "2026-01-01", "not a time"):
        payload = json.loads(await tools["is_open_at"].ainvoke({"iso": bad}))
        assert payload == {"error": "need_iso_from_parse_time"}


async def test_parse_then_is_open_at_answers_a_relative_question(test_db, monkeypatch):
    await ShopService(test_db).set_hours("08:00", "19:00", [])
    user = await a_user(test_db)
    ctx = await _ctx(test_db, user)
    tools = {t.name: t for t in make_shop_info_tools(ctx)}

    parsed = json.loads(await tools["parse_time"].ainvoke(
        {"date_kind": "relative_day", "relative_day": "tomorrow", "hour": 8, "part_of_day": "toi"}))
    checked = json.loads(await tools["is_open_at"].ainvoke({"iso": parsed["iso"]}))
    assert checked["at"]["iso"] == parsed["iso"]
    assert checked["open"] is False  # 20h ngoài giờ đóng cửa 19h

    model = scripted([
        tool_call("parse_time", {"date_kind": "relative_day", "relative_day": "tomorrow", "hour": 8, "part_of_day": "toi"}),
        tool_call("is_open_at", {"iso": parsed["iso"]}),
        result(status="ok"),
    ])
    use_model(monkeypatch, model)

    command = await _run(test_db, user, request="Is the shop open tomorrow evening?")

    at_moment = command.artifact["results"][-1]["result"]["at"]
    assert at_moment["iso"] == parsed["iso"]


async def test_shop_info_exact_off_grid_time_inquiry_forces_inquiry_purpose(test_db, monkeypatch):
    await ShopService(test_db).set_hours("08:00", "19:00", [])
    user = await a_user(test_db)
    asked_at = datetime(2026, 11, 30, 10, 0, tzinfo=TZ)
    expected_iso = "2026-12-01T15:10:00+07:00"

    model = scripted([
        # Purpose intentionally omitted: ctx.domain == "shop_info" forces "inquiry" so 15:10 is not off_grid.
        tool_call("parse_time", {"date_kind": "relative_day", "relative_day": "tomorrow", "hour": 15, "minute": 10}),
        tool_call("is_open_at", {"iso": expected_iso}),
        result(status="ok"),
    ])
    use_model(monkeypatch, model)

    command = await _run(
        test_db,
        user,
        question="mai 15:10 tiệm có mở không?",
        request="Check if the shop is open tomorrow at 15:10",
        asked_at=asked_at,
    )

    parsed = command.artifact["results"][0]["result"]
    assert parsed["status"] == "valid"
    assert parsed["purpose"] == "inquiry"
    assert parsed["iso"] == expected_iso

    checked = command.artifact["results"][1]["result"]
    assert checked["at"]["iso"] == expected_iso
    assert checked["open"] is True


async def test_shop_info_is_now_resolves_exact_minute_before_closing(test_db, monkeypatch):
    await ShopService(test_db).set_hours("08:00", "13:30", [])
    user = await a_user(test_db)
    asked_at = datetime(2026, 11, 30, 13, 20, tzinfo=TZ)
    expected_iso = "2026-11-30T13:20:00+07:00"

    model = scripted([
        tool_call("parse_time", {"is_now": True}),
        tool_call("is_open_at", {"iso": expected_iso}),
        result(status="ok"),
    ])
    use_model(monkeypatch, model)

    command = await _run(
        test_db,
        user,
        question="bây giờ tiệm còn mở không?",
        request="Check if the shop is still open right now",
        asked_at=asked_at,
    )

    parsed = command.artifact["results"][0]["result"]
    assert parsed["status"] == "valid"
    assert parsed["purpose"] == "inquiry"
    assert parsed["iso"] == expected_iso

    checked = command.artifact["results"][1]["result"]
    assert checked["at"]["iso"] == expected_iso
    assert checked["open"] is True
