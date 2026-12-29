"""Access token (JWT HS256): ký, kiểm và tương thích với token python-jose đã phát."""
import base64
import hashlib
import hmac
import json
import re
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from freezegun import freeze_time
from pydantic import SecretStr

from app.core.clock import now_utc
from app.core.config import settings
from app.core.security import create_access_token, create_access_token_for, verify_token

SECRET = "legacy-compat-test-secret-0123456789abcdef"
FAR_FUTURE = 4102444800  # 2100-01-01T00:00:00Z

# Do python-jose 3.3.0 ký thật bằng SECRET ở trên, trước khi gỡ thư viện.
JOSE_TOKEN = ".".join((
    "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9",
    "eyJzdWIiOiI2NjVmMDAwMDAwMDAwMDAwMDAwMDAwMDEiLCJ0diI6MywiZXhwIjo0MTAyNDQ0ODAwfQ",
    "r2mmVybaIbrh3IlMYMQ1xcJAE5yA0NYbvmZOOpqbvD0",
))


@pytest.fixture(autouse=True)
def _known_secret(monkeypatch):
    monkeypatch.setattr(settings, "jwt_secret", SecretStr(SECRET))
    monkeypatch.setattr(settings, "jwt_algorithm", "HS256")


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _forge(header: dict, payload: dict, digest=None) -> str:
    """Tự ráp token, không qua thư viện nào — kẻ tấn công cũng không cần thư viện."""
    body = f"{_b64(json.dumps(header).encode())}.{_b64(json.dumps(payload).encode())}"
    signature = hmac.new(SECRET.encode(), body.encode(), digest).digest() if digest else b""
    return f"{body}.{_b64(signature)}"


def _assert_rejected(token) -> None:
    with pytest.raises(HTTPException) as caught:
        verify_token(token)
    assert caught.value.status_code == 401


def test_token_signed_by_python_jose_still_works():
    """Đổi thư viện không được đăng xuất ai."""
    assert verify_token(JOSE_TOKEN) == {
        "sub": "665f00000000000000000001", "tv": 3, "exp": FAR_FUTURE}


def test_round_trip_keeps_a_string_subject_and_token_version():
    user = SimpleNamespace(id=665, token_version=7)
    token = create_access_token_for(user)
    assert isinstance(token, str)
    payload = verify_token(token)
    assert (payload["sub"], payload["tv"]) == ("665", 7)
    assert isinstance(payload["exp"], int)


def test_token_dies_at_the_exact_second_it_expires():
    with freeze_time("2026-12-29T10:00:00Z") as clock:
        token = create_access_token({"sub": "u1"}, timedelta(seconds=60))
        assert verify_token(token)["exp"] == int(now_utc().timestamp()) + 60
        clock.tick(59)
        assert verify_token(token)["sub"] == "u1"
        clock.tick(1)
        _assert_rejected(token)


@pytest.mark.parametrize("token", [
    "", "abc", "a.b.c", JOSE_TOKEN[:-4] + "AAAA", None, 123, {"token": "x"},
], ids=["empty", "one-part", "garbage", "bad-signature", "none", "int", "dict"])
def test_malformed_or_tampered_tokens_are_rejected(token):
    _assert_rejected(token)


def test_token_signed_with_another_secret_is_rejected(monkeypatch):
    monkeypatch.setattr(settings, "jwt_secret", SecretStr("x" * 48))
    _assert_rejected(JOSE_TOKEN)


def test_only_the_configured_algorithm_is_accepted():
    payload = {"sub": "u1", "tv": 0, "exp": FAR_FUTURE}
    assert verify_token(_forge({"alg": "HS256", "typ": "JWT"}, payload, hashlib.sha256))["sub"] == "u1"
    _assert_rejected(_forge({"alg": "HS512", "typ": "JWT"}, payload, hashlib.sha512))
    _assert_rejected(_forge({"alg": "none", "typ": "JWT"}, payload))


def test_python_jose_is_gone_from_every_dependency_list():
    for name in ("requirements.txt", "pyproject.toml", "uv.lock"):
        assert not re.search(r"\bjose\b", Path(name).read_text(encoding="utf-8")), name
