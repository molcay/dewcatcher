from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class SettingOut(BaseModel):
    label: str
    value: bool | str | None
    is_set: bool
    secret: bool
    saved: bool
    unreadable: bool
    default_is_set: bool
    # Only for a list of KEY=value lines: the names in it.
    names: list[str] | None = None


class NotificationSettingsOut(BaseModel):
    editable: bool
    fields: dict[str, SettingOut]


class SettingsSectionOut(BaseModel):
    id: str
    title: str
    fields: dict[str, SettingOut]


class SectionedSettingsOut(BaseModel):
    editable: bool
    sections: list[SettingsSectionOut]
    # A config file that was imported and still exists.
    imported_file: str | None = None


class NotificationSettingsUpdate(BaseModel):
    """Omitted fields stay unchanged; ``null`` restores the environment default."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    notifications_enabled: bool | None = None
    public_url: str | None = None
    ntfy_url: str | None = None
    ntfy_topic: str | None = None
    ntfy_token: str | None = None
    discord_webhook_url: str | None = None
    webhook_url: str | None = None
    webhook_token: str | None = None
