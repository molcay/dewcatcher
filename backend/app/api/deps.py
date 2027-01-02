from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request

from app.config import Settings
from app.db import Database
from app.services.app_settings import AppSettingsService
from app.services.auth import AuthService
from app.services.auth_sessions import AuthSessionService
from app.services.daily_claimer import DailyClaimer
from app.services.drop_workers import DropWorkerService
from app.services.fgc_runner import FgcRunner
from app.services.log_bus import LogBus
from app.services.miner import MinerService
from app.services.notifications import NotificationService
from app.services.scheduler import SchedulerService
from app.services.vnc_proxy import VncProxyService


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_db(request: Request) -> Database:
    return request.app.state.db


def get_runner(request: Request) -> FgcRunner:
    return request.app.state.runner


def get_scheduler(request: Request) -> SchedulerService:
    return request.app.state.scheduler


def get_log_bus(request: Request) -> LogBus:
    return request.app.state.log_bus


def get_auth_sessions(request: Request) -> AuthSessionService:
    return request.app.state.auth_sessions


def get_auth_service(request: Request) -> AuthService:
    return request.app.state.auth_service


def get_app_settings(request: Request) -> AppSettingsService:
    return request.app.state.app_settings


def get_drop_workers(request: Request) -> DropWorkerService:
    return request.app.state.drop_workers


def get_miner(request: Request) -> MinerService:
    return request.app.state.miner


def get_daily_claimer(request: Request) -> DailyClaimer:
    return request.app.state.daily_claimer


def get_vnc_proxy(request: Request) -> VncProxyService:
    return request.app.state.vnc_proxy


def get_notifier(request: Request) -> NotificationService:
    return request.app.state.notifier


SettingsDep = Annotated[Settings, Depends(get_settings)]
DbDep = Annotated[Database, Depends(get_db)]
RunnerDep = Annotated[FgcRunner, Depends(get_runner)]
SchedulerDep = Annotated[SchedulerService, Depends(get_scheduler)]
LogBusDep = Annotated[LogBus, Depends(get_log_bus)]
AuthSessionsDep = Annotated[AuthSessionService, Depends(get_auth_sessions)]
AuthDep = Annotated[AuthService, Depends(get_auth_service)]
AppSettingsDep = Annotated[AppSettingsService, Depends(get_app_settings)]
DropWorkersDep = Annotated[DropWorkerService, Depends(get_drop_workers)]
MinerDep = Annotated[MinerService, Depends(get_miner)]
DailyClaimerDep = Annotated[DailyClaimer, Depends(get_daily_claimer)]
VncProxyDep = Annotated[VncProxyService, Depends(get_vnc_proxy)]
NotifierDep = Annotated[NotificationService, Depends(get_notifier)]
