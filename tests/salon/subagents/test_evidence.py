import asyncio
import json
from datetime import timedelta

import pytest
from langchain_core.messages import HumanMessage
from pydantic import TypeAdapter

from app.agents.salon.booking.contracts import EvidenceRef
from app.agents.salon.subagents import dispatch
from app.agents.salon.subagents.appointment.agent import APPOINTMENT
from app.agents.salon.subagents.dispatch import run_subagent
from app.agents.salon.subagents.service.agent import SERVICE
from app.services.appointment import AppointmentService
from app.services.shop import ShopService
from tests.fakes import scripted, tool_call, tool_calls
from tests.salon.subagents import (
    a_runtime,
    a_user,
    default_hours,
    result,
    seed_services,
    tomorrow_at,
    use_model,
)


async def invoke(db, user, spec, request, model, monkeypatch, question="", *, known_day=None):
    use_model(monkeypatch, model)
    message = await run_subagent(spec, request=request, runtime=a_runtime(user, question=question),
                                 db=db, user=user, known_day=known_day)
    assert len([m for m in model.calls[0] if isinstance(m, HumanMessage)]) == 1
    assert set(message.artifact["evidence"]) <= set(json.loads(message.content)["evidence"])
    return message


async def test_parallel_results_are_independent(test_db, monkeypatch):
    await seed_services(test_db)
    user = await a_user(test_db)
    models = [scripted([tool_call("list_services", {}), result(status="ok", summary="invented-id")])
              for _ in range(2)]
    pending = iter(models)
    monkeypatch.setattr(dispatch, "build_chat_model", lambda **kw: next(pending))
    first, second = await asyncio.gather(*(
        run_subagent(SERVICE, request="List services", runtime=a_runtime(user), db=test_db, user=user)
        for _ in models))
    for model in models:
        assert len([m for m in model.calls[0] if isinstance(m, HumanMessage)]) == 1
    for message in (first, second):
        refs = message.artifact["evidence"]
        assert len(refs) == 4
        assert set(refs) == set(json.loads(message.content)["evidence"])
        assert all(TypeAdapter(EvidenceRef).validate_python(r).startswith("svc_") for r in refs)
        assert "invented-id" not in json.dumps(message.artifact)
    assert first.artifact["evidence"].keys().isdisjoint(second.artifact["evidence"])


@pytest.mark.parametrize("request_text,expected", [
    ("Check availability only", 0), ("Check or hold an exact requested slot", 0),
    ("HOLD exact requested slot", 1),
])
async def test_only_successful_hold_has_ref(test_db, monkeypatch, request_text, expected):
    await default_hours(test_db)
    user = await a_user(test_db)
    at = tomorrow_at(10)
    model = scripted([tool_call("hold_slot", {"iso": at.isoformat()}), result(status="ok")])
    msg = await invoke(test_db, user, APPOINTMENT, request_text, model, monkeypatch,
                           question="Đặt lịch ngày mai 10 giờ sáng")
    assert len(msg.artifact["evidence"]) == expected
    if expected:
        [record] = msg.artifact["evidence"].values()
        assert record["item"]["iso"] == at.isoformat()
        await AppointmentService(test_db).create(user, at, None)
        model = scripted([tool_call("hold_slot", {"iso": at.isoformat()}), result(status="ok")])
        busy = await invoke(test_db, user, APPOINTMENT, request_text, model, monkeypatch,
                           question="Đặt lịch ngày mai 10 giờ sáng")
        assert busy.artifact["evidence"] == {}


