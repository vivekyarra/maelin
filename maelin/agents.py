"""Three bounded specialist agents, sharing context only through FalkorDB.

Deterministic specialist policies are disclosed: these are tool-using agents,
not three separate LLM calls masquerading as experts. Optional language-model
integration can be layered on top without granting it direct Cypher access.
"""
from .band_collab import get_band_bus
from .hindsight_memory import get_hindsight
from .logic import analyze
from .llm import adjudicate, synthesize_recon_insight, synthesize_memory_insight, synthesize_remediation_insight
from .reasoner import reason_with_tools
from .evidence import (assign_evidence_ids, severance_sentence,
                       traversed_node_ids, verify_agent_remediation)
from .telemetry import merge_trace, telemetry_scope
import os


def graph_tool(store, tenant, sid, name, parameters, direct, result_key, whole=False):
    """Call a bounded graph tool over real MCP stdio (or directly in tests).

    whole=True returns the complete structured tool result instead of just
    the record list stored under result_key.
    """
    if os.getenv("MAELIN_AGENT_TOOLS", "direct") != "mcp":
        return direct()
    from .store import Store
    if not isinstance(store, Store):  # Offline test doubles cannot serve the real MCP transport.
        return direct()
    from .mcp_client import call_tool
    result = call_tool(name, {"tenant":tenant, **parameters})
    # Queries ran inside the MCP subprocess; merge their FalkorDB timings into
    # this investigation's execution trace.
    merge_trace(result.get("telemetry") if isinstance(result, dict) else None)
    if result_key not in result or not isinstance(result[result_key], list):
        raise RuntimeError("Invalid MCP graph tool evidence")
    store.handoff(tenant, sid, "mcp", "tool_called", {
        "transport":"stdio", "tool":name, "arguments":parameters,
        "returned_records":len(result[result_key])})
    return result if whole else result[result_key]


class ReconAgent:
    name = "recon"
    def run(self, store, tenant, sid, scene, *, band=None):
        paths = graph_tool(store, tenant, sid, "inspect_attack_paths",
            {"source":scene["source"],"vulnerable":scene["vulnerable"],"target":scene["target"]},
            lambda:store.attack_paths(tenant,scene["source"],scene["vulnerable"],scene["target"]), "paths")
        business = graph_tool(store, tenant, sid, "inspect_business_dependencies", {},
            lambda:store.business_paths(tenant), "dependency_paths")
        chokepoints = graph_tool(store, tenant, sid, "find_attack_chokepoints",
            {"source":scene["source"], "target":scene["target"]},
            lambda:store.chokepoints(tenant, scene["source"], scene["target"]), "chokepoints")             if hasattr(store, "chokepoints") else []
        # Track 01: native betweenness + attack-path cut simulation. Optional
        # for offline doubles; a missing implementation never fabricates data.
        critical = {}
        if hasattr(store, "critical_chokepoints"):
            critical = graph_tool(store, tenant, sid, "find_critical_chokepoints",
                {"vulnerable":scene["vulnerable"], "source":scene["source"], "target":scene["target"]},
                lambda:store.critical_chokepoints(tenant, scene["vulnerable"],
                                                  scene["source"], scene["target"]),
                "chokepoints", whole=True)
        kinds = {n["id"]: n["kind"] for n in store.topology(tenant)["nodes"]} if hasattr(store, "topology") else {}
        service_tier = kinds.get(scene["vulnerable"], "service")
        intervention_catalog = store.interventions(tenant) if hasattr(store, "interventions") else []
        store.handoff(tenant, sid, self.name, "mapped", {
            "chokepoints":chokepoints,
            "critical_chokepoints":critical.get("chokepoints", []),
            "betweenness_available":critical.get("betweenness_available", None),
            "service_tier":service_tier,
            # Persisted so the Episodic agent can derive paths severed by the
            # chosen action without re-running reconnaissance.
            "interventions":intervention_catalog,
            "threat_paths":len(paths), "business_dependencies":len(business),
            "verified_path_payload":paths,"customer_dependency_payload":business,
            "agent_reasoning":synthesize_recon_insight(paths,business,scene),
            "cypher_query":"MATCH p=(s:Asset {id:$source})-[:CAN_PIVOT*1..7]->(t:Asset {id:$target}) "
                "WITH p WHERE ANY(n IN nodes(p) WHERE n.id = $vulnerable) "
                "RETURN [n IN nodes(p) | n.id] AS assets, [r IN relationships(p) | r.edge_id] AS pivots, "
                "[r IN relationships(p) | r.evidence] AS edge_evidence, nodes(p) AS path_nodes, "
                "relationships(p) AS path_relationships LIMIT 257 -- vulnerable: "+scene["vulnerable"],
            "query_parameters":{"source":scene["source"],"target":scene["target"],
                "vulnerable":scene["vulnerable"]},
            "source":scene["source"], "vulnerable":scene["vulnerable"], "target":scene["target"],
            "query_limits":"max depth 7, max 256 threat paths, max 1024 business paths",
             "llm_analysis":reason_with_tools("recon",store,tenant,sid,scene,
                {"attack_paths":paths[:6],"business_dependencies":business[:8]})})
        crit_list = critical.get("chokepoints", [])
        (band or get_band_bus()).post_handoff(
            tenant,
            sid,
            "recon",
            "@memory",
            f"Recon complete on {scene['source']}->{scene['vulnerable']}->{scene['target']}: "
            f"{len(paths)} attack route(s), {len(business)} customer flow(s), "
            f"{len(crit_list)} chokepoint(s). Recall prior outcomes and reflect.",
            {"attack_paths": len(paths), "chokepoints": len(crit_list)},
        )
        return paths, business


