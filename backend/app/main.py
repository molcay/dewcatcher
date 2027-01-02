from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.api import api_router, vnc_router
from app.config import Settings, get_settings
from app.db import Database, adopt_old_database
from app.middleware import AuthMiddleware, RateLimitMiddleware, SecurityHeadersMiddleware
from app.services.app_settings import (
    AppSettingsService,
    SettingsKeyError,
    SettingsSourceError,
)
from app.services.auth import AuthService
from app.services.auth_sessions import AuthSessionService
from app.services.daily_claimer import DailyClaimer
from app.services.docker_client import DockerBackend, DockerManager
from app.services.drop_workers import DropWorkerService
from app.services.fgc_runner import FgcRunner
from app.services.locks import ProfileLocks
from app.services.log_bus import LogBus
from app.services.miner import MinerService
from app.services.miner_monitor import MinerMonitor
from app.services.notifications import NotificationService
from app.services.scheduler import SchedulerService
from app.services.vnc_proxy import UpstreamConnector, VncProxyService

logger = logging.getLogger(__name__)


def _warn_on_loose_secret_permissions(path: Path, label: str) -> None:
    try:
        mode = path.stat().st_mode
    except OSError:
        return
    if mode & 0o077:
        logger.warning(
            "%s is readable by group/others (mode %o); restrict it with chmod 600",
            label,
            mode & 0o777,
        )


