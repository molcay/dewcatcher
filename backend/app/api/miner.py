from __future__ import annotations

import base64
import binascii
from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from fastapi.routing import APIRoute

from app.api.deps import MinerDep, SettingsDep
from app.schemas.miner import (
    AccountId,
    AccountUpdate,
    GameAdd,
    GameList,
    KickCookies,
    KickResult,
    MinerOut,
    TwitchCode,
    TwitchCodeRequest,
    TwitchCodeStatus,
    TwitchImport,
)
from app.services.docker_client import DockerError
from app.services.miner import MinerError


class _MinerRoute(APIRoute):
    """Turns miner and Docker problems into readable API errors."""

    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                return await handler(request)
            except MinerError as exc:
                raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
            except DockerError as exc:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail=f"Docker operation failed: {exc}",
                ) from exc

        return handle


router = APIRouter(prefix="/miner", tags=["miner"], route_class=_MinerRoute)

_NO_CONTENT = status.HTTP_204_NO_CONTENT


@router.get("", response_model=MinerOut)
async def read_miner(miner: MinerDep, settings: SettingsDep) -> dict[str, Any]:
    """Status, accounts, games, and the latest drops. Codes need sign-in to be on."""
    return await miner.describe(show_codes=settings.auth_enabled)


@router.post("/start", status_code=_NO_CONTENT)
async def start_miner(miner: MinerDep) -> None:
    await miner.start()


@router.post("/stop", status_code=_NO_CONTENT)
async def stop_miner(miner: MinerDep) -> None:
    await miner.stop()


@router.post("/twitch/code", response_model=TwitchCode)
async def start_twitch_code(payload: TwitchCodeRequest, miner: MinerDep) -> dict[str, Any]:
    return await miner.start_twitch_code(payload.account_id)


@router.get("/twitch/code/{account_id}", response_model=TwitchCodeStatus)
async def read_twitch_code(account_id: AccountId, miner: MinerDep) -> dict[str, str]:
    return {"status": await miner.twitch_code_status(account_id)}


@router.post("/twitch/import", status_code=_NO_CONTENT)
async def import_twitch(payload: TwitchImport, miner: MinerDep) -> None:
    try:
        cookies_jar = base64.b64decode(payload.cookies_jar, validate=True)
    except binascii.Error as exc:
        raise MinerError("The file didn't arrive in one piece. Try again.", 400) from exc
    await miner.import_twitch(cookies_jar, payload.account_id)


@router.post("/kick/cookies", response_model=KickResult)
async def save_kick_cookies(payload: KickCookies, miner: MinerDep) -> dict[str, bool]:
    return {"verified": await miner.save_kick_cookies(payload.cookies_txt, payload.account_id)}


@router.patch("/accounts/{account_id}", status_code=_NO_CONTENT)
async def update_account(account_id: AccountId, payload: AccountUpdate, miner: MinerDep) -> None:
    await miner.set_account_enabled(account_id, payload.enabled)


@router.delete("/accounts/{account_id}", status_code=_NO_CONTENT)
async def remove_account(account_id: AccountId, miner: MinerDep) -> None:
    await miner.remove_account(account_id)


@router.get("/games/search", response_model=list[str])
async def search_games(
    miner: MinerDep, q: Annotated[str, Query(min_length=1, max_length=200)]
) -> list[str]:
    return await miner.search_games(q)


@router.post("/games", status_code=_NO_CONTENT)
async def add_game(payload: GameAdd, miner: MinerDep) -> None:
    await miner.add_game(payload.name)


@router.put("/games", status_code=_NO_CONTENT)
async def set_games(payload: GameList, miner: MinerDep) -> None:
    """Replace the list. The first game has the highest priority."""
    await miner.set_games(payload.ids)
