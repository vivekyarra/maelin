"""Band AI Desktop agent collaboration layer for MAELIN.

Connects Recon, Memory, and Remediation agents in a tenant-isolated Band room
with structured @mention handoffs and delivery verification. When Band agent
credentials are configured, dispatches messages through band-sdk RestClient and
verifies delivery receipts; otherwise runs in explicit local-protocol mode.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any

try:
    import band  # noqa: F401
    from band.client.rest import RestClient
    BAND_SDK_AVAILABLE = True
except ImportError:  # pragma: no cover
    RestClient = None  # type: ignore[assignment]
    BAND_SDK_AVAILABLE = False

DEFAULT_BAND_URL = "https://app.band.ai"
MAX_ROOMS = 200


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class BandCollaborationBus:
    """Tracks tenant-scoped Band AI rooms, @mention handoffs, and delivery state."""

    def __init__(self, *, local_only: bool = False, clients: dict[str, Any] | None = None) -> None:
        self.local_only = local_only
        self.base_url = (os.getenv("BAND_BASE_URL") or DEFAULT_BAND_URL).strip()
        self._timelines: dict[tuple[str, str], list[dict[str, Any]]] = {}
        self._rooms: dict[tuple[str, str], dict[str, Any]] = {}
        self._clients: dict[str, Any] = dict(clients or {})
        self._verified_live = bool(clients)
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
                            token=token,
                            timeout=10.0,
                        )
                    except TypeError:
                        try:
                            self._clients[role] = RestClient(base_url=self.base_url, token=token)
                        except Exception:
                            pass
                    except Exception:
                        pass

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
            "mode": mode,
            "agents": ["@recon", "@memory", "@remediation", "@operator"],
            "active_rooms": len(self._rooms),
        }

    def clear_tenant(self, tenant: str) -> None:
        keys = [k for k in self._rooms if k[0] == tenant]
        for k in keys:
            self._rooms.pop(k, None)
            self._timelines.pop(k, None)

    def open_room(self, tenant: str, session_id: str, scene: dict[str, Any]) -> dict[str, Any]:
        key = (tenant, session_id)
        remote_room_id = os.getenv("BAND_ROOM_ID", "").strip() or None
        mode = "band_local_bus"
        room_error: str | None = None

        if not remote_room_id and "recon" in self._clients:
            client = self._clients["recon"]
            try:
                resp = client.agent_api_chats.create_room(
                    title=f"MAELIN {tenant} {session_id[:8]}",
                )
                remote_room_id = getattr(resp, "id", None) or getattr(getattr(resp, "data", None), "id", None)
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
            "participants": ["recon", "memory", "remediation", "operator"],
        }
        self._rooms[key] = room
        self._timelines[key] = []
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
        mention_norm = mention if mention.startswith("@") else f"@{mention}"
        sender_clean = sender.lstrip("@")

        transport = "band_local_bus"
        delivered = True
        delivery_error: str | None = None
        remote_message_id: str | None = None
        recipients: list[str] = []

        client = self._clients.get(sender_clean)
        if client is not None:
            try:
                resp = client.agent_api_messages.send_message(
                    room_id=room["room_id"],
                    content=f"{mention_norm} {message}",
                )
                remote_message_id = getattr(resp, "id", None) or getattr(resp, "message_id", None)
                raw_recips = getattr(resp, "recipients", None) or []
                recipients = [str(getattr(r, "agent_id", None) or getattr(r, "id", None) or r) for r in raw_recips]
                if remote_message_id:
                    self._verified_live = True
                    transport = "band_sdk"
                else:
                    delivered = False
                    transport = "band_sdk_unconfirmed"
                    delivery_error = "Band SDK did not return a remote message_id"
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
        return event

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
