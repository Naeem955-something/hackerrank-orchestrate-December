# Campaign-plan agent — solution README

Deterministic agent for the HackerRank Orchestrate December 2026 problem.
**No LLM/API is called** (best free-cost option: $0, byte-identical reruns).
All numbers are computed with `Decimal` money math from the raw SQLite/CSV
evidence; prose is generated from deterministic templates filled with record
values, so pending figures can never be invented.

## Run

From the repository root:

```bash
pip install -r code/requirements.txt
python code/main.py --offline
```

This writes `output.csv` (500 scored rows) at the repository root, one trace
JSON per case under `code/traces/`, and the offline cache manifest
`code/cache/manifest.json`, then validates every row fail-loud (exit 1 names
the case and rule on any violation).

Other modes:

```bash
python code/main.py --requests samples --out code/sample_candidate.csv
python -m src.scorer code/sample_candidate.csv --strict   # run from code/
python code/evaluation/main.py                            # independent evaluator
python -m pytest tests -q                                 # run from code/
```

## How it works

- **src/ingest.py (C1)** — loads all CSVs, 8 SQLite databases, and 30 briefs.
- **src/parser.py (C2)** — deterministic question parser → `CaseIntent` +
  ask checklist (prices, blocks, bundles, shared caps, worst-case audits,
  test pricing/timing, creative asks incl. peer-suggestion and artwork cues).
- **src/evidence.py + limits.py (C3/C4)** — as-of evidence resolution:
  latest snapshot `reported_on <= as_of` per delivery (never summed within a
  delivery), pooled across deliveries afterward; ad limits version-resolved
  (`effective_on`/`reported_on <= as_of`, latest wins); `remaining_capacity`
  is a unit count and is never used as a dollar cap; running per-scope totals
  enforce shared scope caps.
- **src/metrics.py + allocator.py (C5/C6)** — per-objective ranking
  (cost per outcome, outcomes per dollar, net per dollar with
  `outcomes x (contribution - incentive) - spend`), secondary-limit filter,
  greedy allocation, §7.6 indivisible blocks (all-or-nothing, projected
  outcomes/net, subset choice), fixed bundles, conditional zero-count tests.
- **src/comparisons.py (C7)** — analysed A/B comparisons bound to the case's
  own deliveries with isolation checks; proposed tests with whole-dollar
  pricing, `fits_budget`, and `fits_deadline` computed from brief windows
  (no sample contains `fits_deadline`; the formula is documented in PLAN.md).
- **src/assembler.py (C9/C12)** — strict 8-column output, deterministic
  evidence details, sample extra fields, funded+rejected+pending candidates
  in `decision_metrics`, per-case trace JSON under `traces/`.
- **src/validator.py (C10)** — fail-loud contract validator (budget
  reconciliation, eligibility, caps, as-of statuses, ID existence, LF/UTF-8).
- **src/scorer.py** — strict golden scorer vs the 37 samples (exact
  allocations/unallocated/metrics/comparisons/creative presence).
- **evaluation/main.py (C11)** — *independent* evaluator: separate stdlib-only
  code recomputing everything from raw SQLite; writes
  `evaluation/evaluation.md` (500 Evidence→Reasoning→Decision verdicts plus
  hand-checks of the no-golden incentive/block cases) and
  `evaluation/usage_report.md` (0 LLM calls, $0).

## Reproducibility

The agent never calls a network or model. `--offline` is accepted for
explicitness; reruns are byte-identical (compare `code/cache/manifest.json`
`output_sha256`). Creative evidence is text-only (`ad_copy`/CTA plus
`video_segment_metrics` timestamps) because the local `dataset/media/` folder
is empty in this checkout; no vision provider is required.
