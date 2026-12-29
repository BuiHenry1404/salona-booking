import asyncio
import pathlib

import uvicorn
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

ROOT = pathlib.Path(__file__).resolve().parents[1]
FORWARDED_ALLOW_IPS = "127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"


def _run_cmd_line():
    for line in (ROOT / "Dockerfile").read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped.startswith("CMD ["):
            return stripped
    raise AssertionError("no CMD [ line found in Dockerfile")


def test_dockerfile_run_cmd_has_proxy_headers_and_no_workers():
    line = _run_cmd_line()
    assert "--proxy-headers" in line
    assert f"--forwarded-allow-ips {FORWARDED_ALLOW_IPS}" in line \
        or f'"--forwarded-allow-ips", "{FORWARDED_ALLOW_IPS}"' in line
    assert "*" not in line
    assert "--workers" not in line


def test_dockerignore_excludes_dev_only_paths():
    text = (ROOT / ".dockerignore").read_text(encoding="utf-8")
    entries = [
        "frontend/",
        ".agentbox/",
        ".claude/",
        ".gemini/",
        "evals/",
        "*.rar",
        "*.tar.gz",
        "*.gz",
        ".playwright-mcp/",
        ".superpowers/",
        ".agents/",
        ".codex/",
        "tools/",
        ".genesis/",
        ".vscode/",
        "data/",
    ]
    for entry in entries:
        assert entry in text, f"missing {entry} in .dockerignore"


def test_uvicorn_pinned_version():
    assert uvicorn.__version__ == "0.35.0"


def _scope(client_ip, xff):
    return {
        "type": "http",
        "client": (client_ip, 12345),
        "headers": [(b"x-forwarded-for", xff.encode("latin1"))],
    }


def _seen_client(client_ip, xff):
    middleware = ProxyHeadersMiddleware(None, trusted_hosts=FORWARDED_ALLOW_IPS)
    seen = {}

    async def app(scope, receive, send):
        seen["client"] = scope["client"][0]

    middleware.app = app

    async def receive():
        raise AssertionError("not used")

    async def send(message):
        raise AssertionError("not used")

    asyncio.run(middleware(_scope(client_ip, xff), receive, send))
    return seen["client"]


def test_trusted_docker_gateway_ip_is_replaced_by_forwarded_for():
    assert _seen_client("172.18.0.5", "203.0.113.9") == "203.0.113.9"


def test_untrusted_public_ip_keeps_real_client_despite_forwarded_for():
    assert _seen_client("203.0.113.7", "203.0.113.9") == "203.0.113.7"
