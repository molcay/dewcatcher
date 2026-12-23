from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field


@dataclass(slots=True)
class _RunLogState:
    history: list[tuple[int, str]] = field(default_factory=list)
    subscribers: set[asyncio.Queue[tuple[int, str] | None]] = field(default_factory=set)
    next_seq: int = 1
    closed: bool = False


@dataclass(slots=True)
class LogSubscription:
    history: list[tuple[int, str]]
    queue: asyncio.Queue[tuple[int, str] | None]


class LogBus:
    """In-process fan-out of live run logs for SSE subscribers."""

    def __init__(self) -> None:
        self._states: dict[str, _RunLogState] = {}

    def open(self, run_id: str) -> None:
        self._states[run_id] = _RunLogState()

    def is_active(self, run_id: str) -> bool:
        return run_id in self._states

    def publish(self, run_id: str, line: str) -> None:
        state = self._states.get(run_id)
        if state is None or state.closed:
            return
        seq = state.next_seq
        state.next_seq += 1
        item = (seq, line)
        state.history.append(item)
        for queue in state.subscribers:
            queue.put_nowait(item)

    def close(self, run_id: str) -> None:
        state = self._states.pop(run_id, None)
        if state is None:
            return
        state.closed = True
        for queue in state.subscribers:
            queue.put_nowait(None)
        state.subscribers.clear()

    def subscribe(self, run_id: str, after_seq: int = 0) -> LogSubscription | None:
        """Atomically return replay history and register a live queue.

        Returns None when no live state exists (completed run or other process).
        """
        state = self._states.get(run_id)
        if state is None or state.closed:
            return None
        history = [(seq, line) for seq, line in state.history if seq > after_seq]
        queue: asyncio.Queue[tuple[int, str] | None] = asyncio.Queue()
        state.subscribers.add(queue)
        return LogSubscription(history=history, queue=queue)

    def unsubscribe(self, run_id: str, queue: asyncio.Queue[tuple[int, str] | None]) -> None:
        state = self._states.get(run_id)
        if state is not None:
            state.subscribers.discard(queue)


def format_sse_log(seq: int, line: str) -> str:
    payload = json.dumps({"line": line}, ensure_ascii=False)
    return f"id: {seq}\ndata: {payload}\n\n"


def format_sse_end() -> str:
    return "event: end\ndata: {}\n\n"
