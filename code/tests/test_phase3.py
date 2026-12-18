"""Phase 3-6 tests: entrypoint generation, §7.6 $N-block projection, peer/artwork
creative coverage, and independent-evaluator hand-check agreement."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from src.assembler import run_deterministic_case
from src.ingest import load_dataset
from src.scorer import score_against_golden
from src.validator import validate_row

CODE_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = CODE_DIR.parent


@pytest.fixture(scope="module")
def idx():
    return load_dataset()


def _load_evaluator():
    spec = importlib.util.spec_from_file_location("evaluator_main", CODE_DIR / "evaluation" / "main.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_main_generates_valid_sample_candidate(idx, tmp_path):
    from main import generate

    summary = generate(
        requests="samples",
        out_path=tmp_path / "sample_candidate.csv",
        trace_dir=tmp_path / "traces_samples",
    )
    assert summary["cases"] == 37
    assert summary["validated"] is True
    assert (tmp_path / "traces_samples" / "case_01.json").exists()
    import csv as _csv

    rows = list(_csv.DictReader(open(tmp_path / "sample_candidate.csv", encoding="utf-8")))
    rep = score_against_golden(rows, idx)
    assert rep.alloc_matches == 37


def test_case36_dollar_block_is_projected(idx):
    # Hand-derived: floor(125*280/1340.64)=26; 26*22-125=447 (ad_09). ad_11: floor(125*224/1340.64)=20; 20*25-125=375.
    row = run_deterministic_case(idx.requests_by_id["case_36"], idx)
    validate_row(row, idx.requests_by_id["case_36"], idx)
    allocs = json.loads(row["allocations_json"])
    assert allocs == [{"ad_variant_id": "ad_09", "scope": {"scope_id": "scope_1379"}, "allocation_usd": 125}]
    metrics = {(m["ad_variant_id"], m["scope"]["scope_id"]): m for m in json.loads(row["decision_metrics_json"])}
    assert metrics[("ad_09", "scope_1379")]["primary"] == {
        "name": "net_value", "value": 447, "unit": "USD", "status": "projected"
    }
    assert metrics[("ad_11", "scope_1379")]["primary"]["value"] == 375


def test_peer_creative_suggestion_case68(idx):
    row = run_deterministic_case(idx.requests_by_id["case_68"], idx)
    creatives = json.loads(row["creative_recommendations_json"])
    assert len(creatives) == 1
    assert creatives[0]["element"] == "peer creative idea"
    assert creatives[0]["reference"]  # cites the actual peer detail


def test_artwork_exact_cue_case625(idx):
    row = run_deterministic_case(idx.requests_by_id["case_625"], idx)
    assert json.loads(row["creative_recommendations_json"])


def test_independent_evaluator_handchecks_agree(idx):
    ev = _load_evaluator()
    raw = ev.Raw(REPO_ROOT / "dataset")
    for cid in ("case_54", "case_59", "case_63", "case_36", "case_145"):
        row = run_deterministic_case(idx.requests_by_id[cid], idx)
        ok, _lines = ev.hand_check(raw, row)
        assert ok, cid


def test_independent_evaluator_passes_case59(idx):
    ev = _load_evaluator()
    raw = ev.Raw(REPO_ROOT / "dataset")
    req = idx.requests_by_id["case_59"]
    row = run_deterministic_case(req, idx)
    verdict, reasons, warnings = ev.evaluate_case(raw, raw.requests["case_59"], row)
    assert verdict == "PASS", (reasons, warnings)


def test_analyzed_varied_uses_treatment_row_deterministically(idx):
    # Regression: varied/held_fixed must come from the treatment arm (arm_02),
    # not next(iter(set)) which varied with PYTHONHASHSEED across processes.
    row = run_deterministic_case(idx.requests_by_id["case_47"], idx)
    comps = json.loads(row["comparisons_json"])
    analyzed = [c for c in comps if c.get("status") == "analyzed"]
    assert analyzed
    treatment_row = max(idx.abtests_by_id["ab-test_47"], key=lambda r: r.arm_id)
    assert analyzed[0]["varied"] == [treatment_row.changed_element]
    assert analyzed[0]["held_fixed"] == [treatment_row.held_fixed]
