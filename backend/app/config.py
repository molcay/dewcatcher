from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.security import is_valid_password_hash

APP_DIR = Path(__file__).resolve().parent

# The upstream FGC entrypoint starts noVNC/websockify on this internal port.
FGC_NOVNC_PORT = 7080

# FGC settings that may be forwarded from config/fgc.env. Everything else is dropped:
# notification variables, VNC settings, scheduler controls, data paths, and reset flags
# are owned by the control plane.
_FGC_ENV_PREFIXES = (
    "STEAM_",
    "EPIC_",
    "FAB_",
    "PRIME_",
    "PG_",
    "GOG_",
    "MS_",
    "MICROSOFT_",
    "UBI_",
    "UNITY_",
    "AE_",
    "ALIEXPRESS_",
    "LEGACY_",
    "LG_",
    "FANATICAL_",
    "ITCHIO_",
    "INDIEGALA_",
    "EG_",
    "AMAZON_",
)
_FGC_ENV_KEYS = frozenset(
    {
        "TZ",
        "BROWSER_TIMEZONE",
        "BROWSER_TIMEZONE_REFRESH",
        "DEBUG",
        "DEBUG_LIBS",
        "DEBUG_SCREENSHOTS",
        "DRYRUN",
        "SHOW",
        "WIDTH",
        "HEIGHT",
        "DEPTH",
        "PUID",
        "PGID",
        "GP_UNKNOWN_STORES",
    }
)

_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def is_allowed_fgc_env_key(key: str) -> bool:
    """Return whether an FGC environment variable may be forwarded from fgc.env."""
    return key in _FGC_ENV_KEYS or key.startswith(_FGC_ENV_PREFIXES)


def _parse_env_value(raw: str) -> str:
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        quote = value[0]
        inner = value[1:-1]
        if quote == '"':
            inner = (
                inner.replace("\\n", "\n")
                .replace("\\r", "\r")
                .replace("\\t", "\t")
                .replace('\\"', '"')
                .replace("\\\\", "\\")
            )
        return inner
    return re.split(r"\s+#", value, maxsplit=1)[0].rstrip()


def parse_env_text(text: str) -> dict[str, str]:
    """Parse simple KEY=VALUE lines without executing interpolation."""
    values: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        if "=" not in line:
            continue
        key, raw_value = line.split("=", 1)
        key = key.strip()
        if not _ENV_KEY_RE.match(key):
            continue
        values[key] = _parse_env_value(raw_value)
    return values


def format_env_text(values: Mapping[str, str]) -> str:
    """Write values so that ``parse_env_text`` reads the same ones back."""
    lines = []
    for key, value in values.items():
        if "\n" in value or "\r" in value:
            escaped = value.replace("\r", "\\r").replace("\n", "\\n")
            lines.append(f'{key}="{escaped}"')
        else:
            lines.append(f"{key}='{value}'")
    return "\n".join(lines)


def parse_env_file(path: Path) -> dict[str, str]:
    return parse_env_text(path.read_text(encoding="utf-8")) if path.is_file() else {}


def load_fgc_env(path: Path) -> dict[str, str]:
    """Load only allowlisted FGC credentials and store settings from disk."""
    return {
        key: value for key, value in parse_env_file(path).items() if is_allowed_fgc_env_key(key)
    }


def build_fgc_run_env(
    store_ids: Sequence[str],
    base_env: dict[str, str],
    *,
    vnc_login_timeout: int,
    vnc_password: str,
) -> dict[str, str]:
    """Combine allowlisted FGC settings with control-plane-owned run settings."""
    env = dict(base_env)
    env.update(
        {
            "STORES": ",".join(store_ids),
            "SCHEDULER_HOURS": "0",
            "SCHEDULER_FIXED_TIMES": "",
            "VNC_LOGIN_TIMEOUT": str(vnc_login_timeout),
            "RUN_ON_STARTUP": "true",
            "RUN_ONCE": "false",
            "RESET_DB_GAMES": "false",
            "NOTIFY_TEST": "false",
            "VNC_PASSWORD": vnc_password,
        }
    )
    return env


def build_login_env(
    base_env: dict[str, str],
    *,
    vnc_password: str,
    screen: tuple[int, int] | None = None,
) -> dict[str, str]:
    """Combine allowlisted FGC settings with login-container-owned VNC credentials."""
    env = dict(base_env)
    env["VNC_PASSWORD"] = vnc_password
    if screen is not None:
        env["WIDTH"], env["HEIGHT"] = (str(size) for size in screen)
    return env


