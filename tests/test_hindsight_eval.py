"""Contract, isolation, durability, auth, and evaluation tests for Hindsight & Band AI."""
from __future__ import annotations

import json
import httpx
from fastapi.testclient import TestClient
from band.client.rest import RestClient
from hindsight_client import RecallResponse, RecallResult, ReflectResponse, RetainResponse
from hindsight_client_api.models import RecallScores, ReflectBasedOn, ReflectFact

from maelin.agents import investigate
from maelin.api import api
from maelin.band_collab import BandCollaborationBus
from maelin.eval_hindsight import _EvalGraphStore, run_hindsight_evaluation
from maelin.hindsight_memory import HindsightMemoryLayer
from maelin.logic import analyze
from maelin.seed import dataset


def test_hindsight_retain_recall_reflect_mirror():
    hs = HindsightMemoryLayer(local_only=True)
    ret = hs.retain(
        "alpha",
        "Action quarantine-auth caused unexpected_outage ($120k/h) on checkout-flow.",
        context="failed_mitigation",
        metadata={"action_id": "quarantine-auth", "outcome": "unexpected_outage", "cost_observed": "120"},
        tags=["alpha", "unexpected_outage"],
    )
    assert ret["ok"] is True
    assert ret["bank_id"] == "maelin-alpha"

    rec = hs.recall("alpha", "quarantine-auth checkout-flow unexpected_outage")
    assert rec["count"] >= 1
    assert rec["citations"][0]["action_id"] == "quarantine-auth"

    refl = hs.reflect("alpha", "Which actions failed?", recalled_citations=rec["citations"])
    assert "quarantine-auth" in refl["avoid_actions"]
    assert len(hs.recent_operations("alpha")) == 3


def test_hindsight_sdk_real_contract_retain_recall_reflect(tmp_path, monkeypatch):
    monkeypatch.setenv("MAELIN_HINDSIGHT_DB", str(tmp_path / "contract_outbox.db"))
    calls = []

    class ContractClient:
        def __init__(self, *, retain_ok: bool = True, empty_recall: bool = False, abstain: bool = False):
            self.retain_ok = retain_ok
            self.empty_recall = empty_recall
            self.abstain = abstain

        def retain(self, **kwargs):
            calls.append(("retain", kwargs))
            return RetainResponse(success=self.retain_ok, bank_id=kwargs["bank_id"], items_count=1, **{"async": False})

        def recall(self, **kwargs):
            calls.append(("recall", kwargs))
            if self.empty_recall:
                return RecallResponse(results=[])
            return RecallResponse(
                results=[
                    RecallResult(
                        id="mem-1",
                        text="quarantine-auth failed in prod",
                        type="experience",
                        tags=["prod"],
                        metadata={"action_id": "quarantine-auth", "outcome": "unexpected_outage", "cost_observed": "120"},
                        scores=RecallScores(final=0.21),
                    ),
                    RecallResult(
                        id="mem-2",
                        text="unscored observation",
                        type="observation",
                        scores=None,
                    ),
                ]
            )

        def reflect(self, **kwargs):
            calls.append(("reflect", kwargs))
            return ReflectResponse(
                text="" if self.abstain else "Avoid quarantine-auth.",
                abstained=self.abstain,
                structured_output=None if self.abstain else {
                    "strategy": "Avoid quarantine-auth.",
                    "avoid_actions": ["quarantine-auth", "revoke-admin-role"],
                    "preferred_actions": ["rotate-auth-credentials"],
                    "contradictions": ["quarantine-auth"],
                },
                based_on=ReflectBasedOn(
                    memories=[ReflectFact(id="f1", text="quarantine-auth caused outage")],
                    mental_models=[],
                    directives=[],
                ),
            )

    hs_fail = HindsightMemoryLayer(client=ContractClient(retain_ok=False))
    r_fail = hs_fail.retain("alpha", "test failure")
    assert r_fail["ok"] is False
    assert r_fail["status"] == "failed"
    assert len(hs_fail.pending_outbox("alpha")) == 1

    hs_ok = HindsightMemoryLayer(client=ContractClient())
    rec = hs_ok.recall("alpha", "quarantine-auth")
    assert rec["source"] == "hindsight_cloud"
    assert rec["citations"][0]["score"] == 0.21
    assert rec["citations"][1]["score"] is None

    hs_empty = HindsightMemoryLayer(client=ContractClient(empty_recall=True))
    hs_empty._mirror["maelin-alpha"] = [{"id": "local-1", "content": "quarantine-auth", "metadata": {}, "tags": []}]
    rec_empty = hs_empty.recall("alpha", "quarantine-auth")
    assert rec_empty["source"] == "hindsight_cloud"
    assert rec_empty["citations"] == []

    refl = hs_ok.reflect("alpha", "what failed?", recalled_citations=rec["citations"])
    assert refl["source"] == "hindsight_cloud"
    assert "revoke-admin-role" in refl["avoid_actions"]
    assert "rotate-auth-credentials" in refl["preferred_actions"]
    assert refl["based_on"] == {"memories": 1, "mental_models": 0, "directives": 0}
    assert refl["facts_used"] == ["quarantine-auth caused outage"]

    hs_abs = HindsightMemoryLayer(client=ContractClient(abstain=True))
    refl_abs = hs_abs.reflect("alpha", "unknown?", abstain=True)
    assert refl_abs["abstained"] is True


