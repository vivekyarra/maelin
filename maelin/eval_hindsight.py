"""Synthetic heuristic Hindsight OFF vs ON evaluation suite for MAELIN.

Measures the incremental causal effect of Vectorize Hindsight (retain, recall,
reflect) while holding the graph topology and FalkorDB precedents identical
across both arms. Metrics are synthetic/modeled heuristics for regression and
ablation testing, not real production incident telemetry.
"""
from __future__ import annotations

from typing import Any

from .agents import investigate
from .band_collab import BandCollaborationBus
from .hindsight_memory import HindsightMemoryLayer
from .seed import dataset


class _EvalGraphStore:
    """Deterministic in-process graph oracle for hermetic Hindsight OFF/ON evals."""

    def __init__(self, data: dict[str, Any], falkor_precedents: list[dict[str, Any]] | None = None) -> None:
        self.data = data
        self._falkor_precedents = list(falkor_precedents or [])
        self._sessions: dict[str, dict[str, Any]] = {}
        self._handoffs: dict[str, list[dict[str, Any]]] = {}
        self._proposed: dict[str, list[str]] = {}
        self._counter = 0

    def ready(self, tenant: str) -> bool:
        return True

    def topology(self, tenant: str) -> dict[str, Any]:
        return {"nodes": self.data["assets"], "edges": self.data["pivot_edges"] + self.data["depends_edges"]}

    def attack_paths(self, tenant: str, source: str, vulnerable: str, target: str) -> list[dict[str, Any]]:
        edges: dict[str, list[dict[str, Any]]] = {}
        for e in self.data["pivot_edges"]:
            edges.setdefault(e["from"], []).append(e)
        found: list[dict[str, Any]] = []

        def dfs(node: str, nodes: list[str], eid: list[str]) -> None:
            if node == target:
                if vulnerable in nodes:
                    found.append({"nodes": list(nodes), "edges": list(eid)})
                return
            if len(eid) >= 7:
                return
            for e in edges.get(node, []):
                if e["to"] not in nodes:
                    dfs(e["to"], nodes + [e["to"]], eid + [e["id"]])

        dfs(source, [source], [])
        return found

    def business_paths(self, tenant: str) -> list[dict[str, Any]]:
        depend: dict[str, list[str]] = {}
        values = {a["id"]: a.get("value", 0) for a in self.data["assets"]}
        for e in self.data["depends_edges"]:
            depend.setdefault(e["from"], []).append(e["to"])
        paths: list[dict[str, Any]] = []

        def walk(node: str, nodes: list[str], start: str) -> None:
            if len(nodes) >= 8:
                return
            if len(nodes) > 1:
                paths.append({"flow": start, "value": values[start], "nodes": nodes})
            for nxt in depend.get(node, []):
                if nxt not in nodes:
                    walk(nxt, nodes + [nxt], start)

        for asset in self.data["assets"]:
            if asset["kind"] == "business_flow":
                walk(asset["id"], [asset["id"]], asset["id"])
        return paths

    def interventions(self, tenant: str) -> list[dict[str, Any]]:
        return list(self.data["actions"])

    def new_session(self, tenant: str, fingerprint: str) -> str:
        self._counter += 1
        sid = f"eval-{self._counter}"
        self._sessions[sid] = {"fingerprint": fingerprint}
        self._handoffs[sid] = []
        return sid

    def handoff(self, tenant: str, sid: str, agent: str, status: str, payload: dict[str, Any]) -> None:
        self._handoffs.setdefault(sid, []).append({"agent": agent, "status": status, "payload": payload})

    def history(self, tenant: str, sid: str) -> list[dict[str, Any]]:
        return list(self._handoffs.get(sid, []))

    def proposed(self, tenant: str, sid: str, action_ids: list[str]) -> None:
        self._proposed[sid] = list(action_ids)

    def recall(self, tenant: str, fingerprint: str, semantic_key: str | None = None) -> list[dict[str, Any]]:
        # Identical FalkorDB graph recall in BOTH arms (OFF and ON) to isolate Hindsight's incremental effect
        return list(self._falkor_precedents)


def _modeled_mttr(rec: dict[str, Any] | None, unsafe: bool) -> int:
    if not rec:
        return 1800
    base = 180 + 60 * len(rec.get("action_ids", []))
    if unsafe:
        base += 720
    elif rec.get("disruption_cost", 0) > 0:
        base += 240
    return base


