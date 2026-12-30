"""Kịch bản chạy thật 10 lượt cho gói `app/agents/salon/` (Task 18 — chạy
thử thuộc Task 19, chủ dự án duyệt từng lần). Gọi Azure OpenAI thật, KHÔNG chạy
tự động — chỉ `py_compile` trong CI/kiểm thử (xem `.superpowers/sdd/...`).

    docker compose up -d mongo
    PYTHONPATH=. .venv/bin/python scripts/test_live_10_turns.py             # xoá DB, kịch bản A
    PYTHONPATH=. .venv/bin/python scripts/test_live_10_turns.py --keep-db   # giữ DB, kịch bản B

Kịch bản B (`--keep-db`, chủ dự án 11/11): KHÔNG xoá gì, tạo một khách mới
(Chị Mai, số điện thoại chưa có) và chạy 10 lượt trên lịch ĐANG CÓ của DB dev.
Trước khi gọi Azure, script tự đọc hai lịch đã đặt sớm nhất của KHÁCH KHÁC vào
ngày mai (`pick_taken_starts`) để hỏi đúng giờ đang bận, và dừng — không gọi
Azure — nếu DB chưa có đủ hai lịch đó. Hai lượt "chốt giờ" (4 và 8) đọc lựa
chọn đầu tiên từ kết quả tra giờ trống của đúng lượt (`offered_slot`) và dừng
nếu phiên không còn lựa chọn nào.

Trình tự: xoá sạch dữ liệu hội thoại/lịch, seed lại user dev + danh mục dịch
vụ (`scripts/seed_services.py`), tạo sẵn MỘT lịch chặn lúc 15:00 ngày mai
(khách khác, tiệm phục vụ từng khách một — CONTEXT.md quyết định 12) rồi chạy
10 lượt chat của Cô Lan qua `app.agents.salon.run_turn`:

 1. Chào hỏi.
 2. Đặt sơn gel 3 giờ chiều mai — giờ đó đã có người (lịch chặn ở trên).
 3. Hỏi giờ mở cửa (lạc đề, không được làm mất phiên đang chờ của Đặt lịch).
 4. "4 giờ đi" — tiếp phiên đang chờ bằng giờ mới.
 5. Bấm Đồng ý trên đề xuất (nút bấm = API bằng code, không gọi model).
 6. Hỏi giá nhuộm tóc.
 7. Đặt nhuộm tóc sáng mai.
 8. Đồng ý bằng chữ (gõ chữ, qua Decision Gate, không bấm nút).
 9. Cảm ơn.
10. Xem lại lịch hẹn.

Mỗi lượt in: câu khách, các tool đã gọi, câu bot đáp, nguồn câu (llm/code,
đọc từ `salon_turns` — ledger của gói mới), thời gian chạy lượt, và trạng thái
nghiệp vụ trong Mongo sau lượt (phiên chờ, đề xuất gần nhất, lịch sắp tới).
"""
import argparse
import asyncio
import json
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from uuid import uuid4

from motor.motor_asyncio import AsyncIOMotorClient

from app.agents.salon import ResumeAction, run_turn
from app.agents.salon.shared.ledger import LEDGER_COLLECTION
from app.core.clock import TZ, local_day_bounds, now_utc, to_local
from app.core.config import settings
from app.core.vi_format import format_vi_hhmm
from app.infrastructure.database import drop_legacy_service_id_index, ensure_indexes
from app.models.service import Service
from app.models.user import User
from app.repositories.user import UserRepository
from app.services.appointment import AppointmentService
from app.services.auth import AuthService
from app.services.proposal import ProposalService
from app.services.service_catalog import ServiceCatalogService
from scripts.seed_dev_users import DEV_USERS
from scripts.seed_services import DATA_PATH