async def test_cancel_candidates(test_db, monkeypatch):
    await default_hours(test_db)
    user = await a_user(test_db)
    other = await a_user(test_db, phone="0987654321")
    appointments = AppointmentService(test_db)
    foreign = await appointments.create(other, tomorrow_at(8), None)

    async def resolve(question="Hủy lịch giúp chị", **args):
        model = scripted([tool_call("resolve_target", args), result(status="ok")])
        return (await invoke(test_db, user, APPOINTMENT, "Resolve cancellation target",
                             model, monkeypatch, question=question)).artifact

    historical = await appointments.create(user, tomorrow_at(16), None)
    await test_db.appointments.update_one({"_id": historical.id},
                                          {"$set": {"start_at": tomorrow_at(16) - timedelta(days=4)}})
    assert (await resolve())["evidence"] == {}
    first = await appointments.create(user, tomorrow_at(10), None)
    [single] = (await resolve())["evidence"].values()
    assert single["source_tool"] == "resolve_target"
    assert single["item"]["appointment_id"] == str(first.id)
    await appointments.create(user, tomorrow_at(13), None)
    assert (await resolve())["evidence"] == {}
    assert not (await resolve(selected_iso=tomorrow_at(10).isoformat()))["evidence"]
    assert (await resolve("Lịch 10 giờ sáng", selected_iso=tomorrow_at(10).isoformat()))["evidence"]
    assert (await resolve("Lịch 8 giờ sáng", selected_iso=foreign.start_at.isoformat()))["evidence"] == {}
    await appointments.cancel(user, str(first.id))
    assert (await resolve("Lịch 10 giờ sáng", selected_iso=tomorrow_at(10).isoformat()))["evidence"] == {}
    listing = await invoke(test_db, user, APPOINTMENT, "List my appointments; read only",
                           scripted([tool_call("list_my_appointments", {}), result(status="ok")]),
                           monkeypatch)
    assert listing.artifact["evidence"] == {}
    assert len(listing.artifact["results"][0]["result"]["appointments"]) == 1

async def test_partial_day_and_failed_lookup(test_db, monkeypatch):
    user = await a_user(test_db)
    model = scripted([tool_call("parse_time", {"day_offset": 1}), result(status="need_info",
                      question_fields=["time"], question_text="Which time?")])
    msg = await invoke(test_db, user, APPOINTMENT, "Parse tomorrow", model, monkeypatch)
    [record] = msg.artifact["evidence"].values()
    assert record["item"]["iso"] == tomorrow_at(9).date().isoformat()
    assert record["source_tool"] == "parse_time"
    model = scripted([tool_call("search_services", {"query": "missing"}),
                      result(status="ok", summary="svc_invented")])
    msg = await invoke(test_db, user, SERVICE, "Search catalog", model, monkeypatch)
    assert msg.artifact["evidence"] == {}
    assert json.loads(msg.content)["summary"] == "svc_invented"

@pytest.mark.parametrize("words", [
    "", "đặt ngày mai", "đặt 10 giờ sáng", "ngày mai lúc 11 giờ sáng",
    "ngày kia 10 giờ sáng", "10 giờ sáng hay 11 giờ sáng ngày mai",
    "ngày mai không phải 10 giờ sáng mà 11 giờ sáng",
])
async def test_hold_rejects_ungrounded_time(test_db, monkeypatch, words):
    await default_hours(test_db)
    user = await a_user(test_db)
    model = scripted([tool_call("hold_slot", {"iso": tomorrow_at(10).isoformat()}),
                      result(status="ok")])
    msg = await invoke(test_db, user, APPOINTMENT, "HOLD exact requested slot", model,
                       monkeypatch, question=words)
    assert msg.artifact["evidence"] == {}


async def test_repeated_hold_and_distinct_requested_times(test_db, monkeypatch):
    await default_hours(test_db)
    user = await a_user(test_db)
    times = [tomorrow_at(i).isoformat() for i in (10, 10, 14, 16)]
    model = scripted([tool_calls(*[("hold_slot", {"iso": iso}) for iso in times]), result(status="ok")])
    msg = await invoke(test_db, user, APPOINTMENT, "HOLD exact requested slots", model, monkeypatch,
                       question="Đặt ngày mai 10 giờ sáng và 2 giờ chiều")
    assert sorted(r["item"]["iso"] for r in msg.artifact["evidence"].values()) == [times[0], times[2]]


@pytest.mark.parametrize("use_weekday", [False, True])
async def test_selection_quote_cannot_discard_a_stale_day(test_db, monkeypatch, use_weekday):
    await default_hours(test_db)
    user = await a_user(test_db)
    at = tomorrow_at(10)
    await AppointmentService(test_db).create(user, at, None)
    stale = at + timedelta(days=1)
    day = ("thứ hai", "thứ ba", "thứ tư", "thứ năm", "thứ sáu", "thứ bảy", "chủ nhật")[stale.weekday()] if use_weekday else f"ngày {stale.day}/{stale.month}"
    model = scripted([tool_call("resolve_target", {"selection_quote": "10 giờ sáng"}),
                      result(status="ok")])
    msg = await invoke(test_db, user, APPOINTMENT, "Resolve cancellation target", model, monkeypatch,
                       question=f"Hủy lịch {day} lúc 10 giờ sáng")
    assert msg.artifact["evidence"] == {}