class MemoryAgent:
    name = "memory"
    def run(self, store, tenant, sid, scene, *, use_hindsight: bool = True, hindsight=None, band=None):
        (band or get_band_bus()).acknowledge_handoff(tenant, sid, self.name)
        # The next specialist MUST retrieve the Recon handoff from the durable
        # memory graph; no hidden in-process shared state between specialists.
        ledger = store.history(tenant, sid)
        if not any(h["agent"]=="recon" and h["status"]=="mapped" for h in ledger):
            raise RuntimeError("Recon graph handoff missing; cannot coordinate")
        semantic_key = scene.get("semantic_key")
        prior = list(graph_tool(store, tenant, sid, "recall_incident_outcomes",
            {"fingerprint":scene["fingerprint"], "semantic_key":semantic_key or ""},
            lambda:store.recall(tenant,scene["fingerprint"],semantic_key)
            if hasattr(store,"graph_scene") else
            (store.recall(tenant,scene["fingerprint"],scene.get("vulnerable"))
             if "component" in store.recall.__code__.co_varnames else store.recall(tenant,scene["fingerprint"])), "precedents"))
        # Cross-session recall of proven playbooks (Track 02). Offline doubles
        # without the tool simply report none; nothing is fabricated.
        tier = (semantic_key or "").split("|")
        service_tier = tier[1] if len(tier) == 3 else "service"
        playbooks = graph_tool(store, tenant, sid, "recall_proven_playbook",
            {"cve_id":scene["fingerprint"], "service_tier":service_tier},
            lambda:store.recall_proven_playbook(tenant, scene["fingerprint"], service_tier),
            "playbooks") if hasattr(store, "recall_proven_playbook") else []

        falkor_only_count = len(prior)
        hs = hindsight or get_hindsight()
        hs_citations = []
        hs_reflection = None
        if use_hindsight:
            query = (
                f"Incident {scene.get('scenario', '')} {scene['fingerprint']} "
                f"from {scene['source']} via {scene['vulnerable']} to {scene['target']} "
                f"semantic {semantic_key or ''}"
            )
            recalled_hs = hs.recall(tenant, query, limit=8)
            hs_citations = recalled_hs.get("citations", [])
            hs_reflection = hs.reflect(
                tenant,
                f"What remediation actions failed, succeeded, or had contradictory outcomes for {scene['vulnerable']} ({scene['fingerprint']})?",
                context=scene.get("scenario"),
                recalled_citations=hs_citations,
            )
            seen_keys = {(p.get("action_id"), p.get("outcome"), p.get("episode_id")) for p in prior}
            for cit in hs_citations:
                aid = cit.get("action_id")
                outcome = cit.get("outcome")
                if not aid or outcome not in {"unexpected_outage", "safe"}:
                    continue
                ep_id = cit.get("metadata", {}).get("episode_id") or cit.get("id")
                key = (aid, outcome, ep_id)
                if key in seen_keys:
                    continue
                if any(p.get("action_id") == aid and p.get("outcome") == outcome and p.get("match_kind") == "exact" for p in prior):
                    continue
                seen_keys.add(key)
                raw_score = cit.get("score")
                mem_w = min(1.0, max(0.5, float(raw_score))) if raw_score is not None else 0.7
                prior.append({
                    "action_id": aid,
                    "outcome": outcome,
                    "cost_observed": cit.get("cost_observed") if cit.get("cost_observed") is not None else 90,
                    "note": cit.get("text", ""),
                    "episode_id": ep_id,
                    "match_kind": "hindsight",
                    "memory_weight": mem_w,
                    "citation_id": cit.get("citation_id"),
                })

        store.handoff(tenant, sid, self.name, "recalled", {
            "fingerprint":scene["fingerprint"],"precedents":len(prior),
            "falkordb_precedents_count": falkor_only_count,
            "proven_playbooks":playbooks,
            "reported_failures":sum(x["outcome"]=="unexpected_outage" for x in prior),
            "recalled_experiences":prior,
            "use_hindsight": use_hindsight,
            "hindsight_citations": hs_citations,
            "hindsight_reflection": hs_reflection,
            "agent_reasoning":synthesize_memory_insight(prior,scene["fingerprint"]),
            "llm_analysis":reason_with_tools("memory",store,tenant,sid,scene,{"precedents":prior[:10]})})
        (band or get_band_bus()).post_handoff(
            tenant,
            sid,
            "memory",
            "@remediation",
            (
                f"Hindsight {'ON' if use_hindsight else 'OFF'}: recalled {len(prior)} precedent(s), "
                f"{len(hs_citations)} Hindsight citation(s). "
                + (hs_reflection["strategy"] if hs_reflection else "Hindsight skipped (baseline mode).")
            ),
            {
                "use_hindsight": use_hindsight,
                "hindsight_citations": len(hs_citations),
                "avoid_actions": (hs_reflection or {}).get("avoid_actions", []),
            },
        )
        return prior


