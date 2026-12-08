"""
WebSocket Connection Manager
Handles WebSocket connections, Redis Pub/Sub message routing across pods,
and Redis ZSET-backed cluster presence.
"""
import asyncio
import json
import logging
import os
import random
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from fastapi import WebSocket

from app.core.cache import create_redis_pubsub_client, get_redis
from app.websocket.presence import PresenceStore

logger = logging.getLogger(__name__)

WS_PUBSUB_CHANNEL = "ws:events"
SWEEP_INTERVAL_SECONDS = 12.0


class ConnectionManager:
    """
    Manages WebSocket connections for real-time communication across pods.

    - Local WebSocket objects stay in memory on the pod that accepted the TCP socket.
    - Outbound messages/notifications publish to a single Redis Pub/Sub channel (`ws:events`).
    - Presence is tracked cluster-wide in Redis Sorted Sets via `PresenceStore`.
    """

    def __init__(
        self,
        presence: Optional[PresenceStore] = None,
        redis_getter: Callable[[], Awaitable[Optional[Any]]] = get_redis,
        pubsub_client_factory: Callable[[], Awaitable[Any]] = create_redis_pubsub_client,
    ):
        # user_id -> {conn_id: WebSocket}
        self.active_connections: Dict[int, Dict[str, WebSocket]] = {}
        self.connection_info: Dict[int, Dict] = {}
        self.pod_id: str = f"{os.getenv('HOSTNAME', 'local')}-{uuid.uuid4().hex[:8]}"

        self.presence: PresenceStore = presence or PresenceStore(redis_getter=redis_getter)
        self._redis_getter = redis_getter
        self._pubsub_client_factory = pubsub_client_factory

        self._pubsub_task: Optional[asyncio.Task] = None
        self._sweeper_task: Optional[asyncio.Task] = None
        self._running: bool = False
        self._pubsub_connected: bool = False
        self._on_users_expired: Optional[Callable[[List[int]], Awaitable[None]]] = None

    async def start(
        self,
        on_users_expired: Optional[Callable[[List[int]], Awaitable[None]]] = None,
    ) -> None:
        """Start background Redis Pub/Sub subscriber and expired-presence sweeper."""
        if on_users_expired is not None:
            self._on_users_expired = on_users_expired

        if self._running:
            return

        self._running = True
        self._pubsub_task = asyncio.create_task(
            self._pubsub_listener_loop(), name=f"ws-pubsub-{self.pod_id}"
        )
        self._sweeper_task = asyncio.create_task(
            self._sweeper_loop(), name=f"ws-sweeper-{self.pod_id}"
        )
        logger.info(f"🚀 WebSocket ConnectionManager started (pod_id={self.pod_id})")

    async def stop(self) -> None:
        """Gracefully stop background tasks, close local sockets, and clean Redis presence."""
        if not self._running and not self.active_connections:
            return

        self._running = False
        self._pubsub_connected = False

        for task in (self._pubsub_task, self._sweeper_task):
            if task and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        self._pubsub_task = None
        self._sweeper_task = None

        snapshot: List[Tuple[int, str, WebSocket]] = [
            (uid, cid, ws)
            for uid, conns in list(self.active_connections.items())
            for cid, ws in list(conns.items())
        ]

        newly_offline: List[int] = []
        for uid, cid, ws in snapshot:
            try:
                await ws.close(code=1001, reason="Server shutting down")
            except Exception:
                pass
            became_offline = await self.disconnect(uid, cid)
            if became_offline:
                newly_offline.append(uid)

        if newly_offline and self._on_users_expired is not None:
            try:
                await self._on_users_expired(newly_offline)
            except Exception as e:
                logger.warning(f"Failed to broadcast offline during shutdown: {e}")

        logger.info(f"🛑 WebSocket ConnectionManager stopped (pod_id={self.pod_id})")

    async def _resync_local_presence(self) -> None:
        """Re-register/refresh all local connections after a Redis Pub/Sub (re)connect."""
        snapshot = [
            (uid, cid)
            for uid, conns in list(self.active_connections.items())
            for cid in list(conns.keys())
        ]
        for uid, cid in snapshot:
            await self.presence.refresh_connection(uid, cid)

    async def _pubsub_listener_loop(self) -> None:
        """Listen on `ws:events` with dedicated Redis connection and exponential backoff."""
        backoff = 1.0
        while self._running:
            client = None
            pubsub = None
            try:
                client = await self._pubsub_client_factory()
                await client.ping()
                pubsub = client.pubsub()
                await pubsub.subscribe(WS_PUBSUB_CHANNEL)

                self._pubsub_connected = True
                backoff = 1.0
                logger.info(f"✅ Subscribed to Redis Pub/Sub channel '{WS_PUBSUB_CHANNEL}'")

                await self._resync_local_presence()

                async for raw_msg in pubsub.listen():
                    if not self._running:
                        break
                    if not isinstance(raw_msg, dict) or raw_msg.get("type") != "message":
                        continue

                    try:
                        envelope = json.loads(raw_msg["data"])
                        await self._deliver_local(
                            target_user_ids=envelope.get("target_user_ids", []),
                            message=envelope.get("message", {}),
                            exclude_user_id=envelope.get("exclude_user_id"),
                            exclude_conn_id=envelope.get("exclude_conn_id"),
                        )
                    except Exception as parse_err:
                        logger.warning(f"Invalid Pub/Sub payload ignored: {parse_err}")

            except asyncio.CancelledError:
                raise
            except Exception as e:
                self._pubsub_connected = False
                logger.warning(
                    f"⚠️ Redis Pub/Sub listener disconnected ({e}); reconnecting in {backoff:.0f}s"
                )
            finally:
                self._pubsub_connected = False
                if pubsub is not None:
                    try:
                        await pubsub.unsubscribe(WS_PUBSUB_CHANNEL)
                    except Exception:
                        pass
                    try:
                        await pubsub.aclose()
                    except Exception:
                        pass
                if client is not None:
                    try:
                        await client.aclose()
                    except Exception:
                        pass

            if self._running:
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2.0, 15.0)

    async def _sweeper_loop(self) -> None:
        """Periodically sweep expired connections from Redis and notify offline transitions."""
        batch_size = 100
        while self._running:
            try:
                jitter = random.uniform(-2.0, 2.0)
                await asyncio.sleep(SWEEP_INTERVAL_SECONDS + jitter)
                if not self._running:
                    break

                newly_offline: List[int] = []
                seen_uids = set()
                for _ in range(10):
                    expired_uids = await self.presence.sweep_expired(batch_size=batch_size)
                    for uid in expired_uids:
                        if uid not in seen_uids:
                            seen_uids.add(uid)
                            newly_offline.append(uid)
                    if self.presence._last_sweep_popped_count < batch_size:
                        break

                if newly_offline and self._on_users_expired is not None:
                    await self._on_users_expired(newly_offline)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.warning(f"Presence sweeper error: {e}")

    async def connect(
        self,
        user_id: int,
        websocket: WebSocket,
        metadata: Optional[Dict] = None,
    ) -> Tuple[str, bool]:
        """Accept and register a WebSocket connection; return `(conn_id, became_online)`."""
        await websocket.accept()
        conn_id = uuid.uuid4().hex

        if user_id not in self.active_connections:
            self.active_connections[user_id] = {}
            self.connection_info[user_id] = {
                "connected_at": datetime.now(timezone.utc),
                "connection_count": 0,
                "metadata": metadata or {},
            }

        self.active_connections[user_id][conn_id] = websocket
        self.connection_info[user_id]["connection_count"] = len(
            self.active_connections[user_id]
        )

        became_online = await self.presence.register_connection(user_id, conn_id)
        if became_online is None:
            became_online = len(self.active_connections[user_id]) == 1

        logger.info(
            f"✅ User {user_id} connected (conn_id={conn_id[:8]}). "
            f"Local conns: {len(self.active_connections[user_id])}"
        )
        return conn_id, became_online

    async def heartbeat(self, user_id: int, conn_id: str) -> None:
        """Refresh TTL for a live connection on heartbeat ping."""
        await self.presence.refresh_connection(user_id, conn_id)

    async def disconnect(self, user_id: int, conn_id: str) -> bool:
        """Remove a WebSocket connection; return True if user is now offline cluster-wide."""
        user_conns = self.active_connections.get(user_id)
        if user_conns and conn_id in user_conns:
            del user_conns[conn_id]
            if not user_conns:
                del self.active_connections[user_id]
                self.connection_info.pop(user_id, None)
                logger.info(f"🔌 User {user_id} local connections closed")
            else:
                if user_id in self.connection_info:
                    self.connection_info[user_id]["connection_count"] = len(user_conns)
                logger.info(
                    f"🔌 User {user_id} conn {conn_id[:8]} closed. Local remaining: {len(user_conns)}"
                )
        else:
            logger.debug(
                f"Tried to disconnect non-existent connection {conn_id[:8]} for user {user_id}"
            )

        became_offline = await self.presence.remove_connection(user_id, conn_id)
        if became_offline is None:
            became_offline = not self.is_online(user_id)
        return became_offline

    def is_online(self, user_id: int) -> bool:
        """Check if a user has any active connections on THIS pod."""
        return user_id in self.active_connections and len(self.active_connections[user_id]) > 0

    def get_online_users(self) -> List[int]:
        """Get list of user IDs connected to THIS pod."""
        return list(self.active_connections.keys())

    def get_connection_count(self, user_id: int) -> int:
        """Get number of active connections for a user on THIS pod."""
        return len(self.active_connections.get(user_id, {}))

    async def is_online_cluster(self, user_id: int) -> bool:
        """Check if a user has any active connection across all pods."""
        res = await self.presence.is_online(user_id)
        if res is None:
            return self.is_online(user_id)
        return res

    async def get_connection_count_cluster(self, user_id: int) -> int:
        """Get active connection count for a user across all pods."""
        res = await self.presence.count_active_connections(user_id)
        if res is None:
            return self.get_connection_count(user_id)
        return res

    async def get_online_users_in_list(self, user_ids: List[int]) -> List[int]:
        """Filter user_ids to those online across the cluster."""
        res = await self.presence.get_online_users_in_list(user_ids)
        if res is None:
            return [uid for uid in user_ids if self.is_online(uid)]
        return res

    async def get_stats_cluster(self) -> dict:
        """Get cluster-wide connection statistics with local pod info."""
        local_stats = self.get_stats()
        cluster_stats = await self.presence.get_cluster_stats()
        if cluster_stats is None:
            return {
                **local_stats,
                "pod_id": self.pod_id,
                "local_connections": local_stats["total_connections"],
                "pubsub_connected": self._pubsub_connected,
            }
        return {
            **cluster_stats,
            "pod_id": self.pod_id,
            "local_connections": local_stats["total_connections"],
            "pubsub_connected": self._pubsub_connected,
        }

    async def _deliver_local(
        self,
        target_user_ids: List[int],
        message: dict,
        exclude_user_id: Optional[int] = None,
        exclude_conn_id: Optional[str] = None,
    ) -> None:
        """Deliver a message to matching WebSocket connections hosted on THIS pod."""
        if not target_user_ids:
            return

        payload = dict(message)
        payload.setdefault(
            "_server_timestamp",
            datetime.now(timezone(timedelta(hours=7))).isoformat(),
        )

        dead_connections: List[Tuple[int, str]] = []
        for user_id in target_user_ids:
            if exclude_user_id is not None and user_id == exclude_user_id:
                continue
            conns = self.active_connections.get(user_id)
            if not conns:
                continue

            for conn_id, ws in list(conns.items()):
                if exclude_conn_id is not None and conn_id == exclude_conn_id:
                    continue
                try:
                    await ws.send_json(payload)
                except Exception as e:
                    logger.error(
                        f"❌ Failed to send message to user {user_id} (conn={conn_id[:8]}): {e}"
                    )
                    dead_connections.append((user_id, conn_id))

        for user_id, conn_id in dead_connections:
            await self.disconnect(user_id, conn_id)

    async def _publish_event(
        self,
        target_user_ids: List[int],
        message: dict,
        exclude_user_id: Optional[int] = None,
        exclude_conn_id: Optional[str] = None,
    ) -> None:
        """
        Publish an event to Redis Pub/Sub so every pod delivers to its local sockets.
        Falls back to local delivery only when Redis Pub/Sub is unavailable.
        """
        if not target_user_ids:
            return

        payload_msg = dict(message)
        payload_msg.setdefault(
            "_server_timestamp",
            datetime.now(timezone(timedelta(hours=7))).isoformat(),
        )

        if self._pubsub_connected:
            client = await self._redis_getter()
            if client is not None:
                envelope = {
                    "target_user_ids": target_user_ids,
                    "exclude_user_id": exclude_user_id,
                    "exclude_conn_id": exclude_conn_id,
                    "message": payload_msg,
                }
                try:
                    await client.publish(WS_PUBSUB_CHANNEL, json.dumps(envelope))
                    return
                except Exception as e:
                    logger.warning(
                        f"⚠️ Redis publish failed ({e}); falling back to local delivery"
                    )

        await self._deliver_local(
            target_user_ids,
            payload_msg,
            exclude_user_id=exclude_user_id,
            exclude_conn_id=exclude_conn_id,
        )

    async def send_personal_message(
        self,
        user_id: int,
        message: dict,
        exclude_connection: Optional[WebSocket] = None,
    ) -> None:
        """Send a message to all connections of a specific user across all pods."""
        exclude_conn_id: Optional[str] = None
        if exclude_connection is not None:
            for cid, ws in self.active_connections.get(user_id, {}).items():
                if ws is exclude_connection:
                    exclude_conn_id = cid
                    break

        await self._publish_event(
            [user_id],
            message,
            exclude_conn_id=exclude_conn_id,
        )

    async def broadcast_to_group(
        self,
        user_ids: List[int],
        message: dict,
        exclude_user_id: Optional[int] = None,
    ) -> None:
        """Broadcast a message to multiple users across all pods in a single publish."""
        logger.info(
            f"📢 Broadcasting to {len(user_ids)} users (excluding {exclude_user_id})"
        )
        await self._publish_event(
            user_ids,
            message,
            exclude_user_id=exclude_user_id,
        )

    async def send_to_study_group(
        self,
        group_id: int,
        message: dict,
        exclude_user_id: Optional[int] = None,
    ) -> None:
        """Legacy helper preserved for signature compatibility."""
        message["group_id"] = group_id
        logger.info(f"📢 Sending to study group {group_id}")

    async def notify_user(
        self,
        user_id: int,
        notification_type: str,
        data: dict,
    ) -> None:
        """Send a notification to a user across all pods."""
        message = {
            "type": "notification",
            "notification_type": notification_type,
            "data": data,
            "timestamp": datetime.now(timezone(timedelta(hours=7))).isoformat(),
        }
        await self.send_personal_message(user_id, message)

    def get_stats(self) -> dict:
        """Get local pod connection statistics."""
        return {
            "total_online_users": len(self.active_connections),
            "total_connections": sum(
                len(conns) for conns in self.active_connections.values()
            ),
            "online_user_ids": self.get_online_users(),
        }


# Global singleton instance
manager = ConnectionManager()