@pytest.mark.parametrize("replace,expected", [(True, "free"), (False, "yours")])
async def test_own_time_with_and_without_a_move(test_db, monkeypatch, replace, expected):
    await default_hours(test_db)
    user = await a_user(test_db)
    own = await AppointmentService(test_db).create(user, tomorrow_at(15), None)
    around = tomorrow_at(15, 15)
    args = {"day": around.date().isoformat(), "around": around.isoformat()}
    if replace:
        args["replaces_appointment_id"] = str(own.id)
    model = scripted([tool_call("find_free_slots", args), result(status="ok")])
    msg = await invoke(test_db, user, APPOINTMENT, "Check availability only", model, monkeypatch)
    [row] = msg.artifact["results"]
    assert row["result"]["asked_status"] == expected
    if not replace:
        assert row["result"]["yours"]["id"] == str(own.id)
    assert msg.artifact["evidence"] == {}


@pytest.mark.parametrize("expired,expected", [(False, 1), (True, 0)])
async def test_followup_clock_uses_current_intent_day(test_db, monkeypatch, expired, expected):
    from app.agents.salon.orchestrator.tools import make_orchestrator_tools

    await default_hours(test_db)
    user = await a_user(test_db)
    at = tomorrow_at(14)
    runtime = a_runtime(user, question="2 giờ chiều")
    runtime.state["booking_intent"] = {
        "day": {"iso": at.date().isoformat(), "spoken": "ngày mai"},
        "kind": "book",
        "expires_at": (runtime.context.asked_at + timedelta(minutes=-1 if expired else 1)).isoformat(),
    }
    model = scripted([tool_call("hold_slot", {"iso": at.isoformat()}), result(status="ok")])
    use_model(monkeypatch, model)
    appointment = next(t for t in make_orchestrator_tools(test_db, user, None)
                       if t.name == "appointment_task")
    message = await appointment.coroutine(request="HOLD exact requested slot", runtime=runtime)
    assert len(message.artifact["evidence"]) == expected


async def test_explicit_24_hour_clock(test_db, monkeypatch):
    await default_hours(test_db)
    user = await a_user(test_db)
    at = tomorrow_at(10)
    model = scripted([tool_call("hold_slot", {"iso": at.isoformat()}), result(status="ok")])
    msg = await invoke(test_db, user, APPOINTMENT, "HOLD exact requested slot", model,
                       monkeypatch, question=f"Đặt lịch {at.date().isoformat()} lúc 10:00")
    assert [record["item"]["iso"] for record in msg.artifact["evidence"].values()] == [at.isoformat()]


@pytest.mark.parametrize("question,days,hour,expected", [
    ("Đặt cho chị ngày mai 10 giờ sáng được không?", 0, 10, True),
    ("Dời lịch ngày mai từ 9 giờ sáng sang 10 giờ sáng", 0, 10, True),
    ("Dời lịch ngày mai từ 9 giờ sáng sang 10 giờ sáng", 0, 9, False),
    ("Dời lịch ngày mai từ 9 giờ sáng sang ngày kia 10 giờ sáng", 1, 10, True),
    ("Dời lịch ngày mai từ 9 giờ sáng sang ngày kia 10 giờ sáng", 0, 10, False),
    ("Dời lịch ngày mai 9 giờ sang 14:00", 0, 14, True),
    ("Dời lịch ngày mai 9 giờ sang 14:00", 0, 9, False),
    ("Dời lịch ngày mai 9 giờ sang ngày kia lúc 14:00", 1, 14, True),
    ("Đừng đặt ngày mai lúc 10 giờ sáng", 0, 10, False),
    ("Chị không chuyển lịch ngày mai từ 9:00 sang 14:00", 0, 14, False),
])
async def test_explicit_customer_destination(test_db, monkeypatch, question, days, hour, expected):
    await default_hours(test_db)
    user = await a_user(test_db)
    at = tomorrow_at(hour) + timedelta(days=days)
    model = scripted([tool_call("hold_slot", {"iso": at.isoformat()}), result(status="ok")])
    msg = await invoke(test_db, user, APPOINTMENT, "HOLD exact requested slot", model,
                       monkeypatch, question=question)
    assert bool(msg.artifact["evidence"]) == expected


