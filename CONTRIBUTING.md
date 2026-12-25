# Contributing to Dewcatcher

Bug reports, fixes and new ideas are welcome. For anything bigger than a small fix, please open an issue first, so nobody does work that doesn't fit.

- **Bug reports:** say what you did, what you expected and what happened, and add the output of `docker compose logs control-plane`. Remove account names, addresses and anything else private first.
- **A store stopped working:** the claiming itself is done by [FGC](https://github.com/P-Adamiec/Free-Games-Claimer-Remaster), and watching streams by [GrubDrops](https://github.com/grubdrops/grubdrops). If their own log shows the problem, it's best reported there.
- **Pull requests:** keep each one to a single change, add a test for it, and make sure the checks below pass. GitHub runs the same ones.
- **Never use real accounts in tests**, and never commit anything from `data/`, `.env` or `config/`.

By contributing you agree that your work is published under the [AGPL-3.0](LICENSE), like the rest of Dewcatcher.

## Layout

```text
.
├── Dockerfile                 # Multi-stage frontend + backend image
├── docker-compose.yml         # control-plane + restricted docker-socket-proxy
├── docker-compose.https.yml   # optional Caddy in front of it
├── .env.example               # optional settings
├── config/drop_workers.json.example  # drop-worker configuration template
├── data/                      # database, keys, FGC and miner data (bind mount)
├── logs/runs/                 # per-run log files (bind mount)
├── backend/
│   ├── pyproject.toml, uv.lock
│   ├── app/
│   │   ├── main.py            # app factory + lifespan
│   │   ├── config.py          # settings, secret-file loading, FGC env allowlist
│   │   ├── middleware.py      # auth/CSRF, rate-limit, security-header middleware
│   │   ├── security.py        # scrypt password hashing, token hashing, constant-time helpers
│   │   ├── cli.py             # reset-account and hash-password commands
│   │   ├── db.py              # aiosqlite wrapper + migrations
│   │   ├── migrations/
│   │   ├── api/               # settings, health, stores, runs, claimed-items, auth, operator auth, vnc, drop-workers, notifications
│   │   ├── schemas/           # Pydantic response/request models
│   │   ├── services/          # runner, docker, login sessions, operator auth, rate limiting, VNC proxy, drop workers, notifications, scheduler, logs, locks
│   │   └── static/            # built frontend copied here in the image
│   └── tests/
└── frontend/                  # Vue 3 + Vite + TypeScript management UI
```

## Running the checks

Prerequisites: `uv`, `bun`, Node.js 22.12+ (for the type checker), Docker 29+, and Python 3.13 (uv can provision it).

```sh
# Backend
cd backend
uv sync
uv run ruff check .
uv run ruff format --check .
uv run pytest

# Frontend
cd ../frontend
bun install --frozen-lockfile
bun run typecheck
bun run build
```

Run the backend directly on the host (requires Docker socket access and a writable host FGC data directory):

```sh
cd backend
DATA_DIR=../data \
LOGS_DIR=../logs \
DROP_WORKERS_FILE=../config/drop_workers.json \
HOST_FGC_DATA_PATH=/absolute/path/to/fgc-data \
DOCKER_HOST=unix:///var/run/docker.sock \
uv run uvicorn app.main:app --reload --port 8000
```

The first visit asks you to create an account; add `AUTH_ENABLED=false` to skip that. You can also test a bearer token with `curl -H "Authorization: Bearer <token>" http://127.0.0.1:8000/api/stores`.

The Vite dev server (`cd frontend && bun run dev`, port 5173) proxies `/api` and `/vnc` (WebSocket) to `http://127.0.0.1:8000`. To let FastAPI serve a local production build directly, set `STATIC_DIR=../frontend/dist` or copy `frontend/dist` into `backend/app/static`.

Notification settings can be tested locally without external services by pointing `WEBHOOK_URL` at a local HTTP echo endpoint and using the **Send test** button or `POST /api/notifications/test`.

## Tests

The backend tests need no Docker, network or accounts: `tests/conftest.py` has an in-memory stand-in for Docker, and outside services are replaced with fake HTTP answers. Run one file with `uv run pytest tests/test_miner.py`.

The frontend has no tests of its own yet, only type checks, so try interface changes in a browser and on a narrow screen.

## Releasing

1. Update `version` in `backend/app/config.py`, `backend/pyproject.toml` and `frontend/package.json`, and merge that.
2. Tag it and push the tag: `git tag v0.2.0 && git push origin v0.2.0`.

GitHub runs the checks and then publishes the image for Intel and ARM to `ghcr.io`.
