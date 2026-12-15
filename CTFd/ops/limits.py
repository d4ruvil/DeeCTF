"""Guards for the container start path: one start per (account, challenge) at a time, and a global
cap on concurrent starts. Both live in Redis so they hold across gunicorn workers."""

import time
import uuid
from contextlib import contextmanager

from CTFd.cache import cache
from CTFd.utils import get_config

LOCK_TTL = 180  # longer than a slow start (image pull); released in `finally` anyway
SLOTS = "deectf_ops:start_slots"
RETRY_AFTER = 5


def redis():
    """The raw Redis client behind CTFd's cache, or None (simple/filesystem cache)."""
    return getattr(getattr(cache, "cache", None), "_write_client", None)


def max_starts():
    try:
        return int(get_config("ops_max_concurrent_starts", default=8) or 0)
    except (TypeError, ValueError):
        return 8


def count_busy():
    r = redis()
    if r is not None:
        r.hincrby(f"deectf_ops:st:{int(time.time() // 60)}", "busy", 1)


@contextmanager
def start_guard(account_id, challenge_id, user_id=None):
    """Yields None when the caller may start the instance, else a (http_status, message) refusal.
    user_id is given when team members run their own instances, so two members can start at once."""
    lock = f"deectf_ops_start_lock:{account_id}:{challenge_id}" + (
        f":{user_id}" if user_id else ""
    )
    if not cache.add(
        lock, 1, timeout=LOCK_TTL
    ):  # SETNX: a twin request is already starting it
        yield 409, f"This instance is already starting. Retry in {RETRY_AFTER} s."
        return
    r, limit, token = redis(), max_starts(), uuid.uuid4().hex
    try:
        if r is not None and limit > 0:
            # Sorted set of start tokens scored by time: entries older than LOCK_TTL are pruned, so a
            # crashed worker can't leak a slot forever. Our rank decides if we fit under the cap.
            now = time.time()
            p = r.pipeline()
            p.zremrangebyscore(SLOTS, 0, now - LOCK_TTL)
            p.zadd(SLOTS, {token: now})
            p.zrank(SLOTS, token)
            p.expire(SLOTS, LOCK_TTL)
            rank = p.execute()[2]
            if rank is not None and rank >= limit:
                r.zrem(SLOTS, token)
                count_busy()
                yield (
                    429,
                    f"The server is busy starting other instances. Retry in {RETRY_AFTER} s.",
                )
                return
        yield None
    finally:
        if r is not None:
            r.zrem(SLOTS, token)
        cache.delete(lock)