class RemediationAgent:
    name = "remediation"
    def run(self, store, tenant, sid, scene, goal, *, band=None):
        (band or get_band_bus()).acknowledge_handoff(tenant, sid, self.name)
        # Both path evidence and learned procedural constraints arrive through
        # an explicit persisted graph handoff, NOT Python arguments.
        ledger=store.history(tenant,sid)
        recon=next((h for h in ledger if h["agent"]=="recon"), None)
        memory=next((h for h in ledger if h["agent"]=="memory"), None)
        if not recon or not memory:
            raise RuntimeError("Required graph handoff missing: refusing remediation")
        paths=recon["payload"]["verified_path_payload"]
        business=recon["payload"]["customer_dependency_payload"]
        precedent=memory["payload"]["recalled_experiences"]
        critical = recon["payload"].get("critical_chokepoints") or []
        interventions = graph_tool(store, tenant, sid, "list_candidate_interventions", {},
            lambda:store.interventions(tenant), "interventions")
        hs_reflection = memory["payload"].get("hindsight_reflection")
        falkor_only = [p for p in precedent if p.get("match_kind") != "hindsight"]
        result = analyze(paths, business, interventions, precedent, reflection_constraints=hs_reflection)
        # Track 01: explain the cut in blast-radius terms, not just cost terms.
        # The sentence is derived from the same Cypher cut simulation Recon ran.
        if critical:
            result["critical_chokepoints"] = critical
            result["chokepoint_summary"] = severance_sentence(critical)
        else:
            result["critical_chokepoints"] = []
            result["chokepoint_summary"] = ""
        # Controlled ablation: same live graph and action catalog, with the
        # recalled memory removed. This is a causal policy comparison, not a
        # claim that the operator's report is independently verified.
        cold_policy = analyze(paths, business, interventions, ())
        cold = cold_policy["recommended"]
        warm = result["recommended"]
        result["memory_ablation"] = {
            "without_memory_actions": cold["action_ids"] if cold else None,
            "without_memory_score": cold["score"] if cold else None,
            "with_memory_actions": warm["action_ids"] if warm else None,
            "with_memory_score": warm["score"] if warm else None,
            "recommendation_changed": bool(cold and warm and cold["action_ids"] != warm["action_ids"]),
            "reports_considered": len(precedent),
            "evidence_kind": "operator_report, not independent forensic verification",
            "interpretation": "Same topology, same candidate set; only previous operator reports were removed.",
        }
        if hasattr(store, "min_cut"):
            cut = graph_tool(store, tenant, sid, "compute_min_cut",
                {"vulnerable":scene["vulnerable"], "target":scene["target"]},
                lambda:store.min_cut(tenant, scene["vulnerable"], scene["target"]), "cut_edges", whole=True)
            rec = result["recommended"]
            result["min_cut"] = {
                **cut,
                "plan_edge_cuts": len(rec["blocked_edges"]) if rec else None,
                "plan_node_cuts": len(rec["blocked_nodes"]) if rec else None,
                "optimal": bool(rec and not rec["blocked_nodes"] and len(rec["blocked_edges"]) == cut["max_flow"]),
                "meaning": "Menger bound: at least max_flow independent pivots must be cut "
                           "between the compromised asset and the target.",
            }
        naive = next((a for a in interventions if a["id"] == "quarantine-auth"), None)
        baseline = analyze(paths, business, [naive], ()) if naive else None
        result["naive_emergency_brake"] = baseline["recommended"] if baseline else None
        result["agent_reasoning"]=synthesize_remediation_insight(result["recommended"], result["naive_emergency_brake"])
        result["remediation_reasoning"] = reason_with_tools(
            "remediation",store,tenant,sid,scene,
            {"goal":goal,"candidate_plans":[{"actions":p["action_ids"],"score":p["score"],
                "impact":p["disruption_cost"]} for p in result["plans"][:8]]})
        result["agent_choice"] = adjudicate(result["plans"],goal)
        falkor_only_policy = analyze(paths, business, interventions, falkor_only, reflection_constraints=None)
        falkor_rec = falkor_only_policy["recommended"]
        result["hindsight_ablation"] = {
            "falkordb_only_actions": falkor_rec["action_ids"] if falkor_rec else None,
            "falkordb_only_score": falkor_rec["score"] if falkor_rec else None,
            "hybrid_actions": warm["action_ids"] if warm else None,
            "hybrid_score": warm["score"] if warm else None,
            "hindsight_changed_decision": bool(falkor_rec and warm and falkor_rec["action_ids"] != warm["action_ids"]),
            "hindsight_citations_used": len(memory["payload"].get("hindsight_citations", [])),
        }
        result["use_hindsight"] = memory["payload"].get("use_hindsight", True)
        result["hindsight_citations"] = memory["payload"].get("hindsight_citations", [])
        result["hindsight_reflection"] = memory["payload"].get("hindsight_reflection")
        result["hybrid_memory"] = {
            "structural_layer": "FalkorDB (topology, algo.maxFlow, algo.pageRank, clone replay)",
            "experiential_layer": "Vectorize Hindsight (retain, recall, reflect)" if result["use_hindsight"] else "Hindsight OFF (cold baseline)",
        }
        # The approved action IDs are persisted as a session-scoped graph handoff.
        offered = sorted(set(id for p in result["plans"] for id in p["action_ids"]))
        store.proposed(tenant, sid, offered)
        store.handoff(tenant, sid, self.name, "proposed", {
            "candidate_plans":len(result["plans"]),
            "recommended":result["recommended"]["action_ids"] if result["recommended"] else None,
            "outcome":result["reason"],"agent_choice":result["agent_choice"],
            "remediation_reasoning":result["remediation_reasoning"],
            "agent_reasoning":result["agent_reasoning"],
            "chokepoint_summary":result["chokepoint_summary"],
            "critical_chokepoints":result["critical_chokepoints"],
            "memory_ablation":result["memory_ablation"],
            "use_hindsight": result["use_hindsight"],
            "hindsight_citations": result["hindsight_citations"],
            "hindsight_reflection": result["hindsight_reflection"],
            "min_cut":result.get("min_cut")})
        rec = result.get("recommended")
        (band or get_band_bus()).post_handoff(
            tenant,
            sid,
            "remediation",
            "@operator",
            (
                f"Recommended plan: {', '.join(rec['action_ids'])} (score {rec['score']}, "
                f"disruption ${rec['disruption_cost']}k/h). Ready for clone replay."
                if rec else "No complete containment plan found."
            ),
            {"recommended": rec["action_ids"] if rec else None, "score": rec["score"] if rec else None},
        )
        return result