@pytest.mark.parametrize("question,hour,expected", [
    ("Dat ngay mai 10 gio sang", 10, True),
    ("dung dat ngay mai luc 14:00", 14, False),
    ("đừng đặt ngày mai lúc 14:00", 14, False),
    ("Đặt đúng ngày mai lúc 14:00", 14, True),
    ("Dùng giờ hẹn ngày mai lúc 14:00", 14, True),
    ("Doi lich ngay mai tu 9 gio sang sang 10 gio sang", 10, True),
    ("Doi lich ngay mai tu 9 gio sang sang 10 gio sang", 9, False),
    ("Dat ngay mai 9 gio sang va 2 gio chieu", 9, True),
    ("Dat ngay mai 9 gio sang. Lich 14:00 con trong chu?", 14, False),
    ("Dat ngay mai 9 gio sang neu tiem ranh 14:00 thi bao chi", 14, False),
    ("Dat ngay mai 09:00 sang neu tiem ranh 14:00 thi bao chi", 14, False),
    ("Ngay mai 9 gio sang con muon doi sang 14:00 duoc khong?", 9, False),
    ("Dat ngay mai 9 gio sang con 14:00 hay 15:00 cung duoc?", 9, False),
])
async def test_unaccented_selected_clock(test_db, monkeypatch, question, hour, expected):
    await default_hours(test_db)
    user = await a_user(test_db)
    at = tomorrow_at(hour)
    model = scripted([tool_call("hold_slot", {"iso": at.isoformat()}), result(status="ok")])
    msg = await invoke(test_db, user, APPOINTMENT, "HOLD exact requested slot", model, monkeypatch,
                       question=question)
    assert bool(msg.artifact["evidence"]) == expected


@pytest.mark.parametrize("question,clause,hour", [
    ("Dat ngay mai 9 gio sang con 14:00 co trong chu?", "Dat ngay mai 9 gio sang", 9),
    ("Đặt ngày mai 9 giờ sáng, còn 14:00 có trống chứ?", "Đặt ngày mai 9 giờ sáng", 9),
    ("Ngày mai tiệm có rảnh lúc 9 giờ sáng còn 14:00 đặt giúp chị được không?",
     "14:00 đặt giúp chị được không?", 14),
    ("Ngày mai tiệm có rảnh lúc 9 giờ sáng, và 14:00 đặt giúp chị được không?",
     "14:00 đặt giúp chị được không?", 14),
])
@pytest.mark.parametrize("selection", ["generic", "verbatim", "fabricated"])
async def test_mixed_hold_requires_grounded_booking_clause(
    test_db, monkeypatch, question, clause, hour, selection,
):
    await default_hours(test_db)
    user = await a_user(test_db)
    morning, afternoon = (tomorrow_at(h).isoformat() for h in (9, 14))
    model = scripted([tool_calls(("hold_slot", {"iso": morning}), ("hold_slot", {"iso": afternoon})),
                      result(status="ok")])
    request = "HOLD exact requested slot"
    if selection == "verbatim":
        request += f' for the booking clause "{clause}"'
    elif selection == "fabricated":
        request += ' for the booking clause "đặt cho chị lúc 14:00"'
    msg = await invoke(test_db, user, APPOINTMENT, request, model, monkeypatch, question=question)
    expected = [tomorrow_at(hour).isoformat()] if selection == "verbatim" else []
    assert [row["item"]["iso"] for row in msg.artifact["evidence"].values()] == expected


@pytest.mark.parametrize("instruction,question,hour,minute,matched", [
    ("Resolve cancellation target", "Hủy lịch lúc 03:00 ngày mai", 15, 0, False),
    ("Resolve cancellation target", "Hủy lịch lúc 03:00,ngày mai", 15, 0, False),
    ("Resolve cancellation target", "Hủy lịch lúc 09:30,ngày mai", 21, 30, False),
    ("Resolve move target", "Dời lịch 09:30,ngày mai sang 14:00", 21, 30, False),
    ("Resolve move target", "Dời lịch 09:30 ngày mai sang 14:00", 21, 30, False),
    ("Resolve move target", "Dời lịch 09:30 ngày mai sang 14:00", 9, 30, True),
    ("Resolve cancellation target", "Hủy lịch lúc 3 giờ ngày mai", 15, 0, True),
])
async def test_resolve_target_matches_numeric_clocks_exactly(test_db, monkeypatch, instruction, question,
                                                             hour, minute, matched):
    await ShopService(test_db).set_hours("08:00", "23:00", [])
    user = await a_user(test_db)
    at = tomorrow_at(hour, minute)
    appointment = await AppointmentService(test_db).create(user, at, None)
    model = scripted([tool_call("resolve_target", {"selected_iso": at.isoformat()}), result(status="ok")])
    msg = await invoke(test_db, user, APPOINTMENT, instruction, model, monkeypatch, question=question)
    assert [r["item"]["appointment_id"] for r in msg.artifact["evidence"].values()] == (
        [str(appointment.id)] if matched else [])