def test_band_real_sdk_931_rest_client_and_isolation(tmp_path, monkeypatch):
    seen_requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append((request.method, request.url.path, request.headers.get("authorization")))
        if request.method == "POST" and request.url.path == "/api/v1/agent/chats":
            return httpx.Response(200, json={
                "data": {
                    "id": "chat-real-1",
                    "title": "MAELIN alpha",
                    "inserted_at": "2026-12-19T00:00:00Z",
                    "updated_at": "2026-12-19T00:00:00Z",
                }
            })
        if request.method == "POST" and request.url.path == "/api/v1/agent/chats/chat-real-1/messages":
            return httpx.Response(200, json={
                "data": {
                    "id": "msg-real-1",
                    "success": True,
                    "recipients": [{"id": "agent-memory", "handle": "memory"}],
                }
            })
        return httpx.Response(503, json={"error": "disconnected"})

    http_ok = httpx.Client(transport=httpx.MockTransport(handler))
    http_fail = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(503, json={"error": "down"})))

    clients = {
        "recon": RestClient(base_url="https://api.band.test", api_key="band_a_recon", httpx_client=http_ok),
        "memory": RestClient(base_url="https://api.band.test", api_key="band_a_memory", httpx_client=http_ok),
        "remediation": RestClient(base_url="https://api.band.test", api_key="band_a_rem", httpx_client=http_fail),
    }
    db_file = tmp_path / "band.db"
    bus = BandCollaborationBus(clients=clients, db_path=db_file)
    room = bus.open_room("alpha", "sess-1", {"source": "a", "vulnerable": "b", "target": "c"})
    assert room["room_id"] == "chat-real-1"
    assert room["mode"] == "band_desktop_live"

    e1 = bus.post_handoff("alpha", "sess-1", "recon", "@memory", "handoff 1")
    e2 = bus.post_handoff("alpha", "sess-1", "remediation", "@operator", "handoff 2")
    assert e1["delivered"] is True and e1["transport"] == "band_sdk" and e1["remote_message_id"] == "msg-real-1"
    assert e2["delivered"] is False and e2["transport"] == "band_sdk_error"

    # Durable restart recovery: reload BandCollaborationBus from SQLite
    bus_restarted = BandCollaborationBus(local_only=False, clients={}, db_path=db_file)
    tl_alpha = bus_restarted.timeline("alpha", "sess-1")
    tl_beta = bus_restarted.timeline("beta", "sess-1")
    assert len(tl_alpha["events"]) == 2
    assert tl_alpha["all_delivered"] is False
    assert tl_beta["events"] == []
    assert tl_beta["room"] is None

    # Configured BAND_ROOM_ID must never be shared across tenants
    monkeypatch.setenv("BAND_ROOM_ID", "shared-room")
    r_a = bus.open_room("alpha", "s-a", {"source": "a", "vulnerable": "b", "target": "c"})
    r_b = bus.open_room("beta", "s-b", {"source": "a", "vulnerable": "b", "target": "c"})
    assert r_a["room_id"] != r_b["room_id"]


def test_hindsight_durable_outbox_restart_and_retry(tmp_path, monkeypatch):
    db_file = tmp_path / "outbox.db"
    monkeypatch.setenv("MAELIN_HINDSIGHT_DB", str(db_file))

    class FlakyClient:
        def __init__(self, succeed: bool):
            self.succeed = succeed

        def retain(self, **kwargs):
            return RetainResponse(success=self.succeed, bank_id=kwargs["bank_id"], items_count=1, **{"async": False})

    hs1 = HindsightMemoryLayer(client=FlakyClient(succeed=False))
    hs1.retain("alpha", "outage note")
    assert len(hs1.pending_outbox("alpha")) == 1

    # Simulate restart with recovered client
    hs2 = HindsightMemoryLayer(client=FlakyClient(succeed=True))
    assert len(hs2.pending_outbox("alpha")) == 1
    retried = hs2.retry_outbox("alpha")
    assert retried["succeeded"] == 1
    assert retried["remaining"] == 0


