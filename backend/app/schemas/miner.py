from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

MinerPlatform = Literal["twitch", "kick"]
# Used in the miner's URLs.
AccountId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
GameName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class MinerProgress(BaseModel):
    game: str
    reward: str
    minutes: int
    required_minutes: int


class MinerAccount(BaseModel):
    id: str
    platform: MinerPlatform
    name: str
    enabled: bool
    needs_login: bool
    state: str
    channel: str | None
    current: MinerProgress | None


class MinerCampaign(BaseModel):
    platform: MinerPlatform
    name: str
    ends_at: datetime | None


class MinerAccountLink(BaseModel):
    account_name: str
    url: str | None


class MinerGame(BaseModel):
    id: str
    name: str
    campaigns: list[MinerCampaign]
    needs_link: list[MinerAccountLink]


class MinerDrop(BaseModel):
    name: str
    game: str
    platform: MinerPlatform
    account_name: str
    claimed_at: datetime
    has_code: bool
    code: str | None


class MinerOut(BaseModel):
    status: Literal["off", "running", "unavailable", "failed"]
    error: str | None
    accounts: list[MinerAccount]
    games: list[MinerGame]
    drops: list[MinerDrop]
    drop_total: int


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TwitchCodeRequest(_Request):
    account_id: AccountId | None = None


class TwitchCode(BaseModel):
    account_id: str
    user_code: str
    verification_url: str
    expires_at: datetime


class TwitchCodeStatus(BaseModel):
    status: str


class TwitchImport(_Request):
    # The file, base64-encoded.
    cookies_jar: str = Field(min_length=1, max_length=500_000)
    account_id: AccountId | None = None


class KickCookies(_Request):
    cookies_txt: str = Field(min_length=1, max_length=500_000)
    account_id: AccountId | None = None


class KickResult(BaseModel):
    verified: bool


class AccountUpdate(_Request):
    enabled: bool


class GameAdd(_Request):
    name: GameName


class GameList(_Request):
    ids: list[Annotated[str, StringConstraints(max_length=200)]] = Field(max_length=500)