async def test_move_resolves_original_clock_with_its_morning_period(test_db, monkeypatch):
    await ShopService(test_db).set_hours("08:00", "23:00", [])
    user = await a_user(test_db)
    original = await AppointmentService(test_db).create(user, tomorrow_at(9), None)
    await AppointmentService(test_db).create(user, tomorrow_at(21), None)
    model = scripted([tool_call("resolve_target", {}), result(status="ok")])
    msg = await invoke(test_db, user, APPOINTMENT, "Resolve move target", model, monkeypatch,
                       question="Doi lich ngay mai tu 9 gio sang sang 2 gio chieu")
    [record] = msg.artifact["evidence"].values()
    assert record["item"]["appointment_id"] == str(original.id)


async def test_move_between_clocks_without_from_resolves_source(test_db, monkeypatch):
    await default_hours(test_db)
    user = await a_user(test_db)
    appointments = AppointmentService(test_db)
    original = await appointments.create(user, tomorrow_at(9), None)
    await appointments.create(user, tomorrow_at(14), None)
    model = scripted([tool_call("resolve_target", {}), result(status="ok")])
    msg = await invoke(test_db, user, APPOINTMENT, "Resolve move target", model, monkeypatch,
                       question="Dời lịch ngày mai 9 giờ sang 14:00")
    [record] = msg.artifact["evidence"].values()
    assert record["item"]["appointment_id"] == str(original.id)


@pytest.mark.parametrize("question", [
    "Đặt cho chị lúc 14:00, còn ngày mai tiệm có rảnh lúc 9:00?",
    "Tiệm có rảnh lúc 9:00 ngày mai không, còn đặt cho chị lúc 14:00?",
    "Ngày mai tiệm có rảnh lúc 9:00? Đặt cho chị lúc 14:00.",
])
@pytest.mark.parametrize("known", [True, False])
async def test_quoted_hold_excludes_inquiry_day(test_db, monkeypatch, question, known):
    await default_hours(test_db)
    user = await a_user(test_db)
    inquiry = tomorrow_at(14)
    booking = inquiry + timedelta(days=1)
    model = scripted([tool_calls(("hold_slot", {"iso": inquiry.isoformat()}),
                                 ("hold_slot", {"iso": booking.isoformat()})), result(status="ok")])
    msg = await invoke(test_db, user, APPOINTMENT, 'HOLD exact requested slot "đặt cho chị lúc 14:00"',
                       model, monkeypatch, question=question, known_day=booking.date() if known else None)
    assert [record["item"]["iso"] for record in msg.artifact["evidence"].values()] == (
        [booking.isoformat()] if known else [])


@pytest.mark.parametrize("question,clause", [
    ("Ngày mai tiệm rảnh 9 giờ sáng còn đặt cắt và gội lúc 14:00 cho chị nhé?",
     "đặt cắt và gội lúc 14:00 cho chị nhé?"),
    ("Con dat ngay mai luc 14:00 cho con nhe, con tiem ranh 9 gio sang khong?",
     "Con dat ngay mai luc 14:00 cho con nhe"),
])
async def test_booking_clause_retains_internal_words(test_db, monkeypatch, question, clause):
    await default_hours(test_db)
    user = await a_user(test_db)
    at = tomorrow_at(14).isoformat()
    model = scripted([tool_calls(("hold_slot", {"iso": tomorrow_at(9).isoformat()}),
                                 ("hold_slot", {"iso": at})), result(status="ok")])
    msg = await invoke(test_db, user, APPOINTMENT, f'HOLD exact requested slot "{clause}"',
                       model, monkeypatch, question)
    assert [record["item"]["iso"] for record in msg.artifact["evidence"].values()] == [at]


