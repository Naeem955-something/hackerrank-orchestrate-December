"""Unit tests for Phase 2 deterministic core (37 golden samples + uncovered scored case rules)."""

from __future__ import annotations

import json
from decimal import Decimal
import pytest

from src.assembler import run_deterministic_case
from src.ingest import load_dataset
from src.parser import parse_case_intent
from src.scorer import score_against_golden
from src.validator import validate_row


@pytest.fixture(scope="module")
def idx():
    return load_dataset()


def test_all_37_golden_samples_exact_match(idx):
    rows = [run_deterministic_case(r, idx) for r in idx.sample_requests]
    for row, req in zip(rows, idx.sample_requests):
        validate_row(row, req, idx)
    rep = score_against_golden(rows, idx)
    assert rep.alloc_matches == 37
    assert rep.unalloc_matches == 37
    assert rep.metrics_matches == 37
    assert rep.comparison_matches == 37
    assert rep.creative_presence_matches == 37


def test_case_82_shared_ad_cap_enforced(idx):
    req = idx.requests_by_id["case_82"]
    row = run_deterministic_case(req, idx)
    validate_row(row, req, idx)
    allocs = json.loads(row["allocations_json"])
    total = sum(a["allocation_usd"] for a in allocs)
    # budget=125, shared cap effective 2026-10-05 is $110 -> total must be <= 110
    assert total == 110
    assert row["unallocated_budget_usd"] == "15"


def test_case_55_vs_case_83_conditional_zero_count_gate(idx):
    row_55 = run_deterministic_case(idx.requests_by_id["case_55"], idx)
    row_83 = run_deterministic_case(idx.requests_by_id["case_83"], idx)
    # case_55 has confirmed count=0 for ad_46 -> proposes test
    assert len(json.loads(row_55["comparisons_json"])) == 1
    assert len(json.loads(row_55["creative_recommendations_json"])) == 1
    # case_83 has pending (None) for ad_75 -> must NOT propose test
    assert json.loads(row_83["comparisons_json"]) == []
    assert json.loads(row_83["creative_recommendations_json"]) == []


def test_case_50_test_timing_schedule_and_cost(idx):
    req = idx.requests_by_id["case_50"]
    row = run_deterministic_case(req, idx)
    validate_row(row, req, idx)
    comps = json.loads(row["comparisons_json"])
    assert len(comps) == 1
    assert comps[0]["estimated_cost_usd"] == 50
    assert comps[0]["available_for_test_usd"] == 51
    assert comps[0]["fits_budget"] is True
    assert comps[0]["fits_deadline"] is True
    assert comps[0]["result_date"] == "2026-01-31"


def test_case_642_vs_case_643_worst_case_override(idx):
    r642 = run_deterministic_case(idx.requests_by_id["case_642"], idx)
    r643 = run_deterministic_case(idx.requests_by_id["case_643"], idx)
    validate_row(r642, idx.requests_by_id["case_642"], idx)
    validate_row(r643, idx.requests_by_id["case_643"], idx)
    # case_642: 0 misroutes + 2 unresolved = 2% <= 2% -> Spanish ad_191 passes
    dm642 = {m["ad_variant_id"]: m for m in json.loads(r642["decision_metrics_json"])}
    assert dm642["ad_191"]["secondary"]["value"] == 2
    assert dm642["ad_191"]["secondary"]["meets_limit"] is True
    # case_643: 1 misroute + 2 unresolved = 3% > 2% -> Spanish ad_191 fails
    dm643 = {m["ad_variant_id"]: m for m in json.loads(r643["decision_metrics_json"])}
    assert dm643["ad_191"]["secondary"]["value"] == 3
    assert dm643["ad_191"]["secondary"]["meets_limit"] is False
    allocs_643 = {a["ad_variant_id"] for a in json.loads(r643["allocations_json"])}
    assert "ad_191" not in allocs_643
