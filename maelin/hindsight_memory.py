"""Vectorize Hindsight experiential memory layer for MAELIN.

Complements FalkorDB's structural graph intelligence with persistent
episodic/experiential learning via Hindsight's three core operations:
- retain(): store incident outcomes, failed mitigations, and operator feedback
- recall(): retrieve relevant historical experiences before recommending actions
- reflect(): synthesize improved remediation strategies and resolve contradictions
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from hindsight_client import Hindsight
except ImportError:  # pragma: no cover - optional at import time
    Hindsight = None  # type: ignore[assignment]


DEFAULT_HINDSIGHT_URL = "https://api.hindsight.vectorize.io"
MAX_MIRROR_PER_BANK = 500
MAX_OPERATIONS_LOG = 200


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _tokenize(text: str) -> set[str]:
    cleaned = "".join(ch.lower() if ch.isalnum() else " " for ch in (text or ""))
    return {t for t in cleaned.split() if len(t) > 1}


def _extract_recall_score(item: Any) -> float | None:
    """Extract score from real Hindsight RecallResult.scores.final (never invent a default)."""
    scores = getattr(item, "scores", None)
    if scores is not None:
        final = getattr(scores, "final", None)
        if final is not None:
            try:
                return round(float(final), 4)
            except (TypeError, ValueError):
                return None
    # Only if a dict-like test double explicitly provided numeric 'score'
    if isinstance(item, dict) and item.get("score") is not None:
        try:
            return round(float(item["score"]), 4)
        except (TypeError, ValueError):
            return None
    return None


def _extract_reflect_facts(based_on: Any) -> tuple[list[str], dict[str, int]]:
    """Extract facts from ReflectBasedOn (memories, mental_models, directives)."""
    if based_on is None:
        return [], {"memories": 0, "mental_models": 0, "directives": 0}
    memories = getattr(based_on, "memories", None) or []
    mental_models = getattr(based_on, "mental_models", None) or []
    directives = getattr(based_on, "directives", None) or []
    facts: list[str] = []
    for m in memories[:8]:
        txt = getattr(m, "text", None) or getattr(m, "fact", None) or str(m)
        if txt:
            facts.append(txt)
    for mm in mental_models[:4]:
        name = getattr(mm, "name", None) or getattr(mm, "id", None) or str(mm)
        if name:
            facts.append(f"[mental_model] {name}")
    counts = {
        "memories": len(memories),
        "mental_models": len(mental_models),
        "directives": len(directives),
    }
    return facts, counts


class HindsightMemoryLayer:
    """Hybrid Hindsight client with typed SDK parsing, operation telemetry, and local mirror."""

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        bank_prefix: str | None = None,
        client: Any | None = None,
        *,
        local_only: bool = False,
        timeout: float = 15.0,
    ) -> None:
        self.local_only = local_only
        self.timeout = timeout
        self.base_url = (
            "" if local_only else (base_url if base_url is not None else os.getenv("HINDSIGHT_BASE_URL", DEFAULT_HINDSIGHT_URL))
        ).strip()
        self.api_key = (
            "" if local_only else (api_key if api_key is not None else os.getenv("HINDSIGHT_API_KEY", ""))
        ).strip()
        self.bank_prefix = (bank_prefix or os.getenv("HINDSIGHT_BANK_PREFIX") or "maelin").strip()
        self._client = client
        if not local_only and self._client is None and Hindsight is not None and (self.api_key or (base_url is not None and base_url.strip()) or os.getenv("HINDSIGHT_BASE_URL", "").strip()):
            kwargs: dict[str, Any] = {"base_url": self.base_url or DEFAULT_HINDSIGHT_URL, "timeout": timeout}
            if self.api_key:
                kwargs["api_key"] = self.api_key
            try:
                self._client = Hindsight(**kwargs)
            except TypeError:
                kwargs.pop("timeout", None)
                try:
                    self._client = Hindsight(**kwargs)
                except Exception:
                    self._client = None
            except Exception:
                self._client = None
        self._mirror: dict[str, list[dict[str, Any]]] = {}
        self._outbox: list[dict[str, Any]] = []
        self._operations: list[dict[str, Any]] = []
        self._op_seq = 0
        self._db_path = Path(
            os.getenv("MAELIN_HINDSIGHT_DB") or (Path(".maelin_state") / "hindsight_outbox.db")
        ) if not local_only else None
        if self._db_path is not None:
            self._init_outbox_db()

    def _init_outbox_db(self) -> None:
        assert self._db_path is not None
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self._db_path) as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS outbox "
                "(id INTEGER PRIMARY KEY AUTOINCREMENT, bank_id TEXT, document_id TEXT, "
                "content TEXT, metadata TEXT, tags TEXT, error TEXT, created TEXT)"
            )
            for row in conn.execute(
                "SELECT bank_id, document_id, content, metadata, tags, error FROM outbox"
            ):
                self._outbox.append({
                    "bank_id": row[0],
                    "document_id": row[1],
                    "content": row[2],
                    "metadata": json.loads(row[3] or "{}"),
                    "tags": json.loads(row[4] or "[]"),
                    "error": row[5],
                })

    def _persist_outbox_item(self, item: dict[str, Any]) -> None:
        self._outbox.append(item)
        if self._db_path is None:
            return
        with sqlite3.connect(self._db_path) as conn:
            conn.execute(
                "INSERT INTO outbox (bank_id, document_id, content, metadata, tags, error, created) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    item["bank_id"],
                    item["document_id"],
                    item["content"],
                    json.dumps(item.get("metadata", {})),
                    json.dumps(item.get("tags", [])),
                    item.get("error", ""),
                    _iso_now(),
                ),
            )

    def retry_outbox(self, tenant: str | None = None) -> dict[str, Any]:
        """Retry failed retain() items from durable outbox when cloud recovers."""
        if self._client is None:
            return {"retried": 0, "succeeded": 0, "remaining": len(self.pending_outbox(tenant))}
        bid_filter = self.bank_id(tenant) if tenant else None
        remaining: list[dict[str, Any]] = []
        retried = 0
        succeeded = 0
        for item in self._outbox:
            if bid_filter and item["bank_id"] != bid_filter:
                remaining.append(item)
                continue
            retried += 1
            try:
                resp = self._client.retain(
                    bank_id=item["bank_id"],
                    content=item["content"],
                    document_id=item["document_id"],
                    metadata=item.get("metadata") or None,
                    tags=item.get("tags") or None,
                )
                if getattr(resp, "success", None) is True:
                    succeeded += 1
                else:
                    remaining.append(item)
            except Exception as exc:
                item["error"] = str(exc)
                remaining.append(item)
        self._outbox = remaining
        if self._db_path is not None and self._db_path.exists():
            with sqlite3.connect(self._db_path) as conn:
                conn.execute("DELETE FROM outbox")
                for it in remaining:
                    conn.execute(
                        "INSERT INTO outbox (bank_id, document_id, content, metadata, tags, error, created) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (it["bank_id"], it["document_id"], it["content"],
                         json.dumps(it.get("metadata", {})), json.dumps(it.get("tags", [])),
                         it.get("error", ""), _iso_now()),
                    )
        return {"retried": retried, "succeeded": succeeded, "remaining": len(self.pending_outbox(tenant))}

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
        status: str,
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self._op_seq += 1
        entry = {
            "id": f"hs-op-{self._op_seq}",
            "op": op,
            "bank_id": bank_id,
            "mode": self.mode(),
            "status": status,
            "summary": summary,
            "latency_ms": round(latency_ms, 2),
            "timestamp": _iso_now(),
            "details": details or {},
        }
        self._operations.append(entry)
        if len(self._operations) > MAX_OPERATIONS_LOG:
            self._operations = self._operations[-MAX_OPERATIONS_LOG:]
        return entry

    def recent_operations(self, tenant: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
        ops = self._operations
        if tenant:
            bid = self.bank_id(tenant)
            ops = [o for o in ops if o["bank_id"] == bid]
        return list(reversed(ops[-limit:]))

    def pending_outbox(self, tenant: str | None = None) -> list[dict[str, Any]]:
        if tenant is None:
            return list(self._outbox)
        bid = self.bank_id(tenant)
        return [o for o in self._outbox if o["bank_id"] == bid]

    def clear_mirror(self, tenant: str | None = None) -> None:
        if tenant is None:
            self._mirror.clear()
            self._operations.clear()
            self._outbox.clear()
        else:
            bid = self.bank_id(tenant)
            self._mirror.pop(bid, None)
            self._operations = [o for o in self._operations if o["bank_id"] != bid]
            self._outbox = [o for o in self._outbox if o["bank_id"] != bid]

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
        doc_id = document_id or f"hs-{hashlib.sha1(f'{bid}:{content}'.encode()).hexdigest()[:12]}"
        meta = {str(k): str(v) for k, v in (metadata or {}).items()}
        tag_list = [str(t) for t in (tags or []) if t]

        # Deduplicate mirror writes by document_id
        bank_records = self._mirror.setdefault(bid, [])
        if not any(r["id"] == doc_id for r in bank_records):
            bank_records.append({
                "id": doc_id,
                "bank_id": bid,
                "content": content,
                "context": context,
                "metadata": meta,
                "tags": tag_list,
                "timestamp": _iso_now(),
                "type": "experience" if context in {"incident_outcome", "failed_mitigation", "operator_feedback"} else "world",
            })
            if len(bank_records) > MAX_MIRROR_PER_BANK:
                self._mirror[bid] = bank_records[-MAX_MIRROR_PER_BANK:]

        ok = True
        remote_status = "local_mirror"
        error_msg: str | None = None
        if self._client is not None:
            try:
                resp = self._client.retain(
                    bank_id=bid,
                    content=content,
                    context=context,
                    document_id=doc_id,
                    metadata=meta or None,
                    tags=tag_list or None,
                )
                success_val = getattr(resp, "success", None)
                if success_val is True:
                    remote_status = "retained"
                else:
                    ok = False
                    remote_status = "failed"
                    error_msg = "Hindsight retain() returned success=False"
                    self._persist_outbox_item({"bank_id": bid, "document_id": doc_id, "content": content, "metadata": meta, "tags": tag_list, "error": error_msg})
            except Exception as exc:
                ok = False
                remote_status = f"error:{type(exc).__name__}"
                error_msg = str(exc)
                self._persist_outbox_item({"bank_id": bid, "document_id": doc_id, "content": content, "metadata": meta, "tags": tag_list, "error": error_msg})

        latency_ms = (time.perf_counter() - t0) * 1000.0
        op_entry = self._log_op(
            "retain",
            bid,
            f"Retain {context} ({remote_status}): {content[:80]}",
            latency_ms,
            status=remote_status,
            details={"document_id": doc_id, "tags": tag_list, "metadata": meta, "ok": ok, "error": error_msg},
        )
        return {
            "ok": ok,
            "bank_id": bid,
            "document_id": doc_id,
            "status": remote_status,
            "error": error_msg,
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
        error_msg: str | None = None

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
                    m_type = getattr(item, "type", None) or "experience"
                    score = _extract_recall_score(item)
                    item_tags = list(getattr(item, "tags", None) or [])
                    item_meta = dict(getattr(item, "metadata", None) or {})
                    citations.append({
                        "citation_id": f"HS-{idx}",
                        "id": getattr(item, "id", f"hs-{idx}"),
                        "text": text,
                        "type": m_type,
                        "score": score,
                        "tags": item_tags,
                        "metadata": item_meta,
                        "action_id": item_meta.get("action_id"),
                        "outcome": item_meta.get("outcome"),
                        "cost_observed": _safe_float(item_meta.get("cost_observed")),
                        "source": "hindsight_cloud",
                    })
                # Never fabricate local hits when cloud legitimately returned empty results
                source_mode = "hindsight_cloud"
            except Exception as exc:
                error_msg = f"{type(exc).__name__}: {exc}"
                source_mode = "local_mirror_fallback"
        else:
            source_mode = "local_mirror"

        if source_mode in {"local_mirror", "local_mirror_fallback"}:
            q_tokens = _tokenize(query)
            scored: list[tuple[float, dict[str, Any]]] = []
            for item in self._mirror.get(bid, []):
                if tags and not set(tags).intersection(item.get("tags", [])):
                    continue
                item_tokens = _tokenize(item["content"] + " " + " ".join(item.get("tags", [])))
                overlap = len(q_tokens & item_tokens)
                union = len(q_tokens | item_tokens) or 1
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
                    "score": round(score, 4),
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
            f"Recalled {len(citations)} memories ({source_mode}): {query[:70]}",
            latency_ms,
            status="error" if error_msg else source_mode,
            details={"count": len(citations), "source": source_mode, "error": error_msg},
        )
        return {
            "bank_id": bid,
            "query": query,
            "citations": citations,
            "count": len(citations),
            "source": source_mode,
            "error": error_msg,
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
        response_schema: dict[str, Any] | None = None,
        abstain: bool = False,
    ) -> dict[str, Any]:
        """Synthesize remediation strategies and detect contradictions across memories."""
        t0 = time.perf_counter()
        bid = self.bank_id(tenant)
        analysis_text = ""
        facts_used: list[str] = []
        based_on_counts = {"memories": 0, "mental_models": 0, "directives": 0}
        abstained = False
        structured_output: dict[str, Any] | None = None
        structured_output_error: str | None = None
        source_mode = "local_mirror"
        error_msg: str | None = None

        if response_schema is None:
            response_schema = {
                "type": "object",
                "properties": {
                    "strategy": {"type": "string"},
                    "avoid_actions": {"type": "array", "items": {"type": "string"}},
                    "preferred_actions": {"type": "array", "items": {"type": "string"}},
                    "contradictions": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["strategy", "avoid_actions"],
            }

        if self._client is not None:
            try:
                kwargs: dict[str, Any] = {
                    "bank_id": bid,
                    "query": query,
                    "budget": budget,
                    "context": context,
                    "include_facts": True,
                    "response_schema": response_schema,
                }
                if abstain:
                    kwargs["abstain"] = True
                resp = self._client.reflect(**kwargs)
                abstained = bool(getattr(resp, "abstained", False))
                structured_output = getattr(resp, "structured_output", None)
                structured_output_error = getattr(resp, "structured_output_error", None)
                analysis_text = getattr(resp, "text", None) or ""
                facts_used, based_on_counts = _extract_reflect_facts(getattr(resp, "based_on", None))
                source_mode = "hindsight_cloud"
            except Exception as exc:
                error_msg = f"{type(exc).__name__}: {exc}"
                source_mode = "local_mirror_fallback"

        cits = recalled_citations or []
        if source_mode in {"local_mirror", "local_mirror_fallback"} and not cits and bid in self._mirror:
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

        # If structured_output from Hindsight reflect() is present and valid, merge it directly
        if isinstance(structured_output, dict) and not structured_output_error:
            if isinstance(structured_output.get("avoid_actions"), list):
                avoid_actions = sorted(set(avoid_actions) | {str(x) for x in structured_output["avoid_actions"]})
            if isinstance(structured_output.get("preferred_actions"), list):
                preferred_actions = sorted(set(preferred_actions) | {str(x) for x in structured_output["preferred_actions"]})
            if isinstance(structured_output.get("contradictions"), list):
                contradictions = sorted(set(contradictions) | {str(x) for x in structured_output["contradictions"]})
            if structured_output.get("strategy") and not analysis_text:
                analysis_text = str(structured_output["strategy"])

        if source_mode in {"local_mirror", "local_mirror_fallback"} and not analysis_text:
            parts: list[str] = []
            if avoid_actions:
                parts.append(
                    f"Avoid {', '.join(avoid_actions)}: historical Hindsight experiences show unexpected customer outages."
                )
            if contradictions:
                parts.append(
                    f"Contradictory outcomes detected for {', '.join(contradictions)} — prioritize surgical isolation or operator review."
                )
            if preferred_actions:
                parts.append(
                    f"Proven safe precedents favor {', '.join(preferred_actions)}."
                )
            if not parts:
                parts.append("No prior Hindsight incident memories matched; relying on FalkorDB structural min-cut.")
            analysis_text = " ".join(parts)
            facts_used = [f"[{c['citation_id']}] {c['text'][:140]}" for c in cits[:5]]
        elif abstained and not analysis_text:
            analysis_text = "Hindsight abstained: insufficient memory evidence to answer."

        latency_ms = (time.perf_counter() - t0) * 1000.0
        op_status = "abstained" if abstained else ("error" if error_msg or structured_output_error else source_mode)
        op_entry = self._log_op(
            "reflect",
            bid,
            f"Reflect ({op_status}) on {len(cits)} citations -> avoid={avoid_actions or 'none'}",
            latency_ms,
            status=op_status,
            details={
                "avoid_actions": avoid_actions,
                "preferred_actions": preferred_actions,
                "contradictions": contradictions,
                "based_on": based_on_counts,
                "abstained": abstained,
                "structured_output_error": structured_output_error,
                "source": source_mode,
                "error": error_msg,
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
            "based_on": based_on_counts,
            "abstained": abstained,
            "structured_output": structured_output,
            "structured_output_error": structured_output_error,
            "source": source_mode,
            "error": error_msg,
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
