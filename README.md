# Dewcatcher

Dewcatcher claims free games and stream drops for you, on your own computer or server. It runs [Free Games Claimer Remaster (FGC)](https://github.com/P-Adamiec/Free-Games-Claimer-Remaster) for the stores and [GrubDrops](https://github.com/grubdrops/grubdrops) for Twitch and Kick, and you manage both from one web page.

- **Free games** from 14 stores, on one schedule for all of them. When a store wants you to sign in, you do it in a browser window inside Dewcatcher.
- **Twitch and Kick drops**, around the clock.
- **Daily bonuses** from websites with a "Claim" button, such as forums. This is optional and needs the Daily Claimer image.
- **Messages** through Discord, ntfy or a webhook when something is claimed, fails or needs you.
- **One command to start, one port, and everything else in the browser.** Store passwords are encrypted, and the containers it starts can't reach Docker.

> [!WARNING]
> Most stores, Twitch and Kick don't allow automated claiming or watching. They could limit or ban your account, and **you could permanently lose it, including the games you paid for**.
>
> Don't use an account you can't afford to lose. You use Dewcatcher at your own risk, and its authors aren't responsible for lost accounts, games or purchases. Dewcatcher isn't connected to or approved by any of these companies.

## Quick start (Docker Compose)

You need Docker with Compose 2.24 or newer.

1. **Get the code and start it**, from the folder you want Dewcatcher to live in:

   ```sh
   docker compose up -d --build
   ```

   On Linux, if `id -u` prints something other than `1000`, first copy `.env.example` to `.env` and set `DEWCATCHER_UID` and `DEWCATCHER_GID` in it.

2. **Open `http://your-server:8080`**, with your server's local IP address (`127.0.0.1` on the same computer), and choose a username and password. Do this right away: whoever opens Dewcatcher first creates the account.

   Every device that can reach the server can open this page, and the connection isn't encrypted. To allow only the server itself, change `"8080:8080"` to `"127.0.0.1:8080:8080"` in `docker-compose.yml`. From another computer, you then open an SSH tunnel and visit `http://127.0.0.1:8080`:

   ```sh
   ssh -L 8080:127.0.0.1:8080 your-server
   ```

   Do this on a server with a public address. Docker's published ports can bypass host firewalls such as `ufw`.

3. **Set up your stores.** On **Stores**, sign in to each store you want and turn it on, then choose when they run. Notifications and optional store accounts are on **Settings**. All stores start turned off.

If the page doesn't open, run `docker compose logs dewcatcher`. The first run downloads the FGC image, which is over 1 GB.

### Opening Dewcatcher from anywhere

The SSH tunnel above is the safest way. A private network such as Tailscale or WireGuard is also a good one. If you want a normal web address instead, Dewcatcher can serve itself over HTTPS with [Caddy](https://caddyserver.com):

1. Start Dewcatcher as above and **create your account first**, on your own network or through the tunnel. Dewcatcher refuses to create it from a public address, where a stranger could be faster.
2. Point a domain at your server, and open ports 80 and 443 in its firewall.
3. Add this to `.env`, with your own domain:

   ```dotenv
   COMPOSE_FILE=docker-compose.yml:docker-compose.https.yml
   DOMAIN=dewcatcher.example.com
   ```

4. Run `docker compose up -d` and open `https://dewcatcher.example.com`. Getting the certificate can take a minute; `docker compose logs caddy` shows what is wrong if it doesn't work.

Use a long, unique password: the sign-in page is then open to everyone.

If you already run a reverse proxy, point it at port 8080 with WebSockets allowed, and set `AUTH_COOKIE_SECURE=true` and `PUBLIC_URL` in `.env`. Set `FORWARDED_ALLOW_IPS` to the address the proxy connects from, so sign-in limits apply to each visitor and not to the proxy.

### Mining Twitch and Kick drops

1. Stop any other miner that uses the same accounts.
2. On **Miner**, choose **Turn on**. Dewcatcher downloads GrubDrops and starts it.
3. Add your accounts. Twitch gives you a short code to enter on its site; Kick needs a `cookies.txt` exported from your browser. To keep the login of TwitchDropsMiner, pick its `cookies.jar` instead of asking for a code.
4. Add the games you want, most wanted first.

Dewcatcher restarts the miner if it stops, and can notify you about claimed drops, accounts that need you, and outages. Reward codes are hidden if you turn sign-in off.

The miner's data is in `data/miner`, and Dewcatcher's password for it is in `data/miner-password`. To move the data of a GrubDrops you ran yourself, stop both, copy its data folder to `data/miner` (owned by `DEWCATCHER_UID:DEWCATCHER_GID`) and put its password in `data/miner-password`.

### Collecting daily bonuses

Daily Claimer visits websites once a day and clicks their "Claim" button. Dewcatcher runs it in its own container, like the miner. Many websites, above all torrent trackers, ban automation, more than one account per person, or VPN use. Check their rules first: you could lose your account.

1. Put its image in `.env` and run `docker compose up -d`:

   ```dotenv
   DAILY_CLAIMER_IMAGE=registry.example.com/daily-claimer:0.1
   ```

   If the registry needs a login, run `docker login` and `docker pull` on the server first. Dewcatcher uses an image that is already there.

2. On **Daily**, choose **Turn on**.
3. Add a website and an account, and choose **Sign in**. You sign in yourself in a browser window, and no password is saved.
4. Choose **Claim now** to try it. If the result is "Failed", **History** shows a screenshot to copy the missing text from.

The schedule on **Stores** also starts the daily claims, even when no store is turned on. It claims each account once a day at most. Dewcatcher sends a message when a scheduled claim fails or needs a new sign-in, and when Daily Claimer stops working.

To update, change the version in `.env` and run `docker compose up -d` again. Dewcatcher then replaces the container and keeps its data, which is in `data/daily-claimer`. The saved sign-ins in it are as sensitive as passwords.

To open the websites through a proxy, such as a [Gluetun](https://github.com/qdm12/gluetun-wiki) VPN container on `dewcatcher_net`, set `DAILY_CLAIMER_PROXY=http://gluetun:8888`. The browser then has no other connection, so claims fail while the VPN is down.

To keep the data of a Daily Claimer you ran yourself, stop both, copy its data to `data/daily-claimer` (owned by `DEWCATCHER_UID:DEWCATCHER_GID`) and put its account in `data/daily-claimer-account` as `name:password`.

### Upgrading from a version with `config/fgc.env`

Dewcatcher copies `config/fgc.env` into its own encrypted settings the next time it starts, and doesn't read the file again. **Settings → Store accounts** tells you when it can be deleted. Options that have no field of their own are kept under **Other FGC options**.

Sign-in is now on by default. If `.env` has no password, the next visit asks you to choose one.

`config/drop_workers.json` still works for other Twitch and Kick miners, which most people don't need now that there is a **Miner** page. See [Drop-worker configuration](#drop-worker-configuration-configdrop_workersjson).

### Upgrading from a version with the `control-plane` service

The service is now called `dewcatcher`. The old container still uses port 8080, so remove it while you update:

```sh
docker compose up -d --build --remove-orphans
```

### Everyday commands

| Task | Command |
| --- | --- |
| Follow the log | `docker compose logs -f dewcatcher` |
| Apply changes to `.env` | `docker compose up -d` |
| Apply changes to `config/drop_workers.json` | `docker compose restart dewcatcher` |
| Update after pulling new code | `docker compose up -d --build` |
| Forget the username and password | `docker compose exec dewcatcher python -m app.cli reset-account` |
| Stop Dewcatcher | `docker compose stop` |

The miner, Daily Claimer and any drop workers run in their own containers and keep running when Dewcatcher stops, so turn them off on their pages first if you want everything off. Prefer `stop` to `docker compose down`: `down` also tries to remove the network that they use.

To back up, stop Dewcatcher and copy `data/`, `.env` if you have one, and any folders you keep elsewhere. `data/settings.key` decrypts the passwords saved on the Settings page, so keep that copy private.

### Moving from an existing FGC or Twitch miner

You can keep your existing logins by reusing their data folders.

1. Stop the old container. Two containers must never use the same folder at once.
2. Back up its folder.
3. For FGC, set `HOST_FGC_DATA_PATH` to the folder that was mounted at `/fgc/data`. For a miner, set `host_data_path` in `config/drop_workers.json`; there is a [complete Twitch example](#example-dungfutwitch-drops-miner).
4. If the old FGC container had settings such as accounts, `PUID` or `PGID`, put them in `config/fgc.env` as `KEY=value` lines before you start Dewcatcher. It imports them once.
5. Start Dewcatcher and run one store by hand to check that it is still signed in.

This brings over logins and, after the first run, the games FGC already claimed. Stores may still ask you to sign in again.

### Docker security model

- `socket-proxy` uses `tecnativa/docker-socket-proxy` with only `CONTAINERS`, `IMAGES`, `POST`, and `NETWORKS` enabled. All other API areas are explicitly denied, and the proxy publishes no host port.
- `docker_proxy` is an internal bridge network shared only by `dewcatcher` and `socket-proxy`. Workers and login containers attach only to `dewcatcher_net`, so they cannot reach the Docker API.
- Dewcatcher listens on port 8080 on every network address of the host, without HTTPS.
- FGC run containers and login containers expose no host ports and join `dewcatcher_net` only. Interactive login is reached exclusively through the FastAPI VNC WebSocket proxy.
- Login containers reuse the upstream FGC entrypoint (TurboVNC, noVNC, tini) and receive the saved FGC settings plus a fresh random `VNC_PASSWORD`; notification, scheduler, path, and Dewcatcher variables are never forwarded.
- Drop-worker containers attach only to `dewcatcher_net`. They get only the folders and host ports listed in `config/drop_workers.json`, which the UI can't change, and ports listen on `127.0.0.1` unless `host_ip` says otherwise. Dewcatcher doesn't give them the Docker socket. Miners that require access to the host Docker socket (for example some Kick fallback modes) will not work inside Dewcatcher by design.
- The miner container joins only `dewcatcher_net`, publishes no port, and sees only `data/miner`. It runs as `DEWCATCHER_UID:DEWCATCHER_GID` with a read-only root filesystem, no Linux capabilities, `no-new-privileges`, and no Docker socket. Its version is pinned.
- The Daily Claimer container has the same limits as the miner and sees only `data/daily-claimer`. Its seccomp profile is Docker's default plus the system calls that Chromium's own sandbox needs.
- The control plane runs as `DEWCATCHER_UID:DEWCATCHER_GID` with a read-only root filesystem, a noexec/nosuid `/tmp` tmpfs, all Linux capabilities dropped, Docker init enabled, and `no-new-privileges`. Uvicorn runs with `--no-server-header`.
- The control plane must run as a single instance: the run queue, profile locks, operator sessions, and rate-limit counters are process-local.

## Authentication and access control

Sign-in is on by default. The first visit creates the one account, and until then every other request is refused. The password is stored as a salted scrypt hash. Change it under **Settings → Sign-in**, which also signs out every other browser.

If you forget it, run `docker compose exec dewcatcher python -m app.cli reset-account` and open Dewcatcher right away to create a new account. Nothing else is lost.

`/api/*` (except health and the sign-in calls), `/docs`, `/redoc`, `/openapi.json` and the login windows need sign-in. The static page itself doesn't, so the browser can show the form.

- **Password in `.env` instead:** set `AUTH_USERNAME` and `AUTH_PASSWORD_HASH` (from `python -m app.cli hash-password`, in single quotes) or `AUTH_PASSWORD`. They replace the account made in the browser.
- **No sign-in at all:** set `AUTH_ENABLED=false`. Anyone who can open the address then controls Dewcatcher, so the Settings page is read-only.
- **Sessions** last `AUTH_OPERATOR_SESSION_TTL_SECONDS` (12 hours). The cookie is HttpOnly and SameSite=Lax, and only a hash of its token is stored. Set `AUTH_COOKIE_SECURE=true` when you serve Dewcatcher over HTTPS.
- **CSRF:** changes made with a session cookie need the header `X-Dewcatcher-CSRF: 1`. The web page adds it.

### Bearer API tokens

Set `AUTH_API_TOKEN` (or `AUTH_API_TOKEN_FILE`) to a random value of at least 16 characters. API clients send `Authorization: Bearer <token>`; the token is compared in constant time and is not accepted as a browser login. When authentication is disabled, API tokens and cookies are ignored.

```sh
curl -H "Authorization: Bearer $AUTH_API_TOKEN" \
  http://127.0.0.1:8080/api/stores
```

The FastAPI `/docs` UI can browse the schema with a browser session; to execute protected mutations from Swagger UI either use its **Authorize** button with the bearer token or use curl. Requests from browser sessions outside the Vue client need the CSRF header.

### VNC protection

The noVNC WebSocket at `/vnc/{session_id}/websockify` validates the operator session cookie or bearer token when auth is enabled. Unauthenticated connections are accepted only to close with code `4401` (`Authentication required`); existing session rejection codes (`4404`, `4409`, `4502`) remain unchanged. Rate-limited WebSockets close with `4429`.

### Rate limiting and headers

- Failed browser logins are throttled per client IP after `AUTH_LOGIN_RATE_LIMIT_ATTEMPTS` (default `5`) within `AUTH_LOGIN_RATE_LIMIT_WINDOW_SECONDS` (default `300`), returning `429` with `Retry-After`.
- API requests and VNC WebSocket handshakes are limited per client IP by a sliding window (`RATE_LIMIT_REQUESTS`, default `300`, per `RATE_LIMIT_WINDOW_SECONDS`, default `60`). `/api/health` is exempt. Set `RATE_LIMIT_ENABLED=false` to disable.
- Responses include a strict Content Security Policy (relaxed only for the bundled Swagger UI/ReDoc pages), `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Permissions-Policy`, COOP/CORP, `Cache-Control: no-store` on API responses, and `Strict-Transport-Security` on HTTPS requests. The `Server` header is removed.
- Set `ALLOWED_HOSTS` to a comma-separated list (for example `dewcatcher.example,localhost,127.0.0.1`) to enforce Trusted Host checking; the default `*` allows any Host header. Reverse proxy hostnames must be included if enabled.
- All limits are in-memory and single-instance; restarting the control plane clears them.

### Secret handling

- Sensitive settings use masked `SecretStr` values and are never included in settings representations. Secret-file variants (`AUTH_PASSWORD_FILE`, `AUTH_PASSWORD_HASH_FILE`, `AUTH_API_TOKEN_FILE`, `NTFY_TOKEN_FILE`, `DISCORD_WEBHOOK_URL_FILE`, `WEBHOOK_TOKEN_FILE`) are read at startup and override inline values. Missing or unreadable files fail startup.
- Startup fails if a plaintext `AUTH_PASSWORD` is shorter than 8 characters, `AUTH_PASSWORD_HASH` is invalid, or a configured API token is shorter than 16 characters. A plaintext `AUTH_PASSWORD` logs a warning recommending a hash; using an HTTPS `PUBLIC_URL` with `AUTH_COOKIE_SECURE=false` also logs a warning.
- Dewcatcher logs a warning when `config/fgc.env`, `config/drop_workers.json`, or configured secret files are readable by group/others; use `chmod 600` and keep `config/secrets/` private.
- Notification and authentication secrets are never forwarded to FGC, login, or drop-worker containers.

## Configuration

### Compose settings (`.env`)

All of these are optional, and everything in `.env` is passed to Dewcatcher. For notifications, a value saved on the Settings page takes priority.

| Variable | Default | Purpose |
| --- | --- | --- |
| `HOST_FGC_DATA_PATH` | `./data/fgc` | Absolute host path bind-mounted to `/fgc/data` in FGC containers. |
| `DEWCATCHER_UID` / `DEWCATCHER_GID` | `1000` / `1000` | UID/GID used by the Dewcatcher container for `./data` and `./logs`. |
| `SCHEDULER_TIMEZONE` | `UTC` | Default time zone of the claim schedule. The Stores page can change it. |
| `FGC_IMAGE` | `ghcr.io/p-adamiec/free-games-claimer-remaster:latest` | FGC image to run. |
| `FGC_AUTO_UPDATE` | `true` | Fetch the newest `FGC_IMAGE` before each scheduled run and remove the old one. If that fails, the run uses the image already there. |
| `DAILY_CLAIMER_IMAGE` | empty | Image of Daily Claimer. Without one, daily claims can't be turned on. |
| `DAILY_CLAIMER_PROXY` | empty | HTTP proxy for its browser, such as `http://gluetun:8888`. |
| `RUN_TIMEOUT_MINUTES_PER_STORE` | `30` | Stop a run after this many minutes for each store in it. |
| `HISTORY_RETENTION_DAYS` | `90` | Delete older runs, logs, logins, and sent notifications. `0` keeps them. Claimed games are always kept. |
| `SETTINGS_KEY_FILE` | `data/settings.key` | Key that encrypts secrets saved on the Settings page. Created on first use. |
| `NOTIFICATIONS_ENABLED` | `true` | Master switch for outbound notifications; `false` pauses delivery. |
| `PUBLIC_URL` | `http://127.0.0.1:8080` | Base URL used for links in notifications. |
| `NTFY_URL` / `NTFY_TOPIC` / `NTFY_TOKEN` | `https://ntfy.sh` / empty / empty | ntfy server, topic, and optional bearer token. Set `NTFY_TOPIC` to enable ntfy. |
| `DISCORD_WEBHOOK_URL` | empty | Discord webhook URL; set to enable Discord. |
| `WEBHOOK_URL` / `WEBHOOK_TOKEN` | empty / empty | Generic JSON webhook URL and optional bearer token; set `WEBHOOK_URL` to enable. |
| `NTFY_TOKEN_FILE` / `DISCORD_WEBHOOK_URL_FILE` / `WEBHOOK_TOKEN_FILE` | empty | Optional container paths to secret files; override inline values. |
| `NOTIFICATION_TIMEOUT_SECONDS` | `10` | Per-channel HTTP timeout in seconds. |
| `AUTH_ENABLED` | `true` | Ask for sign-in. |
| `AUTH_USERNAME` | `admin` | Username, only used with a password from `.env`. |
| `AUTH_PASSWORD_HASH` / `AUTH_PASSWORD` | empty | Password hash (preferred) or plain password. Without one, the account is created in the browser. |
| `AUTH_PASSWORD_HASH_FILE` / `AUTH_PASSWORD_FILE` | empty | Optional container paths to password/hash secret files; override inline values. |
| `AUTH_API_TOKEN` / `AUTH_API_TOKEN_FILE` | empty | Optional bearer API token (at least 16 characters) or its secret-file path. |
| `AUTH_OPERATOR_SESSION_TTL_SECONDS` | `43200` | Browser operator-session lifetime in seconds (minimum 60). |
| `AUTH_COOKIE_SECURE` | `false` | Mark the session cookie `Secure`; enable behind HTTPS. |
| `AUTH_LOGIN_RATE_LIMIT_ATTEMPTS` / `AUTH_LOGIN_RATE_LIMIT_WINDOW_SECONDS` | `5` / `300` | Failed-login throttle per client. |
| `RATE_LIMIT_ENABLED` / `RATE_LIMIT_REQUESTS` / `RATE_LIMIT_WINDOW_SECONDS` | `true` / `300` / `60` | General API/VNC per-client rate limit; `/api/health` is exempt. |
| `DEWCATCHER_IMAGE` | built locally | Published image to run instead of building one. |
| `COMPOSE_FILE` / `DOMAIN` | empty | Turn on HTTPS; see [Opening Dewcatcher from anywhere](#opening-dewcatcher-from-anywhere). |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` | Reverse proxies whose `X-Forwarded-For` is trusted. |
| `ALLOWED_HOSTS` | `*` | Comma-separated Trusted Host allowlist (e.g. `dewcatcher.example,localhost`); `*` allows all. |

### Backend settings

Settings use `pydantic-settings` and can be overridden with environment variables (or a local `.env`):

`APP_NAME`, `VERSION`, `DATA_DIR`, `LOGS_DIR`, `DATABASE_PATH`, `STATIC_DIR`, `FGC_ENV_FILE`, `FGC_IMAGE`, `FGC_CONTAINER_PREFIX`, `HOST_FGC_DATA_PATH`, `DEWCATCHER_NET_NAME`, `FGC_VNC_LOGIN_TIMEOUT` (default `15`), `FGC_LOGIN_READY_TIMEOUT_SECONDS` (default `20`), `AUTH_SESSION_TTL_SECONDS` (default `1800`, interactive store-login session TTL), `AUTH_SESSION_REAP_INTERVAL_SECONDS` (default `15`), `AUTH_SESSION_CLOSE_TIMEOUT_SECONDS` (default `10`), `VNC_CONNECT_TIMEOUT_SECONDS` (default `10`), `DROP_WORKERS_FILE` (default `config/drop_workers.json`), `DROP_WORKER_CONTAINER_PREFIX` (default `dewcatcher-drop`), `MINER_IMAGE` (default `ghcr.io/grubdrops/grubdrops:v2.6.0`), `MINER_CONTAINER_NAME` (default `dewcatcher-miner`), `DAILY_CLAIMER_CONTAINER_NAME` (default `dewcatcher-daily-claimer`), `NOTIFICATIONS_ENABLED` (default `true`), `NTFY_URL` (default `https://ntfy.sh`), `NTFY_TOPIC`, `NTFY_TOKEN`, `NTFY_TOKEN_FILE`, `DISCORD_WEBHOOK_URL`, `DISCORD_WEBHOOK_URL_FILE`, `WEBHOOK_URL`, `WEBHOOK_TOKEN`, `WEBHOOK_TOKEN_FILE`, `NOTIFICATION_TIMEOUT_SECONDS` (default `10`), `PUBLIC_URL` (default `http://127.0.0.1:8080`), `SCHEDULER_ENABLED` (default `true`), `SCHEDULER_TIMEZONE`, `CLAIM_SCHEDULE` (default `0 9 * * *`, until a schedule is saved), `FGC_AUTO_UPDATE`, `RUN_TIMEOUT_MINUTES_PER_STORE`, `HISTORY_RETENTION_DAYS`, `RECONCILE_ON_STARTUP` (default `true`), `DOCKER_API_VERSION` (default `1.44`), `DOCKER_TIMEOUT_SECONDS` (default `30`), `SSE_KEEPALIVE_SECONDS` (default `15`), and `DOCKER_HOST`.

Operator-authentication and hardening settings: `AUTH_ENABLED` (default `true`), `AUTH_USERNAME` (default `admin`), `AUTH_PASSWORD`, `AUTH_PASSWORD_FILE`, `AUTH_PASSWORD_HASH`, `AUTH_PASSWORD_HASH_FILE`, `AUTH_API_TOKEN`, `AUTH_API_TOKEN_FILE`, `AUTH_OPERATOR_SESSION_TTL_SECONDS` (default `43200`), `AUTH_COOKIE_SECURE` (default `false`), `AUTH_LOGIN_RATE_LIMIT_ATTEMPTS` (default `5`), `AUTH_LOGIN_RATE_LIMIT_WINDOW_SECONDS` (default `300`), `RATE_LIMIT_ENABLED` (default `true`), `RATE_LIMIT_REQUESTS` (default `300`), `RATE_LIMIT_WINDOW_SECONDS` (default `60`), and `ALLOWED_HOSTS` (default `*`). `AUTH_OPERATOR_SESSION_TTL_SECONDS` controls browser operator sessions; `AUTH_SESSION_TTL_SECONDS` controls FGC interactive login containers.

`docker-py` is initialized with an explicit API version (`1.44`) so it does not call the denied `GET /version` endpoint on the restricted socket proxy. Log streaming and container wait use a client with no read timeout because legitimate runs can stay quiet for minutes during VNC login waits.

### FGC options

Accounts and common options have fields on the [Settings page](#settings-page). Others go in **Other FGC options** there, one `KEY=value` per line. Only these are accepted:

- Prefixes: `STEAM_`, `EPIC_`, `FAB_`, `PRIME_`, `PG_`, `GOG_`, `MS_`, `MICROSOFT_`, `UBI_`, `UNITY_`, `AE_`, `ALIEXPRESS_`, `LEGACY_`, `LG_`, `FANATICAL_`, `ITCHIO_`, `INDIEGALA_`, `EG_`, `AMAZON_`
- Exact keys: `TZ`, `BROWSER_TIMEZONE`, `BROWSER_TIMEZONE_REFRESH`, `DEBUG`, `DEBUG_LIBS`, `DEBUG_SCREENSHOTS`, `DRYRUN`, `SHOW`, `WIDTH`, `HEIGHT`, `DEPTH`, `PUID`, `PGID`, `GP_UNKNOWN_STORES`

Everything else is refused, including notification settings, `VNC_*`, scheduler settings, store selection, reset flags, and arbitrary path overrides. Per run, Dewcatcher forces:

```text
STORES=<store_id>
SCHEDULER_HOURS=0
SCHEDULER_FIXED_TIMES=
VNC_LOGIN_TIMEOUT=15
RUN_ON_STARTUP=true
RUN_ONCE=false
RESET_DB_GAMES=false
NOTIFY_TEST=false
VNC_PASSWORD=<random per-container secret>
```

Login containers receive the same allowlisted base settings plus only a per-session random `VNC_PASSWORD`.

### Drop-worker configuration (`config/drop_workers.json`)

```json
{
  "workers": [
    {
      "id": "twitch-miner",
      "name": "Twitch Drops Miner",
      "platform": "twitch",
      "image": "rangermix/twitch-drops-miner:latest",
      "host_data_path": "/absolute/host/path/drop-workers/twitch",
      "data_mount_path": "/app/data",
      "internal_ui_port": 8080,
      "environment": {"TZ": "UTC"},
      "command": null,
      "stop_timeout": 30,
      "init": true,
      "shm_size": "256m"
    }
  ]
}
```

| Field | Default | Purpose |
| --- | --- | --- |
| `id` | required | Lowercase worker ID (`[a-z0-9][a-z0-9_-]{0,63}`); container is `dewcatcher-drop-<id>`. |
| `name` | required | Display name. |
| `platform` | required | `twitch` or `kick`. |
| `image` | required | Container image; pulled on demand. |
| `host_data_path` | required | Absolute host directory bind-mounted into the worker. |
| `data_mount_path` | `/data` | Absolute mount path inside the worker. |
| `extra_mounts` | `[]` | More host folders, as `{"host_path", "container_path", "read_only"}`. Both paths are absolute; `read_only` defaults to `false`. |
| `ports` | `[]` | TCP ports to publish, as `{"container_port", "host_port", "host_ip"}`. `host_ip` defaults to `127.0.0.1`. |
| `internal_ui_port` | `null` | Container port of the miner's web page. If `ports` also publishes it, the Drop workers page links to it. |
| `environment` | `{}` | Environment variables passed to the worker. |
| `command` | `null` | Optional command override as an argv list. |
| `stop_timeout` | `30` | Graceful stop timeout in seconds (`1`–`600`). |
| `init` | `true` | Enable Docker's init process for signal/reaping handling. |
| `shm_size` | `null` | Optional shared-memory size, e.g. `256m` or a byte count. |

Worker definitions are validated strictly at startup; unknown fields, duplicate IDs, invalid platforms, relative paths, malformed sizes, two folders on one container path, and reused host ports fail startup. Each definition is synced into the `drop_workers` table, and removing a worker from the config deletes its row and container during startup reconciliation. Containers are persistent and reused across `stop`/`start`/`restart` until their configuration changes; then the next start, or Dewcatcher startup for a worker that should be running, removes the container and creates a new one. Containers from Dewcatcher versions without this check are recreated once. Mounted folders are kept, but anything a miner wrote elsewhere in its container is lost. On startup, workers with `desired_state = running` are restarted or adopted if running, and workers with `desired_state = stopped` are stopped; there is no continuous background auto-restart loop.

#### Example: `dungfu/twitch-drops-miner`

```json
{
  "id": "twitch-miner",
  "name": "Twitch Drops Miner",
  "platform": "twitch",
  "image": "dungfu/twitch-drops-miner:latest",
  "host_data_path": "/absolute/host/path/tdm-config",
  "data_mount_path": "/TwitchDropsMiner/config",
  "extra_mounts": [
    {"host_path": "/absolute/host/path/tdm-cache", "container_path": "/TwitchDropsMiner/cache"}
  ],
  "ports": [{"container_port": 5800, "host_port": 5800}],
  "internal_ui_port": 5800,
  "environment": {"TZ": "Europe/Warsaw", "USER_ID": "1000", "GROUP_ID": "1000"}
}
```

Create both folders first and make them writable by that user. Stop any other copy of the miner that uses the same folders or port.

This image's web page has no password by default. To open it from another computer, use an SSH tunnel (`ssh -L 5800:127.0.0.1:5800 your-server`) and visit `http://localhost:5800`. Setting `host_ip` to the server's LAN address, or `0.0.0.0` for every address, exposes it to that network. Docker's published ports can bypass host firewalls such as `ufw`.

## Interactive login and VNC proxy

1. `POST /api/stores/{store_id}/login` locks the store's browser profile, records a `starting` auth session with a 30-minute expiry, and starts a login container using the FGC image and default upstream entrypoint with a direct Chrome command against the store's persistent FGC profile (`/fgc/data/browser/<profile>`). Once the internal noVNC/websockify port (`7080`) accepts connections on `dewcatcher_net`, the session becomes `active` and the response includes `websockify_path` and the per-session `vnc_password`.
2. noVNC clients connect to `WS /vnc/{session_id}/websockify` (echoing the `binary` subprotocol when requested). FastAPI verifies the session is active and unexpired, resolves the container IP on `dewcatcher_net` via Docker inspect, opens a WebSocket to `ws://<container-ip>:7080/websockify`, and forwards binary/text frames in both directions. Rejections close with `4404` (unknown session), `4409` (inactive/expired/closed), or `4502` (container or upstream unavailable).
3. `DELETE /api/auth-sessions/{session_id}` marks the session `closing`, stops the container with a 10-second timeout (the login script traps `SIGTERM`, closes Chrome with `SIGHUP` so that it saves its newest cookies, waits up to ~9 seconds, then force-kills), force-removes the container, clears `stores.needs_auth`, marks the session `closed`, releases the profile, and queues a `post_login` verification run, or reuses a queued run that covers the store. The response includes `verification_run_id`. Closing an already ended session is idempotent and returns `verification_run_id: null`. If stopping/removing fails, the session is marked `failed`, `needs_auth` is left unchanged, no verification run is started, and the lock is released.
4. A background reaper runs every 15 seconds and expires `starting`/`active` sessions past `expires_at`: it stops/removes the container, releases the browser profile, and marks the session `expired` without clearing `needs_auth` or starting a verification run.
5. On startup reconciliation, `starting`/`active`/`closing` sessions are marked `failed` and orphaned `dewcatcher.kind=login` containers are removed. Active sessions surviving on shutdown are stopped, removed, and marked `failed`.

## Notifications

Notifications are configured on the **Settings** page or through Dewcatcher environment variables; they are never forwarded to FGC, login, or drop-worker containers.

### Settings page

`GET`/`PATCH /api/settings/notifications`, `/api/settings/fgc`, and `/api/settings/drop-workers` back the Settings page. For notifications, environment variables are the defaults and a saved value takes priority. Notification changes apply immediately, FGC changes from the next run or login, and drop-worker changes when the worker is next started or restarted. In a `PATCH`, omitted fields stay unchanged, `""` clears a value, and `null` drops the saved value so the environment default applies again.

- Changes need sign-in to be on; otherwise the page is read-only and `PATCH` returns `403`.
- The Discord webhook URL, generic webhook URL, both tokens, and all store passwords and 2FA keys are write-only in the API and encrypted in SQLite with the key in `SETTINGS_KEY_FILE`.
- **Back up the key along with the database, but store it separately.** Without the key, saved secrets are ignored (the environment default applies) and must be entered again.
- FGC variables without a field of their own (for example `PUID`, `EG_OTP_CODES`, or `AE_MIN_COINS`) go in **Other FGC options**. They are encrypted too, so the page only shows their names.
- Saved accounts are passed to FGC containers as environment variables, so anyone with Docker access on the host can read them while a container exists.
- In Compose, `./config` is read-only, so to keep the key under `config/secrets/` create it yourself first with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` and set `SETTINGS_KEY_FILE=/app/config/secrets/settings.key`.

### Channels and events

| Channel | Enabled when | Payload |
| --- | --- | --- |
| ntfy | `NTFY_TOPIC` is set | JSON POST to `NTFY_URL` with `topic`, `title`, `message`, `priority`, and optional `click` link; `NTFY_TOKEN` adds `Authorization: Bearer …`. |
| Discord | `DISCORD_WEBHOOK_URL` is set | JSON POST with `username: "Dewcatcher"` and `content` (title, message, link; truncated to fit Discord's limit). |
| Webhook | `WEBHOOK_URL` is set | JSON POST `{event, title, message, store_id, run_id, link, timestamp}`; `WEBHOOK_TOKEN` adds `Authorization: Bearer …`. |

Events:

- `claims`: sent once per run when new deduplicated items are claimed. Individual claimed items are marked `notified_at` only when at least one channel accepts the notification. If notifications are disabled/unconfigured or every channel fails, `notified_at` stays empty.
- `run_failed`: sent for failed runs with the run error message.
- `auth_required`: sent only when a store transitions from not needing login to needing login; repeated `needs_auth` runs do not resend it.
- `drops`: the miner claimed one or more drops; codes are never included.
- `miner_login`: a miner account must sign in again, or must be linked to a game account.
- `miner_down`: the miner didn't answer three checks in a row (about three minutes), or answers again; also sent when a drop worker stops unexpectedly.
- `test`: sent by `POST /api/notifications/test` to verify configuration.

Delivery behavior:

- Each channel is attempted independently; a failure on one channel is recorded and does not stop other channels or affect the run.
- Every attempt is persisted in `notification_deliveries` with `sent`/`failed` status, optional error, event, channel, store, run, title, message, and timestamp.
- Notifications are dispatched after the run is finalized and its browser profiles are released, so a slow notification endpoint can't block a new run of the same stores.
- Cancelled runs, and runs interrupted by a Dewcatcher shutdown, do not send failure notifications.
- Setting `NOTIFICATIONS_ENABLED=false` makes all event dispatch a no-op and disables test sends with `400`. With no configured channels, test sends also return `400`.
- `PUBLIC_URL` is used to build links back to the relevant UI view (`?view=claims&store=…`, `?view=runs&run=…`, or `?login=…` for interactive login).
- `NTFY_TOKEN`, `DISCORD_WEBHOOK_URL`, and `WEBHOOK_TOKEN` may be supplied inline or via `NTFY_TOKEN_FILE`, `DISCORD_WEBHOOK_URL_FILE`, and `WEBHOOK_TOKEN_FILE`; secret files override inline values and are read only at startup.

## Management UI

The Vue 3 UI is built into the container image and served by FastAPI at `/`. The first visit asks you to create the account. After that the page shows a **Sign in** screen until signed in, displays the signed-in operator with a sign-out link in the header, and returns to sign-in automatically when an API call reports `401`:

- **Overview**: whether free games and drops are on and what happens next, stores needing login, open logins, recent runs and claims, and notification status.
- **Stores**: on/off switches, the shared schedule, running one or all enabled stores, and interactive login buttons.
- **Runs**: filterable/paginated run history with live and replayed SSE logs in a modal, results per store, and cancelling.
- **Claims**: filterable/paginated claim history with server-side store and notification-state filters and links to run logs.
- **Settings**: notifications, a test message and what was sent; store accounts and FGC options; and your password.
- **Miner**: turning the miner on and off, Twitch and Kick accounts with live progress, the list of games, and claimed drops.
- **Drop workers** (only when some are configured): live worker status, uptime, memory, error details, and start/stop/restart controls, a link to the miner's own web page, and a note when a restart is needed to apply settings.

URL query parameters support deep links: `?view=<view>`, `?view=claims&store=<store_id>`, `?view=runs&run=<run_id>`, and `?login=<store_id>` (opens an active login session or starts one). Deep links are applied after sign-in when authentication is enabled. The in-app noVNC viewer connects to `/vnc/{session_id}/websockify` with the session password and offers **Finish login & verify** to flush cookies and queue the verification run.

## API

List endpoints return `{ "items": [...], "total": n, "limit": n, "offset": n }`.

Requests need either the `dewcatcher_session` cookie (browser) or `Authorization: Bearer <AUTH_API_TOKEN>` (API). Cookie-authenticated `POST`/`PATCH`/`PUT`/`DELETE` API calls also require `X-Dewcatcher-CSRF: 1`. Unauthenticated protected requests return `401` with `WWW-Authenticate: Bearer`; missing/invalid CSRF returns `403`; rate limits return `429` with `Retry-After`.

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/api/health` | Service, database, and scheduler status (public). |
| `GET` | `/api/auth/status` | Auth enablement, current authentication state, username, method, session expiry, and CSRF header name (public). |
| `POST` | `/api/auth/setup` | Create the account from `{username, password}` on the first visit, and sign in (public; `409` when there already is one). |
| `POST` | `/api/auth/password` | Change the password with `{current_password, new_password}` and end all other sessions. |
| `POST` | `/api/auth/login` | Exchange `{username, password}` for an HttpOnly session cookie (public; `400` when auth is disabled, `401` invalid credentials, `429` throttled). |
| `POST` | `/api/auth/logout` | Revoke the current session cookie and clear it; cookie-authenticated calls require the CSRF header. |
| `GET` | `/api/stores` | List stores (`limit`, `offset`). |
| `GET` | `/api/stores/{store_id}` | Get one store. |
| `PATCH` | `/api/stores/{store_id}` | Update `enabled`. |
| `POST` | `/api/stores/{store_id}/run` | Queue a run of one store (`202`); `409` if a queued or active run already covers it. |
| `POST` | `/api/stores/{store_id}/login` | Start an interactive login session (`201`), optionally with `{width, height}` for the remote screen; `404`, `409` if busy, `502` if startup fails, `503` on Docker failure. |
| `GET` | `/api/auth-sessions` | List auth sessions; filters `store_id`, `status`; paginated. |
| `GET` | `/api/auth-sessions/{session_id}` | Get one auth session (includes `vnc_password` while active). |
| `DELETE` | `/api/auth-sessions/{session_id}` | Close a login session, flush cookies, clear `needs_auth`, and trigger `post_login` verification. |
| `WS` | `/vnc/{session_id}/websockify` | Proxy a noVNC WebSocket to the login container. |
| `GET` / `PATCH` | `/api/schedule` | Read or change the shared schedule: `cron` (empty turns it off) and `timezone`. |
| `POST` | `/api/runs` | Queue a run of `store_ids`, or of every enabled store when omitted (`202`); `409` if already covered. |
| `POST` | `/api/runs/{run_id}/cancel` | Cancel a queued or active run; `409` if it has finished. |
| `GET` | `/api/runs` | List runs; filters `store_id`, `status`; paginated. |
| `GET` | `/api/runs/{run_id}` | Get one run. |
| `GET` | `/api/runs/{run_id}/logs` | SSE log stream; supports `Last-Event-ID` header and `?after=<seq>` query. |
| `GET` | `/api/claimed-items` | List deduplicated claimed items; filters `store_id`, `run_id`, `notified` (`true`/`false`); paginated. |
| `GET` | `/api/miner` | Miner status, accounts, games, and latest drops. |
| `POST` | `/api/miner/start`, `/api/miner/stop` | Turn the miner on or off. |
| `POST` | `/api/miner/twitch/code` | Get a Twitch sign-in code, for a new account or `account_id`. |
| `GET` | `/api/miner/twitch/code/{account_id}` | Whether that code was used. |
| `POST` | `/api/miner/twitch/import` | Sign in with a base64-encoded `cookies.jar` from TwitchDropsMiner. |
| `POST` | `/api/miner/kick/cookies` | Sign in to Kick with the text of a `cookies.txt`. |
| `PATCH`, `DELETE` | `/api/miner/accounts/{account_id}` | Pause or resume, or remove, an account. |
| `GET` | `/api/miner/games/search` | Find games by name (`q`). |
| `POST`, `PUT` | `/api/miner/games` | Add a game, or replace the ordered list. |
| `GET` | `/api/drop-workers` | List configured drop workers with live Docker status; filters `platform`, `status`; paginated. |
| `GET` | `/api/drop-workers/{worker_id}` | Get one drop worker with live Docker status. |
| `POST` | `/api/drop-workers/{worker_id}/start` | Create/adopt and start a worker; persists `desired_state = running`. |
| `POST` | `/api/drop-workers/{worker_id}/stop` | Gracefully stop a worker; persists `desired_state = stopped`. |
| `POST` | `/api/drop-workers/{worker_id}/restart` | Stop then start a worker. |
| `GET` | `/api/notifications/status` | Notification enablement, configured channels, and supported events. |
| `GET` | `/api/notifications/deliveries` | List notification delivery attempts; filters `event`, `channel`, `status` (`sent`/`failed`); paginated. |
| `POST` | `/api/notifications/test` | Send a test notification to all configured channels; returns per-channel results (`400` if disabled or unconfigured). |

### Run behavior

- A run starts as `queued`, becomes `running`, and finishes as one of `succeeded`, `needs_auth`, `failed`, or `cancelled`. Each store in it has its own status.
- Runs go one at a time, in order. A run waits while a login has one of its browser profiles open. A scheduled run is skipped if the previous one hasn't finished.
- A run that reaches its time limit is stopped and marked `failed`. After a timeout or a cancel, games already claimed are still recorded.
- Weekdays in a custom schedule must be names, such as `0 9 * * mon-fri`.
- Nonzero container exit or infrastructure errors produce `failed`. Otherwise auth signals produce `needs_auth` (and set the store's `needs_auth` flag), soft crash signals produce `failed`, and a clean run produces `succeeded`. A store that finishes cleanly clears its `needs_auth` flag.
- The runner streams logs with incremental UTF-8 decoding, strips ANSI escapes, appends to `logs/runs/<run_id>.log` with flush, publishes lines to SSE subscribers, then flushes/fsyncs/closes the file before force-removing the container.
- After the container exits, Dewcatcher copies FGC's `fgc.db` out of it and records the claims. It never reads the redemption codes. Claims from before the run are added without a notification. If the file can't be read, claims are taken from the log.
- Claimed items are inserted with `ON CONFLICT (store_id, title) DO NOTHING`; duplicates within or across runs are not new claims.
- After finalization, new claims, failed runs, and `needs_auth` transitions dispatch notifications. Notification failures are recorded but never change run status.
- SSE log events use the default event name with `id: <seq>` and `data: {"line": "..."}`. The stream ends with `event: end` and `data: {}`; idle streams emit `: keepalive` comments every 15 seconds.

### Drop-worker status behavior

- Stored `status` is `stopped`, `starting`, `running`, `stopping`, or `failed`; `desired_state` is `running` or `stopped`.
- Live fields are resolved from Docker inspect/stats on list/get/action and synced back when the container is missing, unexpectedly exited, or externally started: `docker_status`, `running`, `exit_code`, `uptime_seconds`, `memory_usage_bytes`, and `memory_limit_bytes`.
- When Docker cannot be inspected, the request still succeeds and reports `docker_status: "unavailable"` with `running: false`; last known stored status is kept.
- Action failures mark the worker `failed`, store `last_error`, and return `503`; a later `start` recovers. Unexpected container exit is detected on the next read (`failed` with `Container exited with code <n>`).
- Docker containers are named `dewcatcher-drop-<id>` and labeled `dewcatcher.managed=true`, `dewcatcher.kind=drop_worker`, `dewcatcher.worker_id`, `dewcatcher.platform`, and `dewcatcher.config_hash`.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). To report a security problem, see [SECURITY.md](SECURITY.md).

## License

Dewcatcher is licensed under the [GNU Affero General Public License v3.0](LICENSE).
