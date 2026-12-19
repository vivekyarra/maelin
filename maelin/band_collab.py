"""Band AI Desktop agent collaboration layer for MAELIN (Band SDK 9.3.1).

Connects Recon, Memory, and Remediation agents in a tenant-isolated Band chat
room with real RestClient calls (create_agent_chat, create_agent_chat_message,
get_agent_next_message, mark_agent_message_processed) and durable SQLite
persistence for rooms and timelines across restarts.
"""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    import band  # noqa: F401
    from band.client.rest import ChatMessageRequest, ChatMessageRequestMentionsItem, ChatRoomRequest, RestClient
    BAND_SDK_AVAILABLE = True
except ImportError:  # pragma: no cover
    ChatMessageRequest = None  # type: ignore[assignment]
    ChatMessageRequestMentionsItem = None  # type: ignore[assignment]
    ChatRoomRequest = None  # type: ignore[assignment]
    RestClient = None  # type: ignore[assignment]
    BAND_SDK_AVAILABLE = False

DEFAULT_BAND_URL = "https://api.band.ai"
MAX_ROOMS = 200


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class BandCollaborationBus:
    """Tracks tenant-scoped Band AI rooms, @mention handoffs, and delivery receipts."""

    def __init__(
        self,
        *,
        local_only: bool = False,
        clients: dict[str, Any] | None = None,
        db_path: str | Path | None = None,
    ) -> None:
        self.local_only = local_only
        self.base_url = (os.getenv("BAND_BASE_URL") or DEFAULT_BAND_URL).strip()
        self._timelines: dict[tuple[str, str], list[dict[str, Any]]] = {}
        self._rooms: dict[tuple[str, str], dict[str, Any]] = {}
        self._clients: dict[str, Any] = dict(clients or {})
        self._verified_live = False
        self._db_path = Path(
            db_path or os.getenv("MAELIN_BAND_DB") or (Path(".maelin_state") / "band.db")
        ) if not local_only else None
        if self._db_path is not None:
            self._init_db()
            self._load_from_db()

        if not local_only and not self._clients and BAND_SDK_AVAILABLE and RestClient is not None:
            default_key = os.getenv("BAND_API_KEY", "").strip()
            for role, env_name in [
                ("recon", "BAND_RECON_KEY"),
                ("memory", "BAND_MEMORY_KEY"),
                ("remediation", "BAND_REMEDIATION_KEY"),
            ]:
                token = os.getenv(env_name, "").strip() or default_key
                if token:
                    try:
                        self._clients[role] = RestClient(
                            base_url=self.base_url,
                            api_key=token,
                            timeout=10.0,
                        )
                    except Exception:
                        pass

    def _init_db(self) -> None:
        assert self._db_path is not None
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self._db_path) as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS band_rooms "
                "(tenant TEXT, session_id TEXT, data TEXT, PRIMARY KEY (tenant, session_id))"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS band_events "
                "(tenant TEXT, session_id TEXT, seq INTEGER, data TEXT, "
                "PRIMARY KEY (tenant, session_id, seq))"
            )

    def _load_from_db(self) -> None:
        if self._db_path is None or not self._db_path.exists():
            return
        with sqlite3.connect(self._db_path) as conn:
            for tenant, sid, raw in conn.execute("SELECT tenant, session_id, data FROM band_rooms"):
                self._rooms[(tenant, sid)] = json.loads(raw)
            for tenant, sid, _seq, raw in conn.execute(
                "SELECT tenant, session_id, seq, data FROM band_events ORDER BY seq ASC"
            ):
                self._timelines.setdefault((tenant, sid), []).append(json.loads(raw))

    def _save_room(self, tenant: str, session_id: str, room: dict[str, Any]) -> None:
        if self._db_path is None:
            return
        with sqlite3.connect(self._db_path) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO band_rooms (tenant, session_id, data) VALUES (?, ?, ?)",
                (tenant, session_id, json.dumps(room)),
            )

    def _save_event(self, tenant: str, session_id: str, event: dict[str, Any]) -> None:
        if self._db_path is None:
            return
        with sqlite3.connect(self._db_path) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO band_events (tenant, session_id, seq, data) VALUES (?, ?, ?, ?)",
                (tenant, session_id, event["seq"], json.dumps(event)),
            )

    @property
    def configured(self) -> bool:
        return bool(self._clients)

    @property
    def live_verified(self) -> bool:
        return self._verified_live

    def status(self) -> dict[str, Any]:
        mode = (
            "band_desktop_live"
            if self._verified_live
            else ("band_sdk_configured_unverified" if self.configured else "band_local_bus")
        )
        return {
            "sdk_installed": BAND_SDK_AVAILABLE,
            "band_configured": self.configured,
            "band_desktop_connected": self._verified_live,
            "durable_store": str(self._db_path) if self._db_path else "in_memory_test",
            "mode": mode,
            "agents": ["@recon", "@memory", "@remediation", "@operator"],
            "active_rooms": len(self._rooms),
        }

    def clear_tenant(self, tenant: str) -> None:
        keys = [k for k in self._rooms if k[0] == tenant]
        for k in keys:
            self._rooms.pop(k, None)
            self._timelines.pop(k, None)
        if self._db_path is not None and self._db_path.exists():
            with sqlite3.connect(self._db_path) as conn:
                conn.execute("DELETE FROM band_rooms WHERE tenant = ?", (tenant,))
                conn.execute("DELETE FROM band_events WHERE tenant = ?", (tenant,))

    def open_room(self, tenant: str, session_id: str, scene: dict[str, Any]) -> dict[str, Any]:
        key = (tenant, session_id)
        # Never share a single remote BAND_ROOM_ID across multiple tenants
        env_room = os.getenv("BAND_ROOM_ID", "").strip()
        remote_room_id = f"{env_room}-{tenant}" if env_room else None
        mode = "band_local_bus"
        room_error: str | None = None

        if not remote_room_id and "recon" in self._clients and ChatRoomRequest is not None:
            client = self._clients["recon"]
            try:
                resp = client.agent_api_chats.create_agent_chat(
                    chat=ChatRoomRequest(title=f"MAELIN {tenant} {session_id[:8]}"),
                )
                chat_obj = getattr(resp, "data", None)
                remote_room_id = getattr(chat_obj, "id", None)
                if remote_room_id:
                    self._verified_live = True
                    mode = "band_desktop_live"
            except Exception as exc:
                room_error = f"{type(exc).__name__}: {exc}"
                mode = "band_sdk_error"
        elif remote_room_id and self.configured:
            mode = "band_sdk_configured"

        room_id = remote_room_id or f"maelin-{tenant}-{session_id[:8]}"
        room = {
            "room_id": room_id,
            "remote_room": bool(remote_room_id),
            "tenant": tenant,
            "session_id": session_id,
            "goal": f"Contain {scene.get('source')} -> {scene.get('vulnerable')} -> {scene.get('target')}",
            "created": _iso_now(),
            "mode": mode,
            "error": room_error,
            "participants": [f"{tenant}-recon", f"{tenant}-memory", f"{tenant}-remediation", f"{tenant}-operator"],
        }
        self._rooms[key] = room
        self._timelines[key] = []
        self._save_room(tenant, session_id, room)
        if len(self._rooms) > MAX_ROOMS:
            oldest = next(iter(self._rooms))
            self._rooms.pop(oldest, None)
            self._timelines.pop(oldest, None)
        return room

    def post_handoff(
        self,
        tenant: str,
        session_id: str,
        sender: str,
        mention: str,
        message: str,
        artifacts: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        key = (tenant, session_id)
        timeline = self._timelines.setdefault(key, [])
        room = self._rooms.get(key, {"room_id": f"maelin-{tenant}-{session_id[:8]}", "remote_room": False})
        mention_clean = mention.lstrip("@")
        mention_norm = f"@{mention_clean}"
        sender_clean = sender.lstrip("@")

        transport = "band_local_bus"
        delivered = True
        delivery_error: str | None = None
        remote_message_id: str | None = None
        recipients: list[str] = []

        client = self._clients.get(sender_clean)
        if client is not None and ChatMessageRequest is not None:
            try:
                resp = client.agent_api_messages.create_agent_chat_message(
                    chat_id=room["room_id"],
                    message=ChatMessageRequest(
                        content=f"{mention_norm} {message}",
                        mentions=[ChatMessageRequestMentionsItem(handle=mention_clean, kind="mention")]
                        if ChatMessageRequestMentionsItem is not None else [],
                    ),
                )
                msg_data = getattr(resp, "data", None)
                remote_message_id = getattr(msg_data, "id", None)
                success_flag = getattr(msg_data, "success", None)
                raw_recips = getattr(msg_data, "recipients", None) or []
                recipients = [str(getattr(r, "id", None) or r) for r in raw_recips]
                if remote_message_id and success_flag is True:
                    self._verified_live = True
                    transport = "band_sdk"
                else:
                    delivered = False
                    transport = "band_sdk_unconfirmed"
                    delivery_error = "Band SDK did not confirm message delivery (success!=True)"
            except Exception as exc:
                delivered = False
                transport = "band_sdk_error"
                delivery_error = f"{type(exc).__name__}: {exc}"

        event = {
            "seq": len(timeline) + 1,
            "tenant": tenant,
            "room_id": room["room_id"],
            "sender": f"@{sender_clean}",
            "mention": mention_norm,
            "message": message,
            "artifacts": artifacts or {},
            "timestamp": _iso_now(),
            "transport": transport,
            "delivered": delivered,
            "remote_message_id": remote_message_id,
            "recipients": recipients,
            "delivery_error": delivery_error,
        }
        timeline.append(event)
        self._save_event(tenant, session_id, event)
        return event

    def acknowledge_handoff(self, tenant: str, session_id: str, recipient_role: str) -> dict[str, Any]:
        """Allow an independent recipient agent to poll & acknowledge its incoming Band message."""
        role_clean = recipient_role.lstrip("@")
        client = self._clients.get(role_clean)
        if client is None:
            return {"acknowledged": False, "mode": "band_local_bus"}
        try:
            nxt = client.agent_api_messages.get_agent_next_message()
            msg = getattr(nxt, "data", None)
            msg_id = getattr(msg, "id", None)
            if msg_id:
                client.agent_api_messages.mark_agent_message_processing(message_id=msg_id)
                client.agent_api_messages.mark_agent_message_processed(message_id=msg_id)
                return {"acknowledged": True, "message_id": msg_id, "role": role_clean}
            return {"acknowledged": False, "reason": "no_pending_message"}
        except Exception as exc:
            return {"acknowledged": False, "error": f"{type(exc).__name__}: {exc}"}

    def timeline(self, tenant: str, session_id: str) -> dict[str, Any]:
        key = (tenant, session_id)
        room = self._rooms.get(key)
        events = list(self._timelines.get(key, []))
        return {
            "room": room,
            "events": events,
            "all_delivered": all(e.get("delivered", False) for e in events) if events else True,
            "status": self.status(),
        }


_DEFAULT_BAND = BandCollaborationBus()


def get_band_bus() -> BandCollaborationBus:
    return _DEFAULT_BAND