def create_app(
    settings: Settings | None = None,
    docker_backend: DockerBackend | None = None,
    *,
    vnc_connector: UpstreamConnector | None = None,
    notification_transport: httpx.AsyncBaseTransport | None = None,
    miner_transport: httpx.AsyncBaseTransport | None = None,
    daily_claimer_transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    app_settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if not logging.getLogger().handlers:
            logging.basicConfig(
                level=logging.INFO,
                format="%(asctime)s %(levelname)s %(name)s: %(message)s",
            )

        # httpx logs full request URLs at INFO, which would leak webhook credentials.
        logging.getLogger("httpx").setLevel(logging.WARNING)

        app_settings.ensure_directories()
        adopt_old_database(app_settings.db_path)
        db = Database(app_settings.db_path)
        await db.initialize()
        auth_service = AuthService(settings=app_settings, db=db)
        await auth_service.cleanup_expired_sessions()

        saved_settings = AppSettingsService(settings=app_settings, db=db)
        await saved_settings.load()
        try:
            await saved_settings.import_fgc_env()
        except (SettingsKeyError, SettingsSourceError) as exc:
            # Runs keep reading the file, and the next start tries again.
            logger.error("Can't import %s: %s", app_settings.fgc_env_file, exc)

        log_bus = LogBus()
        locks = ProfileLocks()
        backend = docker_backend
        if backend is None:
            backend = DockerManager(
                api_version=app_settings.docker_api_version,
                timeout=app_settings.docker_timeout_seconds,
            )

        notifier = NotificationService(
            settings=lambda: saved_settings.effective,
            db=db,
            transport=notification_transport,
        )
        runner = FgcRunner(
            settings=app_settings,
            db=db,
            docker=backend,
            locks=locks,
            log_bus=log_bus,
            notifier=notifier,
            fgc_env=saved_settings.fgc_env,
        )
        auth_sessions = AuthSessionService(
            settings=app_settings,
            db=db,
            docker=backend,
            locks=locks,
            runner=runner,
            fgc_env=saved_settings.fgc_env,
        )
        drop_workers = DropWorkerService(
            settings=app_settings,
            db=db,
            docker=backend,
            saved_options=saved_settings.worker_options,
        )
        miner = MinerService(
            settings=app_settings,
            app_settings=saved_settings,
            docker=backend,
            transport=miner_transport,
        )
        miner_monitor = MinerMonitor(
            db=db,
            miner=miner,
            drop_workers=drop_workers,
            notifier=notifier,
        )
        vnc_proxy = VncProxyService(
            settings=app_settings,
            db=db,
            docker=backend,
            connector=vnc_connector,
        )
        daily_claimer = DailyClaimer(
            settings=app_settings,
            app_settings=saved_settings,
            db=db,
            docker=backend,
            notifier=notifier,
            transport=daily_claimer_transport,
        )
        scheduler = SchedulerService(
            settings=lambda: saved_settings.effective,
            db=db,
            runner=runner,
            daily_claimer=daily_claimer,
        )

        app.state.settings = app_settings
        app.state.db = db
        app.state.app_settings = saved_settings
        app.state.auth_service = auth_service
        app.state.docker = backend
        app.state.locks = locks
        app.state.log_bus = log_bus
        app.state.runner = runner
        app.state.auth_sessions = auth_sessions
        app.state.drop_workers = drop_workers
        app.state.miner = miner
        app.state.miner_monitor = miner_monitor
        app.state.daily_claimer = daily_claimer
        app.state.vnc_proxy = vnc_proxy
        app.state.scheduler = scheduler
        app.state.notifier = notifier

        if app_settings.reconcile_on_startup:
            await runner.reconcile_interrupted_runs()
            await auth_sessions.reconcile_on_startup()
        await drop_workers.initialize(reconcile=app_settings.reconcile_on_startup)
        await scheduler.delete_old_history()
        await auth_sessions.start_reaper()
        await scheduler.start()
        if app_settings.reconcile_on_startup:
            miner_monitor.start()
            await daily_claimer.start_checks()
        _warn_on_loose_secret_permissions(app_settings.fgc_env_file, "FGC env file")
        _warn_on_loose_secret_permissions(
            app_settings.drop_workers_file,
            "Drop-worker config file",
        )
        _warn_on_loose_secret_permissions(app_settings.settings_key_path, "Settings key file")
        for raw_secret_path, label in (
            (app_settings.auth_password_file, "AUTH_PASSWORD_FILE"),
            (app_settings.auth_password_hash_file, "AUTH_PASSWORD_HASH_FILE"),
            (app_settings.auth_api_token_file, "AUTH_API_TOKEN_FILE"),
            (app_settings.ntfy_token_file, "NTFY_TOKEN_FILE"),
            (app_settings.webhook_token_file, "WEBHOOK_TOKEN_FILE"),
            (app_settings.discord_webhook_url_file, "DISCORD_WEBHOOK_URL_FILE"),
        ):
            if raw_secret_path:
                _warn_on_loose_secret_permissions(Path(raw_secret_path), label)
        if app_settings.auth_enabled:
            if await auth_service.setup_needed():
                logger.warning("No account yet: open Dewcatcher in a browser to create one")
            if (
                app_settings.auth_password.get_secret_value()
                and not app_settings.auth_password_hash.get_secret_value()
            ):
                logger.warning(
                    "Plaintext AUTH_PASSWORD is configured; prefer AUTH_PASSWORD_HASH "
                    "(generate it with `python -m app.cli hash-password`)"
                )
            if (
                app_settings.public_url.startswith("https://")
                and not app_settings.auth_cookie_secure
            ):
                logger.warning(
                    "PUBLIC_URL uses HTTPS but AUTH_COOKIE_SECURE=false; set "
                    "AUTH_COOKIE_SECURE=true to mark operator cookies Secure"
                )
        else:
            logger.info(
                "Sign-in is off (AUTH_ENABLED=false), so anyone who can open Dewcatcher controls it"
            )
            if (
                app_settings.auth_password.get_secret_value()
                or app_settings.auth_password_hash.get_secret_value()
                or app_settings.auth_api_token.get_secret_value()
            ):
                logger.warning(
                    "Authentication credentials are configured but AUTH_ENABLED=false; "
                    "they are currently ignored"
                )
        logger.info(
            "%s %s started (db=%s, scheduler=%s, drop_workers=%d)",
            app_settings.app_name,
            app_settings.version,
            app_settings.db_path,
            "enabled" if app_settings.scheduler_enabled else "disabled",
            len(drop_workers.definitions),
        )
        try:
            yield
        finally:
            await miner_monitor.stop()
            await miner.close()
            await scheduler.shutdown()
            await daily_claimer.shutdown()
            await auth_sessions.shutdown()
            await runner.shutdown()
            logger.info("%s stopped", app_settings.app_name)

    app = FastAPI(
        title=app_settings.app_name,
        version=app_settings.version,
        lifespan=lifespan,
    )
    # Added inner-to-outer: Starlette wraps later entries around earlier ones.
    app.add_middleware(AuthMiddleware)
    app.add_middleware(RateLimitMiddleware, settings=app_settings)
    allowed_hosts = app_settings.allowed_hosts_list
    if allowed_hosts != ["*"]:
        app.add_middleware(
            TrustedHostMiddleware,
            allowed_hosts=allowed_hosts,
        )
    app.add_middleware(SecurityHeadersMiddleware)

    app.include_router(api_router)
    app.include_router(vnc_router)

    if (app_settings.static_dir / "index.html").is_file():
        app.mount(
            "/",
            StaticFiles(directory=app_settings.static_dir, html=True),
            name="frontend",
        )
    else:

        @app.get("/", include_in_schema=False)
        async def dev_root() -> dict[str, str]:
            return {
                "service": app_settings.app_name,
                "version": app_settings.version,
                "ui": "not built; run the Vite dev server or build the frontend",
                "docs": "/docs",
            }

    return app


app = create_app()
