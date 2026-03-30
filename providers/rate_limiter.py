"""
Token Bucket Rate Limiter.

Per-provider rate limiting with async sleep (never drops requests,
just queues them). Prevents hitting API rate limits.
"""

import asyncio
import time
import logging

log = logging.getLogger("pluto.rate_limiter")


class TokenBucketRateLimiter:
    """
    Token bucket algorithm for rate limiting API calls.
    
    - Bucket starts full
    - Each request consumes 1 token
    - Tokens refill at `rate` per second
    - If empty: awaits until a token is available (backpressure, not drop)
    
    Example:
        limiter = TokenBucketRateLimiter(rate=1.0, burst=1)  # 1 req/sec
        await limiter.acquire()  # blocks if rate exceeded
    """

    def __init__(self, rate: float = 1.0, burst: int = 1):
        """
        Args:
            rate: Tokens added per second (e.g. 0.5 = 1 token every 2 seconds)
            burst: Maximum tokens in bucket (allows short bursts)
        """
        self.rate = rate
        self.burst = burst
        self._tokens = float(burst)
        self._last_refill = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self) -> float:
        """
        Wait until a token is available, then consume it.
        Returns the time waited in seconds.
        """
        wait_total = 0.0

        while True:
            async with self._lock:
                # Refill tokens based on elapsed time
                now = time.monotonic()
                elapsed = now - self._last_refill
                self._tokens = min(self.burst, self._tokens + elapsed * self.rate)
                self._last_refill = now

                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    if wait_total > 0:
                        log.debug(f"Rate limiter: waited {wait_total:.2f}s")
                    return wait_total

                # Calculate wait time for next token
                wait_time = (1.0 - self._tokens) / self.rate

            # Sleep outside the lock so other coroutines aren't blocked
            await asyncio.sleep(wait_time)
            wait_total += wait_time
