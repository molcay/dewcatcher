from __future__ import annotations

from datetime import tzinfo

from apscheduler.triggers.cron import CronTrigger


def parse_cron(value: str, timezone: tzinfo | str | None = None) -> CronTrigger:
    """Parse a five-field cron expression, raising ValueError with a readable message."""
    fields = value.split()
    if len(fields) != 5:
        raise ValueError("must have five parts, for example 0 9 * * *")
    # APScheduler counts days from Monday while cron counts from Sunday, so 1-5 would be wrong.
    if any(character.isdigit() for character in fields[4].split("/")[0]):
        raise ValueError("needs day names, for example mon-fri")
    try:
        return CronTrigger.from_crontab(value, timezone=timezone)
    except ValueError:
        raise ValueError("isn't a valid cron expression") from None
