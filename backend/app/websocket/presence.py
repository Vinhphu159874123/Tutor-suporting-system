"""
Redis-backed WebSocket Presence Store
=====================================
Manages cluster-wide online presence across multiple backend pods using
Redis Sorted Sets (ZSET) and atomic Lua scripts (zero KEYS commands).

Keys:
  - ws:presence:user:{uid}     (ZSET) member=conn_id, score=expire_ts
  - ws:presence:expirations    (ZSET) member="{uid}:{conn_id}", score=expire_ts
  - ws:presence:online_users   (SET)  member="{uid}"

All expiration timestamps are computed inside Lua using `redis.call('TIME')`
to prevent clock skew across worker nodes.
"""
import logging
from typing import Any, Callable, Awaitable, List, Optional

from app.core.cache import get_redis

logger = logging.getLogger(__name__)

PRESENCE_TTL_SECONDS = 60
PRESENCE_KEY_SAFETY_TTL = PRESENCE_TTL_SECONDS + 30
PRESENCE_USER_PREFIX = "ws:presence:user:"
PRESENCE_EXPIRATIONS_KEY = "ws:presence:expirations"
PRESENCE_ONLINE_USERS_KEY = "ws:presence:online_users"

_REGISTER_LUA = """
if redis.replicate_commands then redis.replicate_commands() end
local t = redis.call('TIME')
local now = tonumber(t[1]) + (tonumber(t[2]) / 1000000.0)
local ttl = tonumber(ARGV[4])
local safety_ttl = tonumber(ARGV[5])
local expire_at = now + ttl
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now)
local prev_count = redis.call('ZCARD', KEYS[1])
redis.call('ZADD', KEYS[1], expire_at, ARGV[2])
redis.call('ZADD', KEYS[2], expire_at, ARGV[3])
redis.call('EXPIRE', KEYS[1], safety_ttl)
redis.call('SADD', KEYS[3], ARGV[1])
if prev_count == 0 then
    return 1
end
return 0
"""

_REFRESH_LUA = """
if redis.replicate_commands then redis.replicate_commands() end
local t = redis.call('TIME')
local now = tonumber(t[1]) + (tonumber(t[2]) / 1000000.0)
local ttl = tonumber(ARGV[4])
local safety_ttl = tonumber(ARGV[5])
local expire_at = now + ttl
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now)
redis.call('ZADD', KEYS[1], expire_at, ARGV[2])
redis.call('ZADD', KEYS[2], expire_at, ARGV[3])
redis.call('EXPIRE', KEYS[1], safety_ttl)
redis.call('SADD', KEYS[3], ARGV[1])
return 1
"""

_REMOVE_LUA = """
if redis.replicate_commands then redis.replicate_commands() end
local t = redis.call('TIME')
local now = tonumber(t[1]) + (tonumber(t[2]) / 1000000.0)
redis.call('ZREM', KEYS[1], ARGV[2])
redis.call('ZREM', KEYS[2], ARGV[3])
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now)
local remaining = redis.call('ZCARD', KEYS[1])
if remaining == 0 then
    redis.call('DEL', KEYS[1])
    local was_online = redis.call('SREM', KEYS[3], ARGV[1])
    if was_online == 1 then
        return 1
    end
end
return 0
"""

