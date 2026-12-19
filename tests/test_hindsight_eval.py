"""Contract, isolation, auth, and evaluation tests for Hindsight & Band AI."""
from __future__ import annotations

from types import SimpleNamespace
from fastapi.testclient import TestClient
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


def test_hindsight_sdk_real_contract_retain_recall_reflect():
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
                based_on=ReflectBasedOn(
                    memories=[ReflectFact(id="f1", text="quarantine-auth caused outage")],
                    mental_models=[],
                    directives=[],
                ),
            )

    # 1. Failed retain() must surface ok=False and queue outbox
    hs_fail = HindsightMemoryLayer(client=ContractClient(retain_ok=False))
    r_fail = hs_fail.retain("alpha", "test failure")
    assert r_fail["ok"] is False
    assert r_fail["status"] == "failed"
    assert len(hs_fail.pending_outbox("alpha")) == 1

    # 2. Recall uses real RecallScores.final (0.21, not 0.85) and None when missing
    hs_ok = HindsightMemoryLayer(client=ContractClient())
    rec = hs_ok.recall("alpha", "quarantine-auth")
    assert rec["source"] == "hindsight_cloud"
    assert rec["citations"][0]["score"] == 0.21
    assert rec["citations"][1]["score"] is None

    # 3. Empty cloud recall must NOT fall back to local mirror hits
    hs_empty = HindsightMemoryLayer(client=ContractClient(empty_recall=True))
    hs_empty._mirror["maelin-alpha"] = [{"id": "local-1", "content": "quarantine-auth", "metadata": {}, "tags": []}]
    rec_empty = hs_empty.recall("alpha", "quarantine-auth")
    assert rec_empty["source"] == "hindsight_cloud"
    assert rec_empty["citations"] == []

    # 4. Reflect parses ReflectBasedOn and abstained flag
    refl = hs_ok.reflect("alpha", "what failed?", recalled_citations=rec["citations"])
    assert refl["source"] == "hindsight_cloud"
    assert refl["based_on"] == {"memories": 1, "mental_models": 0, "directives": 0}
    assert refl["facts_used"] == ["quarantine-auth caused outage"]

    hs_abs = HindsightMemoryLayer(client=ContractClient(abstain=True))
    refl_abs = hs_abs.reflect("alpha", "unknown?", abstain=True)
    assert refl_abs["abstained"] is True


def test_band_delivery_failure_and_tenant_isolation():
    class OkChat:
        def create_room(self, title):
            return SimpleNamespace(id="room-remote-1")

    class OkMsg:
        def send_message(self, room_id, content):
            return SimpleNamespace(id="msg-1", recipients=["@memory"])

    class BrokenMsg:
        def send_message(self, room_id, content):
            raise ConnectionError("Band agent disconnected")

    clients = {
        "recon": SimpleNamespace(agent_api_chats=OkChat(), agent_api_messages=OkMsg()),
        "memory": SimpleNamespace(agent_api_chats=OkChat(), agent_api_messages=OkMsg()),
        "remediation": SimpleNamespace(agent_api_chats=OkChat(), agent_api_messages=BrokenMsg()),
    }
    bus = BandCollaborationBus(clients=clients)
    room = bus.open_room("alpha", "sess-1", {"source": "a", "vulnerable": "b", "target": "c"})
    assert room["room_id"] == "room-remote-1"

    e1 = bus.post_handoff("alpha", "sess-1", "recon", "@memory", "handoff 1")
    e2 = bus.post_handoff("alpha", "sess-1", "remediation", "@operator", "handoff 2")
    assert e1["delivered"] is True and e1["transport"] == "band_sdk"
    assert e2["delivered"] is False and e2["transport"] == "band_sdk_error"

    tl_alpha = bus.timeline("alpha", "sess-1")
    tl_beta = bus.timeline("beta", "sess-1")
    assert len(tl_alpha["events"]) == 2
    assert tl_alpha["all_delivered"] is False
    assert tl_beta["events"] == []
    assert tl_beta["room"] is None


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


def test_reflection_constraints_and_policy_warning():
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
    assert res["recommended"]["requires_operator_review"] is True
    assert res["policy_warning"] is not None


def test_hindsight_on_vs_off_evaluation():
    report = run_hindsight_evaluation("eval-test")
    assert report["is_synthetic"] is True
    assert report["scenarios_evaluated"] == 4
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
    assert r_eval.json()["scenarios_evaluated"] == 4

    r_band = client.get("/api/band/timeline/nonexistent?tenant=alpha")
    assert r_band.status_code == 200
    assert r_band.json()["events"] == []


def test_hosted_auth_blocks_non_loopback_private_tenant(monkeypatch):
    monkeypatch.setenv("MAELIN_LOCAL_DEMO", "1")
    monkeypatch.setenv("MAELIN_PUBLIC_DEMO", "1")
    monkeypatch.delenv("MAELIN_OPERATOR_TOKEN", raising=False)
    # Simulate non-loopback internet client trying to access a private tenant
    client = TestClient(api, client=("203.0.113.10", 50000))
    r_priv = client.get("/api/hindsight/status?tenant=private_corp")
    assert r_priv.status_code == 403
    # Public demo tenant alpha remains accessible
    r_pub = client.get("/api/hindsight/status?tenant=alpha")
    assert r_pub.status_code == 200
