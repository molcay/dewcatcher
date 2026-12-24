from __future__ import annotations

import asyncio
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from app.config import Settings
from app.db import Database, utc_now_iso
from app.services.docker_client import DockerError
from app.services.fgc_runner import FgcRunner
from app.services.locks import ProfileLocks, StoreBusyError, StoreNotFoundError
from app.services.log_bus import LogBus
from app.services.runs import fetch_run as get_run
from tests.conftest import FakeDocker, make_settings, wait_until
from tests.test_fgc_history import fgc_database


@dataclass
class RunnerContext:
    settings: Settings
    db: Database
    docker: FakeDocker
    locks: ProfileLocks
    bus: LogBus
    runner: FgcRunner


@pytest.fixture
async def ctx(tmp_path: Path) -> RunnerContext:
    settings = make_settings(tmp_path)
    settings.ensure_directories()
    db = Database(settings.db_path)
    await db.initialize()
    docker = FakeDocker()
    locks = ProfileLocks()
    bus = LogBus()
    runner = FgcRunner(
        settings=settings,
        db=db,
        docker=docker,
        locks=locks,
        log_bus=bus,
    )
    yield RunnerContext(
        settings=settings,
        db=db,
        docker=docker,
        locks=locks,
        bus=bus,
        runner=runner,
    )
    await runner.shutdown(timeout=2)


async def fetch_run(ctx: RunnerContext, run_id: str) -> dict[str, Any]:
    async with ctx.db.connect() as conn:
        cursor = await conn.execute(
            """
            SELECT id, "trigger", status, container_id, exit_code,
                   error, started_at, finished_at, created_at
            FROM runs
            WHERE id = ?
            """,
            (run_id,),
        )
        row = await cursor.fetchone()
        await cursor.close()
    assert row is not None
    return dict(row)


async def fetch_store(ctx: RunnerContext, store_id: str = "steam") -> dict[str, Any]:
    async with ctx.db.connect() as conn:
        cursor = await conn.execute("SELECT * FROM stores WHERE id = ?", (store_id,))
        row = await cursor.fetchone()
        await cursor.close()
    assert row is not None
    return dict(row)


async def fetch_claims(ctx: RunnerContext) -> list[dict[str, Any]]:
    async with ctx.db.connect() as conn:
        cursor = await conn.execute(
            "SELECT id, store_id, run_id, title, raw_line FROM claimed_items ORDER BY id"
        )
        rows = [dict(row) for row in await cursor.fetchall()]
        await cursor.close()
    return rows


async def run_store(
    ctx: RunnerContext,
    *,
    store_id: str = "steam",
    chunks: list[bytes] | None = None,
    exit_code: int = 0,
    trigger: str = "manual",
) -> dict[str, Any]:
    ctx.docker.log_chunks = chunks or []
    ctx.docker.exit_code = exit_code
    queued = await ctx.runner.trigger([store_id], trigger=trigger)
    await wait_until(
        lambda: not ctx.runner._jobs,
        message=f"run {queued['id']} did not finish",
    )
    return await fetch_run(ctx, queued["id"])