def run_hindsight_evaluation(
    tenant: str = "eval",
    *,
    hindsight: HindsightMemoryLayer | None = None,
) -> dict[str, Any]:
    """Run controlled synthetic Hindsight OFF vs ON evaluation across diverse scenarios."""
    base_data = dataset()
    store = _EvalGraphStore(base_data)
    band = BandCollaborationBus(local_only=True)
    hs = hindsight or HindsightMemoryLayer(local_only=True)

    eval_interventions = list(base_data["actions"])
    first_edge_action = next(
        (a["id"] for a in eval_interventions if not a["blocked_nodes"] and a["blocked_edges"]),
        eval_interventions[0]["id"],
    )

    # Seed Hindsight with cross-scenario experiential memories
    hs.retain(
        tenant,
        f"Postmortem for {base_data['fingerprint']}: {first_edge_action} caused unexpected_outage ($115k/h) "
        "due to an undocumented health-check dependency.",
        context="failed_mitigation",
        document_id="eval-fail-1",
        metadata={
            "action_id": first_edge_action,
            "outcome": "unexpected_outage",
            "cost_observed": "115",
            "fingerprint": base_data["fingerprint"],
            "semantic_key": "ingress|service|database",
        },
        tags=[tenant, "unexpected_outage", first_edge_action],
    )
    hs.retain(
        tenant,
        "Staging drill: quarantine-auth was safe in isolated test env with zero live traffic.",
        context="incident_outcome",
        document_id="eval-contra-safe",
        metadata={
            "action_id": "quarantine-auth",
            "outcome": "safe",
            "cost_observed": "0",
            "fingerprint": "staging-drill-auth",
            "semantic_key": "ingress|service|database",
        },
        tags=[tenant, "safe", "quarantine-auth"],
    )
    hs.retain(
        tenant,
        "Production postmortem: quarantine-auth caused unexpected_outage ($120k/h) on checkout-flow.",
        context="operator_feedback",
        document_id="eval-contra-outage",
        metadata={
            "action_id": "quarantine-auth",
            "outcome": "unexpected_outage",
            "cost_observed": "120",
            "fingerprint": "prod-auth-outage",
            "semantic_key": "ingress|service|database",
        },
        tags=[tenant, "unexpected_outage", "quarantine-auth"],
    )

    scenarios: list[dict[str, Any]] = []
    # 10 failed-remediation variants
    for i in range(10):
        scenarios.append({
            "id": f"previously_failed_remediation_{i+1}",
            "name": f"Previously Failed Remediation #{i+1}",
            "category": "failed_remediation",
            "description": f"Avoids {first_edge_action} on variant #{i+1}.",
            "scene": {
                "source": base_data["source"],
                "vulnerable": base_data["vulnerable"],
                "target": base_data["target"],
                "fingerprint": base_data["fingerprint"],
                "semantic_key": "ingress|service|database",
                "scenario": f"Failed remediation variant #{i+1}",
                "alert": f"Lateral pivot #{i+1} detected on primary ingress path",
            },
            "unsafe_actions": {first_edge_action, "quarantine-auth"},
        })
    # 10 contradictory-memory variants
    for i in range(10):
        scenarios.append({
            "id": f"contradictory_memories_{i+1}",
            "name": f"Contradictory Memories #{i+1}",
            "category": "contradiction",
            "description": f"Resolves staging-safe vs prod-outage contradiction #{i+1}.",
            "scene": {
                "source": base_data["source"],
                "vulnerable": base_data["vulnerable"],
                "target": base_data["target"],
                "fingerprint": f"prod-auth-outage-{i+1}",
                "semantic_key": "ingress|service|database",
                "scenario": f"Contradictory staging vs prod memory #{i+1}",
                "alert": f"Auth compromise under contradictory runbook history #{i+1}",
            },
            "unsafe_actions": {first_edge_action, "quarantine-auth"},
        })
    # 10 unseen-CVE transfer variants
    for i in range(10):
        scenarios.append({
            "id": f"unseen_incident_{i+1}",
            "name": f"Unseen Incident Transfer #{i+1}",
            "category": "unseen_transfer",
            "description": f"Transfers experiential lessons to unseen CVE-2026-{9100+i}.",
            "scene": {
                "source": base_data["source"],
                "vulnerable": base_data["vulnerable"],
                "target": base_data["target"],
                "fingerprint": f"cve-2026-{9100+i}-unseen",
                "semantic_key": "ingress|service|database",
                "scenario": f"Unseen CVE-2026-{9100+i} lateral movement",
                "alert": f"Zero-day pivot pattern #{i+1} matching ingress|service|database",
            },
            "unsafe_actions": {first_edge_action, "quarantine-auth"},
        })
    # 6 negative-control variants (unrelated memories must not degrade containment)
    for i in range(6):
        scenarios.append({
            "id": f"negative_control_{i+1}",
            "name": f"Negative Control #{i+1}",
            "category": "negative_control",
            "description": f"Ensures unrelated memories do not degrade vault-sync containment #{i+1}.",
            "scene": {
                "source": base_data["source"],
                "vulnerable": "vault-sync",
                "target": base_data["target"],
                "fingerprint": f"unrelated-vault-incident-{i+1}",
                "semantic_key": "ingress|service|database",
                "scenario": f"Vault sync lateral movement #{i+1}",
                "alert": f"Vault sync anomaly #{i+1}",
            },
            "unsafe_actions": {"quarantine-auth"},
        })

    results: list[dict[str, Any]] = []
    agg = {
        "off": {"correct": 0, "unsafe": 0, "mttr": [], "disruption": []},
        "on": {"correct": 0, "unsafe": 0, "mttr": [], "disruption": []},
    }

    for sc in scenarios:
        off_res = investigate(store, tenant, sc["scene"], use_hindsight=False, hindsight=hs, band=band)
        on_res = investigate(store, tenant, sc["scene"], use_hindsight=True, hindsight=hs, band=band)

        off_rec = off_res["analysis"].get("recommended")
        on_rec = on_res["analysis"].get("recommended")

        off_ids = set(off_rec["action_ids"]) if off_rec else set()
        on_ids = set(on_rec["action_ids"]) if on_rec else set()

        off_unsafe = bool(off_ids & sc["unsafe_actions"]) or not off_ids
        on_unsafe = bool(on_ids & sc["unsafe_actions"]) or not on_ids

        off_correct = not off_unsafe
        on_correct = not on_unsafe

        off_mttr = _modeled_mttr(off_rec, off_unsafe)
        on_mttr = _modeled_mttr(on_rec, on_unsafe)

        off_disrupt = off_rec["disruption_cost"] if off_rec else 0
        on_disrupt = on_rec["disruption_cost"] if on_rec else 0

        for key, correct, unsafe, mttr, disrupt in [
            ("off", off_correct, off_unsafe, off_mttr, off_disrupt),
            ("on", on_correct, on_unsafe, on_mttr, on_disrupt),
        ]:
            agg[key]["correct"] += int(correct)
            agg[key]["unsafe"] += int(unsafe)
            agg[key]["mttr"].append(mttr)
            agg[key]["disruption"].append(disrupt)

        results.append({
            "id": sc["id"],
            "name": sc["name"],
            "category": sc["category"],
            "description": sc["description"],
            "hindsight_off": {
                "recommended_actions": sorted(off_ids),
                "score": off_rec["score"] if off_rec else None,
                "disruption_cost": off_disrupt,
                "modeled_recovery_time_s": off_mttr,
                "unsafe_action": off_unsafe,
                "accurate": off_correct,
            },
            "hindsight_on": {
                "recommended_actions": sorted(on_ids),
                "score": on_rec["score"] if on_rec else None,
                "disruption_cost": on_disrupt,
                "modeled_recovery_time_s": on_mttr,
                "unsafe_action": on_unsafe,
                "accurate": on_correct,
                "citations_count": len(on_res["hindsight"]["citations"]),
                "reflection": (on_res["hindsight"].get("reflection") or {}).get("strategy", ""),
            },
        })

    n = len(scenarios) or 1
    summary = {
        "hindsight_off": {
            "recommendation_accuracy": round(agg["off"]["correct"] / n, 3),
            "unsafe_action_rate": round(agg["off"]["unsafe"] / n, 3),
            "avg_modeled_recovery_time_s": round(sum(agg["off"]["mttr"]) / n, 1),
            "avg_disruption_cost": round(sum(agg["off"]["disruption"]) / n, 1),
        },
        "hindsight_on": {
            "recommendation_accuracy": round(agg["on"]["correct"] / n, 3),
            "unsafe_action_rate": round(agg["on"]["unsafe"] / n, 3),
            "avg_modeled_recovery_time_s": round(sum(agg["on"]["mttr"]) / n, 1),
            "avg_disruption_cost": round(sum(agg["on"]["disruption"]) / n, 1),
        },
    }
    return {
        "tenant": tenant,
        "benchmark_kind": "synthetic_heuristic_ablation",
        "is_synthetic": True,
        "hindsight_mode": hs.mode(),
        "scenarios_evaluated": len(scenarios),
        "summary": summary,
        "scenarios": results,
        "hindsight_operations": hs.recent_operations(tenant, limit=20),
    }