async def test_explicit_clock_list_with_polite_ending(test_db, monkeypatch):
    await default_hours(test_db)
    user = await a_user(test_db)
    morning, afternoon = (tomorrow_at(h).isoformat() for h in (9, 14))
    model = scripted([tool_calls(("hold_slot", {"iso": morning}), ("hold_slot", {"iso": afternoon})),
                      result(status="ok")])
    msg = await invoke(test_db, user, APPOINTMENT, "HOLD exact requested slots", model, monkeypatch,
                       question="Đặt ngày mai lúc 9 giờ sáng và 14:00 nhé.")
    assert sorted(r["item"]["iso"] for r in msg.artifact["evidence"].values()) == [morning, afternoon]


async def test_pronoun_cannot_cut_negation_from_booking_quote(test_db, monkeypatch):
    await default_hours(test_db)
    user = await a_user(test_db)
    at = tomorrow_at(14).isoformat()
    model = scripted([tool_call("hold_slot", {"iso": at}), result(status="ok")])
    msg = await invoke(test_db, user, APPOINTMENT, 'HOLD exact requested slot "dat luc 14:00"',
                       model, monkeypatch, "Ngay mai tiem ranh 9 gio sang, khong cho con dat luc 14:00")
    assert msg.artifact["evidence"] == {}


@pytest.mark.parametrize("question,quote,day", [
    ("Dời lịch ngày mai từ 9 giờ sáng sang 14:00, còn 16:00 có trống không?", "14:00", 0),
    ("Dời lịch ngày mai từ 9 giờ sáng sang ngày kia 14:00, còn 16:00 có trống không?",
     "ngày kia 14:00", 1),
    ("Dời lịch ngày mai từ 9 giờ sáng sang ngày kia 14:00, còn 16:00 có trống không?",
     "14:00", 1),
    ("Tiệm rảnh lúc 16:00 ngày kia, còn dời lịch ngày mai từ 9 giờ sáng sang 14:00?",
     "14:00", 0),
    ("Tiệm rảnh lúc 16:00 ngày mai, còn dời lịch từ 9 giờ sáng sang 14:00?",
     "14:00", None),
    ("Dời lịch từ 9 giờ sáng sang 14:00, còn ngày mai tiệm có rảnh lúc 16:00?",
     "14:00", None),
    ("Chị hỏi tiệm có rảnh lúc 16:00 ngày mai và dời lịch của chị sang 14:00?",
     "14:00", None),
    ("Chi hoi tiem co ranh luc 16:00 ngay mai con doi lich cua chi sang 14:00?",
     "14:00", None),
    ("Tiệm mở cửa ngày mai và dời lịch của chị sang 14:00 nhé?", "14:00 nhé?", None),
    ("Doi lich ngay mai cua con tu 9:00 sang 14:00, con 16:00 co trong khong?", "14:00", 0),
    ("Dời lịch ngày mai với thợ Lan từ 9 giờ sáng sang 14:00, còn 16:00 có trống không?",
     "14:00", 0),
    ("Ngày kia tiệm rảnh 16:00 không và dời lịch ngày mai với thợ Lan từ 9 giờ sáng sang 14:00?",
     "14:00", 0),
    ("Ngày mai tiệm rảnh 16:00 không và dời lịch với thợ Lan từ 9 giờ sáng sang 14:00?",
     "14:00", None),
    ("Ngày mai dời lịch với thợ Lan từ 9 giờ sáng sang 14:00, còn ngày kia tiệm rảnh 16:00 không?",
     "14:00", 0),
    ("Ngày kia tiệm rảnh 16:00 không, còn chuyển buổi gội ngày mai với thợ Lan từ 9:00 sang 14:00?",
     "chuyển buổi gội ngày mai với thợ Lan từ 9:00 sang 14:00?", 0),
    ("Chuyển buổi gội ngày mai với thợ Lan từ 9:00 sang 14:00, còn ngày kia tiệm rảnh 16:00 không?",
     "Chuyển buổi gội ngày mai với thợ Lan từ 9:00 sang 14:00", 0),
    ("Ngày mai tiệm rảnh 16:00 không, còn chuyển buổi gội với thợ Lan từ 9:00 sang 14:00?",
     "chuyển buổi gội với thợ Lan từ 9:00 sang 14:00?", None),
])
@pytest.mark.parametrize("known", [True, False])
async def test_quoted_move_uses_day_from_its_own_clause(test_db, monkeypatch, question, quote, day, known):
    await default_hours(test_db)
    user = await a_user(test_db)
    times = [tomorrow_at(14) + timedelta(days=i) for i in range(3)]
    known_day = times[2].date() if known else None
    model = scripted([tool_calls(*[("hold_slot", {"iso": at.isoformat()}) for at in times]),
                      result(status="ok")])
    msg = await invoke(test_db, user, APPOINTMENT, f'HOLD exact requested slot "{quote}"',
                       model, monkeypatch, question, known_day=known_day)
    expected = [] if day is None and not known else [times[2 if day is None else day].isoformat()]
    assert [record["item"]["iso"] for record in msg.artifact["evidence"].values()] == expected


