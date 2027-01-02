from __future__ import annotations

import asyncio
import base64
import logging
import os
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

import httpx
from cryptography.fernet import Fernet, InvalidToken
from pydantic import SecretStr

from app.config import (
    Settings,
    format_env_text,
    is_allowed_fgc_env_key,
    load_fgc_env,
    parse_env_text,
)
from app.db import Database, utc_now_iso
from app.services.schedule import parse_cron

logger = logging.getLogger(__name__)

MAX_VALUE_LENGTH = 2048
MAX_ENV_LENGTH = 20_000

SettingKind = Literal[
    "bool", "text", "password", "token", "url", "otp", "timezone", "seconds", "cron", "env"
]


class InvalidSettingError(ValueError):
    """A submitted value was rejected. The message never contains the value."""


class SettingsKeyError(RuntimeError):
    """The encryption key file cannot be read, created, or used."""


class SettingsSourceError(RuntimeError):
    """The FGC environment file cannot be read."""


@dataclass(frozen=True, slots=True)
class SettingField:
    key: str
    label: str
    kind: SettingKind
    # Secret values are encrypted at rest and never returned by the API.
    secret: bool = False
    # Private values are only returned while sign-in is on.
    private: bool = False
    required: bool = False
    # What applies when neither the UI nor the environment sets a value (bool fields).
    fallback: bool = False
    # Older name of the same FGC variable, superseded by a saved value.
    legacy_key: str | None = None
    # Shown in front of the label in error messages.
    group: str | None = None


@dataclass(frozen=True, slots=True)
class SettingSection:
    id: str
    title: str
    fields: tuple[SettingField, ...]


def _by_key(fields: tuple[SettingField, ...]) -> dict[str, SettingField]:
    return {field.key: field for field in fields}


NOTIFICATION_FIELDS = _by_key(
    (
        SettingField("notifications_enabled", "Send notifications", "bool", fallback=True),
        SettingField("public_url", "Dewcatcher address", "url"),
        SettingField("ntfy_url", "ntfy server", "url", required=True),
        # Knowing a public ntfy topic is enough to read its messages.
        SettingField("ntfy_topic", "ntfy topic", "text", private=True),
        SettingField("ntfy_token", "ntfy token", "token", secret=True),
        SettingField("discord_webhook_url", "Discord webhook URL", "url", secret=True),
        # Generic webhook URLs often carry a credential in the path or query.
        SettingField("webhook_url", "Webhook URL", "url", secret=True),
        SettingField("webhook_token", "Webhook token", "token", secret=True),
    )
)


SCHEDULE_FIELDS = _by_key(
    (
        # Empty means the claimers only run by hand.
        SettingField("claim_schedule", "Schedule", "cron"),
        SettingField("scheduler_timezone", "Time zone", "timezone", required=True),
    )
)


MINER_FIELDS = _by_key((SettingField("miner_enabled", "Drops miner", "bool"),))


DAILY_CLAIMER_FIELDS = _by_key((SettingField("daily_claimer_enabled", "Daily claims", "bool"),))


def _account(
    prefix: str,
    *,
    login: str = "EMAIL",
    otp: bool = False,
    legacy_otp: bool = False,
) -> tuple[SettingField, ...]:
    label = "Username" if login == "USERNAME" else "Email"
    fields = [
        SettingField(f"{prefix}_{login}", label, "text", private=True),
        SettingField(f"{prefix}_PASSWORD", "Password", "password", secret=True),
    ]
    if otp:
        fields.append(
            SettingField(
                f"{prefix}_OTP_KEY",
                "2FA key",
                "otp",
                secret=True,
                legacy_key=f"{prefix}_OTPKEY" if legacy_otp else None,
            )
        )
    return tuple(fields)


def _option(key: str, label: str, *, fallback: bool) -> SettingField:
    return SettingField(key, label, "bool", fallback=fallback)


# FGC variables without a field of their own, one KEY=value per line. Some hold passwords.
FGC_EXTRA = SettingField("FGC_EXTRA", "Other FGC options", "env", secret=True)

