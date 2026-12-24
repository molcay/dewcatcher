from __future__ import annotations

import asyncio
import codecs
import logging
import os
import secrets
import threading
import uuid
from collections import deque
from collections.abc import Callable, Coroutine, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, TextIO

from app.config import Settings, build_fgc_run_env, load_fgc_env
from app.db import Database, utc_iso, utc_now_iso
from app.services.docker_client import DockerBackend, DockerError
from app.services.fgc_history import (
    FGC_DATABASE_PATH,
    FgcClaim,
    FgcHistoryError,
    read_claims,
)
from app.services.host_paths import host_fgc_folder
from app.services.locks import ProfileLocks, StoreBusyError, StoreNotFoundError
from app.services.log_bus import LogBus
from app.services.log_parser import LogParser, strip_ansi
from app.services.notifications import NotificationService
from app.services.runs import fetch_run
from app.services.store_catalog import STORE_BY_ID

logger = logging.getLogger(__name__)

_STOP_TIMEOUT_SECONDS = 15


class RunNotActiveError(RuntimeError):
    """The run already finished, so there is nothing to cancel."""


class _RunCancelled(Exception):
    pass


@dataclass(slots=True)
class _Job:
    run_id: str
    store_ids: tuple[str, ...]
    trigger: str
    # False while the run is queued or waiting for a login to finish.
    started: bool = False
    cancelled: asyncio.Event = field(default_factory=asyncio.Event)


@dataclass(slots=True)
class _Result:
    status: str = "failed"
    exit_code: int | None = None
    error: str | None = None


def _names(store_ids: Sequence[str]) -> str:
    return ", ".join(STORE_BY_ID[store_id].display_name for store_id in store_ids)


