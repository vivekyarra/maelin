# How I Stopped Repeating $120k/h Outages Using Hindsight

When a security alert fires on an authentication service, the fastest reflex is to quarantine it—and in a connected system, that reflex took down checkout, billing, and mobile login in a $120k/hour self-inflicted outage. Worse, the next time a similar alert fired on a different CVE, our stateless agent recommended the exact same mistake.

Building an incident-response agent that actually learns meant separating two things most agent architectures mash together: **structural topology** (what is connected right now) and **experiential memory** (what blew up in production last month). I built MAELIN around [Hindsight](https://github.com/vectorize-io/hindsight) so that every mitigation outcome, failed runbook, and contradictory staging-versus-production lesson persists across sessions and directly constrains future decisions.

## How the Hybrid Architecture Hangs Together

MAELIN runs three bounded specialists—`@recon`, `@memory`, and `@remediation`—inside a Band AI collaboration room, backed by two complementary stores:

1. **Vectorize Hindsight (Experiential Memory Core)**: Stores incident outcomes, failed mitigations, and operator feedback via `retain()`, retrieves relevant historical experiences with citations via `recall()`, and synthesizes higher-order constraints and contradictions via `reflect()`.
2. **FalkorDB (Structural Graph & Counterfactual Replay)**: Enumerates bounded multi-hop attack paths (`CAN_PIVOT*1..7`), computes Menger min-cuts with `algo.maxFlow`, and replays candidate cuts on a disposable `GRAPH.COPY` clone before anything touches production.

Without [Vectorize agent memory](https://vectorize.io/what-is-agent-memory), graph traversal alone is blind to operational reality. A cut can look minimal and cheap on paper while still triggering an undocumented health-check cascade in production. Conversely, experiential memory without a structural graph cannot prove whether a proposed cut actually severs every lateral-movement path. Pairing the two gives us both structural soundness and institutional memory.

## The Core Story: Making `reflect()` a Hard Decision Control

Early on, I made a classic mistake: I wired `recall()` and `reflect()` to generate nice summaries in the UI, while the deterministic optimizer still ranked plans purely by static cost and raw failure counts. In practice, that meant a contradictory memory—where an action passed in an isolated staging drill but caused an outage in live production—was displayed to the operator as a warning, yet the optimizer still picked it if its static score looked good.

To fix this, I turned the output of `Hindsight.reflect()` into a validated constraint object (`avoid_actions`, `preferred_actions`, `contradictions`) passed straight into the Pareto optimizer in `maelin/logic.py`:

```python
def analyze(paths, business_paths, actions, precedents=(), max_actions=3, reflection_constraints=None):
    # ...
    refl_avoid = set()
    refl_prefer = set()
    refl_contra = set()
    if isinstance(reflection_constraints, dict):
        valid_ids = set(ids)
        refl_avoid = set(reflection_constraints.get("avoid_actions") or []) & valid_ids
        refl_prefer = set(reflection_constraints.get("preferred_actions") or []) & valid_ids
        refl_contra = set(reflection_constraints.get("contradictions") or []) & valid_ids
```

Every candidate plan that hits a reflected `avoid_actions` item receives a heavy `reflection_penalty`, while verified safe precedents earn a calibrated `safe_bonus`. Just as important: if the **only** valid containment plan overlaps with a prior outage or contradiction, MAELIN doesn't silently hide it or crash—it sets `requires_operator_review = True` and surfaces a `policy_warning`:

```python
    rec = pareto[0] if pareto else None
    policy_warning = None
    if rec and rec.get("requires_operator_review"):
        policy_warning = "Recommended containment overlaps with prior outage or contradictory memory; operator review required."
```

Free-form LLM text never overrides graph safety; only validated action IDs from the graph catalog can steer the plan.

## Typed SDK Contracts Beat Wishful Parsing

Integrating the [Hindsight documentation](https://hindsight.vectorize.io/) and Python SDK (`hindsight-client`) taught me another lesson quickly: never assume a memory SDK returns flat dictionaries. In `maelin/hindsight_memory.py`, I had to align our wrapper strictly with the real Pydantic models:

```python
def _extract_recall_score(item: Any) -> float | None:
    """Extract score from real Hindsight RecallResult.scores.final (never invent a default)."""
    scores = getattr(item, "scores", None)
    if scores is not None:
        final = getattr(scores, "final", None)
        if final is not None:
            return round(float(final), 4)
    return None
```

Three contract rules saved us from silent bugs:
- Check `RetainResponse.success is True` explicitly; if `False`, queue the record in an outbox instead of reporting `retained`.
- Read `RecallResult.scores.final` and leave missing scores as `None` (`unscored`) rather than inventing confidence.
- Parse `ReflectBasedOn` via `.memories`, `.mental_models`, and `.directives`, and surface `ReflectResponse.abstained` and `structured_output_error` directly to the operator.

I also learned to keep secret-redaction and replay provenance at the `retain()` boundary. Before `POST /api/outcome` persists an operator's postmortem note into Hindsight, it strips token-like strings (`Bearer ...`, `sk-`, `hs_`, `band_u_`) and tags whether the plan was verified on a disposable FalkorDB clone (`replay_verified`). That way, future sessions know whether an experience came from a verified replay or an unverified manual report.

## Concrete Before / After Behavior

In a cold baseline run (Hindsight OFF), `@recon` maps two attack paths from `internet` through `auth-service` to `customer-db`, and `@remediation` picks the cheapest single-edge cut (`revoke-admin-role`). When an operator later reports that `revoke-admin-role` caused an unexpected outage in production (`POST /api/outcome`), MAELIN calls `retain()` with the redacted postmortem and `replay_verified` flag.

In the next session—even on a brand-new CVE fingerprint sharing the `ingress|service|database` semantic pattern—`@memory` calls `recall()` and `reflect()`, surfaces the `[HS-1]` failure citation and staging-vs-prod contradiction, and steers `@remediation` to `rotate-auth-credentials` with `$0k/h` modeled customer disruption.

Inside the Band AI collaboration room, the handoff timeline makes that learning visible to the operator in real time:
- `@recon` posts the discovered attack paths and chokepoints to `@memory`.
- `@memory` replies with the Hindsight `[HS-*]` citations, the `reflect()` warning, and `avoid_actions`.
- `@remediation` posts the safe cut, proves it on a disposable FalkorDB clone (`2 -> 0` routes), and hands off to `@operator`.

## Lessons Learned

1. **Separate structural truth from experiential truth.** Graphs tell you what is connected; Hindsight tells you what actually broke when you pulled that lever at 2 a.m.
2. **Enforce reflection in code, not just prose.** Displaying `reflect()` text in a sidebar is window dressing; wiring validated `avoid_actions` and `requires_operator_review` into the optimizer is what changes outcomes.
3. **Never mask empty cloud recalls with local fallbacks.** If the cloud memory bank legitimately returns zero hits, return zero hits—only fall back on transport errors, and label the source honestly.
4. **Test against real SDK Pydantic models.** Loose mock dictionaries hide field mismatches (`scores.final`, `ReflectBasedOn.memories`, `RetainResponse.success`) until production.
5. **Isolate tenant timelines and reset state together.** Resetting only the graph database while leaving stale experiential memories or cross-tenant room IDs behind guarantees subtle contamination on the next run.

*Built with [@Code.in](https://code.in/).*