async def clear_database(db) -> None:
    """Xoá sạch collection hội thoại/lịch, giữ cấu trúc sạch cho một lần chạy
    độc lập (không phải `drop_legacy_agent_data.py` — đó là việc dọn một lần
    của dữ liệu gói cũ, đã chạy trên DB dev 10/11)."""
    collections_to_clear = [
        "appointments",
        "checkpoint_writes",
        "checkpoints",
        "conversation_threads",
        "conversation_days",
        "conversations",
        "proposals",
        "rate_limits",
        "refresh_tokens",
        "salon_memories",
        LEDGER_COLLECTION,
        "services",
        "users",
    ]
    print("\n" + "=" * 60)
    print("BƯỚC 1: XOÁ SẠCH DỮ LIỆU CŨ")
    print("=" * 60)
    for col in collections_to_clear:
        count = await db[col].count_documents({})
        await db[col].delete_many({})
        print(f"  - đã xoá {count:4d} tài liệu trong '{col}'")

    await db["shop_status"].update_one(
        {"_id": "singleton"},
        {"$set": {"is_busy": False, "busy_until": None, "updated_at": now_utc()}},
        upsert=True,
    )
    await db["shop_hours"].update_one(
        {"_id": "singleton"},
        {"$set": {"open_time": "08:00", "close_time": "19:00", "closed_days": []}},
        upsert=True,
    )
    print("  - đặt lại shop_status: rảnh, shop_hours: 08:00 - 19:00")

    await drop_legacy_service_id_index(db)
    await ensure_indexes(db)
    print("  - đã đảm bảo index")

    auth_svc = AuthService(db)
    for phone, password, full_name, role in DEV_USERS:
        await auth_svc.create_user(phone, password, full_name, role=role)
    print(f"  - đã tạo {len(DEV_USERS)} tài khoản dev")


async def seed_services(db) -> None:
    """Nạp danh mục dịch vụ mock (như `scripts/seed_services.py`, gọi lại tại
    đây để script này tự đứng độc lập trong cùng một kết nối Mongo)."""
    print("\n" + "=" * 60)
    print("BƯỚC 2: NẠP DANH MỤC DỊCH VỤ")
    print("=" * 60)
    raw = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    services = [Service(**row) for row in raw]
    seeded = await ServiceCatalogService(db).upsert_many(services, overwrite=True)
    print(f"  - đã nạp {len(seeded)} dịch vụ")


async def create_blocking_appointment(db) -> datetime:
    """Tạo sẵn lịch của MỘT khách khác (Chú Hùng) lúc 15:00 ngày mai — tiệm
    phục vụ từng khách một nên giờ này coi như kín, bất kể dịch vụ. Không gắn
    dịch vụ → dài `booking_slot_minutes` (60'), chặn 15:00–16:00: lượt 4 "4 giờ
    đi" phải đặt được (live run 1 dùng úp móng 90' nên 16:00 cũng kín). Trả về
    mốc giờ VN đã chặn để in ra màn hình."""
    print("\n" + "=" * 60)
    print("BƯỚC 3: TẠO LỊCH CHẶN 15:00 NGÀY MAI (khách khác)")
    print("=" * 60)
    chu_hung = await UserRepository(db).get_by_phone("0923456789")
    tomorrow_local = to_local(now_utc()).date() + timedelta(days=1)
    blocked_at = datetime.combine(tomorrow_local, datetime.min.time(), tzinfo=TZ).replace(hour=15)
    appt = await AppointmentService(db).create(
        chu_hung, blocked_at, "Lịch chặn test (Task 18)",
    )
    print(f"  - đã đặt cho {chu_hung.full_name}: {to_local(appt.start_at).isoformat()} "
          f"({appt.duration_minutes} phút)")
    return blocked_at


async def dump_state(db, user: User, thread_id: str | None) -> dict[str, Any]:
    latest_proposal = await ProposalService(db).latest(user, thread_id=thread_id) if thread_id else None
    appointments = await AppointmentService(db).upcoming_for(user)
    return {"proposal": latest_proposal, "appointments": appointments}


def print_state(state: dict[str, Any]) -> None:
    proposal = state["proposal"]
    if proposal is not None:
        print(f"     - đề xuất gần nhất: id={proposal.id} kind={proposal.kind} "
              f"status={proposal.status} start_at={to_local(proposal.start_at).isoformat()}")
    else:
        print("     - đề xuất gần nhất: không có")

    appointments = state["appointments"]
    if appointments:
        print(f"     - lịch sắp tới ({len(appointments)}):")
        for appt in appointments:
            print(f"        * #{appt.id} {to_local(appt.start_at).isoformat()} "
                  f"({appt.duration_minutes} phút) status={appt.status}")
    else:
        print("     - lịch sắp tới   : chưa có")


