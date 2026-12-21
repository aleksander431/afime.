"""Process-local sharing of encoded bytes. Call only after authorizing the request."""
from collections import OrderedDict
from concurrent.futures import Future
from threading import Lock
from time import monotonic


class SegmentPool:
    def __init__(self, byte_limit, ttl=30):
        self.limit = byte_limit
        self.ttl = ttl
        self._lock = Lock()
        self._pending = {}
        self._ready = OrderedDict()
        self._size = 0
        self._hits = self._joined = self._misses = self._failures = 0

    def _trim(self, now):
        # Fixed lifetime, ordered by completion. Reads do not extend it.
        while self._ready:
            expiry, _ = next(iter(self._ready.values()))
            if expiry > now and self._size <= self.limit:
                break
            _, (_, result) = self._ready.popitem(last=False)
            self._size -= len(result[0])

    def stats(self):
        with self._lock:
            self._trim(monotonic())
            return dict(hits=self._hits, joined=self._joined, misses=self._misses,
                        failures=self._failures, pending=len(self._pending),
                        bytes=self._size, limit=self.limit)

    def get(self, key, produce):
        with self._lock:
            self._trim(monotonic())
            if key in self._ready:
                self._hits += 1
                return self._ready[key][1]
            future = self._pending.get(key)
            owner = future is None
            if owner:
                self._misses += 1
                self._pending[key] = future = Future()
            else:
                self._joined += 1
        if not owner:
            return future.result(timeout=30)

        try:
            result = produce()
            with self._lock:
                if result is None:
                    self._failures += 1
                elif len(result[0]) <= self.limit:
                    now = monotonic()
                    self._ready[key] = (now + self.ttl, result)
                    self._size += len(result[0])
                    self._trim(now)
            future.set_result(result)
            return result
        except BaseException as error:
            with self._lock:
                self._failures += 1
            future.set_exception(error)
            raise
        finally:
            with self._lock:
                del self._pending[key]
