"""Vectorize Hindsight experiential memory layer for MAELIN.

Complements FalkorDB's structural graph intelligence with persistent
episodic/experiential learning via Hindsight's three core operations:
- retain(): store incident outcomes, failed mitigations, and operator feedback
- recall(): retrieve relevant historical experiences before recommending actions
- reflect(): synthesize improved remediation strategies and resolve contradictions
"""
from __future__ import annotations

import hashlib
import os
import time
from datetime import datetime, timezone
from typing import Any

try:
    from hindsight_client import Hindsight
except ImportError:  # pragma: no cover - optional at import time
    Hindsight = None  # type: ignore[assignment]


DEFAULT_HINDSIGHT_URL = "https://api.hindsight.vectorize.io"


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _tokenize(text: str) -> set[str]:
    cleaned = "".join(ch.lower() if ch.isalnum() else " " for ch in (text or ""))
    return {t for t in cleaned.split() if len(t) > 1}


class HindsightMemoryLayer:
    """Hybrid Hindsight client with live operation telemetry and local mirror.

    When HINDSIGHT_API_KEY (or HINDSIGHT_BASE_URL for self-hosted Hindsight) is
    configured, every retain/recall/reflect call executes against the real
    Vectorize Hindsight SDK. When credentials are absent (e.g. local demo or
    hermetic CI), an in-process Hindsight-compatible mirror preserves exact
    retain/recall/reflect semantics and citation shapes without failing.
    """

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        bank_prefix: str | None = None,
        client: Any | None = None,
    ) -> None:
        self.base_url = (
            base_url
            or os.getenv("HINDSIGHT_BASE_URL")
            or DEFAULT_HINDSIGHT_URL
        ).strip()
        self.api_key = (api_key if api_key is not None else os.getenv("HINDSIGHT_API_KEY", "")).strip()
        self.bank_prefix = (bank_prefix or os.getenv("HINDSIGHT_BANK_PREFIX") or "maelin").strip()
        self._client = client
        if self._client is None and Hindsight is not None and (self.api_key or os.getenv("HINDSIGHT_BASE_URL")):
            kwargs: dict[str, Any] = {"base_url": self.base_url}
            if self.api_key:
                kwargs["api_key"] = self.api_key
            try:
                self._client = Hindsight(**kwargs)
            except Exception:
                self._client = None
        # Local mirror indexed by bank_id for hermetic tests and offline/local demos
        self._mirror: dict[str, list[dict[str, Any]]] = {}
        self._operations: list[dict[str, Any]] = []

    @property
    def cloud_enabled(self) -> bool:
        return self._client is not None

    def mode(self) -> str:
        return "hindsight_cloud" if self.cloud_enabled else "hindsight_local_mirror"

    def bank_id(self, tenant: str) -> str:
        safe_tenant = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in (tenant or "alpha"))
        return f"{self.bank_prefix}-{safe_tenant}"

    def _log_op(
        self,
        op: str,
        bank_id: str,
        summary: str,
        latency_ms: float,
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        entry = {
            "id": f"hs-op-{len(self._operations) + 1}",
            "op": op,
            "bank_id": bank_id,
            "mode": self.mode(),
            "summary": summary,
            "latency_ms": round(latency_ms, 2),
            "timestamp": _iso_now(),
            "details": details or {},
        }
        self._operations.append(entry)
        if len(self._operations) > 200:
            self._operations = self._operations[-200:]
        return entry

    def recent_operations(self, tenant: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
        ops = self._operations
        if tenant:
            bid = self.bank_id(tenant)
            ops = [o for o in ops if o["bank_id"] == bid]
        return list(reversed(ops[-limit:]))

    def clear_mirror(self, tenant: str | None = None) -> None:
        if tenant is None:
            self._mirror.clear()
            self._operations.clear()
        else:
            bid = self.bank_id(tenant)
            self._mirror.pop(bid, None)
            self._operations = [o for o in self._operations if o["bank_id"] != bid]

    def retain(
        self,
        tenant: str,
        content: str,
        *,
        context: str = "incident_outcome",
        document_id: str | None = None,
        metadata: dict[str, str] | None = None,
        tags: list[str] | None = None,
    ) -> dict[str, Any]:
        """Store an incident outcome, failed mitigation, or operator feedback in Hindsight."""
        t0 = time.perf_counter()
        bid = self.bank_id(tenant)
        doc_id = document_id or f"hs-{hashlib.sha1(f'{bid}:{content}:{_iso_now()}'.encode()).hexdigest()[:12]}"
        meta = {str(k): str(v) for k, v in (metadata or {}).items()}
        tag_list = [str(t) for t in (tags or []) if t]

        # Always keep mirror updated so offline/ablation/comparison works seamlessly
        record = {
            "id": doc_id,
            "bank_id": bid,
            "content": content,
            "context": context,
            "metadata": meta,
            "tags": tag_list,
            "timestamp": _iso_now(),
            "type": "experience" if context in {"incident_outcome", "failed_mitigation", "operator_feedback"} else "world",
        }
        self._mirror.setdefault(bid, []).append(record)

        remote_status = "local_mirror"
        if self._client is not None:
            try:
                self._client.retain(
                    bank_id=bid,
                    content=content,
                    context=context,
                    document_id=doc_id,
                    metadata=meta or None,
                    tags=tag_list or None,
                )
                remote_status = "retained"
            except Exception as exc:
                remote_status = f"mirror_fallback:{type(exc).__name__}"

        latency_ms = (time.perf_counter() - t0) * 1000.0
        op_entry = self._log_op(
            "retain",
            bid,
            f"Retained {context}: {content[:90]}",
            latency_ms,
            {"document_id": doc_id, "tags": tag_list, "metadata": meta, "status": remote_status},
        )
        return {
            "ok": True,
            "bank_id": bid,
            "document_id": doc_id,
            "status": remote_status,
            "operation": op_entry,
        }

    def recall(
        self,
        tenant: str,
        query: str,
        *,
        types: list[str] | None = None,
        tags: list[str] | None = None,
        budget: str = "mid",
        limit: int = 8,
    ) -> dict[str, Any]:
        """Retrieve relevant historical experiences from Hindsight before recommending actions."""
        t0 = time.perf_counter()
        bid = self.bank_id(tenant)
        citations: list[dict[str, Any]] = []
        source_mode = "local_mirror"

        if self._client is not None:
            try:
                resp = self._client.recall(
                    bank_id=bid,
                    query=query,
                    types=types or ["world", "experience", "observation"],
                    budget=budget,
                    include_entities=True,
                    include_source_facts=True,
                    tags=tags or None,
                )
                raw_results = getattr(resp, "results", None) or []
                for idx, item in enumerate(raw_results[:limit], 1):
                    text = getattr(item, "text", None) or str(item)
                    m_type = getattr(item, "type", "experience")
                    score = float(getattr(item, "score", 0.85) or 0.85)
                    item_tags = list(getattr(item, "tags", []) or [])
                    item_meta = dict(getattr(item, "metadata", {}) or {})
                    citations.append({
                        "citation_id": f"HS-{idx}",
                        "id": getattr(item, "id", f"hs-{idx}"),
                        "text": text,
                        "type": m_type,
                        "score": round(score, 3),
                        "tags": item_tags,
                        "metadata": item_meta,
                        "action_id": item_meta.get("action_id"),
                        "outcome": item_meta.get("outcome"),
                        "cost_observed": _safe_float(item_meta.get("cost_observed")),
                        "source": "hindsight_cloud",
                    })
                source_mode = "hindsight_cloud"
            except Exception:
                source_mode = "local_mirror_fallback"

        if not citations:
            q_tokens = _tokenize(query)
            scored: list[tuple[float, dict[str, Any]]] = []
            for item in self._mirror.get(bid, []):
                if tags and not set(tags).intersection(item.get("tags", [])):
                    continue
                item_tokens = _tokenize(item["content"] + " " + " ".join(item.get("tags", [])))
                overlap = len(q_tokens & item_tokens)
                union = len(q_tokens | item_tokens) or 1
                # Boost exact metadata matches (e.g. semantic_key, fingerprint, action_id)
                meta_text = " ".join(item.get("metadata", {}).values()).lower()
                meta_bonus = 0.35 if any(tok in meta_text for tok in q_tokens) else 0.0
                score = min(0.99, (overlap / union) * 1.4 + meta_bonus)
                if overlap > 0 or meta_bonus > 0:
                    scored.append((score, item))
            scored.sort(key=lambda x: x[0], reverse=True)
            for idx, (score, item) in enumerate(scored[:limit], 1):
                meta = item.get("metadata", {})
                citations.append({
                    "citation_id": f"HS-{idx}",
                    "id": item["id"],
                    "text": item["content"],
                    "type": item.get("type", "experience"),
                    "score": round(score, 3),
                    "tags": item.get("tags", []),
                    "metadata": meta,
                    "action_id": meta.get("action_id"),
                    "outcome": meta.get("outcome"),
                    "cost_observed": _safe_float(meta.get("cost_observed")),
                    "source": source_mode,
                })

        latency_ms = (time.perf_counter() - t0) * 1000.0
        op_entry = self._log_op(
            "recall",
            bid,
            f"Recalled {len(citations)} Hindsight memories for: {query[:75]}",
            latency_ms,
            {"count": len(citations), "source": source_mode},
        )
        return {
            "bank_id": bid,
            "query": query,
            "citations": citations,
            "count": len(citations),
            "source": source_mode,
            "operation": op_entry,
        }

    def reflect(
        self,
        tenant: str,
        query: str,
        *,
        context: str | None = None,
        recalled_citations: list[dict[str, Any]] | None = None,
        budget: str = "mid",
    ) -> dict[str, Any]:
        """Synthesize remediation strategies and detect contradictions across memories."""
        t0 = time.perf_counter()
        bid = self.bank_id(tenant)
        analysis_text = ""
        facts_used: list[str] = []
        source_mode = "local_mirror"

        if self._client is not None:
            try:
                resp = self._client.reflect(
                    bank_id=bid,
                    query=query,
                    budget=budget,
                    context=context,
                    include_facts=True,
                )
                analysis_text = (
                    getattr(resp, "text", None)
                    or getattr(resp, "analysis", None)
                    or str(resp)
                )
                raw_facts = getattr(resp, "based_on", None) or getattr(resp, "facts", None) or []
                facts_used = [getattr(f, "text", str(f)) for f in raw_facts[:6]]
                source_mode = "hindsight_cloud"
            except Exception:
                source_mode = "local_mirror_fallback"

        cits = recalled_citations or []
        if not cits and bid in self._mirror:
            cits = self.recall(tenant, query, limit=6)["citations"]

        failed_actions: dict[str, list[dict[str, Any]]] = {}
        safe_actions: dict[str, list[dict[str, Any]]] = {}
        for c in cits:
            aid = c.get("action_id")
            if not aid:
                continue
            if c.get("outcome") == "unexpected_outage":
                failed_actions.setdefault(aid, []).append(c)
            elif c.get("outcome") == "safe":
                safe_actions.setdefault(aid, []).append(c)

        contradictions = sorted(set(failed_actions) & set(safe_actions))
        avoid_actions = sorted(failed_actions.keys())
        preferred_actions = [a for a in safe_actions if a not in failed_actions]

        if not analysis_text:
            parts: list[str] = []
            if avoid_actions:
                parts.append(
                    f"Avoid {', '.join(avoid_actions)}: historical Hindsight experiences show unexpected customer outages."
                )
            if contradictions:
                parts.append(
                    f"Contradictory outcomes detected for {', '.join(contradictions)} — prioritize surgical isolation over broad disruption."
                )
            if preferred_actions:
                parts.append(
                    f"Proven safe precedents favor {', '.join(preferred_actions)}."
                )
            if not parts:
                parts.append("No prior Hindsight incident memories matched; relying on FalkorDB structural min-cut.")
            analysis_text = " ".join(parts)
            facts_used = [f"[{c['citation_id']}] {c['text'][:140]}" for c in cits[:5]]

        latency_ms = (time.perf_counter() - t0) * 1000.0
        op_entry = self._log_op(
            "reflect",
            bid,
            f"Reflected on {len(cits)} memories -> avoid={avoid_actions or 'none'}",
            latency_ms,
            {
                "avoid_actions": avoid_actions,
                "preferred_actions": preferred_actions,
                "contradictions": contradictions,
                "source": source_mode,
            },
        )
        return {
            "bank_id": bid,
            "query": query,
            "strategy": analysis_text,
            "avoid_actions": avoid_actions,
            "preferred_actions": preferred_actions,
            "contradictions": contradictions,
            "facts_used": facts_used,
            "source": source_mode,
            "operation": op_entry,
        }


def _safe_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


_DEFAULT_HINDSIGHT = HindsightMemoryLayer()


def get_hindsight() -> HindsightMemoryLayer:
    return _DEFAULT_HINDSIGHT