def test_band_collaboration_timeline_in_investigate():
    data = dataset()
    store = _EvalGraphStore(data)
    hs = HindsightMemoryLayer(local_only=True)
    band = BandCollaborationBus(local_only=True)
    scene = {
        "source": data["source"],
        "vulnerable": data["vulnerable"],
        "target": data["target"],
        "fingerprint": data["fingerprint"],
        "semantic_key": "ingress|service|database",
        "scenario": data["scenario"],
        "alert": "Test alert",
    }
    res = investigate(store, "alpha", scene, use_hindsight=True, hindsight=hs, band=band)
    events = res["band_timeline"]["events"]
    assert len(events) == 3
    assert [(e["sender"], e["mention"]) for e in events] == [
        ("@recon", "@memory"),
        ("@memory", "@remediation"),
        ("@remediation", "@operator"),
    ]
    assert res["use_hindsight"] is True


def test_reflection_constraints_and_abstention_policy():
    paths = [{"nodes": ["internet", "auth", "db"], "edges": ["e1", "e2"]}]
    business = [{"flow": "checkout", "value": 100, "nodes": ["checkout", "auth"]}]
    actions = [
        {"id": "only-cut", "label": "Only cut", "blocked_nodes": [], "blocked_edges": ["e2"], "cost": 5},
    ]
    res = analyze(
        paths,
        business,
        actions,
        precedents=[{"action_id": "only-cut", "outcome": "unexpected_outage", "cost_observed": 120}],
        reflection_constraints={"avoid_actions": ["only-cut"], "contradictions": ["only-cut"]},
    )
    assert res["recommended"]["action_ids"] == ["only-cut"]
    assert res["approval_required"] is True
    assert res["policy_warning"] is not None

    res_abstain = analyze(
        paths,
        business,
        actions,
        precedents=[{"action_id": "only-cut", "outcome": "unexpected_outage", "cost_observed": 120}],
        reflection_constraints={"avoid_actions": ["only-cut"]},
        abstain_on_unsafe=True,
    )
    assert res_abstain["abstained"] is True
    assert res_abstain["recommended"] is None


def test_hindsight_on_vs_off_evaluation():
    report = run_hindsight_evaluation("eval-test")
    assert report["is_synthetic"] is True
    assert report["scenarios_evaluated"] == 36
    off = report["summary"]["hindsight_off"]
    on = report["summary"]["hindsight_on"]
    assert on["recommendation_accuracy"] >= off["recommendation_accuracy"]
    assert on["unsafe_action_rate"] <= off["unsafe_action_rate"]
    assert on["recommendation_accuracy"] == 1.0
    assert on["unsafe_action_rate"] == 0.0
    assert on["avg_modeled_recovery_time_s"] <= off["avg_modeled_recovery_time_s"]


def test_hindsight_and_band_api_endpoints(monkeypatch):
    monkeypatch.setenv("MAELIN_LOCAL_DEMO", "1")
    monkeypatch.setenv("MAELIN_PUBLIC_DEMO", "1")
    client = TestClient(api)

    r_status = client.get("/api/hindsight/status?tenant=alpha")
    assert r_status.status_code == 200
    assert r_status.json()["bank_id"] == "maelin-alpha"

    r_caps = client.get("/api/capabilities?tenant=alpha")
    assert r_caps.status_code == 200
    assert "hindsight" in r_caps.json() and "band" in r_caps.json()

    r_reflect = client.post("/api/hindsight/reflect", json={"tenant": "alpha", "query": "What failed?"})
    assert r_reflect.status_code == 200
    assert "reflection" in r_reflect.json()

    r_eval = client.post("/api/eval/hindsight?tenant=alpha")
    assert r_eval.status_code == 200
    assert r_eval.json()["scenarios_evaluated"] == 36

    r_band = client.get("/api/band/timeline/nonexistent?tenant=alpha")
    assert r_band.status_code == 200
    assert r_band.json()["events"] == []


def test_hosted_auth_blocks_non_loopback_private_tenant_and_outcome_writes(monkeypatch):
    monkeypatch.setenv("MAELIN_LOCAL_DEMO", "1")
    monkeypatch.setenv("MAELIN_PUBLIC_DEMO", "1")
    monkeypatch.setenv("MAELIN_ENABLE_DEMO_MUTATIONS", "0")
    monkeypatch.setenv("MAELIN_OPERATOR_TOKEN", "secret-op-token")
    client = TestClient(api, client=("203.0.113.10", 50000))

    r_priv = client.get("/api/hindsight/status?tenant=private_corp")
    assert r_priv.status_code == 403

    r_pub = client.get("/api/hindsight/status?tenant=alpha")
    assert r_pub.status_code == 200

    # Unauthenticated /api/outcome write on public demo tenant must be blocked when mutations disabled
    r_out = client.post("/api/outcome", json={
        "tenant": "alpha",
        "session_id": "s1",
        "action_id": "revoke-admin-role",
        "outcome": "unexpected_outage",
        "cost_observed": 120,
    })
    assert r_out.status_code == 403
