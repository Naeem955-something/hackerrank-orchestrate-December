"""Unit tests for Phase 1 data layer (C3 evidence, C4 limits, C5 metrics, pattern tags)."""

from __future__ import annotations

from decimal import Decimal
import pytest

from src.evidence import resolve_case_deliveries
from src.ingest import load_dataset
from src.limits import resolve_ad_limit, resolve_candidate_limits
from src.metrics import compute_candidate_metrics
from src.pattern_analysis import summarize_patterns


@pytest.fixture(scope="module")
def idx():
    return load_dataset()


def test_case_01_starbucks_evidence_and_caps(idx):
    req = idx.requests_by_id["case_01"]
    bundles = resolve_case_deliveries(req, idx)
    # Boston ad_12 (scope_110) has ad_limit $55 and remaining_capacity=12; effective cap must be $55
    sc110 = idx.scopes_by_id["scope_110"]
    lim = resolve_candidate_limits(sc110, "ad_12", req.as_of, idx)
    assert lim.eligible is True
    assert lim.effective_cap_usd == Decimal("55.0")

    m_boston_text = compute_candidate_metrics(req, "ad_12", "scope_110", bundles[("ad_12", "scope_110")])
    assert m_boston_text.primary_value == Decimal("9.00")
    assert m_boston_text.secondary_value == Decimal("4.00")
    assert m_boston_text.secondary_meets_limit is True

    m_boston_vid = compute_candidate_metrics(req, "ad_13", "scope_110", bundles[("ad_13", "scope_110")])
    assert m_boston_vid.primary_value == Decimal("6.00")
    assert m_boston_vid.secondary_value == Decimal("12.00")
    assert m_boston_vid.secondary_meets_limit is False

    m_seattle_text = compute_candidate_metrics(req, "ad_12", "scope_29", bundles[("ad_12", "scope_29")])
    assert m_seattle_text.secondary_status == "pending"
    assert m_seattle_text.secondary_meets_limit is None


def test_case_59_cutoff_blocks_future_limit_and_future_snapshot(idx):
    req = idx.requests_by_id["case_59"]  # as_of = 2026-07-24
    # ad-limit_738 is effective 2026-07-25 (> as_of), so ad-limit_737 (2026-07-23) must win
    lim = resolve_ad_limit(idx, "scope_340", "ad_101", req.as_of)
    assert lim is not None
    assert lim.limit_id == "ad-limit_737"
    assert "$9.20" in lim.reason

    # outcome-report_1669 on delivery_831 is reported 2026-07-25 (> as_of), so 220 (reported 2026-07-16) must win
    bundles = resolve_case_deliveries(req, idx)
    m_102 = compute_candidate_metrics(
        req, "ad_102", "scope_340", bundles[("ad_102", "scope_340")], contribution_per_unit=Decimal("6.30")
    )
    assert m_102.qualifying_outcomes == 220


def test_case_12_net_value_calculation(idx):
    req = idx.requests_by_id["case_12"]
    bundles = resolve_case_deliveries(req, idx)
    m = compute_candidate_metrics(req, "ad_53", "scope_46", bundles[("ad_53", "scope_46")])
    assert m.primary_value == Decimal("343.00")
    assert m.secondary_value == Decimal("5.88")
    assert m.secondary_meets_limit is True


def test_scored_pattern_exact_counts(idx):
    summary = summarize_patterns(idx)
    assert summary["feature_counts"]["is_incentive_block"] == 10
    assert summary["feature_counts"]["is_single_projection_block"] == 20
    assert summary["feature_counts"]["is_bundle_knapsack"] == 2
    assert summary["timing_schedule_cases"] == [
        "case_138", "case_426", "case_433", "case_459", "case_50", "case_88"
    ]