def _normalize_http_url(value: str) -> str:
    normalized = value.strip()
    if normalized and not normalized.startswith(("http://", "https://")):
        raise ValueError("URL must start with http:// or https://")
    return normalized.rstrip("/")


def _read_secret_file(path_text: str, label: str) -> str:
    path = Path(path_text)
    try:
        return path.read_text(encoding="utf-8").rstrip("\r\n")
    except OSError:
        raise ValueError(f"Could not read {label} secret file: {path}") from None


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        env_ignore_empty=True,
    )

    app_name: str = "Dewcatcher"
    version: str = "0.1.0"

    data_dir: Path = Path("data")
    logs_dir: Path = Path("logs")
    database_path: Path | None = None
    static_dir: Path = APP_DIR / "static"
    settings_key_file: Path | None = None

    fgc_env_file: Path = Path("config/fgc.env")
    fgc_image: str = "ghcr.io/p-adamiec/free-games-claimer-remaster:latest"
    fgc_container_prefix: str = "dewcatcher-fgc"
    # Empty means a folder inside our own data folder.
    host_fgc_data_path: str = ""
    dewcatcher_net_name: str = "dewcatcher_net"
    fgc_vnc_login_timeout: int = 15
    fgc_auto_update: bool = True
    run_timeout_minutes_per_store: float = Field(default=30.0, gt=0)
    # Runs, logs, logins, and deliveries older than this are deleted. 0 keeps them forever.
    history_retention_days: int = Field(default=90, ge=0)
    fgc_login_ready_timeout_seconds: float = Field(default=20.0, gt=0)

    auth_session_ttl_seconds: int = Field(default=1800, gt=0)
    auth_session_reap_interval_seconds: float = Field(default=15.0, gt=0)
    auth_session_close_timeout_seconds: int = Field(default=10, ge=1)
    vnc_connect_timeout_seconds: float = Field(default=10.0, gt=0)

    drop_workers_file: Path = Path("config/drop_workers.json")
    drop_worker_container_prefix: str = "dewcatcher-drop"
    # Pinned on purpose: Dewcatcher uses the miner's API, which has no compatibility promise.
    miner_image: str = "ghcr.io/grubdrops/grubdrops:v2.6.0"
    miner_container_name: str = "dewcatcher-miner"
    # Turned on and off from the Miner page.
    miner_enabled: bool = False

    # Runs Daily Claimer. Turned on and off from the Daily page.
    daily_claimer_image: str = ""
    daily_claimer_container_name: str = "dewcatcher-daily-claimer"
    # An HTTP proxy for its browser, such as http://gluetun:8888. Nothing else uses it.
    daily_claimer_proxy: str = ""
    daily_claimer_enabled: bool = False

    notifications_enabled: bool = True
    ntfy_url: str = "https://ntfy.sh"
    ntfy_topic: str = ""
    ntfy_token: SecretStr = SecretStr("")
    ntfy_token_file: str = ""
    discord_webhook_url: SecretStr = SecretStr("")
    discord_webhook_url_file: str = ""
    webhook_url: str = ""
    webhook_token: SecretStr = SecretStr("")
    webhook_token_file: str = ""
    notification_timeout_seconds: float = Field(default=10.0, gt=0)
    public_url: str = "http://127.0.0.1:8080"

    # Without a password here, the account is created in the browser.
    auth_enabled: bool = True
    auth_username: str = "admin"
    auth_password: SecretStr = SecretStr("")
    auth_password_file: str = ""
    auth_password_hash: SecretStr = SecretStr("")
    auth_password_hash_file: str = ""
    auth_api_token: SecretStr = SecretStr("")
    auth_api_token_file: str = ""
    auth_operator_session_ttl_seconds: int = Field(default=43200, ge=60)
    auth_cookie_secure: bool = False
    auth_login_rate_limit_attempts: int = Field(default=5, ge=1)
    auth_login_rate_limit_window_seconds: float = Field(default=300.0, gt=0)

    rate_limit_enabled: bool = True
    rate_limit_requests: int = Field(default=300, ge=1)
    rate_limit_window_seconds: float = Field(default=60.0, gt=0)
    allowed_hosts: str = "*"

    scheduler_enabled: bool = True
    scheduler_timezone: str = "UTC"
    claim_schedule: str = "0 9 * * *"
    reconcile_on_startup: bool = True

    docker_api_version: str = "1.44"
    docker_timeout_seconds: int = 30

    sse_keepalive_seconds: float = 15.0

    @field_validator("settings_key_file", mode="before")
    @classmethod
    def empty_settings_key_file(cls, value: object) -> object:
        return None if value == "" else value

    @field_validator("scheduler_timezone")
    @classmethod
    def validate_scheduler_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except Exception as exc:  # ZoneInfoNotFoundError / ValueError
            raise ValueError(f"Unknown scheduler timezone: {value}") from exc
        return value

    @field_validator("ntfy_url", "webhook_url", "public_url")
    @classmethod
    def validate_http_url(cls, value: str) -> str:
        return _normalize_http_url(value)

    @field_validator("discord_webhook_url")
    @classmethod
    def validate_discord_webhook_url(cls, value: SecretStr) -> SecretStr:
        return SecretStr(_normalize_http_url(value.get_secret_value()))

    @field_validator("ntfy_topic", "daily_claimer_image", "daily_claimer_proxy")
    @classmethod
    def strip_optional_string(cls, value: str) -> str:
        return value.strip()

    @field_validator(
        "ntfy_token",
        "webhook_token",
        "auth_password_hash",
        "auth_api_token",
    )
    @classmethod
    def strip_optional_secret(cls, value: SecretStr) -> SecretStr:
        return SecretStr(value.get_secret_value().strip())

    @model_validator(mode="after")
    def resolve_secret_files_and_validate_auth(self) -> Settings:
        if self.auth_password_file:
            self.auth_password = SecretStr(
                _read_secret_file(self.auth_password_file, "AUTH_PASSWORD")
            )
        if self.auth_password_hash_file:
            self.auth_password_hash = SecretStr(
                _read_secret_file(self.auth_password_hash_file, "AUTH_PASSWORD_HASH").strip()
            )
        if self.auth_api_token_file:
            self.auth_api_token = SecretStr(
                _read_secret_file(self.auth_api_token_file, "AUTH_API_TOKEN").strip()
            )
        if self.ntfy_token_file:
            self.ntfy_token = SecretStr(
                _read_secret_file(self.ntfy_token_file, "NTFY_TOKEN").strip()
            )
        if self.webhook_token_file:
            self.webhook_token = SecretStr(
                _read_secret_file(self.webhook_token_file, "WEBHOOK_TOKEN").strip()
            )
        if self.discord_webhook_url_file:
            self.discord_webhook_url = SecretStr(
                _normalize_http_url(
                    _read_secret_file(
                        self.discord_webhook_url_file,
                        "DISCORD_WEBHOOK_URL",
                    )
                )
            )

        self.auth_username = self.auth_username.strip()
        if self.auth_enabled:
            if not self.auth_username:
                raise ValueError("AUTH_USERNAME must not be empty when AUTH_ENABLED=true")
            password = self.auth_password.get_secret_value()
            password_hash = self.auth_password_hash.get_secret_value()
            if password_hash and not is_valid_password_hash(password_hash):
                raise ValueError("AUTH_PASSWORD_HASH is not a valid scrypt password hash")
            if password and not password_hash and len(password) < 8:
                raise ValueError("AUTH_PASSWORD must be at least 8 characters")
            api_token = self.auth_api_token.get_secret_value()
            if api_token and len(api_token) < 16:
                raise ValueError("AUTH_API_TOKEN must be at least 16 characters")
        return self

    @property
    def auth_password_configured(self) -> bool:
        return bool(
            self.auth_password.get_secret_value() or self.auth_password_hash.get_secret_value()
        )

    @property
    def allowed_hosts_list(self) -> list[str]:
        hosts = [item.strip() for item in self.allowed_hosts.split(",") if item.strip()]
        if not hosts or "*" in hosts:
            return ["*"]
        return list(dict.fromkeys(hosts))

    @property
    def db_path(self) -> Path:
        if self.database_path is not None:
            return self.database_path
        return self.data_dir / "dewcatcher.db"

    @property
    def miner_password_path(self) -> Path:
        return self.data_dir / "miner-password"

    @property
    def daily_claimer_account_path(self) -> Path:
        return self.data_dir / "daily-claimer-account"

    @property
    def settings_key_path(self) -> Path:
        """Key that encrypts secrets saved from the UI. Created on first use."""
        return self.settings_key_file or self.data_dir / "settings.key"

    @property
    def runs_log_dir(self) -> Path:
        return self.logs_dir / "runs"

    def ensure_directories(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.runs_log_dir.mkdir(parents=True, exist_ok=True)

    def validate_host_fgc_data_path(self) -> str:
        value = self.host_fgc_data_path.strip()
        if not value:
            raise ValueError("HOST_FGC_DATA_PATH is not configured")
        if not Path(value).is_absolute():
            raise ValueError(f"HOST_FGC_DATA_PATH must be an absolute path: {value}")
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()