@pytest.mark.parametrize("question,quote", [
    ("Ngày mai chị muốn dời lịch từ 9:00 sang 14:00, còn 16:00 có trống không?", "14:00"),
    ("Ngày mai chị muốn dời lịch từ 9:00 sang 14:00, còn 16:00 có trống không?",
     "Ngày mai chị muốn dời lịch từ 9:00 sang 14:00"),
    ("Chuyển lịch ngày mai từ 9:00 sang 14:00", None),
    ("Chuyển lịch ngày mai, từ 9:00 sang 14:00, còn 16:00 có trống không?",
     "Chuyển lịch ngày mai, từ 9:00 sang 14:00"),
    ("Ngày mai chị muốn dời lịch, từ 9:00 sang 14:00, còn 16:00 có trống không?",
     "Ngày mai chị muốn dời lịch, từ 9:00 sang 14:00"),
    ("Tiệm rảnh ngày kia lúc 16:00 không, còn ngày mai chị muốn dời lịch từ 9:00 sang 14:00?",
     "14:00"),
])
@pytest.mark.parametrize("known", [True, False])
async def test_move_holds_only_the_explicit_booking_day(test_db, monkeypatch, question, quote, known):
    await default_hours(test_db)
    user = await a_user(test_db)
    intended = tomorrow_at(14)
    other = intended + timedelta(days=1)
    attempts = [intended, other, tomorrow_at(9), tomorrow_at(16), other.replace(hour=16)]
    model = scripted([tool_calls(*[("hold_slot", {"iso": at.isoformat()}) for at in attempts]),
                      result(status="ok")])
    request = "HOLD exact requested slot"
    if quote is not None:
        request += f' "{quote}"'
    msg = await invoke(test_db, user, APPOINTMENT, request, model, monkeypatch, question,
                       known_day=other.date() if known else None)
    assert [record["item"]["iso"] for record in msg.artifact["evidence"].values()] == [intended.isoformat()]


@pytest.mark.parametrize("question,quote", [
    ("Tiệm rảnh lúc 16:00 ngày mai và dời lịch với thợ Lan sang 14:00?", None),
    ("Dời lịch với thợ Lan sang 14:00, còn ngày mai tiệm mở mấy giờ?", None),
    ("Tiệm có cho dời lịch ngày mai không, còn chuyển buổi gội sang 14:00?", "14:00"),
    ("Tiệm mở cửa ngày mai và chuyển lịch từ 9:00 sang 14:00?", None),
    ("Tiệm mở cửa ngày mai và chuyển lịch từ 9:00 sang 14:00?",
     "Tiệm mở cửa ngày mai và chuyển lịch từ 9:00 sang 14:00?"),
    ("Tiệm mở cửa ngày mai và dời lịch với thợ Lan sang 14:00?",
     "Tiệm mở cửa ngày mai và dời lịch với thợ Lan sang 14:00?"),
])
async def test_move_cannot_inherit_day_from_a_broader_assignment(test_db, monkeypatch, question, quote):
    await default_hours(test_db)
    user = await a_user(test_db)
    at = tomorrow_at(14)
    request = "HOLD exact requested slot"
    if quote:
        request += f' "{quote}"'
    model = scripted([tool_call("hold_slot", {"iso": at.isoformat()}), result(status="ok")])
    msg = await invoke(test_db, user, APPOINTMENT, request, model, monkeypatch, question,
                       known_day=at.date() + timedelta(days=1))
    assert msg.artifact["evidence"] == {}


