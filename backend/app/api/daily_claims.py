from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from fastapi.routing import APIRoute

from app.api.deps import DailyClaimerDep
from app.schemas.daily_claims import (
    AccountChange,
    AccountIn,
    DailyClaimsOut,
    DailyHistory,
    DailySignIn,
    RemoteId,
    ScreenSize,
    SiteIn,
)
from app.services.daily_claimer import DailyClaimerError
from app.services.docker_client import DockerError


class _DailyRoute(APIRoute):
    """Turns Daily Claimer and Docker problems into readable API errors."""

    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                return await handler(request)
            except DailyClaimerError as exc:
                raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
            except DockerError as exc:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail=f"Docker operation failed: {exc}",
                ) from exc

        return handle


router = APIRouter(prefix="/daily-claims", tags=["daily claims"], route_class=_DailyRoute)

_NO_CONTENT = status.HTTP_204_NO_CONTENT


@router.get("", response_model=DailyClaimsOut)
async def read_daily_claims(daily: DailyClaimerDep) -> DailyClaimsOut:
    """Status, sites, and accounts with their last claim."""
    return await daily.describe()


@router.post("/start", status_code=_NO_CONTENT)
async def start_daily_claimer(daily: DailyClaimerDep) -> None:
    await daily.start()


@router.post("/stop", status_code=_NO_CONTENT)
async def stop_daily_claimer(daily: DailyClaimerDep) -> None:
    await daily.stop()


@router.post("/run", status_code=_NO_CONTENT)
async def claim_all(daily: DailyClaimerDep) -> None:
    """Claim now for every account that is turned on."""
    await daily.claim_all()


@router.post("/sites", status_code=_NO_CONTENT)
async def add_site(payload: SiteIn, daily: DailyClaimerDep) -> None:
    await daily.save_site(payload.model_dump())


@router.put("/sites/{site_id}", status_code=_NO_CONTENT)
async def update_site(site_id: RemoteId, payload: SiteIn, daily: DailyClaimerDep) -> None:
    await daily.save_site(payload.model_dump(), site_id)


@router.delete("/sites/{site_id}", status_code=_NO_CONTENT)
async def delete_site(site_id: RemoteId, daily: DailyClaimerDep) -> None:
    await daily.delete_site(site_id)


@router.post("/sites/{site_id}/accounts", status_code=_NO_CONTENT)
async def add_account(site_id: RemoteId, payload: AccountIn, daily: DailyClaimerDep) -> None:
    await daily.add_account(site_id, payload.label)


@router.put("/accounts/{account_id}", status_code=_NO_CONTENT)
async def update_account(
    account_id: RemoteId, payload: AccountChange, daily: DailyClaimerDep
) -> None:
    await daily.update_account(account_id, payload.model_dump())


@router.delete("/accounts/{account_id}", status_code=_NO_CONTENT)
async def delete_account(account_id: RemoteId, daily: DailyClaimerDep) -> None:
    await daily.delete_account(account_id)


@router.post("/accounts/{account_id}/claim", status_code=_NO_CONTENT)
async def claim_now(account_id: RemoteId, daily: DailyClaimerDep) -> None:
    await daily.claim(account_id)


@router.get("/accounts/{account_id}/claims", response_model=DailyHistory)
async def read_history(
    account_id: RemoteId,
    daily: DailyClaimerDep,
    skip: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
) -> DailyHistory:
    """Finished claims, newest first."""
    return await daily.history(account_id, skip)


@router.post("/accounts/{account_id}/sign-in", response_model=DailySignIn)
async def start_sign_in(
    account_id: RemoteId, payload: ScreenSize, daily: DailyClaimerDep
) -> DailySignIn:
    """Open the website in a browser that the user can see and use."""
    return await daily.start_sign_in(account_id, payload.model_dump())


@router.post("/sign-ins/{sign_in_id}/done", status_code=_NO_CONTENT)
async def finish_sign_in(sign_in_id: RemoteId, daily: DailyClaimerDep) -> None:
    await daily.finish_sign_in(sign_in_id)


@router.get("/claims/{claim_id}/screenshot", response_class=Response)
async def read_screenshot(claim_id: RemoteId, daily: DailyClaimerDep) -> Response:
    """What the website showed after a claim."""
    return Response(await daily.screenshot(claim_id), media_type="image/png")
