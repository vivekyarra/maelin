"""Tests for Vectorize Hindsight integration, Band AI collaboration, and ON/OFF evaluation."""
from __future__ import annotations

from types import SimpleNamespace
from fastapi.testclient import TestClient

from maelin.agents import investigate
from maelin.api import api
from maelin.band_collab import BandCollaborationBus
from maelin.eval_hindsight import _EvalGraphStore, run_hindsight_evaluation
from maelin.hindsight_memory import HindsightMemoryLayer
from maelin.seed import dataset


def test_hindsight_retain_recall_reflect_mirror():
    hs = HindsightMemoryLayer(api_key="", base_url="")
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


def test_hindsight_sdk_client_invocation():
    calls = []

    class FakeClient:
        def retain(self, **kwargs):
            calls.append(("retain", kwargs))
            return SimpleNamespace(success=True)

        def recall(self, **kwargs):
            calls.append(("recall", kwargs))
            return SimpleNamespace(
                results=[
                    SimpleNamespace(
                        id="mem-1",
                        text="quarantine-auth failed in prod",
                        type="experience",
                        score=0.92,
                        tags=["prod"],
                        metadata={"action_id": "quarantine-auth", "outcome": "unexpected_outage", "cost_observed": "120"},
                    )
                ]
            )

        def reflect(self, **kwargs):
            calls.append(("reflect", kwargs))
            return SimpleNamespace(text="Avoid quarantine-auth; prefer surgical edge cut.", based_on=[])

    hs = HindsightMemoryLayer(client=FakeClient())
    assert hs.cloud_enabled is True
    hs.retain("alpha", "quarantine-auth failed", metadata={"action_id": "quarantine-auth", "outcome": "unexpected_outage"})
    rec = hs.recall("alpha", "quarantine-auth")
    refl = hs.reflect("alpha", "what failed?", recalled_citations=rec["citations"])
    assert [c[0] for c in calls] == ["retain", "recall", "reflect"]
    assert rec["source"] == "hindsight_cloud"
    assert refl["source"] == "hindsight_cloud"


def test_band_collaboration_timeline_in_investigate():
    data = dataset()
    store = _EvalGraphStore(data)
    hs = HindsightMemoryLayer(api_key="", base_url="")
    band = BandCollaborationBus()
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


def test_hindsight_on_vs_off_evaluation():
    report = run_hindsight_evaluation("eval-test")
    assert report["scenarios_evaluated"] == 3
    off = report["summary"]["hindsight_off"]
    on = report["summary"]["hindsight_on"]
    assert on["recommendation_accuracy"] >= off["recommendation_accuracy"]
    assert on["unsafe_action_rate"] <= off["unsafe_action_rate"]
    assert on["recommendation_accuracy"] == 1.0
    assert on["unsafe_action_rate"] == 0.0
    assert on["avg_recovery_time_s"] <= off["avg_recovery_time_s"]


def test_hindsight_and_band_api_endpoints(monkeypatch):
    monkeypatch.setenv("MAELIN_LOCAL_DEMO", "1")
    client = TestClient(api)

    r_status = client.get("/api/hindsight/status?tenant=alpha")
    assert r_status.status_code == 200
    assert r_status.json()["bank_id"] == "maelin-alpha"

    r_reflect = client.post("/api/hindsight/reflect", json={"tenant": "alpha", "query": "What failed?"})
    assert r_reflect.status_code == 200
    assert "reflection" in r_reflect.json()

    r_eval = client.post("/api/eval/hindsight?tenant=alpha")
    assert r_eval.status_code == 200
    assert r_eval.json()["scenarios_evaluated"] == 3

    r_band = client.get("/api/band/timeline/nonexistent?tenant=alpha")
    assert r_band.status_code == 200
    assert r_band.json()["events"] == []