async def test_successful_run_writes_logs_parses_claims_and_cleans_up(
    ctx: RunnerContext,
) -> None:
    ctx.settings.fgc_env_file.write_text(
        "\n".join(
            [
                "STEAM_USERNAME=alice",
                "STEAM_PASSWORD=secret",
                "DISCORD_WEBHOOK=https://discord.example/secret",
                "VNC_PASSWORD=attacker",
                "STORES=epic",
                "VNC_LOGIN_TIMEOUT=999",
                "TZ=Europe/Warsaw",
            ]
        ),
        encoding="utf-8",
    )
    raw = (
        "\x1b[32m✓ Claimed 'Café'!\x1b[0m\r\n"
        "✓ Claimed 'Café'!\r\r\n"
        "'Game B': claimed.\n"
        "✓ [Fanatical] Claimed 'Game C', its Steam key is activated.\r\n"
    ).encode()
    # Split inside a multibyte UTF-8 sequence and between \r and \n.
    cut = raw.index("é".encode()) + 1
    rest = raw[cut:]
    cr_cut = rest.index(b"\r\r\n") + 1
    ctx.docker.log_chunks = [raw[:cut], rest[:cr_cut], rest[cr_cut:]]

    queued = await ctx.runner.trigger(["steam"])
    run_id = queued["id"]
    await wait_until(lambda: not ctx.runner._jobs)
    run = await fetch_run(ctx, run_id)

    assert run["status"] == "succeeded"
    assert run["exit_code"] == 0
    assert run["error"] is None
    assert run["trigger"] == "manual"
    assert run["started_at"] is not None
    assert run["finished_at"] is not None
    assert run["container_id"] == "cid-000001"

    assert len(ctx.docker.created) == 1
    created = ctx.docker.created[0]
    assert created["id"] == "cid-000001"
    assert created["name"] == f"dewcatcher-fgc-{run_id}"
    assert created["image"] == ctx.settings.fgc_image
    assert created["command"] == ["python3", "main.py", "--once"]
    assert created["host_data_path"] == ctx.settings.host_fgc_data_path
    assert created["network"] == "dewcatcher_net"
    assert created["labels"] == {
        "dewcatcher.managed": "true",
        "dewcatcher.kind": "fgc",
        "dewcatcher.run_id": run_id,
        "dewcatcher.stores": "steam",
    }

    env = created["environment"]
    assert env["STEAM_USERNAME"] == "alice"
    assert env["STEAM_PASSWORD"] == "secret"
    assert env["TZ"] == "Europe/Warsaw"
    assert "DISCORD_WEBHOOK" not in env
    assert env["STORES"] == "steam"
    assert env["SCHEDULER_HOURS"] == "0"
    assert env["SCHEDULER_FIXED_TIMES"] == ""
    assert env["VNC_LOGIN_TIMEOUT"] == "15"
    assert env["RUN_ON_STARTUP"] == "true"
    assert env["RUN_ONCE"] == "false"
    assert env["RESET_DB_GAMES"] == "false"
    assert env["NOTIFY_TEST"] == "false"
    assert len(env["VNC_PASSWORD"]) >= 12
    assert env["VNC_PASSWORD"] != "attacker"

    assert ctx.docker.pulled == [ctx.settings.fgc_image]
    assert ctx.docker.started == ["cid-000001"]
    assert ctx.docker.removed == ["cid-000001"]
    assert not ctx.bus.is_active(run_id)

    log_lines = (
        (ctx.settings.runs_log_dir / f"{run_id}.log").read_text(encoding="utf-8").splitlines()
    )
    assert log_lines == [
        f"[dewcatcher] Starting run {run_id} for steam",
        f"[dewcatcher] Pulled image {ctx.settings.fgc_image}",
        f"[dewcatcher] Creating container dewcatcher-fgc-{run_id}",
        (f"[dewcatcher] Container dewcatcher-fgc-{run_id} started ({created['id'][:12]})"),
        "✓ Claimed 'Café'!",
        "✓ Claimed 'Café'!",
        "'Game B': claimed.",
        "✓ [Fanatical] Claimed 'Game C', its Steam key is activated.",
        "[dewcatcher] Container exited with code 0",
        "[dewcatcher] Couldn't read FGC's claim history, using its log instead",
        "[dewcatcher] Run finished with status succeeded",
    ]

    claims = await fetch_claims(ctx)
    assert [claim["title"] for claim in claims] == ["Café", "Game B", "Game C"]
    assert [claim["store_id"] for claim in claims] == ["steam", "steam", "fanatical"]
    assert all(claim["run_id"] == run_id for claim in claims)

    store = await fetch_store(ctx)
    assert store["last_run_at"] == run["finished_at"]
    assert store["needs_auth"] == 0


async def test_claims_are_deduplicated_across_runs_and_image_is_reused(
    ctx: RunnerContext,
) -> None:
    first = await run_store(
        ctx,
        chunks=[b"\xe2\x9c\x93 Claimed 'Game A'!\n'Game B': claimed.\n"],
    )
    assert first["status"] == "succeeded"
    assert ctx.docker.pulled == [ctx.settings.fgc_image]
    ctx.docker.pulled.clear()
    ctx.docker.log_chunks = [b"\xe2\x9c\x93 Claimed 'Game A'!\n\xe2\x9c\x93 Claimed 'Game C'!\n"]

    second = await run_store(ctx, chunks=ctx.docker.log_chunks)
    assert second["status"] == "succeeded"
    assert ctx.docker.pulled == []
    assert len(ctx.docker.created) == 2
    assert ctx.docker.removed == ["cid-000001", "cid-000002"]
    assert second["container_id"] == "cid-000002"

    claims = await fetch_claims(ctx)
    assert [(claim["title"], claim["run_id"]) for claim in claims] == [
        ("Game A", first["id"]),
        ("Game B", first["id"]),
        ("Game C", second["id"]),
    ]


