"""C10: Fail-loud deterministic validator enforcing the output contract and all 4 invariant rules."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Sequence

from .ingest import AdLimit, DatasetIndex, MarketingRequest, load_dataset

OUTPUT_COLUMNS: tuple[str, ...] = (
    "case_id",
    "allocations_json",
    "unallocated_budget_usd",
    "decision_metrics_json",
    "creative_recommendations_json",
    "comparisons_json",
    "evidence_refs_json",
    "rationale",
)

JSON_COLUMNS: tuple[str, ...] = (
    "allocations_json",
    "decision_metrics_json",
    "creative_recommendations_json",
    "comparisons_json",
    "evidence_refs_json",
)

VALID_STATUSES: frozenset[str] = frozenset(
    {"confirmed", "pending", "unavailable", "partial_window", "projected"}
)

CENT = Decimal("0.01")


class ValidationError(Exception):
    """Raised on any contract or invariant failure with case_id and violated rule."""


@dataclass(frozen=True)
class ValidationFailure:
    case_id: str
    rule: str
    message: str


def _to_decimal(val: Any, case_id: str, field_name: str, rule: str) -> Decimal:
    if isinstance(val, bool) or val is None or val == "":
        raise ValidationError(f"[{case_id}] {rule}: '{field_name}' must be numeric, got {val!r}")
    try:
        d = Decimal(str(val))
    except (InvalidOperation, ValueError) as exc:
        raise ValidationError(
            f"[{case_id}] {rule}: '{field_name}' is not a valid Decimal ({val!r})"
        ) from exc
    if not d.is_finite():
        raise ValidationError(f"[{case_id}] {rule}: '{field_name}' is not finite ({val!r})")
    return d


def resolve_effective_ad_limit(
    idx: DatasetIndex, scope_id: str, ad_id: str, as_of
) -> AdLimit | None:
    """Return latest ad_limits row for (scope_id, ad_id) with effective_on <= as_of and reported_on <= as_of."""
    rows = idx.limits_by_scope_ad.get((scope_id, ad_id), [])
    valid = [r for r in rows if r.effective_on <= as_of and r.reported_on <= as_of]
    if not valid:
        return None
    valid.sort(key=lambda r: (r.effective_on, r.reported_on, r.limit_id))
    return valid[-1]


def _parse_json_array(raw: str, case_id: str, col: str) -> list[dict[str, Any]]:
    if "\n" in raw or "\r" in raw:
        raise ValidationError(
            f"[{case_id}] Format: '{col}' must be compact single-line JSON (contains newline)"
        )
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValidationError(f"[{case_id}] Format: '{col}' invalid JSON: {exc}") from exc
    if not isinstance(parsed, list):
        raise ValidationError(
            f"[{case_id}] Format: '{col}' must be a JSON array, got {type(parsed).__name__}"
        )
    for i, item in enumerate(parsed):
        if not isinstance(item, dict):
            raise ValidationError(
                f"[{case_id}] Format: '{col}[{i}]' must be a JSON object, got {type(item).__name__}"
            )
    return parsed


def validate_row(
    row: dict[str, str],
    req: MarketingRequest,
    idx: DatasetIndex,
) -> None:
    """Validate one output row against the contract and all 4 invariant rules. Raises ValidationError."""
    cid = req.case_id
    if row.get("case_id") != cid:
        raise ValidationError(
            f"[{cid}] Format: row case_id {row.get('case_id')!r} != expected {cid!r}"
        )

    for col in OUTPUT_COLUMNS:
        if col not in row or row[col] is None:
            raise ValidationError(f"[{cid}] Format: missing column '{col}'")

    if not str(row["rationale"]).strip():
        raise ValidationError(f"[{cid}] Format: 'rationale' must be non-empty")

    allocs = _parse_json_array(row["allocations_json"], cid, "allocations_json")
    metrics = _parse_json_array(row["decision_metrics_json"], cid, "decision_metrics_json")
    creatives = _parse_json_array(
        row["creative_recommendations_json"], cid, "creative_recommendations_json"
    )
    comparisons = _parse_json_array(row["comparisons_json"], cid, "comparisons_json")
    refs = _parse_json_array(row["evidence_refs_json"], cid, "evidence_refs_json")

    # Rule 1: Budget reconciliation
    unalloc = _to_decimal(
        row["unallocated_budget_usd"], cid, "unallocated_budget_usd", "Rule 1 (Budget)"
    )
    if unalloc < Decimal("0"):
        raise ValidationError(
            f"[{cid}] Rule 1 (Budget): unallocated_budget_usd cannot be negative ({unalloc})"
        )

    total_alloc = Decimal("0")
    scope_totals: dict[str, Decimal] = {}
    seen_alloc_pairs: set[tuple[str, str]] = set()
    funded_keys: set[tuple[str, str]] = set()

    for i, alloc in enumerate(allocs):
        ad_id = alloc.get("ad_variant_id")
        scope_obj = alloc.get("scope")
        if not isinstance(ad_id, str) or not ad_id:
            raise ValidationError(
                f"[{cid}] Format: allocations_json[{i}] missing string 'ad_variant_id'"
            )
        if not isinstance(scope_obj, dict) or not isinstance(scope_obj.get("scope_id"), str):
            raise ValidationError(
                f"[{cid}] Format: allocations_json[{i}] missing 'scope.scope_id'"
            )
        scope_id = scope_obj["scope_id"]
        amt = _to_decimal(
            alloc.get("allocation_usd"), cid, f"allocations_json[{i}].allocation_usd", "Rule 1 (Budget)"
        )
        if amt <= Decimal("0"):
            raise ValidationError(
                f"[{cid}] Rule 1 (Budget): allocations_json[{i}] allocation_usd must be > 0, got {amt}"
            )
        pair = (ad_id, scope_id)
        if pair in seen_alloc_pairs:
            raise ValidationError(
                f"[{cid}] Rule 2 (Eligibility/Caps): duplicate allocation for {pair}"
            )
        seen_alloc_pairs.add(pair)
        funded_keys.add(pair)

        # Rule 2: Eligibility & Caps
        sc = idx.scopes_by_id.get(scope_id)
        if sc is None or sc.case_id != cid:
            raise ValidationError(
                f"[{cid}] Rule 2 (Eligibility): scope_id {scope_id!r} does not belong to {cid}"
            )
        if sc.eligible != 1:
            raise ValidationError(
                f"[{cid}] Rule 2 (Eligibility): funded scope_id {scope_id!r} has eligible={sc.eligible}"
            )

        ad = idx.ads_by_id.get(ad_id)
        if ad is None or ad.campaign_id != req.campaign_id:
            raise ValidationError(
                f"[{cid}] Rule 2 (Eligibility): ad_variant_id {ad_id!r} not in campaign {req.campaign_id}"
            )
        if ad.ad_source != "campaign":
            raise ValidationError(
                f"[{cid}] Rule 2 (Eligibility): cannot fund peer ad {ad_id!r} (ad_source={ad.ad_source!r})"
            )

        eff_limit = resolve_effective_ad_limit(idx, scope_id, ad_id, req.as_of)
        if eff_limit is not None and eff_limit.max_spend_usd is not None:
            if eff_limit.max_spend_usd == Decimal("0"):
                raise ValidationError(
                    f"[{cid}] Rule 2 (Caps): ad_limits {eff_limit.limit_id} blocks {pair} (max_spend_usd=0)"
                )
            if amt > eff_limit.max_spend_usd + CENT:
                raise ValidationError(
                    f"[{cid}] Rule 2 (Caps): allocation {amt} for {pair} exceeds ad_limit {eff_limit.max_spend_usd} ({eff_limit.limit_id})"
                )

        scope_totals[scope_id] = scope_totals.get(scope_id, Decimal("0")) + amt
        if sc.max_spend_usd is not None and scope_totals[scope_id] > sc.max_spend_usd + CENT:
            raise ValidationError(
                f"[{cid}] Rule 2 (Caps): total spend {scope_totals[scope_id]} in {scope_id} exceeds scope max_spend_usd {sc.max_spend_usd}"
            )

        total_alloc += amt

    if abs((total_alloc + unalloc) - req.budget_usd) > CENT:
        raise ValidationError(
            f"[{cid}] Rule 1 (Budget): allocations ({total_alloc}) + unallocated ({unalloc}) = {total_alloc + unalloc} != budget ({req.budget_usd})"
        )

    # Rule 3: Decision Metrics & Secondary Limit
    metric_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for i, m in enumerate(metrics):
        ad_id = m.get("ad_variant_id")
        scope_obj = m.get("scope")
        if not isinstance(ad_id, str) or not isinstance(scope_obj, dict) or not isinstance(scope_obj.get("scope_id"), str):
            raise ValidationError(
                f"[{cid}] Format: decision_metrics_json[{i}] must have ad_variant_id and scope.scope_id"
            )
        key = (ad_id, scope_obj["scope_id"])
        metric_by_key[key] = m

        pri = m.get("primary")
        sec = m.get("secondary")
        if not isinstance(pri, dict) or not isinstance(sec, dict):
            raise ValidationError(
                f"[{cid}] Rule 3 (Metrics): decision_metrics_json[{i}] missing primary or secondary object"
            )
        for part_name, part in (("primary", pri), ("secondary", sec)):
            st = part.get("status")
            if st not in VALID_STATUSES:
                raise ValidationError(
                    f"[{cid}] Rule 3 (Metrics): decision_metrics_json[{i}].{part_name}.status invalid ({st!r})"
                )
            if st in ("pending", "unavailable") and part.get("value") is not None:
                raise ValidationError(
                    f"[{cid}] Rule 3 (Metrics): decision_metrics_json[{i}].{part_name} status={st} must have null value, got {part.get('value')!r}"
                )

        if sec.get("operator") != req.secondary_operator:
            raise ValidationError(
                f"[{cid}] Rule 3 (Secondary): operator {sec.get('operator')!r} != expected {req.secondary_operator!r}"
            )
        sec_limit = _to_decimal(
            sec.get("limit"), cid, f"decision_metrics_json[{i}].secondary.limit", "Rule 3 (Secondary)"
        )
        if abs(sec_limit - req.secondary_limit_pct) > Decimal("0.001"):
            raise ValidationError(
                f"[{cid}] Rule 3 (Secondary): limit {sec_limit} != expected {req.secondary_limit_pct}"
            )

        sec_status = sec.get("status")
        sec_val_raw = sec.get("value")
        meets = sec.get("meets_limit")
        if sec_status in ("pending", "unavailable") or sec_val_raw is None:
            if meets is not None:
                raise ValidationError(
                    f"[{cid}] Rule 3 (Secondary): {key} unsettled/null secondary must have meets_limit=null, got {meets!r}"
                )
        elif sec_status == "confirmed":
            sec_val = _to_decimal(
                sec_val_raw, cid, f"decision_metrics_json[{i}].secondary.value", "Rule 3 (Secondary)"
            )
            expected_meets = (
                sec_val <= sec_limit if req.secondary_operator == "<=" else sec_val >= sec_limit
            )
            if meets is not expected_meets:
                raise ValidationError(
                    f"[{cid}] Rule 3 (Secondary): {key} value={sec_val} {req.secondary_operator} {sec_limit} implies meets_limit={expected_meets}, got {meets!r}"
                )

    for pair in funded_keys:
        if pair not in metric_by_key:
            raise ValidationError(
                f"[{cid}] Rule 3 (Metrics): funded placement {pair} missing from decision_metrics_json"
            )
        sec = metric_by_key[pair]["secondary"]
        if sec.get("meets_limit") is not True:
            raise ValidationError(
                f"[{cid}] Rule 3 (Secondary): funded placement {pair} has meets_limit={sec.get('meets_limit')!r} (status={sec.get('status')!r})"
            )

    # Rule 4 & Traceability: Creative recommendations, Comparisons, Evidence Refs
    for i, cr in enumerate(creatives):
        ad_id = cr.get("ad_variant_id")
        if ad_id is not None and ad_id not in idx.ads_by_id:
            raise ValidationError(
                f"[{cid}] Rule 4 (Traceability): creative_recommendations_json[{i}] unknown ad_variant_id {ad_id!r}"
            )
        if not cr.get("element") or not cr.get("proposed_change"):
            raise ValidationError(
                f"[{cid}] Format: creative_recommendations_json[{i}] missing element or proposed_change"
            )

    for i, comp in enumerate(comparisons):
        st = comp.get("status")
        if st not in ("analyzed", "proposed"):
            raise ValidationError(
                f"[{cid}] Format: comparisons_json[{i}].status must be 'analyzed' or 'proposed', got {st!r}"
            )
        for list_field in ("arms", "varied", "held_fixed"):
            v = comp.get(list_field)
            if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
                raise ValidationError(
                    f"[{cid}] Format: comparisons_json[{i}].{list_field} must be list[str]"
                )
        if st == "analyzed":
            comp_id = comp.get("comparison_id")
            if not isinstance(comp_id, str) or comp_id not in idx.abtests_by_id:
                raise ValidationError(
                    f"[{cid}] Rule 4 (Traceability): analyzed comparison_id {comp_id!r} not found in ab_tests"
                )
            ab_rows = idx.abtests_by_id[comp_id]
            for ab_r in ab_rows:
                if ab_r.reported_on > req.as_of:
                    raise ValidationError(
                        f"[{cid}] Rule 4 (Cutoff): analyzed comparison {comp_id} has reported_on={ab_r.reported_on} > as_of={req.as_of}"
                    )
                dr = idx.deliveries_by_id.get(ab_r.delivery_id)
                sc = idx.scopes_by_id.get(dr.scope_id) if dr else None
                if sc is None or sc.case_id != cid:
                    raise ValidationError(
                        f"[{cid}] Rule 4 (Traceability): comparison {comp_id} delivery {ab_r.delivery_id} does not belong to {cid}"
                    )
        else:
            if comp.get("comparison_id") is not None:
                raise ValidationError(
                    f"[{cid}] Format: proposed comparison must have comparison_id=null"
                )
            if "estimated_cost_usd" in comp and "available_for_test_usd" in comp:
                est = _to_decimal(
                    comp["estimated_cost_usd"], cid, "estimated_cost_usd", "Rule 1 (Test budget)"
                )
                avail = _to_decimal(
                    comp["available_for_test_usd"], cid, "available_for_test_usd", "Rule 1 (Test budget)"
                )
                if abs(avail - unalloc) > CENT:
                    raise ValidationError(
                        f"[{cid}] Rule 1 (Test budget): available_for_test_usd={avail} != unallocated_budget_usd={unalloc}"
                    )
                if "fits_budget" in comp and comp["fits_budget"] is not (est <= avail):
                    raise ValidationError(
                        f"[{cid}] Rule 1 (Test budget): fits_budget={comp['fits_budget']!r} mismatches est={est} <= avail={avail}"
                    )

    for i, ref in enumerate(refs):
        src_id = ref.get("source_id")
        if not isinstance(src_id, str) or src_id not in idx.valid_source_ids:
            raise ValidationError(
                f"[{cid}] Rule 4 (Traceability): evidence_refs_json[{i}] unknown source_id {src_id!r}"
            )
        kind, obj = idx.valid_source_ids[src_id]
        if kind in ("outcome_report", "secondary_report", "video_segment"):
            if obj.reported_on > req.as_of:
                raise ValidationError(
                    f"[{cid}] Rule 4 (Cutoff): cited {src_id} has reported_on={obj.reported_on} > as_of={req.as_of}"
                )
        elif kind == "ad_limit":
            if obj.reported_on > req.as_of or obj.effective_on > req.as_of:
                raise ValidationError(
                    f"[{cid}] Rule 4 (Cutoff): cited {src_id} has effective_on={obj.effective_on}/reported_on={obj.reported_on} > as_of={req.as_of}"
                )
        elif kind == "ab_test":
            if any(r.reported_on > req.as_of for r in obj):
                raise ValidationError(
                    f"[{cid}] Rule 4 (Cutoff): cited {src_id} has reported_on > as_of={req.as_of}"
                )
        elif kind == "scope":
            if obj.case_id is not None and obj.case_id != cid:
                raise ValidationError(
                    f"[{cid}] Rule 4 (Traceability): cited scope {src_id} belongs to {obj.case_id}, not {cid}"
                )
        elif kind == "request":
            if obj.case_id != cid:
                raise ValidationError(
                    f"[{cid}] Rule 4 (Traceability): cited case {src_id} != {cid}"
                )


def validate_csv_file(
    csv_path: Path | str,
    idx: DatasetIndex,
    expected_requests: Sequence[MarketingRequest] | None = None,
    check_lf: bool = True,
) -> list[dict[str, str]]:
    """Validate an entire output CSV file strictly. Raises ValidationError on first failure."""
    path = Path(csv_path)
    if not path.exists():
        raise ValidationError(f"[FILE] Format: {path} does not exist")

    raw_bytes = path.read_bytes()
    try:
        raw_text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValidationError(f"[FILE] Format: {path} is not valid UTF-8: {exc}") from exc

    if check_lf and "\r\n" in raw_text:
        raise ValidationError(f"[FILE] Format: {path} contains CRLF line endings; LF required")

    if expected_requests is None:
        expected_requests = idx.scored_requests

    with path.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        if tuple(reader.fieldnames or ()) != OUTPUT_COLUMNS:
            raise ValidationError(
                f"[FILE] Format: header {reader.fieldnames} != expected {list(OUTPUT_COLUMNS)}"
            )
        rows = list(reader)

    expected_by_id = {r.case_id: r for r in expected_requests}
    if len(rows) != len(expected_requests):
        raise ValidationError(
            f"[FILE] Format: row count {len(rows)} != expected {len(expected_requests)}"
        )

    seen_ids: set[str] = set()
    for row in rows:
        cid = row.get("case_id", "")
        if cid in seen_ids:
            raise ValidationError(f"[{cid}] Format: duplicate case_id")
        if cid not in expected_by_id:
            raise ValidationError(f"[{cid}] Format: unexpected case_id not in target requests")
        seen_ids.add(cid)
        validate_row(row, expected_by_id[cid], idx)

    missing = set(expected_by_id) - seen_ids
    if missing:
        raise ValidationError(f"[FILE] Format: missing case_ids: {sorted(missing)[:5]}")

    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="C10 Strict Output Validator")
    parser.add_argument("csv_path", type=Path, help="Path to output CSV to validate")
    parser.add_argument(
        "--sample",
        action="store_true",
        help="Validate against the 37 sample requests instead of the 500 scored requests",
    )
    parser.add_argument(
        "--allow-crlf",
        action="store_true",
        help="Allow CRLF (useful when validating git-checked-out reference CSV on Windows)",
    )
    parser.add_argument("--dataset-dir", type=Path, default=None)
    args = parser.parse_args(argv)

    idx = load_dataset(args.dataset_dir)
    expected = idx.sample_requests if args.sample else idx.scored_requests
    try:
        rows = validate_csv_file(
            args.csv_path,
            idx,
            expected_requests=expected,
            check_lf=not args.allow_crlf,
        )
    except ValidationError as exc:
        print(f"VALIDATION FAILED: {exc}", file=sys.stderr)
        return 1
    print(f"VALIDATION PASSED: {len(rows)} rows validated cleanly in {args.csv_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