async def execute_turn(turn_idx: int, db, user: User, description: str,
                       question: "str | ResumeAction", *, thread_id=None, interrupt_id=None) -> dict[str, Any]:
    label = question.action if isinstance(question, ResumeAction) else question
    print("\n" + "#" * 70)
    print(f"LƯỢT {turn_idx}: {description}")
    print(f"Khách: {label!r}")
    print("-" * 70)

    tools_called: list[dict[str, Any]] = []
    final_complete: dict[str, Any] = {}
    error_event: Optional[dict[str, Any]] = None

    started = time.monotonic()
    async for event in run_turn(db, user, question, client_message_id=uuid4().hex,
                                thread_id=thread_id, interrupt_id=interrupt_id):
        if event.type == "tool_started":
            print(f"  [TOOL BẮT ĐẦU] {event.data.get('name')} — {event.data.get('label')}")
            tools_called.append({"name": event.data.get("name")})
        elif event.type == "tool_finished":
            print(f"  [TOOL XONG]    {event.data.get('name')} ok={event.data.get('ok')}")
        elif event.type == "complete":
            final_complete = event.data
        elif event.type == "error":
            error_event = event.data
            print(f"  [LỖI] {event.data}")
    elapsed = time.monotonic() - started

    thread_id = final_complete.get("thread_id", thread_id)
    turn_id = final_complete.get("turn_id")
    row = await db.salon_turns.find_one({"user_id": str(user.id), "thread_id": thread_id, "turn_id": turn_id})
    source = (row or {}).get("answer_source")
    state = await dump_state(db, user, thread_id)

    answer = final_complete.get("answer", "")
    proposal_payload = final_complete.get("proposal")
    print(f"\n  Bot đáp ({elapsed:.2f}s, nguồn={source}): {answer!r}")
    if proposal_payload:
        print(f"     kèm nút xác nhận: id={proposal_payload.get('id')} "
              f"khi={proposal_payload.get('when_spoken')}")
    print("  Trạng thái sau lượt:")
    print_state(state)

    return {
        "turn": turn_idx, "tools": tools_called, "answer": answer, "source": source,
        "thread_id": thread_id, "turn_id": turn_id, "interrupt": final_complete.get("interrupt"),
        "elapsed": elapsed, "proposal": proposal_payload, "error": error_event,
    }


# ---------------------------------------------------------------------------
# Kịch bản B — giữ DB, khách mới
# ---------------------------------------------------------------------------

PICK_OPTION = "<pick a verified free slot>"  # sentinel for turns 4, 8


def _as_utc(dt: datetime) -> datetime:
    """Mongo trả `datetime` naive khi client không mở `tz_aware=True` — coi
    naive là UTC (Mongo luôn lưu UTC), không để `to_local`/`astimezone` đoán
    nhầm múi giờ máy chủ (bước Finding 2)."""
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def customer_clock_phrase(start: datetime) -> str:
    """Câu giờ khách sẽ gõ, suy từ giờ VN của `start` (ví dụ "4 giờ chiều")."""
    local = to_local(start)
    return format_vi_hhmm(f"{local.hour:02d}:{local.minute:02d}")


async def pick_taken_starts(db, *, exclude_user_id: str) -> Optional[tuple[datetime, datetime]]:
    """Hai mốc giờ sớm nhất, khác nhau, của lịch ĐÃ ĐẶT ngày mai của KHÁCH
    KHÁC (loại `exclude_user_id` — khách mới của kịch bản B chưa có lịch nào,
    nhưng loại cho chắc). `None` nếu chưa đủ hai mốc — script dừng trước khi
    gọi Azure thay vì chạy lệch dữ liệu (bài học live run 1)."""
    tomorrow_local = to_local(now_utc()).date() + timedelta(days=1)
    start_utc, end_utc = local_day_bounds(tomorrow_local)
    cursor = db["appointments"].find(
        {
            "status": "booked",
            "user_id": {"$ne": exclude_user_id},
            "start_at": {"$gte": start_utc, "$lt": end_utc},
        },
        sort=[("start_at", 1)],
    )
    distinct: list[datetime] = []
    async for doc in cursor:
        start = _as_utc(doc["start_at"])
        if start not in distinct:
            distinct.append(start)
        if len(distinct) == 2:
            break
    if len(distinct) < 2:
        return None
    return distinct[0], distinct[1]


