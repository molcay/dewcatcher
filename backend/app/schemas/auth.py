from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

AuthMethod = Literal["none", "session", "api_token"]


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=1024)

    @field_validator("username")
    @classmethod
    def strip_username(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("username must not be empty")
        return stripped


class AccountSetup(LoginRequest):
    password: str = Field(min_length=8, max_length=1024)


class PasswordChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(min_length=1, max_length=1024)
    new_password: str = Field(min_length=8, max_length=1024)


class AuthStatusOut(BaseModel):
    auth_enabled: bool
    authenticated: bool
    # Nobody has created the account yet.
    setup_needed: bool
    password_in_env: bool
    username: str | None
    auth_method: AuthMethod | None
    session_expires_at: datetime | None
    csrf_header: str
