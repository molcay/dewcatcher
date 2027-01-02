"""The Daily page. Most of it is passed on from Daily Claimer, which checks what is typed."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

# Used in Daily Claimer's addresses.
RemoteId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
Text = Annotated[str, StringConstraints(max_length=5000)]


class DailyClaim(BaseModel):
    id: RemoteId
    # claimed, already_claimed, needs_sign_in or failed. Empty while it is going on.
    result: str | None
    message: str
    started_at: datetime
    ended_at: datetime | None
    # The day a scheduled claim was for.
    scheduled_for: str | None
    has_screenshot: bool


class DailyAccount(BaseModel):
    id: RemoteId
    label: str
    enabled: bool
    # never, saved, unclear or needed.
    sign_in: str
    last_claim: DailyClaim | None


class SiteFields(BaseModel):
    name: Text
    address: Text
    button_kind: Literal["text", "css"]
    button: Text
    claimed_texts: Text
    already_claimed_texts: Text
    signed_out_texts: Text
    extra_button: Text


class DailySite(SiteFields):
    id: RemoteId
    accounts: list[DailyAccount]


class DailySignIn(BaseModel):
    id: RemoteId
    account_id: str
    expires_at: datetime
    status: Literal["starting", "open", "checking", "finished"]
    outcome: Literal["saved", "needed", "unclear"] | None


class DailyJob(BaseModel):
    kind: Literal["sign_in", "claim"]
    account_id: str


class DailyState(BaseModel):
    sites: list[DailySite] = []
    busy: DailyJob | None = None
    sign_in: DailySignIn | None = None
    # Whether its browser uses a proxy, such as a VPN.
    vpn: bool = False


class DailyClaimsOut(DailyState):
    # no_image: there is no image to run yet.
    status: Literal["no_image", "off", "running", "unavailable", "failed"]
    error: str | None = None
    # Accounts that are next in a run that is going on.
    waiting: list[str] = []
    run_active: bool = False


class DailyRunAccount(BaseModel):
    account_id: str
    site: str
    label: str
    status: Literal["waiting", "running", "finished", "skipped"]
    result: str | None
    message: str
    started_at: datetime | None


class DailyRun(BaseModel):
    status: Literal["running", "finished"]
    started_at: datetime
    accounts: list[DailyRunAccount]


class DailyHistory(BaseModel):
    claims: list[DailyClaim]
    more: bool


class Created(BaseModel):
    id: RemoteId


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SiteIn(SiteFields, _Request):
    pass


class AccountIn(_Request):
    label: Text


class AccountChange(AccountIn):
    enabled: bool


class ScreenSize(_Request):
    width: int = Field(ge=320, le=1920)
    height: int = Field(ge=320, le=1200)
