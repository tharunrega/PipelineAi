"""
redis_client.py — Async Redis client and low-level key-value operations.

This module provides a thin, async wrapper around the Redis client. It is
intentionally kept simple — no business logic, no serialization, just raw
key/value operations. Higher-level concerns (key naming, TTLs, serialization)
belong in the integration service layer.

Design decision: Module-level singleton client
  - We instantiate one redis.asyncio.Redis client at module load time and reuse
    it for the entire application lifetime. This avoids the overhead of creating
    a new TCP connection for every request (connection pooling is handled
    internally by the redis-py library).
  - Trade-off: the module must be imported after the event loop is running (i.e.,
    at application startup, not before). FastAPI's lifespan mechanism in main.py
    ensures this ordering is correct.
"""

import redis.asyncio as redis
from loguru import logger

from core.config import settings

# ── Client Singleton ───────────────────────────────────────────────────────────

redis_client = redis.Redis(
    host=settings.redis_host,
    port=settings.redis_port,
    db=settings.redis_db,
    decode_responses=False,  # Return raw bytes; callers handle decoding.
)


# ── Public API ─────────────────────────────────────────────────────────────────

async def add_key_value_redis(key: str, value: str, expire: int = None) -> None:
    """
    Store a string value in Redis with an optional expiry time.

    Args:
        key:    The Redis key to set.
        value:  The string value to store (callers are responsible for
                serialization, e.g., json.dumps before calling this).
        expire: Optional TTL in seconds. If None, the key does not expire.
    """
    await redis_client.set(key, value, ex=expire if expire else None)
    logger.debug("Redis SET | key={} ttl={}s", key, expire)


async def get_value_redis(key: str) -> bytes:
    """
    Retrieve the raw bytes value stored at the given Redis key.

    Args:
        key: The Redis key to look up.

    Returns:
        The stored bytes value, or None if the key does not exist or has expired.
    """
    value = await redis_client.get(key)
    logger.debug("Redis GET | key={} found={}", key, value is not None)
    return value


async def delete_key_redis(key: str) -> None:
    """
    Delete a Redis key.

    This is used as part of the single-read-then-delete pattern for short-lived
    credentials — once retrieved, they are immediately removed from Redis to
    prevent replay attacks.

    Args:
        key: The Redis key to delete.
    """
    await redis_client.delete(key)
    logger.debug("Redis DEL | key={}", key)