# Names and fallbacks mirror src/core/config.py in the upstream FGC image.
FGC_SECTIONS: tuple[SettingSection, ...] = (
    SettingSection(
        "general",
        "All stores",
        (
            SettingField("TZ", "Time zone", "timezone"),
            _option("DEBUG_SCREENSHOTS", "Save screenshots for debugging", fallback=False),
            FGC_EXTRA,
        ),
    ),
    SettingSection(
        "steam",
        "Steam",
        (
            *_account("STEAM", login="USERNAME"),
            _option("STEAM_CLAIM_DLC", "Claim free DLC", fallback=True),
            _option("STEAM_SEARCH", "Also look through Steam's own search", fallback=True),
        ),
    ),
    SettingSection(
        "epic",
        "Epic Games and Fab",
        (
            *_account("EG", otp=True, legacy_otp=True),
            _option("EG_CLAIM_DLC", "Claim free DLC", fallback=True),
            _option("EG_MOBILE", "Claim the free mobile games", fallback=True),
            _option("FAB_ACCEPT_EULA", "Accept Fab's licence agreement for me", fallback=True),
        ),
    ),
    SettingSection("prime", "Prime Gaming", _account("PG", otp=True, legacy_otp=True)),
    SettingSection(
        "gog",
        "GOG",
        (
            *_account("GOG", otp=True),
            _option("GOG_NEWSLETTER", "Stay subscribed to the newsletter", fallback=False),
        ),
    ),
    SettingSection(
        "microsoft",
        "Microsoft",
        (
            *_account("MS", otp=True),
            _option("MS_CLAIM_DLC", "Claim free DLC", fallback=True),
        ),
    ),
    SettingSection("ubisoft", "Ubisoft", _account("UBI", otp=True, legacy_otp=True)),
    SettingSection(
        "unity",
        "Unity",
        (
            *_account("UNITY"),
            _option("UNITY_ACCEPT_TOS", "Accept Unity's terms for me", fallback=True),
        ),
    ),
    SettingSection("aliexpress", "AliExpress", _account("AE")),
    SettingSection("itchio", "itch.io", _account("ITCHIO", otp=True)),
    SettingSection(
        "fanatical",
        "Fanatical",
        (
            *_account("FANATICAL", otp=True),
            _option("FANATICAL_NEWSLETTER", "Stay subscribed to the newsletter", fallback=False),
        ),
    ),
    SettingSection("indiegala", "IndieGala", _account("INDIEGALA")),
    SettingSection("legacygames", "Legacy Games", _account("LG")),
)

FGC_FIELDS = _by_key(tuple(field for section in FGC_SECTIONS for field in section.fields))
_FGC_TITLES = {field.key: section.title for section in FGC_SECTIONS for field in section.fields}
# Fields that replace an attribute of Settings.
_APP_FIELDS = NOTIFICATION_FIELDS | SCHEDULE_FIELDS | MINER_FIELDS | DAILY_CLAIMER_FIELDS
# Set once config/fgc.env has been copied into the saved settings and is no longer read.
_IMPORT_FIELDS = _by_key((SettingField("fgc_env_imported", "Imported fgc.env", "bool"),))
ALL_FIELDS = _APP_FIELDS | FGC_FIELDS | _IMPORT_FIELDS

# Only options that can't widen a worker's access to the host. Images, folders, ports, and
# other variables stay in the config file.
_WORKER_PREFIX = "worker:"
_WORKER_OPTIONS = _by_key(
    (
        SettingField("TZ", "Time zone", "timezone"),
        SettingField("stop_timeout", "Seconds to wait when stopping", "seconds", required=True),
    )
)


@dataclass(frozen=True, slots=True)
class WorkerDefaults:
    """Values from the drop-worker config file that the UI can replace."""

    id: str
    name: str
    values: Mapping[str, str]


def _worker_key(worker_id: str, option: str) -> str:
    return f"{_WORKER_PREFIX}{worker_id}:{option}"


def worker_fields(workers: Iterable[WorkerDefaults]) -> dict[str, SettingField]:
    return _by_key(
        tuple(
            replace(field, key=_worker_key(worker.id, option), group=worker.name)
            for worker in workers
            for option, field in _WORKER_OPTIONS.items()
        )
    )


def _find_field(key: str) -> SettingField | None:
    if key.startswith(_WORKER_PREFIX):
        option = _WORKER_OPTIONS.get(key.rpartition(":")[2])
        return replace(option, key=key) if option else None
    return ALL_FIELDS.get(key)


def _plain(value: Any) -> Any:
    return value.get_secret_value() if isinstance(value, SecretStr) else value


