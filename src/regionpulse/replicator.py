"""Local replication emulator (one direction per link).

It copies locally written rows from one regional store to the other with a configurable
delay, can be paused (by hand or by a bounded lab experiment that expires on its own), and
can deliver a batch out of order. It exists to exercise failure handling; it does not claim
to reproduce DynamoDB global table behaviour.
"""

from __future__ import annotations

import random
from collections import deque

from .store import RegionStore, StoreUnavailable

PAUSE_KEY = "fault:replication-pause"


class ReplicationLink:
    def __init__(self, src: RegionStore, dst: RegionStore, clock, delay_s: float = 2.0,
                 shuffle_seed: int | None = None) -> None:
        self.src = src
        self.dst = dst
        self.clock = clock
        self.delay_s = delay_s
        self.manual_pause = False
        self._cursor = 0
        self._queue: deque = deque()
        self._rng = random.Random(shuffle_seed) if shuffle_seed is not None else None
        self.stats = {"delivered": 0, "replayed": 0, "conflicts": 0}

    @property
    def name(self) -> str:
        return f"{self.src.region}->{self.dst.region}"

    def paused(self) -> bool:
        if self.manual_pause:
            return True
        try:
            flag = self.src.control_get(PAUSE_KEY)
        except StoreUnavailable:
            return True
        return bool(flag) and self.clock.now() < flag["expires_at"]

    @property
    def pending(self) -> int:
        return len(self._queue)

    def skip_existing(self) -> None:
        """Start after the rows already in the source (used after seeding identical history in both stores)."""
        rows = self.src.rows_after(self._cursor, limit=1_000_000)
        if rows:
            self._cursor = rows[-1].seq

    def poll(self) -> int:
        """Pick up new rows and deliver the ones whose delay has passed. Returns rows delivered."""
        try:
            for row in self.src.rows_after(self._cursor):
                self._queue.append((self.clock.now() + self.delay_s, row))
                self._cursor = row.seq
        except StoreUnavailable:
            return 0
        if self.paused():
            return 0
        now = self.clock.now()
        ready = []
        while self._queue and self._queue[0][0] <= now:
            ready.append(self._queue.popleft()[1])
        if self._rng is not None:
            self._rng.shuffle(ready)
        delivered = 0
        for i, row in enumerate(ready):
            try:
                outcome = self.dst.apply_replicated(row)
            except StoreUnavailable:
                # Put the rest back at the front, in their original order, and try later.
                for r in reversed(ready[i:]):
                    self._queue.appendleft((now, r))
                break
            if outcome == "created":
                self.stats["delivered"] += 1
                delivered += 1
            elif outcome == "replay":
                self.stats["replayed"] += 1
            else:
                self.stats["conflicts"] += 1
        return delivered
