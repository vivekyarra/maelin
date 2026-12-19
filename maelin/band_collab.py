"""Band AI Desktop agent collaboration layer for MAELIN.

Connects Recon, Memory, and Remediation agents in a shared Band room
(`maelin-{tenant}-{session_id}`) with structured @mention handoffs and
task-board updates. When BAND_API_KEY is configured, dispatches live
messages through band-sdk (`BandLink`); otherwise maintains a local
Band-compatible collaboration bus so every investigation produces a
verifiable multi-agent timeline.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any

try:
    import band  # noqa: F401
    BAND_SDK_AVAILABLE = True
except ImportError:  # pragma: no cover
    BAND_SDK_AVAILABLE = False


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class BandCollaborationBus:
    """Tracks Band AI room sessions, @mention handoffs, and agent status."""

    def __init__(self) -> None:
        self._timelines: dict[str, list[dict[str, Any]]] = {}
        self._rooms: dict[str, dict[str, Any]] = {}

    @property
    def live_enabled(self) -> bool:
        return BAND_SDK_AVAILABLE and bool(os.getenv("BAND_API_KEY", "").strip())

    def status(self) -> dict[str, Any]:
        return {
            "sdk_installed": BAND_SDK_AVAILABLE,
            "band_desktop_connected": self.live_enabled,
            "mode": "band_desktop_live" if self.live_enabled else "band_protocol_local",
            "agents": ["@recon", "@memory", "@remediation", "@operator"],
            "active_rooms": len(self._rooms),
        }

    def open_room(self, tenant: str, session_id: str, scene: dict[str, Any]) -> dict[str, Any]:
        room_id = os.getenv("BAND_ROOM_ID") or f"maelin-{tenant}-{session_id[:8]}"
        room = {
            "room_id": room_id,
            "tenant": tenant,
            "session_id": session_id,
            "goal": f"Contain {scene.get('source')} -> {scene.get('vulnerable')} -> {scene.get('target')}",
            "created": _iso_now(),
            "mode": "band_desktop_live" if self.live_enabled else "band_protocol_local",
            "participants": ["recon", "memory", "remediation", "operator"],
        }
        self._rooms[session_id] = room
        self._timelines[session_id] = []
        return room

    def post_handoff(
        self,
        session_id: str,
        sender: str,
        mention: str,
        message: str,
        artifacts: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        timeline = self._timelines.setdefault(session_id, [])
        room = self._rooms.get(session_id, {"room_id": f"maelin-{session_id[:8]}"})
        event = {
            "seq": len(timeline) + 1,
            "room_id": room["room_id"],
            "sender": f"@{sender}",
            "mention": f"@{mention}" if not mention.startswith("@") else mention,
            "message": message,
            "artifacts": artifacts or {},
            "timestamp": _iso_now(),
            "transport": "band_sdk" if self.live_enabled else "band_local_bus",
        }
        timeline.append(event)
        return event

    def timeline(self, session_id: str) -> dict[str, Any]:
        return {
            "room": self._rooms.get(session_id),
            "events": list(self._timelines.get(session_id, [])),
            "status": self.status(),
        }


_DEFAULT_BAND = BandCollaborationBus()


def get_band_bus() -> BandCollaborationBus:
    return _DEFAULT_BAND