async def offered_slot(db, *, user_id: str, thread_id: str, turn_id: str) -> Optional[datetime]:
    """First verified free slot observed in this scenario's original availability turn."""
    row = await db.salon_turns.find_one({"user_id": user_id, "thread_id": thread_id, "turn_id": turn_id})
    for fact in (row or {}).get("facts", []):
        if fact.get("kind") == "time" and fact.get("role") == "free":
            return _as_utc(datetime.fromisoformat(fact["moment"]["iso"]))
    return None


def keep_db_turns(first_taken: datetime, second_taken: datetime) -> list[tuple]:
    """10 lượt kịch bản B — giờ bận (lượt 2, 7) suy từ `first_taken` /
    `second_taken` (hai lịch đã đặt sớm nhất của khách khác, đọc từ DB),
    lượt 4 và 8 (`PICK_OPTION`) đọc lựa chọn của phiên chờ lúc chạy."""
    return [
        (1, "Chào hỏi, khách mới.", "Chào em, chị là khách mới, lần đầu nhắn tiệm"),
        (2, f"Đặt sơn gel lúc {customer_clock_phrase(first_taken)} mai — giờ này đang bận.",
         f"Em ơi mai chị muốn sơn gel lúc {customer_clock_phrase(first_taken)}"),
        (3, "Hỏi giá sơn gel giữa chừng (phiên Đặt lịch vẫn phải còn chờ).",
         "Mà sơn gel bên em bao nhiêu tiền vậy em?"),
        (4, "Chốt giờ trống cho phiên đang chờ.", PICK_OPTION),
        (5, "Bấm Đồng ý trên đề xuất (nút bấm, không gọi model).", None),
        (6, "Hỏi tiệm có mở Chủ nhật không.", "Chủ nhật tiệm có mở cửa không em?"),
        (7, f"Đặt thêm cắt tóc lúc {customer_clock_phrase(second_taken)} mai — giờ này đang bận.",
         f"Chị muốn đặt thêm cắt tóc lúc {customer_clock_phrase(second_taken)} mai nữa"),
        (8, "Chốt giờ trống cho phiên đang chờ.", PICK_OPTION),
        (9, "Đồng ý bằng chữ (không bấm nút, qua Decision Gate).", "Ừ chị đồng ý"),
        (10, "Xem lại lịch hẹn.", "Chị xem lại lịch hẹn của chị với"),
    ]


async def create_new_customer(db) -> User:
    """Khách mới cho mỗi lần chạy kịch bản B — số điện thoại chưa có trong DB."""
    users = UserRepository(db)
    seed = int(time.time())
    while True:
        phone = f"08{seed % 10**8:08d}"
        if await users.get_by_phone(phone) is None:
            break
        seed += 1
    user = await AuthService(db).create_user(phone, "test123456", "Chị Mai", role="user")
    print(f"  - đã tạo khách mới: {user.full_name} ({user.phone})")
    return user