def investigate(store, tenant, scene, goal="minimize customer disruption", *, use_hindsight: bool = True, hindsight=None, band=None):
    if not store.ready(tenant):
        raise LookupError("Graph not seeded: run python -m maelin.seed")
    hs = hindsight or get_hindsight()
    band_bus = band or get_band_bus()
    with telemetry_scope() as trace:
        sid = store.new_session(tenant, scene["fingerprint"])
        band_bus.open_room(tenant, sid, scene)
        if hasattr(store, "set_session_scene"):
            store.set_session_scene(tenant, sid, scene)
        if hasattr(store, "log_turn"):
            store.log_turn(tenant,sid,"operator","Goal: "+goal+"; alert: "+scene.get("alert",""))
        paths, business = ReconAgent().run(store,tenant,sid,scene,band=band_bus)
        memory = MemoryAgent().run(store,tenant,sid,scene,use_hindsight=use_hindsight,hindsight=hs,band=band_bus)
        result = RemediationAgent().run(store,tenant,sid,scene,goal,band=band_bus)
        if hasattr(store, "log_turn"):
            picked=result.get("recommended")
            store.log_turn(tenant,sid,"assistant",
                "Graph-derived recommendation: "+(", ".join(picked["action_ids"]) if picked else "no complete cut"))
        # Evidence IDs are deterministic per row of FalkorDB output.
        paths = assign_evidence_ids(paths)
        business = assign_evidence_ids(business)
        traversed = traversed_node_ids(paths)
        subject = {
            "recommended": result.get("recommended"),
            # Only chokepoints that actually sever a modeled route are cited.
            "critical_chokepoints": [c for c in (result.get("critical_chokepoints") or [])
                                     if int(c.get("paths_severed") or 0) > 0],
        }
        check = verify_agent_remediation(subject, traversed, paths)
        check["traversed_nodes"] = traversed
        return {"session_id":sid,"scene":scene["scenario"],"paths":paths,"business_paths":business,
                "precedents":memory,"analysis":result,"handoffs":store.history(tenant,sid),
                "use_hindsight": use_hindsight,
                "hindsight": {
                    "mode": hs.mode(),
                    "bank_id": hs.bank_id(tenant),
                    "citations": result.get("hindsight_citations", []),
                    "reflection": result.get("hindsight_reflection"),
                    "operations": hs.recent_operations(tenant, limit=15),
                },
                "band_timeline": band_bus.timeline(tenant, sid),
                "hallucination_check":check,
                "telemetry_trace":list(trace),
                "safety":"Simulation and recommendations only. Never modifies infrastructure.",
                "scope":"Synthetic graph snapshot; bounded paths. Unknown topology is not proof of safety."}
