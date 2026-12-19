<div align="center">

# 🧠 MAELIN

### Incident-response agents that learn from every outage—built on Vectorize Hindsight.

**Vectorize Hindsight is the memory core (`retain`, `recall`, `reflect`). Band AI coordinates the agents. FalkorDB verifies the graph cut.**

[![CI Verification](https://github.com/vivekyarra/maelin/actions/workflows/falkordb-integration.yml/badge.svg)](https://github.com/vivekyarra/maelin/actions)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-3776AB.svg?logo=python&logoColor=white)](https://www.python.org/)
[![Memory: Vectorize Hindsight](https://img.shields.io/badge/Memory-Vectorize%20Hindsight-9b8cff.svg)](https://hindsight.vectorize.io/)
[![Collaboration: Band AI](https://img.shields.io/badge/Agents-Band%20AI%20Desktop-3ee6b0.svg)](https://www.band.ai/)
[![Graph: FalkorDB](https://img.shields.io/badge/Graph-FalkorDB-FF4F00.svg)](https://www.falkordb.com/)
[![Hack with Hyd 4.0](https://img.shields.io/badge/Hack%20with%20Hyd%204.0-AI%20Agents%20That%20Learn-ff6b5b.svg)](#hack-with-hyd-40--hybrid-memory-architecture)
[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)

🎥 **[Watch the Live Demo Video (YouTube)](https://youtu.be/bjQdIfJQax8)**

<p align="center">
  <a href="https://youtu.be/bjQdIfJQax8"><b>Demo Video</b></a> ·
  <a href="#how-maelin-uses-hindsight--band-ai"><b>Hindsight + Band AI</b></a> ·
  <a href="docs/submission/article.md"><b>Technical Article</b></a> ·
  <a href="docs/CYPHER.md"><b>Cypher Catalog</b></a> ·
  <a href="docs/deployment.md"><b>Deployment</b></a>
</p>

</div>

```bash
pytest -q && python -c "from maelin.eval_hindsight import run_hindsight_evaluation; print(run_hindsight_evaluation()['summary'])"
```

---

## The problem

When a production security alert fires, stateless AI agents reach for the fastest blunt instrument: quarantine the compromised service.

- Take down `auth-service` and **checkout, billing, and mobile login go down with it**—turning a security alert into a **\$120k/hour self-inflicted outage**.
- **Stateless agents forget.** Next week, when a similar lateral-movement alert fires on a new CVE, the agent recommends the exact same outage-causing action again.
- **Staging and production contradict each other.** An action that was safe in an isolated staging drill can break undocumented production dependencies.

Every incident tool today asks *what is the fastest containment?* MAELIN asks: **what did we learn from past outages, and can we prove this cut is safe before touching production?**

---

## What MAELIN does

**Vectorize Hindsight** is the core brain of MAELIN: every incident outcome, failed mitigation, and operator feedback loop flows through Hindsight's `retain()`, `recall()`, and `reflect()` pipeline, while **Band AI Desktop** coordinates the specialist agents and **FalkorDB** proves structural cuts on disposable clones.

| | |
|---|---|
| 🧠 **Learns from every outcome (`retain`)** | Every operator-reported outcome, failed mitigation, and postmortem note is stored in **Vectorize Hindsight** (`POST /api/outcome` → `Hindsight.retain()`), tagged by tenant, action, and incident fingerprint. |
| 🔍 **Recalls cross-incident history (`recall`)** | Before proposing a fix, `@memory` queries **Hindsight** (`Hindsight.recall()`) to retrieve relevant past experiences with `[HS-*]` citations and retrieval scores—even on unseen CVE fingerprints. |
| 💡 **Resolves contradictions (`reflect`)** | **Hindsight** (`Hindsight.reflect()`) synthesizes lessons across conflicting memories (e.g. *safe in staging* vs. *outage in prod*) and feeds validated `avoid_actions` and `preferred_actions` constraints directly into the remediation optimizer. |
| 🤝 **Collaborates in Band AI Desktop** | `@recon`, `@memory`, `@remediation`, and `@operator` coordinate in a tenant-isolated **Band AI** room via `@mention` handoffs (`maelin/band_collab.py`), with real `RestClient` message delivery and receipt tracking. |
| 🛡️ **Proves cuts before execution** | **FalkorDB** enumerates bounded attack routes (`nodes(p)`, `relationships(p)`), ranks dependency centrality (`CALL algo.pageRank`), computes Menger min-cuts (`algo.maxFlow`), and replays cuts on a disposable `GRAPH.COPY` clone (`maelin_{tenant}_sim_{uuid4().hex[:8]}`). |
| 📊 **Compares Hindsight OFF vs ON** | Toggle **Hindsight Memory ON / OFF** live in the cockpit or run `POST /api/eval/hindsight` to measure recommendation accuracy, unsafe action rate, and modeled recovery time side-by-side. |

---

## See it work

In the cockpit ([watch the walkthrough](https://youtu.be/bjQdIfJQax8)), three Band AI specialists collaborate around Hindsight memory and FalkorDB proofs:

```text
#maelin-alpha-sess-42  (Band AI Room)
@recon → @memory
  Recon complete on internet->auth-service->customer-db:
  2 attack route(s), 4 customer flow(s), 2 chokepoint(s). Recall prior outcomes and reflect.

@memory → @remediation
  Hindsight ON: recalled 3 citation(s) ([HS-1] revoke-admin-role -> unexpected_outage $115k/h;
  [HS-2] quarantine-auth -> safe in staging; [HS-3] quarantine-auth -> unexpected_outage $120k/h).
  reflect(): Avoid revoke-admin-role, quarantine-auth. Contradiction detected on quarantine-auth.

@remediation → @operator
  Recommended plan: rotate-auth-credentials (score 12, disruption $0k/h).
  Verified on disposable FalkorDB clone (2 -> 0 routes). Ready for execution.
```

---

## Hack with Hyd 4.0 — Hybrid Memory Architecture

Built for **Hack with Hyd 4.0: AI Agents That Learn Using Hindsight**, MAELIN pairs **Vectorize Hindsight** (experiential memory) and **Band AI Desktop** (multi-agent collaboration) with **FalkorDB** (structural graph intelligence):

```mermaid
flowchart LR
    U["@operator (Cockpit / Band Desktop)"] -->|Investigate| R["@recon (Band AI)"]
    R -->|RO_QUERY + algo.betweenness| F[(FalkorDB Topology)]
    R -->|"@memory handoff"| M["@memory (Band AI)"]
    M -->|"recall() + reflect()"| H[(Vectorize Hindsight)]
    M -->|"@remediation handoff"| REM["@remediation (Band AI)"]
    REM -->|"algo.maxFlow + GRAPH.COPY"| F
    U -->|Report Outcome| O["POST /api/outcome"]
    O -->|"retain()"| H
    O -->|Episode + Postmortem| F
```

### How MAELIN Uses Hindsight & Band AI

| Integration | Primitive / Component | Role in MAELIN |
|---|---|---|
| **Vectorize Hindsight** | `retain()` ([hindsight_memory.py](maelin/hindsight_memory.py)) | Stores incident outcomes, failed mitigations, and redacted operator feedback with `RetainResponse.success` verification and outbox tracking |
| **Vectorize Hindsight** | `recall()` ([hindsight_memory.py](maelin/hindsight_memory.py)) | Multi-strategy retrieval (`world`, `experience`, `observation`) returning `[HS-*]` citations and `RecallScores.final` |
| **Vectorize Hindsight** | `reflect()` ([hindsight_memory.py](maelin/hindsight_memory.py)) | Synthesizes strategies, parses `ReflectBasedOn` (`memories`, `mental_models`, `directives`), handles `abstained`, and enforces `avoid_actions` in `logic.analyze()` |
| **Band AI Desktop** | `RestClient` + Room Bus ([band_collab.py](maelin/band_collab.py)) | Creates tenant-isolated rooms, posts `@recon` → `@memory` → `@remediation` → `@operator` handoffs, and tracks `delivered` / `remote_message_id` receipts |
| **FalkorDB** | Structural Graph + `GRAPH.COPY` ([store.py](maelin/store.py)) | Infrastructure topology, `(:Team)-[:OWNS]->(:Asset)` ownership, `CALL algo.pageRank`, `algo.maxFlow` min-cuts, and disposable clone replay |

---

## Quick start

**1. Run offline tests & Hindsight ON/OFF benchmark** (no external keys required):

```bash
python -m venv .venv
.venv\Scripts\activate          # or: source .venv/bin/activate
pip install -r requirements-dev.txt
pytest -q
```

**2. Run with Vectorize Hindsight Cloud, Band AI Desktop, and FalkorDB**:

1. Copy `.env.example` to `.env` and configure:
   - `HINDSIGHT_API_KEY` (from [Hindsight Cloud](https://ui.hindsight.vectorize.io))
   - `BAND_API_KEY` (or per-agent `BAND_RECON_KEY`, `BAND_MEMORY_KEY`, `BAND_REMEDIATION_KEY` from [Band AI](https://www.band.ai))
   - `FALKOR_HOST` / `FALKOR_PORT` (or start local FalkorDB via Docker Compose)
2. Start the stack:
   ```bash
   docker compose up --build
   ```
3. Open `http://localhost:8000` in your browser:
   - Toggle **Hindsight Memory ON / OFF** in the **Respond** tab and click **Investigate**.
   - Inspect **Hindsight Citations (`[HS-*]`)**, **`reflect()` strategy**, and the **Band Collaboration Timeline**.
   - Open the **Memory** tab to view **Live Hindsight Operations** (`RETAIN` / `RECALL` / `REFLECT`) and run the **Synthetic Hindsight ON/OFF Benchmark**.

---

## Engineering & Verification

- **Typed Hindsight SDK contracts**: Verified against `hindsight-client` Pydantic models (`RetainResponse`, `RecallResponse`, `RecallResult`, `RecallScores`, `ReflectResponse`, `ReflectBasedOn`), including `success=False`, missing scores, empty cloud recall, and `abstained` handling.
- **Tenant-isolated Band & API boundaries**: Band rooms are keyed by `(tenant, session_id)`; `MAELIN_LOCAL_DEMO=1` is restricted to loopback requests without `x-forwarded-for`, and `render.yaml` disables mutations by default on public deployments.
- **Validated reflection control**: `logic.analyze()` enforces `avoid_actions` and `contradictions` from `reflect()` and flags `requires_operator_review` + `policy_warning` when the only valid containment action has prior outage history.
- **Protocol-level read-only graph recon**: Every agent graph read uses `GRAPH.RO_QUERY` (`Store._ro`), bounded paths (`CAN_PIVOT*1..7`), and disposable `GRAPH.COPY` clones (`maelin_{tenant}_sim_{uuid4().hex[:8]}`).
- **Test suite**: `117 passed` offline unit, contract, auth, and evaluation tests (`pytest -q`), plus `13` live FalkorDB integration tests (`FALKOR_INTEGRATION=1 pytest -q`) and Playwright E2E browser verification in CI.

---

## Tech stack & Project structure

| Layer | Technology |
|---|---|
| Experiential Memory | **Vectorize Hindsight** (`hindsight-client` — `retain`, `recall`, `reflect`) |
| Agent Collaboration | **Band AI Desktop** (`band-sdk` `RestClient`, tenant-scoped `@mention` rooms) |
| Graph Intelligence | **FalkorDB** (`falkordb`, `GRAPH.RO_QUERY`, `GRAPH.COPY`, `algo.maxFlow`, `algo.pageRank`) |
| API & UI | **FastAPI**, **Pydantic v2**, **FastMCP**, Vanilla JS/SVG Cockpit (`static/`) |

```text
maelin/
  hindsight_memory.py  Vectorize Hindsight retain/recall/reflect client & operation telemetry
  band_collab.py       Band AI Desktop room/handoff bus & delivery verification
  eval_hindsight.py    Synthetic Hindsight OFF vs ON ablation benchmark
  agents.py            @recon, @memory, @remediation orchestration
  logic.py             Deterministic Pareto optimizer + reflection constraint enforcement
  store.py             FalkorDB topology, memory graph, indexes, and GraphBLAS analytics
  simulator.py         Disposable GRAPH.COPY counterfactual replay
  api.py               FastAPI endpoints, fail-closed auth, and capabilities
static/                Single-screen interactive cockpit (Respond, Memory, Brain)
docs/submission/       Hack with Hyd 4.0 article, social posts, and demo script
tests/                 117 offline/contract/auth tests + 13 live FalkorDB tests
```

---

## Submission Deliverables (Hack with Hyd 4.0)

- **Demo Video**: [https://youtu.be/bjQdIfJQax8](https://youtu.be/bjQdIfJQax8)
- **Technical Article**: [docs/submission/article.md](docs/submission/article.md)
- **Social Media Posts**: [docs/submission/social_posts.md](docs/submission/social_posts.md)
- **Demo Walkthrough Script**: [docs/submission/demo_script.md](docs/submission/demo_script.md)
- **Cypher & Evaluation Docs**: [docs/CYPHER.md](docs/CYPHER.md) · [docs/evaluation_guide.md](docs/evaluation_guide.md) · [docs/deployment.md](docs/deployment.md)

All data is synthetic. MAELIN never modifies live infrastructure; recommendations are bounded to the modeled graph snapshot and are not a real-world safety certificate.
