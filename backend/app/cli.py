from __future__ import annotations

import getpass
import sqlite3
import sys

from app.config import Settings
from app.security import hash_password
from app.services.auth import ACCOUNT_KEY

USAGE = """Usage: python -m app.cli COMMAND

  reset-account  Forget the account and sign everyone out. The next visit creates a new one.
  hash-password  Read a password and print an AUTH_PASSWORD_HASH value for .env."""


def _reset_account() -> int:
    settings = Settings()
    if settings.auth_password_configured:
        print("The password is set in .env, so change it there.", file=sys.stderr)
        return 1
    if not settings.db_path.is_file():
        print(f"No database at {settings.db_path}.", file=sys.stderr)
        return 1
    connection = sqlite3.connect(settings.db_path, timeout=10)
    try:
        with connection:
            connection.execute("DELETE FROM app_settings WHERE key = ?", (ACCOUNT_KEY,))
            connection.execute("DELETE FROM operator_sessions")
    finally:
        connection.close()
    print("Done. Open Dewcatcher right away to create a new account.")
    return 0


def _hash_password() -> int:
    if sys.stdin.isatty():
        password = getpass.getpass("Password: ")
        confirmation = getpass.getpass("Confirm password: ")
        if password != confirmation:
            print("Passwords did not match.", file=sys.stderr)
            return 1
    else:
        password = sys.stdin.read().rstrip("\r\n")

    if len(password) < 8:
        print("Password must be at least 8 characters.", file=sys.stderr)
        return 1

    print(hash_password(password))
    return 0


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args == ["reset-account"]:
        return _reset_account()
    if args == ["hash-password"]:
        return _hash_password()
    print(USAGE, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
