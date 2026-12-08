"""
Unit & cross-pod simulation tests for Redis Pub/Sub WebSocket & Presence.
Run with:
    PYTHONPATH=backend python -m unittest backend/tests/test_websocket_redis.py -v
"""
import asyncio
import importlib
import sys
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from unittest.mock import AsyncMock, patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import app.websocket as ws_pkg
from app.core.cache import delete_cached
from app.websocket.manager import ConnectionManager, WS_PUBSUB_CHANNEL
from app.websocket.presence import (
    PRESENCE_EXPIRATIONS_KEY,
    PRESENCE_ONLINE_USERS_KEY,
    PRESENCE_USER_PREFIX,
    PresenceStore,
    _COUNT_ACTIVE_LUA,
    _COUNT_CLUSTER_CONNS_LUA,
    _REFRESH_LUA,
    _REGISTER_LUA,
    _REMOVE_LUA,
    _SWEEP_LUA,
)


class FakeWebSocket:
    def __init__(self):
        self.accepted = False
        self.closed_code: Optional[int] = None
        self.closed_reason: Optional[str] = None
        self.sent_messages: List[dict] = []

    async def accept(self):
        self.accepted = True

    async def send_json(self, data: dict):
        self.sent_messages.append(data)

    async def close(self, code: int = 1000, reason: str = ""):
        self.closed_code = code
        self.closed_reason = reason


class InMemoryRedisState:
    """Thread/task-safe in-memory Redis emulator for ZSET/SET/PubSub + Lua scripts."""

    def __init__(self):
        self.now: float = 1000.0
        self.zsets: Dict[str, Dict[str, float]] = {}
        self.sets: Dict[str, set] = {}
        self.subscribers: Dict[str, List[asyncio.Queue]] = {}
        self.keys_called: bool = False

    def advance_time(self, seconds: float):
        self.now += seconds

    def reset(self):
        self.zsets.clear()
        self.sets.clear()


class InMemoryPubSub:
    def __init__(self, state: InMemoryRedisState):
        self.state = state
        self.queue: asyncio.Queue = asyncio.Queue()
        self.channels: List[str] = []

    async def subscribe(self, channel: str):
        self.channels.append(channel)
        self.state.subscribers.setdefault(channel, []).append(self.queue)

    async def unsubscribe(self, channel: str):
        if channel in self.state.subscribers:
            try:
                self.state.subscribers[channel].remove(self.queue)
            except ValueError:
                pass

    async def aclose(self):
        for ch in list(self.channels):
            await self.unsubscribe(ch)
        await self.queue.put(None)

    async def listen(self):
        while True:
            item = await self.queue.get()
            if item is None:
                break
            yield item