def _clean_env(name: str, text: str) -> str:
    if len(text) > MAX_ENV_LENGTH:
        raise InvalidSettingError(f"{name} is too long")
    lines = [line for raw in text.splitlines() if (line := raw.strip()) and line[0] != "#"]
    values = parse_env_text("\n".join(lines))
    if len(values) != len(lines):
        raise InvalidSettingError(f"{name} must have one KEY=value on each line, without repeats")
    for key in values:
        if not is_allowed_fgc_env_key(key):
            # The key is a name the user typed, not a value.
            raise InvalidSettingError(f"{name} can't include {key[:60]}")
    return format_env_text({key: value for key, value in values.items() if value})


def _clean(field: SettingField, value: bool | str) -> bool | str:
    """Validate and normalize one submitted value."""
    title = field.group or _FGC_TITLES.get(field.key)
    name = f"{title}: {field.label}" if title else field.label
    if field.kind == "bool":
        if not isinstance(value, bool):
            raise InvalidSettingError(f"{name} must be on or off")
        return value
    if not isinstance(value, str):
        raise InvalidSettingError(f"{name} must be text")
    if field.kind == "env":
        return _clean_env(name, value)
    if len(value) > MAX_VALUE_LENGTH:
        raise InvalidSettingError(f"{name} is too long")
    if field.kind == "password":
        # Kept exactly as typed: spaces can be part of a password.
        if any(unicodedata.category(character) in {"Cc", "Cs"} for character in value):
            raise InvalidSettingError(f"{name} can't contain line breaks or control characters")
        return value

    text = value.strip()
    if field.kind == "otp":
        text = "".join(text.split()).upper().rstrip("=")
    if not text:
        if field.required:
            raise InvalidSettingError(f"{name} can't be empty")
        return ""
    if field.kind == "cron":
        try:
            parse_cron(text)
        except ValueError as exc:
            raise InvalidSettingError(f"{name} {exc}") from None
        return " ".join(text.split())
    if not text.isprintable() or any(character.isspace() for character in text):
        raise InvalidSettingError(f"{name} can't contain spaces or line breaks")
    if field.kind == "token" and not text.isascii():
        raise InvalidSettingError(f"{name} contains unsupported characters")
    if field.kind == "otp":
        try:
            base64.b32decode(text + "=" * (-len(text) % 8))
        except ValueError:
            raise InvalidSettingError(
                f"{name} isn't valid. Use the setup key from the store, not a 6-digit code"
            ) from None
    if field.kind == "timezone":
        try:
            ZoneInfo(text)
        except Exception:  # ZoneInfoNotFoundError, ValueError, or an OSError for directories
            raise InvalidSettingError(f"{name} must look like Europe/Warsaw") from None
    if field.kind == "seconds":
        if not (text.isascii() and text.isdigit() and len(text) <= 4 and 1 <= int(text) <= 600):
            raise InvalidSettingError(f"{name} must be a whole number from 1 to 600")
        text = str(int(text))
    if field.kind == "url":
        try:
            url = httpx.URL(text)
            valid = url.scheme in {"http", "https"} and bool(url.host)
        except httpx.InvalidURL:
            valid = False
        if not valid:
            raise InvalidSettingError(
                f"{name} must be a full address starting with http:// or https://"
            )
        text = text.rstrip("/")
    return text


def _fgc_value(field: SettingField, env: Mapping[str, str]) -> bool | str:
    """Read one FGC variable the way the FGC image does."""
    raw = env.get(field.key, "")
    if not raw and field.legacy_key:
        raw = env.get(field.legacy_key, "")
    if field.kind != "bool":
        return raw
    text = raw.strip().lower()
    return text in {"1", "true", "yes"} if text else field.fallback


