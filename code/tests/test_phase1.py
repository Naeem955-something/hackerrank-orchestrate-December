"""Phase 1 unit tests for ingestion, C10 validator (including negative fault injection), and §10 scorer."""

from __future__ import annotations

import copy
import csv
import json
from pathlib import Path

import pytest

from src.ingest import load_dataset
from src.pattern_analysis import summarize_patterns
from src.scorer import score_against_golden
from src.validator import ValidationError, validate_csv_file, validate_row


@pytest.fixture(scope="module")
def idx():
    return load_dataset()


def test_ingestion_counts_and_multiline_media_split(idx):
    assert len(idx.scored_requests) == 500
    assert len(idx.sample_requests) == 37
    assert len(idx.sample_output_rows) == 37
    assert len(idx.brief_by_campaign) == 30
    assert len(idx.ads_by_id) == 221
    distinct_paths = {p for ad in idx.ads_by_id.values() for p in ad.media_paths}
    assert len(distinct_paths) == 88


def test_golden_sample_output_passes_validator_and_self_scorer(idx):
    sample_out = idx.dataset_dir / "sample_output.csv"
    rows = validate_csv_file(
        sample_out,
        idx,
        expected_requests=idx.sample_requests,
        check_lf=False,  # git checkout on Windows may have CRLF
    )
    assert len(rows) == 37
    rep = score_against_golden(rows, idx)
    assert rep.all_allocations_exact
    assert rep.metrics_matches == 37
    assert rep.comparison_matches == 37
    assert rep.creative_presence_matches == 37
    assert rep.mean_source_id_recall == 1.0


def test_validator_catches_budget_mismatch(idx):
    row = copy.deepcopy(idx.sample_output_rows[0])
    req = idx.requests_by_id[row["case_id"]]
    row["unallocated_budget_usd"] = "999"
    with pytest.raises(ValidationError, match="Rule 1"):
        validate_row(row, req, idx)


def test_validator_catches_ineligible_scope(idx):
    # case_02 has scope_41 or another ineligible scope in case_scopes; pick an ineligible one for case_02
    row = copy.deepcopy(idx.sample_output_rows[1])
    req = idx.requests_by_id[row["case_id"]]
    inelig = next(s for s in idx.scopes_by_case[req.case_id] if s.eligible != 1)
    row["allocations_json"] = json.dumps(
        [{"ad_variant_id": "ad_04", "scope": {"scope_id": inelig.scope_id}, "allocation_usd": 10}]
    )
    row["unallocated_budget_usd"] = str(req.budget_usd - 10)
    with pytest.raises(ValidationError, match="Rule 2"):
        validate_row(row, req, idx)


def test_validator_catches_shared_scope_cap_exceeded(idx):
    # case_16 scope_93 has cap $75 shared across ad_69 ($30) and ad_70 ($45)
    row = copy.deepcopy(next(r for r in idx.sample_output_rows if r["case_id"] == "case_16"))
    req = idx.requests_by_id["case_16"]
    allocs = json.loads(row["allocations_json"])
    for a in allocs:
        if a["scope"]["scope_id"] == "scope_93" and a["ad_variant_id"] == "ad_70":
            a["allocation_usd"] = 50  # pushes scope_93 to 30+50=80 > 75
    row["allocations_json"] = json.dumps(allocs)
    row["unallocated_budget_usd"] = str(float(row["unallocated_budget_usd"]) - 5)
    with pytest.raises(ValidationError, match="Rule 2 \\(Caps\\)"):
        validate_row(row, req, idx)


def test_validator_catches_hallucinated_source_id(idx):
    row = copy.deepcopy(idx.sample_output_rows[0])
    req = idx.requests_by_id[row["case_id"]]
    refs = json.loads(row["evidence_refs_json"])
    refs.append({"source_id": "outcome-report_999999", "detail": "fake"})
    row["evidence_refs_json"] = json.dumps(refs)
    with pytest.raises(ValidationError, match="Rule 4 \\(Traceability\\)"):
        validate_row(row, req, idx)


def test_validator_catches_future_reported_on_citation(idx):
    # case_59 has outcome-report_1669 reported_on=2026-07-25 > as_of=2026-07-24
    req = idx.requests_by_id["case_59"]
    row = {
        "case_id": "case_59",
        "allocations_json": "[]",
        "unallocated_budget_usd": str(req.budget_usd),
        "decision_metrics_json": "[]",
        "creative_recommendations_json": "[]",
        "comparisons_json": "[]",
        "evidence_refs_json": json.dumps(
            [{"source_id": "outcome-report_1669", "detail": "future leak"}]
        ),
        "rationale": "Hold.",
    }
    with pytest.raises(ValidationError, match="Rule 4 \\(Cutoff\\)"):
        validate_row(row, req, idx)


def test_validator_catches_wrong_ge_secondary_meets_limit(idx):
    req = next(r for r in idx.scored_requests if r.secondary_operator == ">=")
    row = {
        "case_id": req.case_id,
        "allocations_json": "[]",
        "unallocated_budget_usd": str(req.budget_usd),
        "decision_metrics_json": json.dumps(
            [
                {
                    "ad_variant_id": "ad_20",
                    "scope": {"scope_id": idx.scopes_by_case[req.case_id][0].scope_id},
                    "primary": {"name": req.objective, "value": 5.0, "unit": "USD", "status": "confirmed"},
                    "secondary": {
                        "name": req.secondary_metric,
                        "value": float(req.secondary_limit_pct) - 5.0,
                        "unit": "percent",
                        "status": "confirmed",
                        "operator": ">=",
                        "limit": float(req.secondary_limit_pct),
                        "meets_limit": True,  # WRONG! value < limit for >=
                    },
                }
            ]
        ),
        "creative_recommendations_json": "[]",
        "comparisons_json": "[]",
        "evidence_refs_json": "[]",
        "rationale": "Hold.",
    }
    with pytest.raises(ValidationError, match="Rule 3 \\(Secondary\\)"):
        validate_row(row, req, idx)


def test_validator_catches_multiline_json_and_crlf(idx, tmp_path: Path):
    out_csv = tmp_path / "bad.csv"
    row = copy.deepcopy(idx.sample_output_rows[0])
    row["allocations_json"] = json.dumps(json.loads(row["allocations_json"]), indent=2)
    with out_csv.open("w", encoding="utf-8", newline="\n") as f:
        w = csv.DictWriter(f, fieldnames=list(row.keys()))
        w.writeheader()
        w.writerow(row)
    with pytest.raises(ValidationError):
        validate_csv_file(out_csv, idx, expected_requests=[idx.sample_requests[0]], check_lf=True)


def test_pattern_summary_runs(idx):
    summary = summarize_patterns(idx)
    assert summary["total_scored"] == 500
    assert summary["feature_counts"]["is_incentive_block"] == 10
    assert summary["feature_counts"]["objective_net_value"] == 52
    assert summary["feature_counts"]["objective_max_confirmed_outcomes"] == 30
    assert summary["feature_counts"]["secondary_operator_ge"] == 10