_SWEEP_LUA = """
if redis.replicate_commands then redis.replicate_commands() end
local t = redis.call('TIME')
local now = tonumber(t[1]) + (tonumber(t[2]) / 1000000.0)
local batch_size = tonumber(ARGV[2])
local expired = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', now, 'LIMIT', 0, batch_size)
if #expired == 0 then
    return {0}
end
local touched = {}
local seen = {}
for _, member in ipairs(expired) do
    redis.call('ZREM', KEYS[1], member)
    local sep = string.find(member, ':', 1, true)
    if sep then
        local uid = string.sub(member, 1, sep - 1)
        local cid = string.sub(member, sep + 1)
        redis.call('ZREM', ARGV[1] .. uid, cid)
        if not seen[uid] then
            seen[uid] = true
            table.insert(touched, uid)
        end
    end
end
local result = {#expired}
for _, uid in ipairs(touched) do
    local ukey = ARGV[1] .. uid
    redis.call('ZREMRANGEBYSCORE', ukey, '-inf', now)
    if redis.call('ZCARD', ukey) == 0 then
        redis.call('DEL', ukey)
        local removed = redis.call('SREM', KEYS[2], uid)
        if removed == 1 then
            table.insert(result, uid)
        end
    end
end
return result
"""

_COUNT_ACTIVE_LUA = """
local t = redis.call('TIME')
local now = tonumber(t[1]) + (tonumber(t[2]) / 1000000.0)
return redis.call('ZCOUNT', KEYS[1], now, '+inf')
"""

_COUNT_CLUSTER_CONNS_LUA = """
local t = redis.call('TIME')
local now = tonumber(t[1]) + (tonumber(t[2]) / 1000000.0)
return redis.call('ZCOUNT', KEYS[1], now, '+inf')
"""