@pytest.mark.parametrize("clause,offset", [
    ("Chuyển lịch ngày mai, lúc 9:00 sang 14:00", 0),
    ("Chuyển lịch ngày kia, 9:00 sang 14:00", 1),
    ("Chuyển lịch ngày mai, từ 9 giờ sáng sang 14:00", 0),
    pytest.param("Dời lịch của chị, từ 9:00 ngày mai sang 14:00", 0, id="attached_source_day_numeric"),
    pytest.param("Dời lịch của chị, từ 9 giờ sáng ngày mai sang 14:00", 0, id="attached_source_day_spoken"),
    pytest.param("Dời lịch của chị, từ ngày kia lúc 9:00 sang 14:00", 1, id="attached_source_day_leading"),
    pytest.param("Dời lịch của chị, ngày kia từ 9:00 sang 14:00", 1, id="attached_source_day_before_from"),
    pytest.param("Dời lịch của chị, từ 9:00 và tiệm mở cửa ngày mai sang 14:00", None,
                 id="attached_source_day_separate_inquiry"),
    pytest.param("Dời lịch của chị, từ ngày mai tiệm mở cửa lúc 9:00 sang 14:00", None,
                 id="attached_source_day_intervening_prose"),
    ("Chuyển lịch ngày kia, từ lúc 9:00 sáng sang 14:00", 1),
    ("Tiệm rảnh lúc 16:00 ngày mai, từ 9:00 sang 14:00", None),
    ("Chuyển lịch ngày mai, tiệm rảnh lúc 9:00 sang 14:00", None),
])
@pytest.mark.parametrize("known_offset", [None, 0, 1])
async def test_quoted_move_comma_introduces_one_source_clock(
    test_db, monkeypatch, clause, offset, known_offset,
):
    await default_hours(test_db)
    user = await a_user(test_db)
    tomorrow = tomorrow_at(14)
    attempts = [tomorrow.replace(hour=hour) + timedelta(days=day)
                for day in (0, 1) for hour in (9, 14, 16)]
    model = scripted([tool_calls(*[("hold_slot", {"iso": at.isoformat()}) for at in attempts]),
                      result(status="ok")])
    known_day = tomorrow.date() + timedelta(days=known_offset) if known_offset is not None else None
    msg = await invoke(test_db, user, APPOINTMENT, f'HOLD exact requested slot "{clause}"',
                       model, monkeypatch, clause + ", còn 16:00 có trống không?", known_day=known_day)
    expected = [(tomorrow + timedelta(days=offset)).isoformat()] if offset is not None else []
    assert [record["item"]["iso"] for record in msg.artifact["evidence"].values()] == expected


@pytest.mark.parametrize("opening,closing,words,expected", [
    ("08:00", "19:00", "3 giờ", 15),
    ("01:00", "12:00", "3 giờ", 3),
    ("02:00", "16:00", "3 giờ", None),
    ("02:00", "15:30", "3 giờ", 3),
    ("04:00", "15:30", "3 giờ", None),
    ("08:00", "19:00", "03:00", None),
    ("02:00", "16:00", "3 giờ chiều", 15),
])
async def test_bare_hour_depends_on_full_booking_windows(test_db, monkeypatch, opening, closing, words, expected):
    await ShopService(test_db).set_hours(opening, closing, [])
    user = await a_user(test_db)
    # With two possible periods, an unrelated customer's booking must not pick one.
    if (opening, closing, words) == ("02:00", "16:00", "3 giờ"):
        other = await a_user(test_db, phone="0987654321")
        await AppointmentService(test_db).create(other, tomorrow_at(3), None)
    model = scripted([tool_call("parse_time", {"hour": 3}),
                      tool_calls(*[("hold_slot", {"iso": tomorrow_at(h).isoformat()}) for h in (3, 15)]),
                      result(status="ok")])
    msg = await invoke(test_db, user, APPOINTMENT, "HOLD exact requested slot", model, monkeypatch,
                       question=words, known_day=tomorrow_at(3).date())
    parsed = msg.artifact["results"][0]["result"]
    if words == "03:00":
        assert parsed["iso"] == tomorrow_at(3).isoformat()
    elif expected is None:
        assert parsed["missing"] == ["part_of_day"] and parsed["day"] == tomorrow_at(3).date().isoformat()
    else:
        assert parsed["iso"] == tomorrow_at(expected).isoformat()
    holds = [r["item"]["iso"] for k, r in msg.artifact["evidence"].items() if k.startswith("hold_")]
    assert holds == ([tomorrow_at(expected).isoformat()] if expected else [])
