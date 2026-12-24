from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.config import Settings, is_allowed_fgc_env_key
from app.main import create_app
from app.services.app_settings import FGC_FIELDS, NOTIFICATION_FIELDS
from tests.conftest import FakeDocker, make_settings, wait_for_run, wait_until

URL = "/api/settings/notifications"
API_TOKEN = "test-api-token-0123456789"
DISCORD = "https://discord.test/api/webhooks/1/super-secret"


def _auth_settings(tmp_path: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "auth_enabled": True,
        "auth_password": "correct horse",
        "auth_api_token": API_TOKEN,
    }
    values.update(overrides)
    return make_settings(tmp_path, **values)


@asynccontextmanager
async def _client(
    settings: Settings,
    requests: list[httpx.Request] | None = None,
    *,
    docker: FakeDocker | None = None,
) -> AsyncIterator[httpx.AsyncClient]:
    def handler(request: httpx.Request) -> httpx.Response:
        if requests is not None:
            requests.append(request)
        return httpx.Response(200)

    app = create_app(
        settings=settings,
        docker_backend=docker or FakeDocker(),
        notification_transport=httpx.MockTransport(handler),
    )
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers={"Authorization": f"Bearer {API_TOKEN}"},
        ) as client:
            yield client


async def _fields(client: httpx.AsyncClient) -> dict[str, Any]:
    response = await client.get(URL)
    assert response.status_code == 200
    return response.json()["fields"]


async def test_settings_are_locked_and_topic_hidden_without_sign_in(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, ntfy_topic="private-topic", discord_webhook_url=DISCORD)
    async with _client(settings) as client:
        response = await client.get(URL)
        assert response.json()["editable"] is False
        assert "private-topic" not in response.text
        assert "super-secret" not in response.text

        response = await client.patch(URL, json={"ntfy_url": "https://evil.test"})
        assert response.status_code == 403
        assert (await _fields(client))["ntfy_url"]["value"] == "https://ntfy.sh"


async def test_settings_require_authentication(tmp_path: Path) -> None:
    async with _client(_auth_settings(tmp_path)) as client:
        client.headers.pop("Authorization")
        assert (await client.get(URL)).status_code == 401
        assert (await client.patch(URL, json={"public_url": ""})).status_code == 401


async def test_saved_secret_is_used_immediately_encrypted_and_survives_restart(
    tmp_path: Path,
) -> None:
    settings = _auth_settings(tmp_path)
    requests: list[httpx.Request] = []
    async with _client(settings, requests) as client:
        assert (await client.post("/api/notifications/test")).status_code == 400

        response = await client.patch(URL, json={"discord_webhook_url": f" {DISCORD} "})
        assert response.status_code == 200
        assert "super-secret" not in response.text
        field = response.json()["fields"]["discord_webhook_url"]
        assert field["is_set"] and field["saved"] and field["value"] is None

        assert (await client.post("/api/notifications/test")).json()["sent"] == 1
        assert str(requests[-1].url) == DISCORD

    key_path = tmp_path / "data" / "settings.key"
    assert key_path.stat().st_mode & 0o777 == 0o600
    connection = sqlite3.connect(settings.db_path)
    rows = connection.execute("SELECT value, encrypted FROM app_settings").fetchall()
    connection.close()
    assert len(rows) == 1
    assert rows[0][1] == 1
    assert "super-secret" not in rows[0][0]

    async with _client(settings, requests) as client:
        assert (await client.post("/api/notifications/test")).json()["sent"] == 1
        assert str(requests[-1].url) == DISCORD