class AppSettingsService:
    """Settings saved from the UI, layered over the environment configuration."""

    def __init__(self, *, settings: Settings, db: Database) -> None:
        self._base = settings
        self._db = db
        self._saved: dict[str, bool | str] = {}
        self._unreadable: set[str] = set()
        self._effective = settings
        self._lock = asyncio.Lock()

    @property
    def effective(self) -> Settings:
        """Environment settings with saved values applied. Replaced, never mutated."""
        return self._effective

    async def load(self) -> None:
        async with self._db.connect() as conn:
            cursor = await conn.execute("SELECT key, value, encrypted FROM app_settings")
            rows = await cursor.fetchall()
            await cursor.close()

        cipher: Fernet | None = None
        if any(row["encrypted"] for row in rows):
            try:
                cipher = self._read_cipher()
            except SettingsKeyError as exc:
                logger.error("%s", exc)

        saved: dict[str, bool | str] = {}
        unreadable: set[str] = set()
        for row in rows:
            field = _find_field(row["key"])
            if field is None:
                continue
            value: str = row["value"]
            if row["encrypted"]:
                try:
                    if cipher is None:
                        raise InvalidToken
                    value = cipher.decrypt(value.encode("ascii")).decode("utf-8")
                except InvalidToken, ValueError:
                    unreadable.add(field.key)
                    logger.error(
                        "Saved setting %s can't be decrypted and is ignored; enter it again",
                        field.key,
                    )
                    continue
            saved[field.key] = value == "true" if field.kind == "bool" else value
        self._apply(saved, unreadable)

    def fgc_env(self) -> dict[str, str]:
        """Variables for FGC containers."""
        env = self._fgc_defaults()
        for key, field in FGC_FIELDS.items():
            if key not in self._saved or field is FGC_EXTRA:
                continue
            value = self._saved[key]
            env.pop(key, None)
            if field.legacy_key:
                env.pop(field.legacy_key, None)
            if isinstance(value, bool):
                env[key] = "true" if value else "false"
            elif value:
                env[key] = value
        return env

    def _fgc_defaults(self) -> dict[str, str]:
        """What applies under the saved fields: the other options, or fgc.env until imported."""
        env = {} if self._saved.get("fgc_env_imported") else self._read_fgc_file()
        return env | parse_env_text(str(self._saved.get(FGC_EXTRA.key, "")))

    async def import_fgc_env(self) -> None:
        """Copy config/fgc.env into the saved settings, once. Saved values win."""
        if self._saved.get("fgc_env_imported") or not self._base.fgc_env_file.is_file():
            return
        env = {key: value for key, value in self._read_fgc_file().items() if value}
        changes: dict[str, bool | str | None] = {"fgc_env_imported": True}
        for key, field in FGC_FIELDS.items():
            names = [name for name in (key, field.legacy_key) if name in env]
            if not names:
                continue
            if key not in self._saved and key not in self._unreadable:
                try:
                    changes[key] = _clean(field, _fgc_value(field, env))
                except InvalidSettingError as exc:
                    # Passed on to FGC unchanged, as before.
                    logger.warning("%s in fgc.env was kept as it is: %s", key, exc)
                    continue
            for name in names:
                del env[name]
        if FGC_EXTRA.key not in self._unreadable:
            extra = env | parse_env_text(str(self._saved.get(FGC_EXTRA.key, "")))
            if extra:
                changes[FGC_EXTRA.key] = format_env_text(extra)
        await self.update(changes, allowed=FGC_FIELDS | _IMPORT_FIELDS)
        logger.info("Imported %s. It is no longer read and can be deleted", self._base.fgc_env_file)

    def _read_fgc_file(self) -> dict[str, str]:
        path = self._base.fgc_env_file
        try:
            return load_fgc_env(path)
        except (OSError, UnicodeDecodeError) as exc:
            raise SettingsSourceError(f"Can't read the FGC settings file {path}") from exc

    def describe_notifications(self, *, editable: bool) -> dict[str, Any]:
        fields = {
            key: self._describe_field(
                field,
                value=_plain(getattr(self._effective, key)),
                default=_plain(getattr(self._base, key)),
                editable=editable,
            )
            for key, field in NOTIFICATION_FIELDS.items()
        }
        return {"editable": editable, "fields": fields}

    def describe_fgc(self, *, editable: bool) -> dict[str, Any]:
        current = self.fgc_env()
        defaults = self._fgc_defaults()
        path = self._base.fgc_env_file
        return {
            "editable": editable,
            "imported_file": path.name
            if self._saved.get("fgc_env_imported") and path.is_file()
            else None,
            "sections": [
                {
                    "id": section.id,
                    "title": section.title,
                    "fields": {
                        field.key: self._describe_extra(editable=editable)
                        if field is FGC_EXTRA
                        else self._describe_field(
                            field,
                            value=_fgc_value(field, current),
                            default=_fgc_value(field, defaults),
                            editable=editable,
                        )
                        for field in section.fields
                    },
                }
                for section in FGC_SECTIONS
            ],
        }

    def _describe_extra(self, *, editable: bool) -> dict[str, Any]:
        text = str(self._saved.get(FGC_EXTRA.key, ""))
        return self._describe_field(FGC_EXTRA, value=text, default="", editable=editable) | {
            "names": sorted(parse_env_text(text))
        }

    def worker_options(self, worker_id: str) -> dict[str, str]:
        """Saved options for one drop worker. An empty value clears the default."""
        return {
            option: str(self._saved[key])
            for option in _WORKER_OPTIONS
            if (key := _worker_key(worker_id, option)) in self._saved
        }

    def describe_workers(
        self, workers: Iterable[WorkerDefaults], *, editable: bool
    ) -> dict[str, Any]:
        sections = []
        for worker in workers:
            fields = {}
            for option, field in _WORKER_OPTIONS.items():
                key = _worker_key(worker.id, option)
                default = worker.values[option]
                fields[key] = self._describe_field(
                    replace(field, key=key),
                    value=self._saved.get(key, default),
                    default=default,
                    editable=editable,
                )
            sections.append({"id": worker.id, "title": worker.name, "fields": fields})
        return {"editable": editable, "sections": sections}

    def _describe_field(
        self,
        field: SettingField,
        *,
        value: bool | str,
        default: bool | str,
        editable: bool,
    ) -> dict[str, Any]:
        """Describe one field. Secrets, and private values without sign-in, are withheld."""
        is_bool = field.kind == "bool"
        hidden = field.secret or (field.private and not editable)
        return {
            "label": field.label,
            "value": None if hidden else value,
            "is_set": bool(value),
            "secret": field.secret,
            "saved": field.key in self._saved or field.key in self._unreadable,
            "unreadable": field.key in self._unreadable,
            # A switch always has a default to go back to.
            "default_is_set": is_bool or bool(default),
        }

    async def update(
        self,
        changes: Mapping[str, bool | str | None],
        *,
        allowed: Mapping[str, SettingField],
    ) -> None:
        """Save values atomically. ``None`` drops the saved value and restores the default."""
        cleaned: dict[str, bool | str | None] = {}
        for key, value in changes.items():
            field = allowed.get(key)
            if field is None:
                raise InvalidSettingError("Unknown setting")
            cleaned[key] = None if value is None else _clean(field, value)
        if not cleaned:
            return

        async with self._lock:
            cipher: Fernet | None = None
            if any(value and allowed[key].secret for key, value in cleaned.items()):
                cipher = self._read_cipher(create=True)

            now = utc_now_iso()
            async with self._db.connect() as conn:
                for key, value in cleaned.items():
                    if value is None:
                        await conn.execute("DELETE FROM app_settings WHERE key = ?", (key,))
                        continue
                    stored = str(value).lower() if isinstance(value, bool) else value
                    encrypted = bool(stored) and allowed[key].secret
                    if encrypted:
                        assert cipher is not None
                        stored = cipher.encrypt(stored.encode("utf-8")).decode("ascii")
                    await conn.execute(
                        """
                        INSERT INTO app_settings (key, value, encrypted, updated_at)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT (key) DO UPDATE SET
                            value = excluded.value,
                            encrypted = excluded.encrypted,
                            updated_at = excluded.updated_at
                        """,
                        (key, stored, int(encrypted), now),
                    )
                await conn.commit()

            saved = {key: value for key, value in self._saved.items() if key not in cleaned}
            saved.update({key: value for key, value in cleaned.items() if value is not None})
            self._apply(saved, self._unreadable - cleaned.keys())
        logger.info("Settings updated: %s", ", ".join(sorted(cleaned)))

    def _apply(self, saved: dict[str, bool | str], unreadable: set[str]) -> None:
        overrides: dict[str, Any] = {}
        for key, value in saved.items():
            if key not in _APP_FIELDS:
                continue
            is_secret_type = isinstance(getattr(self._base, key), SecretStr)
            overrides[key] = SecretStr(str(value)) if is_secret_type else value
        self._saved = saved
        self._unreadable = unreadable
        self._effective = self._base.model_copy(update=overrides)

    def _read_cipher(self, *, create: bool = False) -> Fernet:
        path = self._base.settings_key_path
        try:
            if create and not path.exists():
                self._create_key(path)
            return Fernet(path.read_bytes().strip())
        except OSError as exc:
            raise SettingsKeyError(
                f"Can't use the settings key file {path}: {exc.strerror or exc}"
            ) from exc
        except ValueError:
            raise SettingsKeyError(f"The settings key file {path} isn't a valid key") from None

    @staticmethod
    def _create_key(path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(Fernet.generate_key() + b"\n")
        logger.info("Created settings key file %s", path)