class InMemoryRedisClient:
    def __init__(self, state: InMemoryRedisState):
        self.state = state

    async def ping(self):
        return True

    async def aclose(self):
        return None

    def pubsub(self):
        return InMemoryPubSub(self.state)

    async def publish(self, channel: str, data: str):
        queues = list(self.state.subscribers.get(channel, []))
        for q in queues:
            await q.put({"type": "message", "channel": channel, "data": data})
        return len(queues)

    async def keys(self, pattern: str):
        self.state.keys_called = True
        raise AssertionError("KEYS command must never be called!")

    async def smembers(self, key: str):
        return set(self.state.sets.get(key, set()))

    async def smismember(self, key: str, values: List[str]):
        s = self.state.sets.get(key, set())
        return [1 if v in s else 0 for v in values]

    def _prune_zset(self, key: str, cutoff: float):
        zs = self.state.zsets.get(key, {})
        expired = [m for m, sc in zs.items() if sc <= cutoff]
        for m in expired:
            del zs[m]

    async def eval(self, script: str, numkeys: int, *keys_and_args):
        keys = keys_and_args[:numkeys]
        args = keys_and_args[numkeys:]
        now = self.state.now

        if script is _REGISTER_LUA or script is _REFRESH_LUA:
            ukey, exp_key, online_key = keys
            uid_str, cid, exp_member, ttl_str, _safety = args
            ttl = float(ttl_str)
            expire_at = now + ttl
            self._prune_zset(ukey, now)
            uz = self.state.zsets.setdefault(ukey, {})
            prev_count = len(uz)
            uz[cid] = expire_at
            self.state.zsets.setdefault(exp_key, {})[exp_member] = expire_at
            self.state.sets.setdefault(online_key, set()).add(uid_str)
            if script is _REGISTER_LUA:
                return 1 if prev_count == 0 else 0
            return 1

        if script is _REMOVE_LUA:
            ukey, exp_key, online_key = keys
            uid_str, cid, exp_member = args
            self.state.zsets.get(ukey, {}).pop(cid, None)
            self.state.zsets.get(exp_key, {}).pop(exp_member, None)
            self._prune_zset(ukey, now)
            uz = self.state.zsets.get(ukey, {})
            if len(uz) == 0:
                self.state.zsets.pop(ukey, None)
                s = self.state.sets.get(online_key, set())
                if uid_str in s:
                    s.remove(uid_str)
                    return 1
            return 0

        if script is _SWEEP_LUA:
            exp_key, online_key = keys
            user_prefix, batch_size_str = args
            batch_size = int(batch_size_str)
            ez = self.state.zsets.get(exp_key, {})
            expired = sorted(
                ((m, sc) for m, sc in ez.items() if sc <= now),
                key=lambda x: x[1],
            )[:batch_size]
            if not expired:
                return [0]
            touched: List[str] = []
            seen = set()
            for member, _ in expired:
                ez.pop(member, None)
                if ":" in member:
                    uid, cid = member.split(":", 1)
                    self.state.zsets.get(f"{user_prefix}{uid}", {}).pop(cid, None)
                    if uid not in seen:
                        seen.add(uid)
                        touched.append(uid)
            result: List[Any] = [len(expired)]
            s = self.state.sets.get(online_key, set())
            for uid in touched:
                ukey = f"{user_prefix}{uid}"
                self._prune_zset(ukey, now)
                if len(self.state.zsets.get(ukey, {})) == 0:
                    self.state.zsets.pop(ukey, None)
                    if uid in s:
                        s.remove(uid)
                        result.append(uid)
            return result

        if script is _COUNT_ACTIVE_LUA or script is _COUNT_CLUSTER_CONNS_LUA:
            (zkey,) = keys
            zs = self.state.zsets.get(zkey, {})
            return sum(1 for sc in zs.values() if sc >= now)

        raise NotImplementedError("Unexpected Lua script in test")


