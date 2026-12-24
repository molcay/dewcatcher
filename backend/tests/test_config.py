from __future__ import annotations

from pathlib import Path

import pytest

from app.config import (
    build_fgc_run_env,
    is_allowed_fgc_env_key,
    load_fgc_env,
    parse_env_file,
)
from app.services.host_paths import host_fgc_folder
from app.services.store_catalog import STORE_BY_ID, STORE_CATALOG


def test_parse_env_file_handles_quotes_comments_and_export(tmp_path: Path) -> None:
    env_file = tmp_path / "fgc.env"
    env_file.write_text(
        "\n".join(
            [
                "# comment",
                "",
                "STEAM_USERNAME=alice",
                "export STEAM_PASSWORD='p=a#ss'",
                'GOG_PASSWORD="quoted value"',
                "FANATICAL_OTP_CODES=111,222 # inline comment",
                "NOT_A_PAIR",
                "BAD-KEY=value",
                "EMPTY=",
            ]
        ),
        encoding="utf-8",
    )

    values = parse_env_file(env_file)

    assert values == {
        "STEAM_USERNAME": "alice",
        "STEAM_PASSWORD": "p=a#ss",
        "GOG_PASSWORD": "quoted value",
        "FANATICAL_OTP_CODES": "111,222",
        "EMPTY": "",
    }


def test_parse_env_file_missing_returns_empty(tmp_path: Path) -> None:
    assert parse_env_file(tmp_path / "missing.env") == {}


def test_load_fgc_env_filters_secrets_and_control_variables(tmp_path: Path) -> None:
    env_file = tmp_path / "fgc.env"
    env_file.write_text(
        "\n".join(
            [
                "STEAM_USERNAME=alice",
                "STEAM_PASSWORD=secret",
                "EG_PASSWORD=epic-secret",
                "FANATICAL_OTP_CODES=111,222",
                "TZ=Europe/Warsaw",
                "BROWSER_TIMEZONE=auto",
                "DEBUG=false",
                "SHOW=1",
                "DISCORD_WEBHOOK=https://discord.example/secret",
                "NOTIFY_SUMMARY=true",
                "EMAIL=mail@example.com",
                "PASSWORD=apprise-secret",
                "VNC_PASSWORD=leak",
                "VNC_URL=http://attacker.example",
                "NOVNC_PORT=9999",
                "SCHEDULER_HOURS=12",
                "SCHEDULER_FIXED_TIMES=*/5 * * * *",
                "STORES=steam,epic",
                "RESET_DB_GAMES=true",
                "BROWSER_DIR=/tmp/other",
                "SCREENSHOTS_DIR=/tmp/shots",
                "PUID=1000",
            ]
        ),
        encoding="utf-8",
    )

    values = load_fgc_env(env_file)

    assert values == {
        "STEAM_USERNAME": "alice",
        "STEAM_PASSWORD": "secret",
        "EG_PASSWORD": "epic-secret",
        "FANATICAL_OTP_CODES": "111,222",
        "TZ": "Europe/Warsaw",
        "BROWSER_TIMEZONE": "auto",
        "DEBUG": "false",
        "SHOW": "1",
        "PUID": "1000",
    }


def test_allowlist_rejects_unrelated_keys() -> None:
    assert is_allowed_fgc_env_key("STEAM_USERNAME")
    assert is_allowed_fgc_env_key("UNITY_ACCEPT_TOS")
    assert is_allowed_fgc_env_key("BROWSER_TIMEZONE_REFRESH")
    assert not is_allowed_fgc_env_key("DISCORD_WEBHOOK")
    assert not is_allowed_fgc_env_key("VNC_PASSWORD")
    assert not is_allowed_fgc_env_key("HOST_FGC_DATA_PATH")
    assert not is_allowed_fgc_env_key("STORES")


def test_build_fgc_run_env_forces_control_plane_values() -> None:
    env = build_fgc_run_env(
        ["steam", "gog"],
        {
            "STEAM_USERNAME": "alice",
            "STORES": "epic",
            "SCHEDULER_HOURS": "12",
            "VNC_LOGIN_TIMEOUT": "180",
            "VNC_PASSWORD": "",
        },
        vnc_login_timeout=15,
        vnc_password="random-password",
    )

    assert env["STEAM_USERNAME"] == "alice"
    assert env["STORES"] == "steam,gog"
    assert env["SCHEDULER_HOURS"] == "0"
    assert env["SCHEDULER_FIXED_TIMES"] == ""
    assert env["VNC_LOGIN_TIMEOUT"] == "15"
    assert env["VNC_PASSWORD"] == "random-password"
    assert env["RUN_ON_STARTUP"] == "true"
    assert env["RUN_ONCE"] == "false"
    assert env["RESET_DB_GAMES"] == "false"
    assert env["NOTIFY_TEST"] == "false"


def test_store_catalog_has_expected_profiles_and_ids() -> None:
    ids = [store.id for store in STORE_CATALOG]
    assert len(ids) == 14
    assert len(set(ids)) == 14
    assert STORE_BY_ID["fab"].fgc_profile == "epic"
    for store_id in ("itchio", "fanatical", "indiegala", "alienware"):
        assert STORE_BY_ID[store_id].fgc_profile == "base"
    assert STORE_BY_ID["steam"].fgc_profile == "steam"
    assert STORE_BY_ID["legacygames"].fgc_profile == "legacygames"


def test_settings_validate_scheduler_timezone(tmp_path: Path) -> None:
    from pydantic import ValidationError

    from tests.conftest import make_settings

    assert make_settings(tmp_path, scheduler_timezone="Europe/Warsaw").scheduler_timezone == (
        "Europe/Warsaw"
    )
    with pytest.raises(ValidationError, match="Unknown scheduler timezone"):
        make_settings(tmp_path, scheduler_timezone="Not/AZone")


def test_settings_validate_host_fgc_data_path(tmp_path: Path) -> None:
    from tests.conftest import make_settings

    settings = make_settings(tmp_path, host_fgc_data_path="")
    with pytest.raises(ValueError, match="HOST_FGC_DATA_PATH"):
        settings.validate_host_fgc_data_path()

    relative = make_settings(tmp_path, host_fgc_data_path="relative/path")
    with pytest.raises(ValueError, match="absolute"):
        relative.validate_host_fgc_data_path()

    absolute = make_settings(tmp_path, host_fgc_data_path=str(tmp_path / "fgc-data"))
    assert absolute.validate_host_fgc_data_path() == str(tmp_path / "fgc-data")


def test_fgc_folder_defaults_to_the_data_folder(tmp_path: Path) -> None:
    from tests.conftest import FakeDocker, make_settings

    docker = FakeDocker()
    settings = make_settings(tmp_path, host_fgc_data_path="")
    assert host_fgc_folder(settings, docker) == str((tmp_path / "data" / "fgc").resolve())
    docker.mount_sources["/app/data"] = "/srv/dewcatcher/data"
    assert host_fgc_folder(settings, docker) == "/srv/dewcatcher/data/fgc"
    chosen = make_settings(tmp_path, host_fgc_data_path="/srv/games")
    assert host_fgc_folder(chosen, docker) == "/srv/games"
