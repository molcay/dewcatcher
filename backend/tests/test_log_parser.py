from __future__ import annotations

import pytest

from app.services.log_parser import (
    LogParser,
    extract_claimed_title,
    is_auth_signal,
    is_crash_signal,
    strip_ansi,
)


def test_strip_ansi_removes_csi_and_osc_sequences() -> None:
    raw = "\x1b[1;32m✓ Claimed 'Game'!\x1b[0m\x1b]0;title\x07 done"
    assert strip_ansi(raw) == "✓ Claimed 'Game'! done"


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("[12/21/26 22:30:41] INFO     ✓ Claimed 'Game A' successfully!", "Game A"),
        ("✓ Claimed 'Game B'!", "Game B"),
        (
            "✓ [Fanatical] Claimed 'Game C', its Steam key is activated at the end of this run.",
            "Game C",
        ),
        ("✓ [Itch.io] Claimed 'Game D'!", "Game D"),
        ("✓ [IndieGala] Claimed 'Game E'!", "Game E"),
        ("[12/21/26 22:30:41] INFO     'Game F': claimed.", "Game F"),
        ("✓ Claimed 'Assassin's Creed' successfully!", "Assassin's Creed"),
        ("✓ Redeemed 'Old Key' on GOG!", "Old Key"),
        ("✓ Redeemed 'Legacy Game' on Legacy Games, it is in your free games.", "Legacy Game"),
        ("[Fanatical] 'Game G' already claimed.", None),
        ("'Game H' already claimed in an earlier run.", None),
        ("[Fanatical] 'Game I' still has an unfinished step, not claimed.", None),
        ("• Game J (Steam) DLC", None),
    ],
)
def test_extract_claimed_title(line: str, expected: str | None) -> None:
    assert extract_claimed_title(line) == expected


@pytest.mark.parametrize(
    "line",
    [
        "WARNING  [Fab] EG_EMAIL / EG_PASSWORD are not set, manual login needed.",
        "WARNING  [Epic] Automated Epic login failed – requesting manual login via VNC.",
        "WARNING  [Steam] VNC login timed out – skipping.",
        "WARNING  [Prime Gaming] Prime login still not completed after VNC wait – skipping.",
        "WARNING  Nobody answered the last prompt, the rest of this run skips it.",
        "WARNING  A captcha was not solved, so 2 more game(s) wait for the next run.",
        (
            "WARNING  [AliExpress] Verification required "
            "(e.g., 6-digit email verification code or CAPTCHA)!"
        ),
        (
            "WARNING  [Prime Gaming] ⚠️ Amazon security code verification required! "
            "Open http://localhost:7080 to enter the code via VNC."
        ),
        (
            "INFO     [Steam] Open http://localhost:7080/?autoconnect=true "
            "to finish manually (waiting 15s)."
        ),
        "WARNING  [Steam] Could not verify login, continuing as unknown",
        "WARNING  [GOG] Not logged in to GOG – need manual login via VNC.",
        "ERROR    Aborting Epic Games flow due to login failure.",
        "ERROR    Prime Gaming signed out mid-run, 2 game(s) left for the next run.",
        "WARNING  [Fanatical] No credentials set (FANATICAL_EMAIL/PASSWORD). Waiting for VNC...",
        "WARNING  [GOG] GOG login timed out – code not redeemed: ABC",
        "ERROR    Timed out waiting for AliExpress login.",
        "ERROR    Could not find Sign in button or username.",
        "WARNING  [Steam] Automated login failed. Falling back to VNC manual login…",
    ],
)
def test_auth_signals(line: str) -> None:
    assert is_auth_signal(line)


@pytest.mark.parametrize(
    "line",
    [
        "INFO     [Steam] Not signed in – attempting automated login (attempt 1/3)…",
        "INFO     🔓 Signed in as: user@example.com",
        "DEBUG    Captcha check failed: timeout",
        "DEBUG    Automated login stuck (captcha?). Falling back to VNC...",
        "INFO     noVNC (VNC via browser) is running on http://localhost:7080/?autoconnect=true",
        "INFO     ✓ Claimed 'Game A' successfully!",
        "INFO     [Fanatical] 'Game B' already claimed.",
    ],
)
def test_non_auth_lines(line: str) -> None:
    assert not is_auth_signal(line)


@pytest.mark.parametrize(
    "line",
    [
        "ERROR    ✗ Steam crashed",
        "ERROR    Fatal error during Microsoft flow",
        "Traceback (most recent call last):",
        "ERROR    Fatal error",
    ],
)
def test_crash_signals(line: str) -> None:
    assert is_crash_signal(line)


def test_debug_lines_are_ignored_for_status_signals() -> None:
    debug_line = "[12/21/26 22:30:41] DEBUG    Fatal error would be ignored here"
    assert not is_auth_signal(debug_line)
    assert not is_crash_signal(debug_line)

    parser = LogParser(["steam"])
    parser.feed(debug_line)
    assert not parser.crashes
    assert not parser.needs_auth


def test_signals_belong_to_the_store_named_last() -> None:
    parser = LogParser(["steam", "epic", "itchio", "legacygames"])
    for line in (
        "ERROR    Fatal error before any store",
        "DEBUG    ▶ Running Steam claimer…",
        "INFO     ✓ Claimed 'Game A' successfully!",
        "WARNING  [Epic] VNC login timed out – skipping.",
        "INFO     ✓ [Itch.io] Claimed 'Game B'!",
        "ERROR    ✗ Legacy Games crashed",
        "ERROR    Fatal error during Legacy Games flow",
        # Not part of this run, so it doesn't change the current store.
        "WARNING  [GOG] GOG login timed out – code not redeemed: ABC",
    ):
        parser.feed(line)

    assert parser.claims == [("steam", "Game A"), ("itchio", "Game B")]
    assert parser.needs_auth == {"epic"}
    assert parser.crashes == {"legacygames": "ERROR    ✗ Legacy Games crashed"}
    assert parser.general_crash == "ERROR    Fatal error before any store"
    assert parser.seen == {"steam", "epic", "itchio", "legacygames"}


def test_single_store_runs_need_no_label() -> None:
    parser = LogParser(["alienware"])
    parser.feed("INFO     'Game F': claimed.")
    assert parser.claims == [("alienware", "Game F")]
    assert not parser.seen
