"""Spec mục 3: cấu hình yếu bị chặn ở production; dev/stg vẫn chạy để không
khoá luôn môi trường phát triển."""
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import Settings

GOOD = dict(env="prod", debug=False, cookie_secure=True, shop_phone="0287654321",
            jwt_secret="x9" * 20, allowed_origins="https://tiem.vn, https://www.tiem.vn")


def test_valid_prod_settings_pass():
    assert Settings(**GOOD).allowed_origins == ["https://tiem.vn", "https://www.tiem.vn"]


@pytest.mark.parametrize("bad, name", [
    ({"jwt_secret": ""}, "JWT_SECRET"), ({"jwt_secret": "a" * 31}, "JWT_SECRET"),
    ({"jwt_secret": " Change-Me "}, "JWT_SECRET"), ({"cookie_secure": False}, "COOKIE_SECURE"),
    ({"debug": True}, "DEBUG"), ({"allowed_origins": ""}, "ALLOWED_ORIGINS"),
    ({"allowed_origins": "*"}, "ALLOWED_ORIGINS"),
    ({"allowed_origins": "https://tiem.vn,http://tiem.vn"}, "ALLOWED_ORIGINS"),
    ({"shop_phone": "  "}, "SHOP_PHONE")])
def test_each_weak_value_is_refused_in_prod(bad, name):
    with pytest.raises(ValidationError, match=name):
        Settings(**{**GOOD, **bad})
    Settings(**{**GOOD, **bad, "env": "dev"})      # dev vẫn chạy


def test_multiple_violations_are_all_named_and_secret_is_hidden():
    secret = "super-secret-value-should-not-leak"
    with pytest.raises(ValidationError) as exc_info:
        Settings(**{**GOOD, "jwt_secret": secret[:10], "debug": True, "cookie_secure": False})

    message = str(exc_info.value)
    assert "JWT_SECRET" in message
    assert "DEBUG" in message
    assert "COOKIE_SECURE" in message
    assert secret not in message


def test_create_app_hides_debug_routes_in_prod():
    from app.core.config import settings
    from main import create_app

    prod_app = create_app(settings.model_copy(update={"env": "prod"}))
    client = TestClient(prod_app)

    for path in ("/docs", "/redoc", "/openapi.json", "/socket-info", "/static/socketio_test.html"):
        assert client.get(path).status_code == 404, path

    body = client.get("/").json()
    assert set(body.keys()) == {"message", "version", "health"}


def test_create_app_keeps_debug_routes_in_dev():
    from main import app as dev_app

    client = TestClient(dev_app)
    assert client.get("/docs").status_code == 200
    assert client.get("/socket-info").status_code == 200