class FgcRunner:
    """Runs claimers one container at a time, in the order they were requested.

    One container covers all stores of a run: FGC works through them in turn and passes keys
    found in one store on to another.
    """

    def __init__(
        self,
        *,
        settings: Settings,
        db: Database,
        docker: DockerBackend,
        locks: ProfileLocks,
        log_bus: LogBus,
        notifier: NotificationService | None = None,
        fgc_env: Callable[[], dict[str, str]] | None = None,
    ) -> None:
        self._settings = settings
        self._db = db
        self._docker = docker
        self._fgc_env = fgc_env or (lambda: load_fgc_env(settings.fgc_env_file))
        self._locks = locks
        self._log_bus = log_bus
        self._notifier = notifier
        self._queue: deque[_Job] = deque()
        # Every job that hasn't finished, including the ones still queued.
        self._jobs: dict[str, _Job] = {}
        self._worker: asyncio.Task[None] | None = None
        self._stopping = False
        self._queue_lock = asyncio.Lock()

    async def trigger(self, store_ids: Sequence[str], trigger: str = "manual") -> dict[str, Any]:
        """Queue one run for the given stores."""
        requested = tuple(dict.fromkeys(store_ids))
        for store_id in requested:
            if store_id not in STORE_BY_ID:
                raise StoreNotFoundError(store_id)
        if not requested:
            raise ValueError("A run needs at least one store")

        async with self._queue_lock:
            for job in self._jobs.values():
                if not set(requested) <= set(job.store_ids) or job.cancelled.is_set():
                    continue
                if trigger != "post_login":
                    state = "going" if job.started else "queued"
                    raise StoreBusyError(f"{_names(requested)}: a run is already {state}")
                if not job.started:
                    return await self._get_run(job.run_id)

            job = _Job(run_id=str(uuid.uuid4()), store_ids=requested, trigger=trigger)
            async with self._db.connect() as conn:
                await conn.execute(
                    """
                    INSERT INTO runs (id, "trigger", status, created_at)
                    VALUES (?, ?, 'queued', ?)
                    """,
                    (job.run_id, trigger, utc_now_iso()),
                )
                await conn.executemany(
                    """
                    INSERT INTO run_stores (run_id, store_id, position, status)
                    VALUES (?, ?, ?, 'queued')
                    """,
                    [
                        (job.run_id, store_id, position)
                        for position, store_id in enumerate(requested)
                    ],
                )
                await conn.commit()
            run = await self._get_run(job.run_id)

            self._log_bus.open(job.run_id)
            self._jobs[job.run_id] = job
            if trigger == "post_login":
                # Someone is waiting to see whether their login worked.
                self._queue.appendleft(job)
            else:
                self._queue.append(job)
            if self._worker is None or self._worker.done():
                self._worker = asyncio.create_task(self._work(), name="fgc-queue")
        return run

    async def cancel(self, run_id: str) -> dict[str, Any]:
        """Stop a queued or running run. Games it already claimed stay recorded."""
        job = self._jobs.get(run_id)
        if job is None:
            raise RunNotActiveError("This run has already finished")
        job.cancelled.set()
        if job in self._queue:
            self._queue.remove(job)
            await self._finalize_run(job, _Result(status="cancelled"), LogParser(job.store_ids))
            self._log_bus.close(run_id)
            del self._jobs[run_id]
        return await self._get_run(run_id)

    async def _work(self) -> None:
        while self._queue and not self._stopping:
            job = self._queue.popleft()
            try:
                await self._execute(job)
            except Exception:
                logger.exception("FGC run %s crashed", job.run_id)
            finally:
                self._jobs.pop(job.run_id, None)

    async def _get_run(self, run_id: str) -> dict[str, Any]:
        run = await fetch_run(self._db, run_id)
        if run is None:
            raise RuntimeError(f"Run {run_id} disappeared")
        return run

    async def _set_run(self, run_id: str, **fields: str) -> None:
        async with self._db.connect() as conn:
            await conn.execute(
                f"UPDATE runs SET {', '.join(f'{name} = ?' for name in fields)} WHERE id = ?",
                (*fields.values(), run_id),
            )
            if "status" in fields:
                await conn.execute(
                    "UPDATE run_stores SET status = ? WHERE run_id = ?",
                    (fields["status"], run_id),
                )
            await conn.commit()

    @staticmethod
    async def _unless_cancelled[T](
        job: _Job,
        work: Coroutine[Any, Any, T],
        *,
        timeout: float | None = None,
    ) -> T:
        """Await ``work``, but stop early when the run is cancelled or takes too long."""
        task = asyncio.create_task(work)
        cancelled = asyncio.create_task(job.cancelled.wait())
        try:
            await asyncio.wait(
                {task, cancelled}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
            )
            if task.done():
                return task.result()
            if job.cancelled.is_set():
                raise _RunCancelled
            raise TimeoutError
        finally:
            for pending in (task, cancelled):
                pending.cancel()
            await asyncio.gather(task, cancelled, return_exceptions=True)

    async def _record_claims(self, job: _Job, claims: Sequence[FgcClaim], *, since: str) -> None:
        """Store claims Dewcatcher doesn't know yet. Older ones are imported without a run."""
        async with self._db.connect() as conn:
            for claim in claims:
                if claim.store_id not in STORE_BY_ID:
                    continue
                is_new = claim.updated_at >= since
                await conn.execute(
                    """
                    INSERT INTO claimed_items (store_id, run_id, title, claimed_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT (store_id, title) DO NOTHING
                    """,
                    (
                        claim.store_id,
                        job.run_id if is_new else None,
                        claim.title,
                        claim.updated_at if is_new else claim.claimed_at,
                    ),
                )
            await conn.commit()

    async def _collect_claims(
        self,
        job: _Job,
        container_id: str,
        parser: LogParser,
        *,
        since: datetime,
        emit: Callable[[str], None],
    ) -> None:
        """Read claims from FGC's own database, or from its log when that isn't possible."""
        # FGC's timestamps have no fractions of a second.
        since_iso = utc_iso(since.replace(microsecond=0))
        try:
            database = await asyncio.to_thread(
                self._docker.read_file, container_id, FGC_DATABASE_PATH
            )
            if database is None:
                raise FgcHistoryError("FGC has no claim history yet")
            claims = await asyncio.to_thread(read_claims, database)
        except (DockerError, FgcHistoryError) as exc:
            logger.warning("Run %s: %s", job.run_id, exc)
            if parser.claims:
                emit("[dewcatcher] Couldn't read FGC's claim history, using its log instead")
            now = utc_now_iso()
            claims = [FgcClaim(store_id, title, now, now) for store_id, title in parser.claims]
        await self._record_claims(job, claims, since=since_iso)

    async def _finalize_run(
        self,
        job: _Job,
        result: _Result,
        parser: LogParser,
    ) -> tuple[dict[str, str], list[str]]:
        """Save the outcome. Return each store's status and the stores that now need a login."""
        statuses: dict[str, str] = {}
        for store_id in job.store_ids:
            if store_id in parser.needs_auth:
                statuses[store_id] = "needs_auth"
            elif store_id in parser.crashes:
                statuses[store_id] = "failed"
            elif result.status in ("failed", "cancelled"):
                statuses[store_id] = result.status
            else:
                statuses[store_id] = "succeeded"

        if result.status == "succeeded":
            if parser.needs_auth:
                result.status = "needs_auth"
            elif parser.crashes or parser.general_crash:
                result.status = "failed"
            crashes = [
                reason
                for store_id, reason in parser.crashes.items()
                if statuses[store_id] == "failed"
            ]
            if crashes or not parser.needs_auth:
                result.error = crashes[0] if crashes else parser.general_crash

        now = utc_now_iso()
        newly_flagged: list[str] = []
        async with self._db.connect() as conn:
            await conn.execute(
                """
                UPDATE runs SET status = ?, exit_code = ?, error = ?, finished_at = ?
                WHERE id = ?
                """,
                (result.status, result.exit_code, result.error, now, job.run_id),
            )
            for store_id, status in statuses.items():
                await conn.execute(
                    "UPDATE run_stores SET status = ? WHERE run_id = ? AND store_id = ?",
                    (status, job.run_id, store_id),
                )
                if job.started:
                    await conn.execute(
                        "UPDATE stores SET last_run_at = ? WHERE id = ?", (now, store_id)
                    )
                # Only a store FGC actually visited can prove that its login works again.
                if status == "needs_auth" or (status == "succeeded" and store_id in parser.seen):
                    needs_auth = int(status == "needs_auth")
                    cursor = await conn.execute(
                        """
                        UPDATE stores SET needs_auth = ?, updated_at = ?
                        WHERE id = ? AND needs_auth != ?
                        """,
                        (needs_auth, now, store_id, needs_auth),
                    )
                    if needs_auth and cursor.rowcount == 1:
                        newly_flagged.append(store_id)
            await conn.commit()
        return statuses, newly_flagged

    async def _update_image(self, job: _Job, emit: Callable[[str], None]) -> str | None:
        """Make sure FGC is available. Return the ID of an image an update replaced."""
        image = self._settings.fgc_image
        if job.trigger == "scheduled" and self._settings.fgc_auto_update:
            try:
                replaced = await asyncio.to_thread(self._docker.update_image, image)
                if replaced:
                    emit(f"[dewcatcher] Updated {image}")
                return replaced
            except DockerError as exc:
                logger.warning("%s", exc)
                emit("[dewcatcher] Couldn't check for a newer FGC, using the one already here")
        if await asyncio.to_thread(self._docker.ensure_image, image):
            emit(f"[dewcatcher] Pulled image {image}")
        return None

    async def _stream_container_output(
        self,
        *,
        run_id: str,
        container_id: str,
        parser: LogParser,
        emit: Callable[[str], None],
    ) -> int:
        """Collect container logs until EOF, then return the container exit code."""
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[str | None] = asyncio.Queue()
        reader_errors: list[BaseException] = []

        def put(item: str | None) -> None:
            try:
                loop.call_soon_threadsafe(queue.put_nowait, item)
            except RuntimeError:
                # The event loop closed while a daemon reader was finishing.
                pass

        def reader() -> None:
            decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
            buffer = ""
            try:
                for chunk in self._docker.stream_logs(container_id):
                    # TTY-backed container logs translate "\n" to "\r\n" (and
                    # "\r\n" to "\r\r\n"). Dropping CRs avoids blank lines and
                    # is safe even when a chunk boundary splits a "\r\n".
                    text = decoder.decode(chunk).replace("\r", "")
                    buffer += text
                    while "\n" in buffer:
                        line, buffer = buffer.split("\n", 1)
                        put(line)
                buffer += decoder.decode(b"", final=True)
                if buffer:
                    for line in buffer.split("\n"):
                        put(line)
            except BaseException as exc:
                reader_errors.append(exc)
            finally:
                put(None)

        reader_thread = threading.Thread(
            target=reader,
            name=f"fgc-logs-{run_id[:8]}",
            daemon=True,
        )
        reader_thread.start()

        while True:
            raw_line = await queue.get()
            if raw_line is None:
                break
            line = strip_ansi(raw_line).rstrip()
            emit(line)
            parser.feed(line)

        if reader_errors:
            raise DockerError(f"FGC log stream failed: {reader_errors[0]}")
        return await asyncio.to_thread(self._docker.wait_container, container_id)

    async def _execute(self, job: _Job) -> None:
        run_id = job.run_id
        store_list = ", ".join(job.store_ids)
        log_file: TextIO | None = None
        container_id: str | None = None
        replaced_image: str | None = None
        container_started: datetime | None = None
        locked = False
        interrupted = False
        parser = LogParser(job.store_ids)
        result = _Result()

        def emit(line: str) -> None:
            clean = line.rstrip()
            if log_file is not None:
                log_file.write(clean + "\n")
                log_file.flush()
            self._log_bus.publish(run_id, clean)

        try:
            self._settings.runs_log_dir.mkdir(parents=True, exist_ok=True)
            log_file = (self._settings.runs_log_dir / f"{run_id}.log").open("w", encoding="utf-8")

            waiting_for = [store for store in job.store_ids if self._locks.is_locked(store)]
            if waiting_for:
                emit(f"[dewcatcher] Waiting for an open login to finish: {_names(waiting_for)}")
            await self._unless_cancelled(job, self._locks.acquire_all(job.store_ids))
            locked = True
            job.started = True
            await self._set_run(run_id, status="running", started_at=utc_now_iso())
            emit(f"[dewcatcher] Starting run {run_id} for {store_list}")

            host_data_path = await asyncio.to_thread(host_fgc_folder, self._settings, self._docker)
            run_env = build_fgc_run_env(
                job.store_ids,
                self._fgc_env(),
                vnc_login_timeout=self._settings.fgc_vnc_login_timeout,
                vnc_password=secrets.token_urlsafe(12),
            )
            replaced_image = await self._unless_cancelled(job, self._update_image(job, emit))

            container_name = f"{self._settings.fgc_container_prefix}-{run_id}"
            emit(f"[dewcatcher] Creating container {container_name}")
            container_id = await asyncio.to_thread(
                self._docker.create_container,
                name=container_name,
                image=self._settings.fgc_image,
                command=["python3", "main.py", "--once"],
                environment=run_env,
                host_data_path=host_data_path,
                network=self._settings.dewcatcher_net_name,
                labels={
                    "dewcatcher.managed": "true",
                    "dewcatcher.kind": "fgc",
                    "dewcatcher.run_id": run_id,
                    "dewcatcher.stores": ",".join(job.store_ids),
                },
            )
            await self._set_run(run_id, container_id=container_id)
            container_started = datetime.now(UTC)
            await asyncio.to_thread(self._docker.start_container, container_id)
            emit(f"[dewcatcher] Container {container_name} started ({container_id[:12]})")

            result.exit_code = await self._follow_container(job, container_id, parser, emit)
            emit(f"[dewcatcher] Container exited with code {result.exit_code}")
            if result.exit_code == 0:
                result.status = "succeeded"
            else:
                result.error = f"FGC container exited with code {result.exit_code}"
        except asyncio.CancelledError:
            interrupted = True
            result.error = "Run interrupted by control-plane shutdown"
            emit(f"[dewcatcher] ERROR: {result.error}")
        except _RunCancelled:
            result.status = "cancelled"
            emit("[dewcatcher] Cancelled")
        except Exception as exc:
            result.error = str(exc) or exc.__class__.__name__
            logger.exception("FGC run %s failed", run_id)
            emit(f"[dewcatcher] ERROR: {result.error}")

        statuses: dict[str, str] = {}
        newly_flagged: list[str] = []
        finalized = False
        try:
            if container_id is not None:
                if container_started is not None and not interrupted:
                    try:
                        await self._collect_claims(
                            job, container_id, parser, since=container_started, emit=emit
                        )
                    except Exception:
                        logger.exception("Failed to record claims for run %s", run_id)
                try:
                    await asyncio.to_thread(self._docker.remove_container, container_id)
                except Exception:
                    logger.exception("Failed to remove FGC container %s", container_id)
            if replaced_image is not None:
                try:
                    await asyncio.to_thread(self._docker.remove_image, replaced_image)
                except DockerError as exc:
                    logger.info("Kept the previous FGC image: %s", exc)
            try:
                statuses, newly_flagged = await self._finalize_run(job, result, parser)
                finalized = True
            except Exception:
                logger.exception("Failed to finalize run %s", run_id)
            emit(f"[dewcatcher] Run finished with status {result.status}")
            if log_file is not None:
                try:
                    os.fsync(log_file.fileno())
                except OSError:
                    logger.exception("Failed to flush log for run %s", run_id)
        finally:
            if log_file is not None:
                log_file.close()
            self._log_bus.close(run_id)
            if locked:
                self._locks.release(job.store_ids)
            # Sending notifications can be slow and mustn't block a new run of these stores.
            self._jobs.pop(run_id, None)

        if finalized and not interrupted:
            try:
                await self._dispatch_notifications(job, result, statuses, newly_flagged)
            except Exception:
                logger.exception("Failed to dispatch notifications for run %s", run_id)

    async def _follow_container(
        self,
        job: _Job,
        container_id: str,
        parser: LogParser,
        emit: Callable[[str], None],
    ) -> int:
        """Read the log until the container exits, stopping it on cancel or timeout."""
        minutes = self._settings.run_timeout_minutes_per_store * len(job.store_ids)
        output = asyncio.create_task(
            self._stream_container_output(
                run_id=job.run_id, container_id=container_id, parser=parser, emit=emit
            )
        )
        try:
            # Shielded, so the last lines are still read while the container shuts down.
            return await self._unless_cancelled(job, _wait_for(output), timeout=minutes * 60)
        except (_RunCancelled, TimeoutError) as exc:
            emit("[dewcatcher] Stopping the container")
            await asyncio.to_thread(
                self._docker.stop_container, container_id, _STOP_TIMEOUT_SECONDS
            )
            await asyncio.wait({output}, timeout=_STOP_TIMEOUT_SECONDS)
            if isinstance(exc, TimeoutError):
                raise DockerError(f"Stopped after {minutes:g} minutes without finishing") from None
            raise
        finally:
            output.cancel()
            await asyncio.gather(output, return_exceptions=True)

    async def _dispatch_notifications(
        self,
        job: _Job,
        result: _Result,
        statuses: dict[str, str],
        newly_flagged: list[str],
    ) -> None:
        if self._notifier is None:
            return
        base = self._notifier.public_url

        async def send(
            event: str, title: str, message: str, stores: Sequence[str], path: str
        ) -> bool:
            assert self._notifier is not None
            results = await self._notifier.notify(
                event=event,
                title=title,
                message=message,
                store_id=stores[0] if len(stores) == 1 else None,
                run_id=job.run_id,
                link=f"{base}{path}" if base else None,
            )
            return any(item.status == "sent" for item in results)

        async with self._db.connect() as conn:
            cursor = await conn.execute(
                "SELECT store_id, title FROM claimed_items WHERE run_id = ? ORDER BY id",
                (job.run_id,),
            )
            claims = [(row["store_id"], row["title"]) for row in await cursor.fetchall()]
            await cursor.close()
        if claims:
            stores = list(dict.fromkeys(store_id for store_id, _ in claims))
            lines = [
                f"• {title}" if len(stores) == 1 else f"• {title} ({_names([store_id])})"
                for store_id, title in claims[:20]
            ]
            if len(claims) > len(lines):
                lines.append(f"…and {len(claims) - len(lines)} more")
            title = f"Claimed {len(claims)} item{'s' if len(claims) != 1 else ''}"
            path = "/?view=claims" + (f"&store={stores[0]}" if len(stores) == 1 else "")
            if len(stores) == 1:
                title += f" — {_names(stores)}"
            if await send("claims", title, "\n".join(lines), stores, path):
                async with self._db.connect() as conn:
                    await conn.execute(
                        """
                        UPDATE claimed_items SET notified_at = ?
                        WHERE run_id = ? AND notified_at IS NULL
                        """,
                        (utc_now_iso(), job.run_id),
                    )
                    await conn.commit()

        failed = [store_id for store_id, status in statuses.items() if status == "failed"]
        if failed or result.status == "failed":
            stores = failed or list(job.store_ids)
            await send(
                "run_failed",
                f"Run failed — {_names(stores)}",
                result.error or "The run failed without an error message.",
                stores,
                f"/?view=runs&run={job.run_id}",
            )
        if newly_flagged:
            names = _names(newly_flagged)
            await send(
                "auth_required",
                f"Login required — {names}",
                f"Sign in again so Dewcatcher can keep claiming games: {names}.",
                newly_flagged,
                f"/?login={newly_flagged[0]}" if len(newly_flagged) == 1 else "/?view=stores",
            )

    async def remove_leftover_containers(self) -> list[str]:
        """Remove claim containers that a failed clean-up left behind."""
        async with self._queue_lock:
            if self._jobs:
                return []
            try:
                return await asyncio.wait_for(
                    asyncio.to_thread(
                        self._docker.cleanup_managed_containers,
                        {"dewcatcher.managed": "true", "dewcatcher.kind": "fgc"},
                    ),
                    timeout=self._settings.docker_timeout_seconds + 5,
                )
            except Exception as exc:
                logger.warning("Could not remove leftover FGC containers: %s", exc)
                return []

    async def reconcile_interrupted_runs(self) -> tuple[int, list[str]]:
        """Mark runs interrupted by a restart as failed and remove their containers."""
        async with self._db.connect() as conn:
            await conn.execute(
                """
                UPDATE run_stores SET status = 'failed'
                WHERE run_id IN (SELECT id FROM runs WHERE status IN ('queued', 'running'))
                """
            )
            cursor = await conn.execute(
                """
                UPDATE runs
                SET status = 'failed',
                    error = COALESCE(error, 'Interrupted by control-plane restart'),
                    finished_at = COALESCE(finished_at, ?)
                WHERE status IN ('queued', 'running')
                """,
                (utc_now_iso(),),
            )
            interrupted = cursor.rowcount
            await conn.commit()
        removed = await self.remove_leftover_containers()
        if interrupted or removed:
            logger.info(
                "Startup reconciliation: %d interrupted run(s), %d orphan container(s) removed",
                interrupted,
                len(removed),
            )
        return interrupted, removed

    async def shutdown(self, timeout: float = 20.0) -> None:
        """Stop the active run and give it a chance to save its log and remove its container."""
        self._stopping = True
        if self._worker is None or self._worker.done():
            return
        self._worker.cancel()
        _, pending = await asyncio.wait({self._worker}, timeout=timeout)
        if pending:
            logger.warning("The active run did not finish during shutdown")


async def _wait_for[T](task: asyncio.Task[T]) -> T:
    return await asyncio.shield(task)
