# Salona Booking

Conversational booking platform for a nail & hair salon. Customers book and manage appointments through a real-time web chat powered by a LangGraph agent, while the shop owner oversees schedules, catalog, and notifications through an admin web UI and a Telegram bot.

## Highlights

- **Deterministic booking writes:** A LangGraph orchestrator delegates lookups to read-only subagents and only drafts booking proposals. Backend code validates availability and commits appointments inside a MongoDB transaction after explicit customer confirmation.
- **Optional Redis hot cache:** Caches frequently read, rarely changing data (service catalog, shop hours/status, customer memory, 12-month admin stats) and per-user AI call quotas. MongoDB remains the source of truth with clean fallback if Redis is unavailable.
- **Accessible customer UI:** React + TypeScript + Vite SPA built for everyday walk-in customers, with high-contrast large controls, resilient Socket.IO streaming, offline message queuing, and a direct call-the-shop fallback when AI is unavailable.
- **Hardened auth & operations:** Phone + password authentication with `HttpOnly` refresh cookies, login/chat/booking rate limits, fail-fast production config validation, and a Telegram admin allowlist.

## Tech Stack

- **Backend:** Python 3.11, FastAPI, python-socketio, LangGraph / LangChain (Azure OpenAI, OpenAI, or any OpenAI-compatible endpoint)
- **Data:** MongoDB 7 (single-node replica set for transactions), Redis 7 (optional hot cache)
- **Frontend:** React 18, TypeScript, Vite, Socket.IO Client
- **Operations & Observability:** Docker Compose, Nginx, Telegram Bot API (optional), Langfuse (optional)

> **Additional docs (Vietnamese):** [Design Spec](docs/superpowers/specs/2026-08-06-booking-nail-toc/README.md) · [Runbook](RUNBOOK.md) · [Production Checklist](PROD_CHECKLIST.md)

## Architecture

<a href="docs/images/architecture-light.svg">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/architecture-dark.svg">
    <img src="docs/images/architecture-light.svg" alt="Salona production architecture: the React web UI runs in the browser and calls the API and chat through nginx into a single FastAPI app; data lives in MongoDB with a Redis cache; external services are Azure OpenAI, Telegram, Cloudflare R2 and Let's Encrypt">
  </picture>
</a>

Target production setup. Click the diagram to open it full size.

- **Arrows:** blue for incoming traffic from customers and the shop owner, teal for Redis cache and fallback, purple for Azure OpenAI, and grey for MongoDB and internal calls.
- **Web UI:** nginx delivers the React files once; the UI then runs in the browser and calls the API and chat through nginx.
- **Booking agent:** the orchestrator talks to the customer and delegates lookups to three read-only subagents. The AI only drafts a proposal; the booking is written by code after the customer confirms it.
- **MongoDB** is one database; the collections are grouped by their main user. The AI reads schedules and prices through the business modules and never writes bookings itself.
- **Redis** caches data that is read often and rarely changes (services and prices, shop hours, open/busy status, each customer's long-term memory, and 12-month admin stats) and counts each customer's AI calls per hour. MongoDB stays the source of truth (with LangGraph checkpoints saved on turn exit): if Redis goes down, the app uses MongoDB directly.
- The REST API also uses the Bookings and Shop modules directly; those arrows are left out for readability.
- Customer chat messages are sent to Azure OpenAI.

## Quick Start (Local Development)

### 1. Backend

```bash
cp .env.example .env
# Fill in MONGO_URI, JWT_SECRET, LLM provider keys, and set COOKIE_SECURE=false for local HTTP

docker compose up -d mongo
pip install -r requirements.txt
uvicorn main:app --reload
```

- **MongoDB URI for host processes:** `docker-compose.yml` runs MongoDB as a single-node replica set (`rs0`) to support multi-document transactions. Clients running on your host machine must include `directConnection=true`:
  ```env
  MONGO_URI=mongodb://localhost:27017/?directConnection=true
  ```
- **API docs (Swagger UI):** http://localhost:8000/docs

### 2. Web UI

```bash
cd frontend
npm install
npm run dev
```

The dev server starts at http://localhost:5173. Add `http://localhost:5173` to `ALLOWED_ORIGINS` in `.env`, otherwise API and Socket.IO requests will be blocked by CORS.

See [`frontend/README.md`](frontend/README.md) *(Vietnamese)* for UI accessibility invariants and static deployment requirements.

### 3. Create the First Admin Account

Public admin registration is disabled. Create the initial shop owner account via CLI (prompts securely for a ≥12-character password and prints a 6-digit recovery code):

```bash
PYTHONPATH=. python scripts/create_admin.py --phone 0901234567 --name "Shop Owner"
```

Inside the Docker container (`PYTHONPATH=/app` is preconfigured):

```bash
docker exec -it <app-container> python scripts/create_admin.py --phone 0901234567 --name "Shop Owner"
```

Pass `--reset` to reset an existing admin's password or `--new-code` to issue a new recovery code.

## Configuration

- `app/core/config.py` reads **only** `.env` (and `/run/config/env.docker` inside Docker). Shell environment variables are intentionally ignored so exported variables from other projects cannot silently override settings.
- Leave optional keys commented out rather than assigning empty strings (`KEY=` parses as `""`, not `None`).
- When `ENV=prod`, startup fails fast unless:
  - `JWT_SECRET` is at least 32 characters and not a weak placeholder
  - `COOKIE_SECURE=true` and `DEBUG=false`
  - `ALLOWED_ORIGINS` lists explicit `https://` origins (no `*`)
  - `SHOP_PHONE` is non-empty

## Production Notes

```bash
uvicorn main:app --host 0.0.0.0 --port 8000 \
  --proxy-headers --forwarded-allow-ips "127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"
```

**Run strictly 1 worker.** Do not pass `--workers N`, switch to `gunicorn -w N`, or scale the container to multiple replicas. The Telegram bot uses `getUpdates` long polling, and Telegram permits only one active poller per bot token — multiple processes will contend and trigger continuous `409 Conflict` errors. If horizontal scaling is ever required, extract the Telegram poller into a separate process and gate web-lifespan polling with a feature flag.

### Telegram Admin Bot (Optional)

1. Create a bot via [@BotFather](https://t.me/BotFather) and set `TELEGRAM_BOT_TOKEN` in `.env`.
2. Send any message to the bot, then open:
   ```
   https://api.telegram.org/bot<TOKEN>/getUpdates
   ```
3. Copy `result[0].message.chat.id` into `TELEGRAM_ADMIN_CHAT_IDS` (comma-separated for multiple owners).

The bot **only** responds to chat IDs in `TELEGRAM_ADMIN_CHAT_IDS`. Because it can access customer names and phone numbers, this allowlist is a security boundary rather than a convenience filter. Leaving `TELEGRAM_BOT_TOKEN` unset disables the bot without affecting the rest of the app.

## Testing

### Backend

```bash
docker compose up -d mongo
pytest
```

Requires MongoDB on `localhost:27017` (`rs0` replica set). Tests use an isolated `chatbot_test_db` database and clean up after each test. Live LLM tests (`-m llm`) are excluded by default in `pyproject.toml`, so running `pytest` makes zero billable LLM API calls.

### Frontend

```bash
cd frontend
npm test
npm run lint
npm run build
```

## License

[MIT](LICENSE)