async def test_empty_value_overrides_default_and_null_restores_it(tmp_path: Path) -> None:
    settings = _auth_settings(tmp_path, discord_webhook_url=DISCORD, ntfy_topic="from-env")
    async with _client(settings) as client:
        fields = (
            await client.patch(URL, json={"discord_webhook_url": "", "ntfy_topic": "from-ui"})
        ).json()["fields"]
        assert fields["discord_webhook_url"]["is_set"] is False
        assert fields["discord_webhook_url"]["default_is_set"] is True
        assert fields["ntfy_topic"]["value"] == "from-ui"
        channels = (await client.get("/api/notifications/status")).json()["channels"]
        assert {item["name"]: item["configured"] for item in channels} == {
            "ntfy": True,
            "discord": False,
            "webhook": False,
        }

        fields = (
            await client.patch(URL, json={"discord_webhook_url": None, "ntfy_topic": None})
        ).json()["fields"]
        assert fields["discord_webhook_url"]["is_set"] is True
        assert fields["discord_webhook_url"]["saved"] is False
        assert fields["ntfy_topic"]["value"] == "from-env"


async def test_turning_notifications_off_applies_and_persists(tmp_path: Path) -> None:
    settings = _auth_settings(tmp_path, ntfy_topic="topic")
    async with _client(settings) as client:
        await client.patch(URL, json={"notifications_enabled": False})
        assert (await client.get("/api/notifications/status")).json()["active"] is False
    async with _client(settings) as client:
        assert (await _fields(client))["notifications_enabled"]["value"] is False


@pytest.mark.parametrize(
    "bad",
    [
        {"discord_webhook_url": '"https://discord.test/super-secret"'},
        {"discord_webhook_url": "https://"},
        {"webhook_url": "ftp://hook.test/super-secret"},
        {"webhook_token": "super-secret\r\nX-Injected: 1"},
        {"ntfy_token": "super-secrét"},
        {"ntfy_url": ""},
        {"ntfy_topic": "x" * 2049},
    ],
)
async def test_invalid_values_save_nothing_and_are_not_echoed(
    tmp_path: Path, bad: dict[str, str]
) -> None:
    async with _client(_auth_settings(tmp_path)) as client:
        response = await client.patch(URL, json={"public_url": "https://new.test", **bad})
        assert response.status_code == 422
        assert isinstance(response.json()["detail"], str)
        assert "super-secr" not in response.text
        assert not any(field["saved"] for field in (await _fields(client)).values())


async def test_unknown_field_is_rejected(tmp_path: Path) -> None:
    async with _client(_auth_settings(tmp_path)) as client:
        response = await client.patch(URL, json={"auth_enabled": False})
        assert response.status_code == 422


@pytest.mark.parametrize("damage", ["missing", "invalid"])
async def test_lost_key_does_not_stop_startup(tmp_path: Path, damage: str) -> None:
    settings = _auth_settings(tmp_path)
    async with _client(settings) as client:
        await client.patch(URL, json={"discord_webhook_url": DISCORD, "ntfy_topic": "topic"})

    if damage == "missing":
        settings.settings_key_path.unlink()
    else:
        settings.settings_key_path.write_text("not a key")

    async with _client(settings) as client:
        fields = await _fields(client)
        assert fields["discord_webhook_url"]["unreadable"] is True
        assert fields["discord_webhook_url"]["is_set"] is False
        assert fields["ntfy_topic"]["value"] == "topic"

        response = await client.patch(URL, json={"discord_webhook_url": DISCORD})
        if damage == "missing":
            assert response.json()["fields"]["discord_webhook_url"]["unreadable"] is False
        else:
            assert response.status_code == 500
            assert settings.settings_key_path.read_text() == "not a key"


async def test_run_notifications_use_saved_public_url(tmp_path: Path) -> None:
    requests: list[httpx.Request] = []
    docker = FakeDocker()
    docker.exit_code = 1
    settings = _auth_settings(tmp_path)
    async with _client(settings, requests, docker=docker) as client:
        await client.patch(
            URL, json={"ntfy_topic": "topic", "public_url": "https://dewcatcher.test/"}
        )
        run_id = (await client.post("/api/stores/steam/run")).json()["id"]
        await wait_for_run(client, run_id)
        await wait_until(lambda: bool(requests))
        assert json.loads(requests[0].content)["click"].startswith("https://dewcatcher.test/?")


