"""Arrival-ordered, bounded Smart batching. Only the anchor owns each batch."""

import asyncio
from dataclasses import dataclass, field
from itertools import count


@dataclass(frozen=True)
class Arrival:
    arrival_seq: int
    value: object


@dataclass
class _Batch:
    future: asyncio.Future
    arrivals: list = field(default_factory=list)
    timer: asyncio.TimerHandle | None = None
    started: float = 0.0
    last_sender: str = ''


class SmartMerger:
    def __init__(self):
        self._sequence = count(1)
        self._batches = {}

    def arrival(self, value):
        return Arrival(next(self._sequence), value)

    def _seal(self, key, batch):
        if self._batches.get(key) is batch:
            del self._batches[key]
        if batch.timer is not None:
            batch.timer.cancel()
        if not batch.future.done():
            batch.future.set_result(tuple(sorted(batch.arrivals, key=lambda item: item.arrival_seq)))

    async def offer(self, key, arrival, *, wait, limit, strong=False, sender_id='', max_wait=None):
        batch = self._batches.get(key)
        if strong or wait <= 0 or limit <= 1:
            if batch is not None:
                self._seal(key, batch)
            return (arrival,)
        loop = asyncio.get_running_loop()
        now = loop.time()
        if batch is not None and batch.timer is not None and now >= batch.timer.when():
            self._seal(key, batch)
            batch = None
        if batch is not None:
            batch.arrivals.append(arrival)
            if len(batch.arrivals) >= limit:
                self._seal(key, batch)
            elif sender_id and batch.last_sender == sender_id:
                ceiling = batch.started + (max(wait, max_wait) if max_wait is not None else wait)
                target = min(ceiling, now + wait)
                if batch.timer is not None and target > batch.timer.when():
                    batch.timer.cancel()
                    batch.timer = loop.call_at(target, self._seal, key, batch)
            elif sender_id:
                batch.last_sender = sender_id
            return ()
        batch = self._batches[key] = _Batch(loop.create_future(), [arrival], started=now, last_sender=sender_id or '')
        batch.timer = loop.call_at(now + wait, self._seal, key, batch)
        try:
            return await asyncio.shield(batch.future)
        finally:
            self._seal(key, batch)

    def flush(self, key):
        batch = self._batches.get(key)
        if batch is not None:
            self._seal(key, batch)

    def close(self):
        for key, batch in tuple(self._batches.items()):
            self._seal(key, batch)