async def test_auth_signal_sets_needs_auth_on_store(ctx: RunnerContext) -> None:
    chunks = [
        (
            b"INFO     [Steam] Open http://localhost:7080/?autoconnect=true "
            b"to finish manually (waiting 15s).\n"
        ),
        b"WARNING  [Steam] VNC login timed out \xe2\x80\x93 skipping.\n",
    ]
    run = await run_store(ctx, chunks=chunks)
    assert run["status"] == "needs_auth"
    assert run["exit_code"] == 0
    assert run["error"] is None
    store = await fetch_store(ctx)
    assert store["needs_auth"] == 1

    second = await run_store(ctx, chunks=chunks)
    assert second["status"] == "needs_auth"
    assert (await fetch_store(ctx))["needs_auth"] == 1


@pytest.mark.parametrize(
    ("exit_code", "chunks", "expected_status", "expected_error", "expect_needs_auth"),
    [
        (
            0,
            [b"ERROR    Fatal error during Steam flow\n"],
            "failed",
            "ERROR    Fatal error during Steam flow",
            False,
        ),
        (
            0,
            [
                b"WARNING  [Steam] VNC login timed out - skipping.\n",
                b"ERROR    Fatal error during Steam flow\n",
            ],
            "needs_auth",
            None,
            True,
        ),
        (
            1,
            [b"INFO     [Steam] Done\n"],
            "failed",
            "FGC container exited with code 1",
            False,
        ),
        (
            1,
            [b"WARNING  [Steam] manual login needed\n"],
            "failed",
            "FGC container exited with code 1",
            True,
        ),
    ],
)
async def test_run_status_precedence(
    ctx: RunnerContext,
    exit_code: int,
    chunks: list[bytes],
    expected_status: str,
    expected_error: str | None,
    expect_needs_auth: bool,
) -> None:
    run = await run_store(ctx, chunks=chunks, exit_code=exit_code)
    assert run["status"] == expected_status
    assert run["error"] == expected_error
    assert run["exit_code"] == exit_code
    assert (await fetch_store(ctx))["needs_auth"] == int(expect_needs_auth)
    assert ctx.docker.removed == ["cid-000001"]


async def test_create_failure_marks_run_failed_and_releases_lock(ctx: RunnerContext) -> None:
    ctx.docker.create_error = DockerError("cannot create container")
    run = await run_store(ctx)
    assert run["status"] == "failed"
    assert run["error"] == "cannot create container"
    assert run["container_id"] is None
    assert ctx.docker.created == []
    assert ctx.docker.removed == []
    assert not ctx.locks.is_locked("steam")

    log_text = (ctx.settings.runs_log_dir / f"{run['id']}.log").read_text(encoding="utf-8")
    assert "[dewcatcher] ERROR: cannot create container" in log_text
    assert "[dewcatcher] Run finished with status failed" in log_text


async def test_image_pull_failure_marks_run_failed(ctx: RunnerContext) -> None:
    ctx.docker.ensure_image_error = DockerError("image pull denied")
    run = await run_store(ctx)
    assert run["status"] == "failed"
    assert run["error"] == "image pull denied"
    assert ctx.docker.created == []


async def test_start_failure_removes_created_container(ctx: RunnerContext) -> None:
    ctx.docker.start_error = DockerError("start exploded")
    run = await run_store(ctx)
    assert run["status"] == "failed"
    assert run["error"] == "start exploded"
    assert run["container_id"] == "cid-000001"
    assert ctx.docker.removed == ["cid-000001"]


async def test_log_stream_failure_marks_run_failed_and_removes_container(
    ctx: RunnerContext,
) -> None:
    ctx.docker.stream_error = DockerError("log stream broke")
    run = await run_store(ctx)
    assert run["status"] == "failed"
    assert run["error"] == "FGC log stream failed: log stream broke"
    assert ctx.docker.removed == ["cid-000001"]


