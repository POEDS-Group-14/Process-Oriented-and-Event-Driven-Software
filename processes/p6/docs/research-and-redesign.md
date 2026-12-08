# Process 6 — DSB S-Train Commuter Guarantee: Danish Research & TO-BE Redesign

## 1. Research Summary on Real DSB AS-IS Process (Danish Sources)

Based on official Danish documentation (`dsb.dk`, `vorestog.dk`, `dinoffentligetransport.dk`, `naevn.dk`) and public commuter discussions (`r/Denmark`, `r/copenhagen`, `r/dkfinance`, Trustpilot):

### Official DSB S-tog *Pendler Rejsetidsgaranti* Rules (Faithfully Modeled in AS-IS)
- **Official Measurement Corridors (*Målestrækninger*)**: DSB partitions the Copenhagen S-Train network into **8 official corridors** (`Valby – Høje Taastrup`, `Svanemøllen – Farum`, `Valby – Frederikssund`, `Hellerup – Hillerød`, `Dybbølsbro – Køge`, `Valby – Nørreport – Hellerup`, `Hellerup – Klampenborg`, `Hellerup – Flintholm – København Syd`).
- **Punctuality Threshold**: **92.4%** monthly customer punctuality across all 8 S-Train corridors (higher than DSB's general state contract minimum; Fjern- og Regionaltog use 90%).
- **Delay Definition**: Under Danish rail punctuality standards (`vorestog.dk` / DSB), an S-train is unpunctual if it arrives **3 minutes or more (`>= 3.0 min`)** late or is **cancelled**.
- **Minimum Card Validity**: Only commuter passes valid for **at least 30 days (`>= 30`)** qualify; cards under 30 days receive **0 DKK**.
- **Qualifying vs Excluded Card Types**:
  - **Qualifying**: `Pendlerkort`, `Rejsekort Pendlerkort`, `Pendler Kombi`, `Ungdomskort`, `Erhvervskort`.
  - **Excluded**: **`Pendler20`** (flexible 20-day hybrid pass — frequently criticized on `r/Denmark`), pay-as-you-go `Rejsekort`, and `Enkeltbillet` (covered by *Basis Rejsetidsgaranti* at 30+ min single-trip delay).
- **Calculation & Payout Timing**: Calculated automatically on the **15th of the month following card expiry** and transferred to **NemKonto** within **10 banking days**.

### Real-World DSB Pain Points Found in Danish Discussions (Targets for TO-BE)
1. **No Eligibility Reasons or Breakdown (Opacity / Silence)**: DSB does **not** send an explanation or rejection reason when a commuter receives 0 DKK (nor a monthly calculation breakdown). Commuters must manually inspect DSB's historical traffic table or call DSB Kundecenter (`70 13 14 15`), and unresolved disputes go to *Ankenævnet for Bus, Tog og Metro* (`naevn.dk`).
2. **Single-Corridor Lock-In (*Kun én målestrækning*)**: Commuters who transfer across corridors are forced to register only one stretch even when their pass covers multiple corridors — widely criticized on `r/Denmark` and Trustpilot.
3. **Manual Opt-In & NemKonto Trap**: Many commuters on `r/Denmark` report losing compensation because they didn't know they had to actively pre-register before their card expired (no retroactive payouts) or had missing/unverified NemKonto/CPR details that only fail after payday.
4. **Synchronous Back-Office Bottleneck**: Handling missing/failed NemKonto inside the monthly batch delays batch completion and wastes failed banking API calls.

---

## 2. AS-IS vs TO-BE Fairness Principle

Both **AS-IS** and **TO-BE** faithfully implement DSB's statutory baseline rules (`>= 3.0 min` late threshold, `>= 30` day minimum pass validity, all 5 qualifying pass types, and month validation) and are benchmarked against the exact same persistent SQLite dataset (`data/dsb_p6.db`). This ensures every measured difference between AS-IS and TO-BE is a **genuine process improvement over DSB's real-world operation**, not a fix of an AS-IS modeling bug.

---

## 3. TO-BE Redesign Mapping (Reijers & Limam Mansar Heuristics + Devil's Quadrangle)

| # | Real DSB AS-IS Limitation → TO-BE Improvement | Artifact | Redesign Heuristic | Devil's Quadrangle |
|---|---|---|---|---|
| 1 | Single-corridor lock-in (`commuter.routeId = routeId`) → Multi-corridor pass coverage (`list contains(commuter.coveredRoutes, routeId)`) | `to-be-eligibility.dmn` | Customer-oriented rule alignment | **Quality**: unfairly excluded transfer commuters are compensated |
| 2 | Silent decisions (0% reasons) → Structured `eligibilityReason` + transparent calculation breakdown & *Ankenævnet* appeal guidance | `to-be-eligibility.dmn`, `to-be-notify-commuter` | Contact reduction; transparency | **Quality & Cost**: reduces DSB Kundecenter calls and disputes |
| 3 | Blind banking API call + no duplicate guard → Pre-payout SQLite idempotency & NemKonto knock-out check | `to-be.bpmn` (`Task_PrecheckPayout_ToBe`) | Knock-out; control relocation | **Cost & Quality**: 0 wasted `NEMKONTO_ERR` bank calls, 0 duplicate payouts |
| 4 | Synchronous Back-Office user task blocking the monthly batch → Decoupled async exception workflow (`to-be-exception.bpmn`) | `to-be.bpmn`, `to-be-exception.bpmn` | Triage; case-based exception handling | **Time**: monthly batch completes immediately without waiting on manual tasks |
| 5 | Reactive payday-only evaluation → Mid-month Siddhi CEP `EarlyThresholdRisk` proactive outreach | `CommuterGuaranteeApp.siddhi`, `/to-be/proactive_alert` | Integral technology; proactive contact | **Quality & Cost**: warns missing-NemKonto & unregistered commuters before payday |
| 6 | Hardcoded corridor punctuality target → Externalized DMN policy table (`92.4%`) | `to-be-target.dmn` | Business rules separated from process | **Flexibility**: contract target changes require 1 table row edit |
| 7 | Ephemeral per-run JSON → Persistent SQLite operational store (`dsb_p6.db`) | `data/generate_dataset.py`, `event_streams/run_benchmark.py` | Standardized data infrastructure | **Quality & Repeatability**: reproducible apples-to-apples benchmarking |