async def main(keep_db: bool = False) -> None:
    client = AsyncIOMotorClient(str(settings.mongo_uri), tz_aware=True)
    db = client[settings.mongo_db_name]

    if keep_db:
        # Finding 3: pick the taken times BEFORE creating the new customer —
        # a customer that does not exist yet cannot own any appointment, so
        # `exclude_user_id=""` excludes nothing and is safe. If the DB turns
        # out not to have two taken times, we stop here without creating an
        # orphan user.
        starts = await pick_taken_starts(db, exclude_user_id="")
        if starts is None:
            print("\nDừng: DB chưa có đủ hai lịch đã đặt của khách khác vào "
                  "ngày mai, không gọi Azure.")
            client.close()
            return
        first_taken, second_taken = starts
        user = await create_new_customer(db)
        turns = keep_db_turns(first_taken, second_taken)
    else:
        await clear_database(db)
        await seed_services(db)
        blocked_at = await create_blocking_appointment(db)
        user = await UserRepository(db).get_by_phone("0912345678")
        if user is None:
            print("Không tìm thấy user 0912345678!")
            client.close()
            return
        turns = scenario_a_turns(blocked_at)
    print(f"\nBắt đầu {len(turns)} lượt với khách: {user.full_name} ({user.phone})")

    results: list[dict[str, Any]] = []
    thread_id = interrupt_id = None

    for turn_idx, description, text in turns:
        if text is None:
            if interrupt_id is None:
                print(f"\n  [BỎ QUA] lượt {turn_idx}: chưa có đề xuất đang chờ để bấm Đồng ý.")
                continue
            question: str | ResumeAction = ResumeAction("approve")
        elif text == PICK_OPTION:
            availability = next(r for r in results if r["turn"] == (2 if turn_idx == 4 else 7))
            option = await offered_slot(db, user_id=str(user.id), thread_id=thread_id,
                                        turn_id=availability["turn_id"])
            if option is None:
                print(f"\n  [DỪNG] lượt {turn_idx}: phiên chờ không có lựa chọn.")
                break
            question = f"{customer_clock_phrase(option)} đi em"
        else:
            question = text
        result = await execute_turn(turn_idx, db, user, description, question,
                                    thread_id=thread_id, interrupt_id=interrupt_id)
        results.append(result)
        if result["error"]:
            break
        thread_id = result["thread_id"]
        interrupt_id = (result["interrupt"] or {}).get("id")
        await asyncio.sleep(1)  # giãn nhẹ giữa các lượt (tránh dồn trace Langfuse)

    client.close()

    print("\n" + "=" * 70)
    print(f"TỔNG KẾT {len(turns)} LƯỢT")
    print("=" * 70)
    for r in results:
        icon = "LỖI" if r["error"] else "OK "
        print(f"  [{icon}] lượt {r['turn']:>2} | nguồn={r['source']} | "
              f"{r['elapsed']:.2f}s | {r['answer'][:70]!r}")
    errors = [r for r in results if r["error"]]
    if errors:
        print(f"\n{len(errors)} lượt lỗi:")
        for r in errors:
            print(f"  - lượt {r['turn']}: {r['error']}")
    else:
        print("\nKhông lượt nào trả về error.")


def scenario_a_turns(blocked_at: datetime) -> list[tuple]:
    """Kịch bản A (xoá DB): 10 lượt của Cô Lan. `None` = bấm nút Đồng ý."""
    return [
        (1, "Chào hỏi mở đầu.", "Chào em, chị mới qua tiệm lần đầu nè"),
        (2, f"Đặt sơn gel 3 giờ chiều mai — giờ này đã có khách khác "
            f"({to_local(blocked_at).isoformat()}).",
         "Em ơi chị muốn đặt sơn gel lúc 3 giờ chiều mai cho chị"),
        (3, "Hỏi giờ mở cửa (lạc đề, phiên Đặt lịch vẫn phải còn chờ).",
         "À mà tiệm mình mở cửa tới mấy giờ vậy em?"),
        (4, "Chốt giờ mới cho phiên đang chờ.", "4 giờ đi"),
        (5, "Bấm Đồng ý trên đề xuất (nút bấm, không gọi model).", None),
        (6, "Hỏi giá dịch vụ nhuộm tóc.", "Nhuộm tóc bên em giá nhiêu vậy em?"),
        (7, "Đặt nhuộm tóc sáng mai.", "Chị muốn đặt nhuộm tóc sáng mai lúc 9 giờ cho chị"),
        (8, "Đồng ý bằng chữ (không bấm nút, qua Decision Gate).", "Ừ chị đồng ý"),
        (9, "Cảm ơn.", "Cảm ơn em nhiều nha"),
        (10, "Xem lại lịch hẹn.", "Chị xem lại lịch hẹn của chị với"),
    ]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--keep-db", action="store_true",
                        help="giữ DB dev, tạo khách mới, chạy kịch bản B")
    asyncio.run(main(keep_db=parser.parse_args().keep_db))