async def test_trigger_rejects_unknown_store(ctx: RunnerContext) -> None:
    with pytest.raises(StoreNotFoundError):
        await ctx.runner.trigger(["does-not-exist"])


async def test_reconcile_marks_interrupted_runs_and_cleans_managed_containers(
    ctx: RunnerContext,
) -> None:
    now = utc_now_iso()
    async with ctx.db.connect() as conn:
        await conn.execute(
            """
            INSERT INTO runs (id, "trigger", status, created_at)
            VALUES ('run-queued', 'manual', 'queued', ?)
            """,
            (now,),
        )
        await conn.execute(
            """
            INSERT INTO runs (id, "trigger", status, error, created_at)
            VALUES ('run-running', 'scheduled', 'running', 'existing error', ?)
            """,
            (now,),
        )
        await conn.execute(
            """
            INSERT INTO runs (id, "trigger", status, created_at)
            VALUES ('run-done', 'manual', 'succeeded', ?)
            """,
            (now,),
        )
        await conn.commit()
    ctx.docker.cleanup_returns = ["orphan-container"]

    interrupted, removed = await ctx.runner.reconcile_interrupted_runs()

    assert interrupted == 2
    assert removed == ["orphan-container"]
    assert ctx.docker.cleaned_labels == [{"dewcatcher.managed": "true", "dewcatcher.kind": "fgc"}]
    queued = await fetch_run(ctx, "run-queued")
    running = await fetch_run(ctx, "run-running")
    done = await fetch_run(ctx, "run-done")
    assert queued["status"] == "failed"
    assert queued["error"] == "Interrupted by control-plane restart"
    assert queued["finished_at"] is not None
    assert running["status"] == "failed"
    assert running["error"] == "existing error"
    assert running["finished_at"] is not None
    assert done["status"] == "succeeded"
    assert done["error"] is None
    assert done["finished_at"] is None


async def test_reconcile_does_not_fail_when_docker_cleanup_fails(
    ctx: RunnerContext,
) -> None:
    ctx.docker.cleanup_error = DockerError("proxy unavailable")
    interrupted, removed = await ctx.runner.reconcile_interrupted_runs()
    assert interrupted == 0
    assert removed == []


async def test_shutdown_cancels_active_run_flushes_logs_and_removes_container(
    ctx: RunnerContext,
) -> None:
    ctx.docker.stream_gate = threading.Event()
    queued = await ctx.runner.trigger(["steam"])
    run_id = queued["id"]
    await wait_until(
        lambda: ctx.docker.stream_started.is_set(),
        message="log stream did not start",
    )
    try:
        await ctx.runner.shutdown(timeout=5)
    finally:
        ctx.docker.stream_gate.set()

    run = await fetch_run(ctx, run_id)
    assert run["status"] == "failed"
    assert run["error"] == "Run interrupted by control-plane shutdown"
    assert run["finished_at"] is not None
    assert ctx.docker.removed == ["cid-000001"]
    assert not ctx.locks.is_locked("steam")
    log_text = (ctx.settings.runs_log_dir / f"{run_id}.log").read_text(encoding="utf-8")
    assert "Run interrupted by control-plane shutdown" in log_text
    assert "Run finished with status failed" in log_text


NOW = "2099-01-01 00:00:00"
LONG_AGO = "2020-01-01 00:00:00"


async def test_claims_come_from_the_fgc_database(ctx: RunnerContext) -> None:
    ctx.docker.fgc_database = fgc_database(
        ("steam", "Earlier game", "claimed", LONG_AGO, LONG_AGO),
        ("gog", "New game", "claimed", NOW, NOW),
        ("unknown-store", "Ignored", "claimed", NOW, NOW),
    )
    run = await run_store(ctx, chunks=["✓ Claimed 'Only in the log'!\n".encode()])
    assert [(c["store_id"], c["title"], c["run_id"]) for c in await fetch_claims(ctx)] == [
        ("steam", "Earlier game", None),
        ("gog", "New game", run["id"]),
    ]


