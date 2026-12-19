# MAELIN Demo Video & Live Walkthrough Script (Hack with Hyd 4.0)

## 60-Second Hook & Story
1. **0:00–0:15 (The Problem)**: Show the MAELIN topology graph. Explain that when `auth-service` is compromised, a naive quarantine breaks `checkout-flow` ($120k/h impact). Worse, stateless agents forget past outages.
2. **0:15–0:35 (Hindsight OFF vs ON)**:
   - Toggle **Hindsight OFF** and click **Investigate**. Show the cold baseline recommendation and the Band AI timeline (`@recon` → `@memory` → `@remediation`).
   - Simulate on a FalkorDB clone, then click **Caused outage** (`POST /api/outcome`). Point out the live `retain()` operation logged in the Memory tab.
   - Toggle **Hindsight ON** and click **New session: re-investigate with memory**. Show Hindsight `recall()` citations (`[HS-1]`) and `reflect()` strategy warning against the failed action, steering to the zero-impact surgical cut!
3. **0:35–0:55 (Evaluation & Band AI)**:
   - Open the **Memory** tab and click **Run Hindsight ON/OFF Evaluation**.
   - Highlight the Before/After metrics: Accuracy, Unsafe Action Rate, and Recovery Time across Previously Failed Remediation, Contradictory Memories, and Unseen Incident Transfer.
   - Show the **Band AI Collaboration Timeline** (`@recon` → `@memory` → `@remediation` → `@operator`).
4. **0:55–1:00 (Close)**: "MAELIN: FalkorDB for structural proofs, Vectorize Hindsight for experiential learning, and Band AI for multi-agent collaboration."
