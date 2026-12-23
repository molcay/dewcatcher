from __future__ import annotations

import asyncio
import json

from app.services.log_bus import LogBus, format_sse_end, format_sse_log


async def test_log_bus_replays_filters_and_fans_out() -> None:
    bus = LogBus()
    bus.open("run-1")
    bus.publish("run-1", "first")
    bus.publish("run-1", "second")

    sub = bus.subscribe("run-1", after_seq=1)
    assert sub is not None
    assert sub.history == [(2, "second")]

    bus.publish("run-1", "third")
    assert await asyncio.wait_for(sub.queue.get(), timeout=1) == (3, "third")

    bus.close("run-1")
    assert await asyncio.wait_for(sub.queue.get(), timeout=1) is None
    assert bus.subscribe("run-1") is None
    assert not bus.is_active("run-1")


async def test_log_bus_publish_after_close_is_noop() -> None:
    bus = LogBus()
    bus.open("run-1")
    bus.publish("run-1", "one")
    bus.close("run-1")
    bus.publish("run-1", "two")
    assert bus.subscribe("run-1") is None


def test_sse_formatting() -> None:
    line = 'hello "world"\nnext'
    formatted = format_sse_log(7, line)
    assert formatted.startswith("id: 7\ndata: ")
    assert formatted.endswith("\n\n")
    payload = json.loads(formatted.split("data: ", 1)[1].strip())
    assert payload == {"line": line}
    assert format_sse_end() == "event: end\ndata: {}\n\n"