class TestWebSocketRedisArchitecture(unittest.IsolatedAsyncioTestCase):
    def test_single_manager_singleton(self):
        ws_mgr_mod = importlib.import_module("app.websocket.manager")
        self.assertIs(ws_pkg.manager, ws_mgr_mod.manager)

    async def test_presence_store_lifecycle_and_sweeper(self):
        state = InMemoryRedisState()
        client = InMemoryRedisClient(state)
        store = PresenceStore(redis_getter=AsyncMock(return_value=client))

        # First connection transitions 0 -> 1
        became_online_1 = await store.register_connection(10, "c1", ttl=60)
        self.assertTrue(became_online_1)

        # Second tab does not transition 0 -> 1
        became_online_2 = await store.register_connection(10, "c2", ttl=60)
        self.assertFalse(became_online_2)
        self.assertEqual(await store.count_active_connections(10), 2)
        self.assertEqual(await store.get_online_users_in_list([10, 99]), [10])

        # Removing one tab keeps user online
        became_offline_1 = await store.remove_connection(10, "c1")
        self.assertFalse(became_offline_1)
        self.assertTrue(await store.is_online(10))

        # Heartbeat on c2 refreshes TTL
        state.advance_time(20)
        refreshed = await store.refresh_connection(10, "c2", ttl=60)
        self.assertTrue(refreshed)

        # Advance 45s (t=1065): c2 was refreshed at t=1020 -> expires at t=1080, still alive
        state.advance_time(45)
        self.assertEqual(await store.sweep_expired(), [])
        self.assertTrue(await store.is_online(10))

        # Simulate Redis restart (state wiped); heartbeat self-heals without XX
        state.reset()
        await store.refresh_connection(10, "c2", ttl=60)
        self.assertTrue(await store.is_online(10))

        # Advance past TTL -> sweeper pops c2 and reports user 10 offline strictly once
        state.advance_time(65)
        self.assertEqual(await store.sweep_expired(), [10])
        self.assertEqual(await store.sweep_expired(), [])
        self.assertFalse(await store.is_online(10))
        self.assertFalse(state.keys_called)

    async def test_presence_fallback_when_redis_unavailable(self):
        store = PresenceStore(redis_getter=AsyncMock(return_value=None))
        self.assertIsNone(await store.register_connection(1, "c1"))
        self.assertIsNone(await store.remove_connection(1, "c1"))
        self.assertEqual(await store.sweep_expired(), [])
        self.assertIsNone(await store.get_online_users_in_list([1, 2]))

    async def test_cross_pod_pubsub_delivery_and_multi_tab(self):
        state = InMemoryRedisState()

        async def get_client():
            return InMemoryRedisClient(state)

        async def make_pubsub_client():
            return InMemoryRedisClient(state)

        pod_a = ConnectionManager(
            redis_getter=get_client, pubsub_client_factory=make_pubsub_client
        )
        pod_b = ConnectionManager(
            redis_getter=get_client, pubsub_client_factory=make_pubsub_client
        )

        await pod_a.start()
        await pod_b.start()
        for _ in range(50):
            if pod_a._pubsub_connected and pod_b._pubsub_connected:
                break
            await asyncio.sleep(0.01)

        self.assertTrue(pod_a._pubsub_connected)
        self.assertTrue(pod_b._pubsub_connected)

        ws_u1_a = FakeWebSocket()
        ws_u1_b = FakeWebSocket()
        ws_u2_b = FakeWebSocket()

        c1a, on1a = await pod_a.connect(1, ws_u1_a)
        c1b, on1b = await pod_b.connect(1, ws_u1_b)
        c2b, on2b = await pod_b.connect(2, ws_u2_b)

        self.assertTrue(on1a)
        self.assertFalse(on1b)
        self.assertTrue(on2b)

        # Broadcast from Pod A reaches Pod A & Pod B sockets once each
        await pod_a.broadcast_to_group([1, 2], {"type": "new_message", "data": {"text": "hello"}})
        await asyncio.sleep(0.05)

        self.assertEqual(len(ws_u1_a.sent_messages), 1)
        self.assertEqual(len(ws_u1_b.sent_messages), 1)
        self.assertEqual(len(ws_u2_b.sent_messages), 1)
        self.assertEqual(ws_u2_b.sent_messages[0]["data"]["text"], "hello")

        # Notify user 2 from Pod A even though Pod A has no local socket for user 2
        self.assertFalse(pod_a.is_online(2))
        await pod_a.notify_user(2, "session_booked", {"session_id": 42})
        await asyncio.sleep(0.05)

        self.assertEqual(len(ws_u2_b.sent_messages), 2)
        self.assertEqual(ws_u2_b.sent_messages[1]["notification_type"], "session_booked")

        # Disconnect user 1 on Pod A: still online on Pod B -> became_offline is False
        self.assertFalse(await pod_a.disconnect(1, c1a))
        self.assertTrue(await pod_a.is_online_cluster(1))

        # Disconnect user 1 on Pod B: last socket -> became_offline is True
        self.assertTrue(await pod_b.disconnect(1, c1b))
        self.assertFalse(await pod_a.is_online_cluster(1))

        # Graceful stop on Pod B closes user 2 socket with 1001 and removes presence
        await pod_b.stop()
        await pod_a.stop()
        self.assertEqual(ws_u2_b.closed_code, 1001)
        self.assertFalse(await pod_a.is_online_cluster(2))

    async def test_delete_cached_uses_scan_iter_not_keys(self):
        class ScanOnlyClient:
            def __init__(self):
                self.deleted: List[str] = []

            async def keys(self, pattern: str):
                raise AssertionError("keys() must not be called")

            async def scan_iter(self, match: str, count: int = 200):
                for k in ["k1", "k2", "k3"]:
                    yield k

            async def delete(self, *keys):
                self.deleted.extend(keys)
                return len(keys)

        fake_client = ScanOnlyClient()
        with patch("app.core.cache.get_redis", AsyncMock(return_value=fake_client)):
            removed = await delete_cached("notifications:*")

        self.assertEqual(removed, 3)
        self.assertEqual(fake_client.deleted, ["k1", "k2", "k3"])


if __name__ == "__main__":
    unittest.main()
