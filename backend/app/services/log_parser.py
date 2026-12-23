from __future__ import annotations

import re
from collections.abc import Sequence

_ANSI_RE = re.compile(
    r"""
    \x1B
    (?:
        \][^\x07\x1B]*(?:\x07|\x1B\\)   # OSC ... BEL or ST
      | \[[0-?]*[ -/]*[@-~]            # CSI
      | [PX^_][^\x1B]*(?:\x1B\\)?      # DCS/SOS/PM/APC strings
      | [@-Z\\-_]                      # two-character escapes
    )
    """,
    re.VERBOSE,
)

_DEBUG_LINE_RE = re.compile(r"(?:^|\])\s*DEBUG\s")

_CLAIM_PATTERNS = (
    re.compile(r"✓\s+(?:\[[^\]]+\]\s+)?Claimed '(.+?)'(?:\s+successfully)?!"),
    re.compile(r"✓\s+(?:\[[^\]]+\]\s+)?Claimed '(.+?)',"),
    re.compile(r"'(.+?)': claimed\.\s*$"),
    re.compile(r"✓\s+Redeemed '(.+?)' on (?:GOG|Legacy Games)"),
)

_AUTH_PATTERNS = (
    re.compile(r"manual login", re.IGNORECASE),
    re.compile(r"manual vnc", re.IGNORECASE),
    re.compile(r"requesting manual", re.IGNORECASE),
    re.compile(r"waiting for vnc", re.IGNORECASE),
    re.compile(r"finish manually", re.IGNORECASE),
    re.compile(r"falling back to vnc", re.IGNORECASE),
    re.compile(r"vnc login timed out", re.IGNORECASE),
    re.compile(r"login timed out", re.IGNORECASE),
    re.compile(r"timed out waiting for .*login", re.IGNORECASE),
    re.compile(r"not completed after (?:the )?vnc wait", re.IGNORECASE),
    re.compile(r"still not collected after vnc wait", re.IGNORECASE),
    re.compile(r"still not signed in, skipping", re.IGNORECASE),
    re.compile(r"not signed in to steam\b", re.IGNORECASE),
    re.compile(r"nobody answered", re.IGNORECASE),
    re.compile(r"captcha was not solved", re.IGNORECASE),
    re.compile(r"captcha human-check", re.IGNORECASE),
    re.compile(r"could not verify login", re.IGNORECASE),
    re.compile(
        r"\bopen https?://(?:localhost|127\.0\.0\.1):\d+",
        re.IGNORECASE,
    ),
    re.compile(r"could not find sign in button", re.IGNORECASE),
    re.compile(r"login failure", re.IGNORECASE),
    re.compile(r"signed out mid-run", re.IGNORECASE),
    re.compile(r"security code timeout", re.IGNORECASE),
    re.compile(r"verification required", re.IGNORECASE),
)

_CRASH_PATTERNS = (
    re.compile(r"\bcrashed\b", re.IGNORECASE),
    re.compile(r"\bfatal error\b", re.IGNORECASE),
    re.compile(r"Traceback \(most recent call last\)"),
    re.compile(r"unhandled exception", re.IGNORECASE),
)


def strip_ansi(text: str) -> str:
    """Remove terminal escape sequences and carriage returns from a log line."""
    return _ANSI_RE.sub("", text).replace("\r", "")


def _is_debug_line(line: str) -> bool:
    return _DEBUG_LINE_RE.search(line) is not None


def extract_claimed_title(line: str) -> str | None:
    """Extract a claimed or redeemed item title from an FGC log line."""
    for pattern in _CLAIM_PATTERNS:
        match = pattern.search(line)
        if match:
            title = match.group(1).strip()
            if title:
                return title
    return None


def is_auth_signal(line: str) -> bool:
    """Return True for log lines that indicate login, 2FA, or CAPTCHA intervention is needed."""
    if _is_debug_line(line):
        return False
    return any(pattern.search(line) is not None for pattern in _AUTH_PATTERNS)


def is_crash_signal(line: str) -> bool:
    """Return True for log lines that indicate an unexpected FGC failure."""
    if _is_debug_line(line):
        return False
    return any(pattern.search(line) is not None for pattern in _CRASH_PATTERNS)


# How FGC names each store in its log lines.
_STORE_LABELS = {
    "Steam": "steam",
    "Epic": "epic",
    "Epic Games": "epic",
    "Fab": "fab",
    "Prime": "prime",
    "Prime Gaming": "prime",
    "GOG": "gog",
    "Microsoft": "microsoft",
    "Ubisoft": "ubisoft",
    "Unity": "unity",
    "AliExpress": "aliexpress",
    "Itch.io": "itchio",
    "Fanatical": "fanatical",
    "IndieGala": "indiegala",
    "Alienware": "alienware",
    "Legacy Games": "legacygames",
}
_LABEL_CHOICES = "|".join(re.escape(label) for label in _STORE_LABELS)
_STORE_RE = re.compile(
    rf"\[({_LABEL_CHOICES})\]|✗ ({_LABEL_CHOICES}) crashed|▶ Running ({_LABEL_CHOICES}) claimer"
)


class LogParser:
    """Collects claims and problems per store from one run's log stream."""

    def __init__(self, store_ids: Sequence[str]) -> None:
        self._store_ids = tuple(store_ids)
        self._current = store_ids[0] if len(store_ids) == 1 else None
        # Stores the log mentioned at all.
        self.seen: set[str] = set()
        self.needs_auth: set[str] = set()
        self.crashes: dict[str, str] = {}
        # Problems in lines that came before any store was named.
        self.general_crash: str | None = None
        self.claims: list[tuple[str, str]] = []

    def feed(self, line: str) -> None:
        match = _STORE_RE.search(line)
        named = _STORE_LABELS[match[match.lastindex or 0]] if match else None
        if named in self._store_ids:
            self._current = named
            self.seen.add(named)
        if _is_debug_line(line):
            return
        store_id = named or self._current

        title = extract_claimed_title(line)
        if title is not None and store_id is not None:
            self.claims.append((store_id, title))
        if store_id is not None and store_id not in self._store_ids:
            # For example, a key for GOG while GOG isn't part of this run.
            return
        if is_auth_signal(line) and store_id is not None:
            self.needs_auth.add(store_id)
        if is_crash_signal(line):
            reason = line.strip()[:500]
            if store_id is None:
                self.general_crash = self.general_crash or reason
            else:
                self.crashes.setdefault(store_id, reason)
