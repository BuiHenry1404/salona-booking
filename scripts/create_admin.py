"""Tạo tài khoản admin, đặt lại mật khẩu admin, hoặc cấp lại mã khôi phục.

Chạy qua SSH trên máy chủ, không qua HTTP:

    .venv/bin/python scripts/create_admin.py --phone 0901234567 --name "Chủ tiệm"
    .venv/bin/python scripts/create_admin.py --phone 0901234567 --reset
    .venv/bin/python scripts/create_admin.py --phone 0901234567 --new-code

Không có cờ nào nhận mật khẩu trực tiếp (tránh lưu lại trong lịch sử shell):
dùng `--password-stdin` để đọc từ stdin, hoặc bỏ cờ đó để gõ bằng `getpass`
hai lần.
"""
import argparse
import asyncio
import getpass
import sys
from typing import Optional

from motor.motor_asyncio import AsyncIOMotorDatabase

from app.core.config import settings
from app.core.errors import AppError
from app.core.security import MAX_PASSWORD_LENGTH
from app.infrastructure.database import create_mongodb_connection, ensure_indexes
from app.services.auth import AuthService

MIN_PASSWORD_LENGTH = 12


class WeakPasswordError(AppError):
    message = f"Mật khẩu phải có ít nhất {MIN_PASSWORD_LENGTH} ký tự"


class PasswordMismatchError(AppError):
    message = "Hai lần nhập mật khẩu không khớp"


class UnusablePasswordError(AppError):
    message = "Dạ mật khẩu có ký tự không dùng được, anh chị chọn mật khẩu khác giúp em ạ"


class AccountCreatedButCodeFailedError(Exception):
    """Tài khoản đã tạo xong nhưng cấp mã khôi phục đầu tiên bị lỗi."""

    def __init__(self, cause_name: str) -> None:
        self.cause_name = cause_name
        super().__init__(cause_name)


def _check_password(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise WeakPasswordError()
    if len(password) > MAX_PASSWORD_LENGTH:
        raise UnusablePasswordError(
            f"Dạ mật khẩu dài tối đa {MAX_PASSWORD_LENGTH} ký tự thôi ạ"
        )
    if "\x00" in password:
        raise UnusablePasswordError()


async def create_admin(
    db: AsyncIOMotorDatabase, phone: str, name: Optional[str], password: str
) -> str:
    """Tạo admin mới, trả mã khôi phục 6 số."""
    _check_password(password)
    svc = AuthService(db)
    user = await svc.create_user(phone, password, name, role="admin")
    try:
        return await svc.issue_recovery_code(str(user.id))
    except Exception as err:
        raise AccountCreatedButCodeFailedError(type(err).__name__) from err


async def reset_admin(db: AsyncIOMotorDatabase, phone: str, password: str) -> str:
    """Đặt lại mật khẩu của admin đã có, trả mã khôi phục mới."""
    _check_password(password)
    svc = AuthService(db)
    return await svc.reset_admin_password(phone, password)


async def new_code(db: AsyncIOMotorDatabase, phone: str) -> str:
    """Chỉ cấp lại mã khôi phục, không đụng mật khẩu hay thiết bị quen."""
    svc = AuthService(db)
    user = await svc.get_active_admin(phone)
    return await svc.issue_recovery_code(str(user.id))


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Tạo admin / đặt lại mật khẩu admin / cấp lại mã khôi phục"
    )
    parser.add_argument("--phone", required=True)
    parser.add_argument("--name")
    parser.add_argument("--password-stdin", action="store_true")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--reset", action="store_true")
    group.add_argument("--new-code", action="store_true")
    return parser


def _read_password(password_stdin: bool) -> str:
    if password_stdin:
        line = sys.stdin.readline()
        return line[:-2] if line.endswith("\r\n") else line.rstrip("\n")
    first = getpass.getpass("Mật khẩu: ")
    second = getpass.getpass("Nhập lại mật khẩu: ")
    if first != second:
        raise PasswordMismatchError()
    return first


async def _run(args: argparse.Namespace) -> str:
    conn = await create_mongodb_connection(str(settings.mongo_uri), settings.mongo_db_name)
    try:
        db = conn.get_database()
        await ensure_indexes(db)
        if args.new_code:
            return await new_code(db, args.phone)
        password = _read_password(args.password_stdin)
        if args.reset:
            return await reset_admin(db, args.phone, password)
        return await create_admin(db, args.phone, args.name, password)
    finally:
        await conn.disconnect()


def main(argv: Optional[list[str]] = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        code = asyncio.run(_run(args))
    except AccountCreatedButCodeFailedError as err:
        # Chỉ in tên lỗi: nội dung lỗi có thể mang theo dữ liệu đang ghi.
        print(
            f"Dạ tài khoản đã tạo xong nhưng cấp mã khôi phục bị lỗi ({err.cause_name}). Anh "
            "chị chạy lại đúng lệnh vừa rồi, thêm --new-code, giúp em ạ.",
            file=sys.stderr,
        )
        return 1
    except AppError as err:
        print(err.message, file=sys.stderr)
        return 1
    except Exception as err:
        if not args.reset:
            raise
        # Chỉ in tên lỗi: nội dung lỗi có thể mang theo dữ liệu đang ghi.
        print(
            f"Dạ đặt lại mật khẩu bị lỗi giữa chừng ({type(err).__name__}). Mật khẩu có thể đã "
            "đổi rồi, anh chị chạy lại đúng lệnh vừa rồi giúp em ạ.",
            file=sys.stderr,
        )
        return 1
    print(f"Mã khôi phục: {code}. Ghi lại và cất kỹ.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