@pytest.mark.parametrize("problem", ["error", "damaged"])
async def test_claims_fall_back_to_the_log(ctx: RunnerContext, problem: str) -> None:
    ctx.docker.read_error = DockerError("no access") if problem == "error" else None
    ctx.docker.fgc_database = b"damaged"
    run = await run_store(ctx, chunks=["✓ Claimed 'Game A'!\n".encode()])
    assert [(c["title"], c["run_id"]) for c in await fetch_claims(ctx)] == [("Game A", run["id"])]


async def test_one_container_at_a_time_and_results_per_store(ctx: RunnerContext) -> None:
    gate = ctx.docker.stream_gate = threading.Event()
    ctx.docker.log_chunks = [
        b"INFO     [Steam] Nothing new\n",
        b"WARNING  [Epic] manual login needed\n",
        "ERROR    ✗ GOG crashed\n".encode(),
    ]
    async with ctx.db.connect() as conn:
        await conn.execute("UPDATE stores SET needs_auth = 1 WHERE id IN ('steam', 'prime')")
        await conn.commit()
    first = await ctx.runner.trigger(["steam", "epic", "gog", "prime"])
    second = await ctx.runner.trigger(["steam", "ubisoft"])
    with pytest.raises(StoreBusyError):
        await ctx.runner.trigger(["epic", "steam"])
    await wait_until(ctx.docker.stream_started.is_set)
    await asyncio.sleep(0.05)
    assert len(ctx.docker.created) == 1
    gate.set()
    await wait_until(lambda: not ctx.runner._jobs)

    assert [c["labels"]["dewcatcher.run_id"] for c in ctx.docker.created] == [
        first["id"],
        second["id"],
    ]
    run = await get_run(ctx.db, first["id"])
    assert run is not None
    assert run["status"] == "needs_auth"
    assert run["error"] == "ERROR    ✗ GOG crashed"
    assert {s["store_id"]: s["status"] for s in run["stores"]} == {
        "steam": "succeeded",
        "epic": "needs_auth",
        "gog": "failed",
        "prime": "succeeded",
    }
    assert (await fetch_store(ctx, "steam"))["needs_auth"] == 0
    # The log never mentioned Prime, so nothing proves its login works.
    assert (await fetch_store(ctx, "prime"))["needs_auth"] == 1


async def test_run_is_stopped_at_the_time_limit(ctx: RunnerContext) -> None:
    ctx.settings.run_timeout_minutes_per_store = 0.001
    ctx.docker.stream_gate = threading.Event()
    ctx.docker.log_chunks = ["✓ Claimed 'Game A'!\n".encode()]
    run = await run_store(ctx, chunks=ctx.docker.log_chunks)
    assert run["status"] == "failed"
    assert run["error"] == "Stopped after 0.001 minutes without finishing"
    assert len(ctx.docker.stopped) == 1
    assert ctx.docker.removed == ["cid-000001"]
    assert [claim["title"] for claim in await fetch_claims(ctx)] == ["Game A"]


async def test_scheduled_runs_update_fgc(ctx: RunnerContext) -> None:
    ctx.docker.replaced_image = "sha256:old"
    assert (await run_store(ctx, trigger="scheduled"))["status"] == "succeeded"
    assert ctx.docker.updated_images == [ctx.settings.fgc_image]
    assert ctx.docker.removed_images == ["sha256:old"]

    # Offline, or with updates off, the image already here is used.
    ctx.docker.update_error = DockerError("registry unreachable")
    assert (await run_store(ctx, trigger="scheduled"))["status"] == "succeeded"
    ctx.settings.fgc_auto_update = False
    assert (await run_store(ctx, trigger="scheduled"))["status"] == "succeeded"
    assert len(ctx.docker.updated_images) == 1
    assert ctx.docker.pulled == []


async def test_leftover_containers_are_kept_while_a_run_is_active(ctx: RunnerContext) -> None:
    gate = ctx.docker.stream_gate = threading.Event()
    await ctx.runner.trigger(["steam"])
    assert await ctx.runner.remove_leftover_containers() == []
    assert ctx.docker.cleaned_labels == []
    gate.set()
    await wait_until(lambda: not ctx.runner._jobs)
    await ctx.runner.remove_leftover_containers()
    assert len(ctx.docker.cleaned_labels) == 1