async def test_webhook_url_is_not_logged(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    async with _client(_auth_settings(tmp_path)) as client:
        await client.patch(URL, json={"discord_webhook_url": DISCORD})
        assert (await client.post("/api/notifications/test")).json()["sent"] == 1
    assert "super-secret" not in caplog.text


def test_empty_key_file_setting_uses_data_dir(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, settings_key_file="")
    assert settings.settings_key_path == tmp_path / "data" / "settings.key"


FGC_URL = "/api/settings/fgc"


async def _fgc_fields(client: httpx.AsyncClient) -> dict[str, Any]:
    response = await client.get(FGC_URL)
    assert response.status_code == 200
    return {
        key: field
        for section in response.json()["sections"]
        for key, field in section["fields"].items()
    }


def test_every_fgc_field_is_allowed_in_containers() -> None:
    assert all(is_allowed_fgc_env_key(key) for key in FGC_FIELDS if key != "FGC_EXTRA")
    assert not set(FGC_FIELDS) & set(NOTIFICATION_FIELDS)


async def test_fgc_settings_are_locked_and_private_without_sign_in(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.fgc_env_file.write_text("STEAM_USERNAME=private-user\nSTEAM_PASSWORD=super-secret\n")
    async with _client(settings) as client:
        response = await client.get(FGC_URL)
        assert response.json()["editable"] is False
        assert "private-user" not in response.text
        assert "super-secret" not in response.text
        assert (await _fgc_fields(client))["STEAM_PASSWORD"]["is_set"] is True
        response = await client.patch(FGC_URL, json={"STEAM_USERNAME": "someone"})
        assert response.status_code == 403


async def test_saved_accounts_reach_run_and_login_containers(tmp_path: Path) -> None:
    docker = FakeDocker()
    settings = _auth_settings(tmp_path)
    settings.fgc_env_file.write_text(
        "STEAM_USERNAME=file-user\nSTEAM_PASSWORD=file-pass\nPUID=1000\n"
        "EG_OTPKEY=OLDKEY\nGOG_EMAIL=gog@file.test\nSTEAM_CLAIM_DLC=true\n"
    )
    async with _client(settings, docker=docker) as client:
        response = await client.patch(
            FGC_URL,
            json={
                "STEAM_PASSWORD": " super-secret #1 ",
                "EG_OTP_KEY": "jbsw y3dp ehpk 3pxp",
                "GOG_EMAIL": "",
                "STEAM_CLAIM_DLC": False,
                "TZ": "Europe/Warsaw",
            },
        )
        assert response.status_code == 200
        assert "super-secret" not in response.text
        assert "JBSW" not in response.text

        run_id = (await client.post("/api/stores/steam/run")).json()["id"]
        await wait_for_run(client, run_id)
        assert (await client.post("/api/stores/gog/login")).is_success

        assert len(docker.created) == 2
        for created in docker.created:
            env = created["environment"]
            assert env["STEAM_USERNAME"] == "file-user"
            assert env["STEAM_PASSWORD"] == " super-secret #1 "
            assert env["PUID"] == "1000"
            assert env["EG_OTP_KEY"] == "JBSWY3DPEHPK3PXP"
            assert "EG_OTPKEY" not in env
            assert "GOG_EMAIL" not in env
            assert env["STEAM_CLAIM_DLC"] == "false"
            assert env["TZ"] == "Europe/Warsaw"

    connection = sqlite3.connect(settings.db_path)
    rows = dict(connection.execute("SELECT key, value FROM app_settings").fetchall())
    connection.close()
    assert "super-secret" not in rows["STEAM_PASSWORD"]
    assert "JBSW" not in rows["EG_OTP_KEY"]


async def test_fgc_env_is_imported_once(tmp_path: Path) -> None:
    settings = _auth_settings(tmp_path)
    settings.fgc_env_file.write_text(
        "STEAM_USERNAME=file-user\nSTEAM_PASSWORD='super secret'\nMS_CLAIM_DLC=no\n"
        "UBI_OTPKEY=JBSWY3DPEHPK3PXP\nGOG_OTP_KEY=123456\nPUID=1000\nPG_EMAIL=\nSTORES=all\n"
    )
    async with _client(settings) as client:
        response = await client.get(FGC_URL)
        assert "super secret" not in response.text
        assert response.json()["imported_file"] == "fgc.env"
        fields = await _fgc_fields(client)
        assert fields["STEAM_USERNAME"]["value"] == "file-user"
        assert fields["STEAM_PASSWORD"]["is_set"] and fields["STEAM_PASSWORD"]["saved"]
        assert fields["MS_CLAIM_DLC"]["value"] is False
        assert fields["UBI_OTP_KEY"]["saved"] is True
        assert fields["PG_EMAIL"]["saved"] is False
        # Nothing is lost: a key we'd refuse and options without a field are passed on.
        assert fields["FGC_EXTRA"]["names"] == ["GOG_OTP_KEY", "PUID"]
        env = client._transport.app.state.app_settings.fgc_env()
        assert env == {
            "STEAM_USERNAME": "file-user",
            "STEAM_PASSWORD": "super secret",
            "MS_CLAIM_DLC": "false",
            "UBI_OTP_KEY": "JBSWY3DPEHPK3PXP",
            "GOG_OTP_KEY": "123456",
            "PUID": "1000",
        }
        await client.patch(FGC_URL, json={"STEAM_USERNAME": None})

    connection = sqlite3.connect(settings.db_path)
    stored = str(connection.execute("SELECT value FROM app_settings").fetchall())
    connection.close()
    assert "super secret" not in stored and "123456" not in stored

    settings.fgc_env_file.write_text("STEAM_USERNAME=edited-user\n")
    async with _client(settings) as client:
        assert (await _fgc_fields(client))["STEAM_USERNAME"]["value"] == ""
        env = client._transport.app.state.app_settings.fgc_env()
        assert env["PUID"] == "1000" and "STEAM_USERNAME" not in env
        settings.fgc_env_file.unlink()
        assert (await client.get(FGC_URL)).json()["imported_file"] is None


async def test_failed_import_keeps_using_the_file(tmp_path: Path) -> None:
    key_file = tmp_path / "broken.key"
    key_file.write_text("not a key")
    settings = _auth_settings(tmp_path, settings_key_file=key_file)
    settings.fgc_env_file.write_text("STEAM_PASSWORD=super-secret\n")
    async with _client(settings) as client:
        assert (await client.get(FGC_URL)).json()["imported_file"] is None
        env = client._transport.app.state.app_settings.fgc_env()
        assert env == {"STEAM_PASSWORD": "super-secret"}


async def test_other_fgc_options(tmp_path: Path) -> None:
    async with _client(_auth_settings(tmp_path)) as client:
        response = await client.patch(
            FGC_URL, json={"FGC_EXTRA": "# mine\nPUID=1000\n\nDEBUG = 'a # b'\n"}
        )
        assert response.status_code == 200
        assert (await _fgc_fields(client))["FGC_EXTRA"]["names"] == ["DEBUG", "PUID"]
        env = client._transport.app.state.app_settings.fgc_env()
        assert env == {"PUID": "1000", "DEBUG": "a # b"}
        for bad in ("VNC_PASSWORD=super-secret", "super-secret", "PUID=1\nPUID=2"):
            response = await client.patch(FGC_URL, json={"FGC_EXTRA": bad})
            assert response.status_code == 422
            assert "super-secret" not in response.text


@pytest.mark.parametrize(
    ("bad", "expected"),
    [
        ({"PG_OTP_KEY": "123456"}, "Prime Gaming: 2FA key"),
        ({"TZ": "Mars/Olympus"}, "time zone"),
        ({"TZ": "Europe"}, "time zone"),
        ({"STEAM_PASSWORD": "super-secret\nSTORES=all"}, "Steam: Password"),
        ({"STEAM_SEARCH": "true"}, "on or off"),
        ({"STEAM_USERNAME": True}, "must be text"),
        ({"VNC_PASSWORD": "super-secret"}, "unknown setting"),
        ({"discord_webhook_url": "https://discord.test/super-secret"}, "unknown setting"),
    ],
)
async def test_invalid_fgc_values_save_nothing(
    tmp_path: Path, bad: dict[str, Any], expected: str
) -> None:
    async with _client(_auth_settings(tmp_path)) as client:
        response = await client.patch(FGC_URL, json={"EG_EMAIL": "a@b.test", **bad})
        assert response.status_code == 422
        assert expected.lower() in response.json()["detail"].lower()
        assert "super-secret" not in response.text
        assert not any(field["saved"] for field in (await _fgc_fields(client)).values())


def _write_worker(settings: Settings) -> None:
    worker = {
        "id": "twitch-miner",
        "name": "Twitch Miner",
        "platform": "twitch",
        "image": "miner:latest",
        "host_data_path": "/host/twitch",
        "environment": {"TZ": "UTC", "OTHER": "kept"},
    }
    settings.drop_workers_file.write_text(json.dumps({"workers": [worker]}), encoding="utf-8")


WORKERS_URL = "/api/settings/drop-workers"
WORKER_TZ = "worker:twitch-miner:TZ"
WORKER_STOP = "worker:twitch-miner:stop_timeout"


async def test_worker_options_apply_on_restart_and_can_be_restored(tmp_path: Path) -> None:
    settings = _auth_settings(tmp_path)
    _write_worker(settings)
    docker = FakeDocker()
    action = "/api/drop-workers/twitch-miner"
    async with _client(settings, docker=docker) as client:
        section = (await client.get(WORKERS_URL)).json()["sections"][0]
        assert section["title"] == "Twitch Miner"
        assert section["fields"][WORKER_TZ]["value"] == "UTC"
        assert section["fields"][WORKER_STOP]["value"] == "30"

        await client.post(f"{action}/start")
        response = await client.patch(
            WORKERS_URL, json={WORKER_TZ: "Europe/Warsaw", WORKER_STOP: "60"}
        )
        assert response.status_code == 200
        assert response.json()["sections"][0]["fields"][WORKER_TZ]["saved"] is True
        assert len(docker.created) == 1
        assert (await client.get(action)).json()["restart_needed"] is True

        restarted = (await client.post(f"{action}/restart")).json()
        assert restarted["restart_needed"] is False
        assert docker.created[-1]["environment"] == {"TZ": "Europe/Warsaw", "OTHER": "kept"}
        assert docker.created[-1]["stop_timeout"] == 60

    # Saved values are read back after Dewcatcher restarts.
    async with _client(settings, docker=docker) as client:
        assert (await client.get(action)).json()["restart_needed"] is False
        await client.patch(WORKERS_URL, json={WORKER_TZ: None, WORKER_STOP: None})
        await client.post(f"{action}/restart")
        assert docker.created[-1]["environment"]["TZ"] == "UTC"
        assert docker.created[-1]["stop_timeout"] == 30


@pytest.mark.parametrize(
    "changes",
    [
        {WORKER_TZ: "Warsaw"},
        {WORKER_STOP: "0"},
        {WORKER_STOP: "601"},
        {WORKER_STOP: "soon"},
        {WORKER_STOP: ""},
        {"worker:twitch-miner:image": "evil:latest"},
        {"worker:unknown:TZ": "UTC"},
        {"STEAM_USERNAME": "x"},
    ],
)
async def test_invalid_worker_options_save_nothing(tmp_path: Path, changes: dict[str, str]) -> None:
    settings = _auth_settings(tmp_path)
    _write_worker(settings)
    async with _client(settings) as client:
        response = await client.patch(WORKERS_URL, json=changes)
        assert response.status_code == 422
        section = (await client.get(WORKERS_URL)).json()["sections"][0]
        assert not any(field["saved"] for field in section["fields"].values())


async def test_worker_options_are_locked_without_sign_in(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    _write_worker(settings)
    async with _client(settings) as client:
        assert (await client.get(WORKERS_URL)).json()["editable"] is False
        response = await client.patch(WORKERS_URL, json={WORKER_TZ: "UTC"})
        assert response.status_code == 403
