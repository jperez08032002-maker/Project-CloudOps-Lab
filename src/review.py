"""Bounded, short-lived, single-use deletion reviews for the local app."""
import secrets
import threading
import time

class DeletionReviews:
    def __init__(self, ttl=300, capacity=256, clock=time.monotonic):
        self.ttl = ttl
        self.capacity = capacity
        self.clock = clock
        self.pending = {}
        self.lock = threading.Lock()

    def issue(self, scope, snapshot=None):
        with self.lock:
            now = self.clock()
            self.pending = {k: v for k, v in self.pending.items() if v[0] > now}
            while len(self.pending) >= self.capacity:
                self.pending.pop(next(iter(self.pending)))
            token = secrets.token_urlsafe(32)
            self.pending[token] = (now + self.ttl, scope, snapshot)
            return token

    def consume(self, token, scope):
        with self.lock:
            record = self.pending.get(token)
            if record is None:
                return False, None
            expiry, expected_scope, snapshot = record
            if expiry <= self.clock():
                del self.pending[token]
                return False, None
            if expected_scope != scope:
                return False, None
            del self.pending[token]
            return True, snapshot
