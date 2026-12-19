# 3-Minute Demo Video Script & Thumbnail Prompt

## 5 High-Performing YouTube Titles
1. My Incident Agent Kept Breaking Production Until It Learned With Hindsight
2. I Gave My AI Incident Agent Persistent Memory (Hindsight + Band AI + FalkorDB)
3. Why Stateless AI Agents Repeat $120k/h Outages (And How Hindsight Fixes It)
4. How AI Agents Learn From Failed Mitigations Using Vectorize Hindsight
5. Inside MAELIN: Hindsight Memory + FalkorDB Clone Replay in 3 Minutes

---

## 3-Minute Screen-Recording Script

### 1. Quick Intro (0:00–0:30)
- **On Screen**: Show [README.md](https://github.com/vivekyarra/maelin) and the live MAELIN cockpit (`http://localhost:8000`).
- **Narration**: "Hey, I'm Vivek. This is MAELIN—an incident-response system where AI agents actually learn from past production outages instead of repeating them. It uses Vectorize Hindsight as the experiential memory core, Band AI for multi-agent handoffs, and FalkorDB for graph proofs and disposable clone replay."

### 2. The Problem — Without Memory (0:30–1:00)
- **On Screen**: In the **Respond** tab, toggle **Hindsight OFF** and click **Investigate**. Show the graph routes (`internet -> auth-service -> customer-db`) and the cold recommendation.
- **Narration**: "Here's the problem with stateless agents. With Hindsight OFF, the agent only sees the current graph. It picks the cheapest cut—or worse, a naive quarantine that takes down checkout. Next week, when a similar alert fires, it has zero memory of what went wrong."

### 3. Live Demo — `retain()`, `recall()`, `reflect()` (1:00–2:30)
- **On Screen**:
  1. Click **Replay B on a graph clone**, then click **Caused outage** (`POST /api/outcome`) to report an unexpected outage.
  2. Switch to the **Memory** tab and point out the live `RETAIN` operation in `maelin/hindsight_memory.py`.
  3. Toggle **Hindsight Memory ON** and click **New session: re-investigate with memory** (or change to an unseen CVE).
  4. Highlight the `[HS-1]` **Retrieved Hindsight Citations**, the **`reflect()` strategy** resolving staging-vs-prod contradictions, and the **Band Collaboration Timeline** (`@recon -> @memory -> @remediation -> @operator`).
  5. Click **Run Synthetic Hindsight ON/OFF Benchmark** (`POST /api/eval/hindsight`) to show the before/after comparison.
- **Narration**: "Watch what happens once we report that outage. `POST /api/outcome` calls `Hindsight.retain()` to store the failed mitigation. Now I turn Hindsight ON and start a fresh session. `@recon` maps the graph, `@memory` calls `recall()` and `reflect()`, spots the past outage and contradictory staging vs. prod history, and passes `avoid_actions` straight into `logic.analyze()`. `@remediation` routes around the trap with zero customer disruption."

### 4. One Key Takeaway (2:30–3:00)
- **On Screen**: Show `maelin/logic.py` (`reflection_constraints`) and the final green cockpit state.
- **Narration**: "My biggest takeaway: displaying memory in a sidebar isn't enough. Turning `reflect()` into a validated constraint inside the optimizer—and testing it against real SDK contracts—is what actually stops agents from repeating outages. Links to the repo and Hindsight are in the description."

---

## Thumbnail Prompt (16:9 for Google Nano Banana / Gemini Image Gen)
Create a high-contrast 16:9 YouTube thumbnail for an AI engineering video. On the left, a glowing red broken server network graph labeled "WITHOUT MEMORY: $120k/h OUTAGE" with an alert icon. On the right, a clean glowing emerald-and-purple network graph labeled "WITH HINDSIGHT: $0k/h SAFE CUT" with a brain/memory node connecting the paths. Bold, clean sans-serif tech typography, dark obsidian background (#0b0c10), crisp neon accents (#9b8cff purple, #3ee6b0 green, #ff6b5b red), high readability on mobile, no clutter.