class PresenceStore:
    """Cluster-wide WebSocket presence store backed by Redis ZSETs + Lua."""

    def __init__(self, redis_getter: Callable[[], Awaitable[Optional[Any]]] = get_redis):
        self._get_redis = redis_getter
        self._last_sweep_popped_count: int = 0

    @staticmethod
    def _user_key(user_id: int) -> str:
        return f"{PRESENCE_USER_PREFIX}{user_id}"

    @staticmethod
    def _exp_member(user_id: int, conn_id: str) -> str:
        return f"{user_id}:{conn_id}"

    async def register_connection(
        self,
        user_id: int,
        conn_id: str,
        ttl: int = PRESENCE_TTL_SECONDS,
        client: Optional[Any] = None,
    ) -> Optional[bool]:
        """
        Register a socket connection in Redis.
        Returns True if the user transitioned offline -> online, False if already online,
        or None if Redis is unavailable.
        """
        redis_client = client if client is not None else await self._get_redis()
        if redis_client is None:
            return None
        try:
            safety_ttl = ttl + 30
            res = await redis_client.eval(
                _REGISTER_LUA,
                3,
                self._user_key(user_id),
                PRESENCE_EXPIRATIONS_KEY,
                PRESENCE_ONLINE_USERS_KEY,
                str(user_id),
                conn_id,
                self._exp_member(user_id, conn_id),
                str(ttl),
                str(safety_ttl),
            )
            return int(res) == 1
        except Exception as e:
            logger.warning(f"Presence register_connection failed for user {user_id}: {e}")
            return None

    async def refresh_connection(
        self,
        user_id: int,
        conn_id: str,
        ttl: int = PRESENCE_TTL_SECONDS,
        client: Optional[Any] = None,
    ) -> bool:
        """
        Refresh TTL for an active connection on heartbeat.
        Omits XX intentionally so active clients self-heal if Redis restarts.
        """
        redis_client = client if client is not None else await self._get_redis()
        if redis_client is None:
            return False
        try:
            safety_ttl = ttl + 30
            await redis_client.eval(
                _REFRESH_LUA,
                3,
                self._user_key(user_id),
                PRESENCE_EXPIRATIONS_KEY,
                PRESENCE_ONLINE_USERS_KEY,
                str(user_id),
                conn_id,
                self._exp_member(user_id, conn_id),
                str(ttl),
                str(safety_ttl),
            )
            return True
        except Exception as e:
            logger.warning(f"Presence refresh_connection failed for user {user_id}: {e}")
            return False

    async def remove_connection(
        self,
        user_id: int,
        conn_id: str,
        client: Optional[Any] = None,
    ) -> Optional[bool]:
        """
        Remove a socket connection from Redis.
        Returns True strictly once when the user transitions online -> offline,
        False if other active sockets remain or user was already removed,
        or None if Redis is unavailable.
        """
        redis_client = client if client is not None else await self._get_redis()
        if redis_client is None:
            return None
        try:
            res = await redis_client.eval(
                _REMOVE_LUA,
                3,
                self._user_key(user_id),
                PRESENCE_EXPIRATIONS_KEY,
                PRESENCE_ONLINE_USERS_KEY,
                str(user_id),
                conn_id,
                self._exp_member(user_id, conn_id),
            )
            return int(res) == 1
        except Exception as e:
            logger.warning(f"Presence remove_connection failed for user {user_id}: {e}")
            return None

    async def sweep_expired(
        self,
        batch_size: int = 100,
        client: Optional[Any] = None,
    ) -> List[int]:
        """
        Atomically pop up to `batch_size` expired connections and return user_ids
        that transitioned to offline during this sweep.
        """
        self._last_sweep_popped_count = 0
        redis_client = client if client is not None else await self._get_redis()
        if redis_client is None:
            return []
        try:
            raw = await redis_client.eval(
                _SWEEP_LUA,
                2,
                PRESENCE_EXPIRATIONS_KEY,
                PRESENCE_ONLINE_USERS_KEY,
                PRESENCE_USER_PREFIX,
                str(batch_size),
            )
            if not raw:
                return []
            self._last_sweep_popped_count = int(raw[0])
            return [int(uid) for uid in raw[1:]]
        except Exception as e:
            logger.warning(f"Presence sweep_expired failed: {e}")
            return []

    async def count_active_connections(
        self,
        user_id: int,
        client: Optional[Any] = None,
    ) -> Optional[int]:
        """Count non-expired connections for a user across all pods."""
        redis_client = client if client is not None else await self._get_redis()
        if redis_client is None:
            return None
        try:
            res = await redis_client.eval(
                _COUNT_ACTIVE_LUA,
                1,
                self._user_key(user_id),
            )
            return int(res)
        except Exception as e:
            logger.warning(f"Presence count_active_connections failed for user {user_id}: {e}")
            return None

    async def is_online(
        self,
        user_id: int,
        client: Optional[Any] = None,
    ) -> Optional[bool]:
        """Check whether a user has any non-expired connection cluster-wide."""
        count = await self.count_active_connections(user_id, client=client)
        if count is None:
            return None
        return count > 0

    async def get_online_users_in_list(
        self,
        user_ids: List[int],
        client: Optional[Any] = None,
    ) -> Optional[List[int]]:
        """Filter `user_ids` to those currently online using a single SMISMEMBER call."""
        if not user_ids:
            return []
        redis_client = client if client is not None else await self._get_redis()
        if redis_client is None:
            return None
        try:
            flags = await redis_client.smismember(
                PRESENCE_ONLINE_USERS_KEY, [str(uid) for uid in user_ids]
            )
            return [uid for uid, present in zip(user_ids, flags) if present]
        except Exception as e:
            logger.warning(f"Presence get_online_users_in_list failed: {e}")
            return None

    async def get_cluster_stats(self, client: Optional[Any] = None) -> Optional[dict]:
        """Get cluster-wide online users and total active connections."""
        redis_client = client if client is not None else await self._get_redis()
        if redis_client is None:
            return None
        try:
            online_members = await redis_client.smembers(PRESENCE_ONLINE_USERS_KEY)
            online_user_ids = sorted(int(uid) for uid in online_members)
            total_connections = await redis_client.eval(
                _COUNT_CLUSTER_CONNS_LUA,
                1,
                PRESENCE_EXPIRATIONS_KEY,
            )
            return {
                "total_online_users": len(online_user_ids),
                "total_connections": int(total_connections),
                "online_user_ids": online_user_ids,
            }
        except Exception as e:
            logger.warning(f"Presence get_cluster_stats failed: {e}")
            return None
