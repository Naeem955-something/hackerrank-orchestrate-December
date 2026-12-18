"""C7: Comparison engine for completed A/B analyses (as_of-filtered) and proposed test designs."""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from .evidence import resolve_outcome_snapshot, resolve_secondary_snapshot
from .ingest import AbTestRow, DatasetIndex, MarketingRequest
from .parser import CaseIntent


def _fmt_num(val: Decimal) -> int | float:
    if val == val.to_integral_value():
        return int(val)
    return float(val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _passes_conditional_zero_gate(
    req: MarketingRequest,
    intent: CaseIntent,
    idx: DatasetIndex,
) -> bool:
    """For 'Recommend ... only if the current cohort has a settled count of zero', verify confirmed count == 0."""
    target_ad = intent.conditional_zero_test_ad
    if target_ad is None:
        return True
    for sc in idx.scopes_by_case.get(req.case_id, []):
        if sc.eligible != 1:
            continue
        for dr in idx.deliveries_by_scope.get(sc.scope_id, []):
            if dr.ad_id != target_ad or dr.delivery_date > req.as_of:
                continue
            out_res = resolve_outcome_snapshot(
                idx.outcomes_by_delivery.get(dr.delivery_id, []),
                req.success_event,
                "outcome",
                req.as_of,
            )
            if out_res.status == "confirmed" and out_res.report is not None and out_res.report.count == 0:
                return True
    return False


def analyze_case_comparisons(
    req: MarketingRequest,
    intent: CaseIntent,
    idx: DatasetIndex,
    unallocated_budget_usd: Decimal,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Build deterministic analyzed & baseline proposed comparison entries plus cited comparison IDs."""
    case_scope_ids = {s.scope_id for s in idx.scopes_by_case.get(req.case_id, [])}
    # Find ab_tests whose deliveries all belong to this case and reported_on <= as_of
    comp_rows_by_id: dict[str, list[AbTestRow]] = defaultdict(list)
    for sid in case_scope_ids:
        for dr in idx.deliveries_by_scope.get(sid, []):
            for ab in idx.abtest_by_delivery.get(dr.delivery_id, []):
                if ab.reported_on <= req.as_of:
                    comp_rows_by_id[ab.comparison_id].append(ab)

    analyzed_list: list[dict[str, Any]] = []
    cited_comp_ids: list[str] = []

    for comp_id in sorted(comp_rows_by_id):
        all_rows = idx.abtests_by_id[comp_id]
        if any(r.reported_on > req.as_of for r in all_rows):
            continue
        # Bind comparison strictly to this case's own deliveries
        if not all(
            (idx.deliveries_by_id.get(r.delivery_id) is not None)
            and (idx.deliveries_by_id[r.delivery_id].scope_id in case_scope_ids)
            for r in all_rows
        ):
            continue

        arms_map: dict[str, list[AbTestRow]] = defaultdict(list)
        for r in all_rows:
            arms_map[r.arm_id].append(r)

        arm_ids = sorted(arms_map.keys())
        arm_summaries: list[str] = []
        for aid in arm_ids:
            d_ids = [r.delivery_id for r in arms_map[aid]]
            spend = sum((idx.deliveries_by_id[d].spend_usd for d in d_ids), Decimal("0"))
            outs = []
            secs = []
            for d in d_ids:
                o_res = resolve_outcome_snapshot(
                    idx.outcomes_by_delivery.get(d, []), req.success_event, "outcome", req.as_of
                )
                s_res = resolve_secondary_snapshot(
                    idx.secondary_by_delivery.get(d, []), req.secondary_metric, req.as_of
                )
                outs.append(o_res)
                secs.append(s_res)
            if all(o.status == "confirmed" for o in outs):
                out_cnt = sum(int(o.report.count) for o in outs)  # type: ignore[union-attr,arg-type]
                if out_cnt > 0:
                    cpo = (spend / Decimal(out_cnt)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    pri_str = f"{out_cnt} outcomes (${cpo}/outcome)"
                else:
                    pri_str = "0 outcomes"
            else:
                pri_str = f"outcome {outs[0].status}"

            if all(s.status == "confirmed" for s in secs):
                num = sum(int(s.report.numerator) for s in secs)  # type: ignore[union-attr,arg-type]
                den = sum(int(s.report.denominator) for s in secs)  # type: ignore[union-attr,arg-type]
                pct = ((Decimal(num) / Decimal(den)) * Decimal("100")).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                passes = (
                    pct <= req.secondary_limit_pct
                    if req.secondary_operator == "<="
                    else pct >= req.secondary_limit_pct
                )
                sec_str = f"{pct}% ({num}/{den}, {'passes' if passes else 'fails'} {req.secondary_operator} {req.secondary_limit_pct}%)"
            else:
                sec_str = f"secondary {secs[0].status}"
            arm_summaries.append(f"{aid} ({', '.join(d_ids)}): {pri_str}, {sec_str}")

        # Extract varied / held_fixed notes cleanly. Deterministic: take the
        # treatment arm's row (last arm_id, arm_02) — never next(iter(set)),
        # whose order varies with PYTHONHASHSEED between processes.
        sorted_rows = sorted(all_rows, key=lambda r: r.arm_id)
        sample_changed = sorted_rows[-1].changed_element
        sample_held = sorted_rows[-1].held_fixed

        analyzed_list.append(
            {
                "status": "analyzed",
                "comparison_id": comp_id,
                "arms": arm_ids,
                "varied": [sample_changed],
                "held_fixed": [sample_held],
                "finding": "; ".join(arm_summaries) + ".",
            }
        )
        cited_comp_ids.append(comp_id)

    # Deterministic baseline proposed test if requested by question / schedules / test_pricing
    proposed_list: list[dict[str, Any]] = []
    if (
        (intent.wants_proposed_ab or intent.test_per_arm_usd is not None or intent.test_schedules)
        and _passes_conditional_zero_gate(req, intent, idx)
    ):
        if intent.test_schedules:
            # Choose best feasible option (or report best available schedule with fits_deadline)
            feasible = [
                s
                for s in intent.test_schedules
                if s.has_enough_inventory
                and s.cost_usd <= unallocated_budget_usd
                and (intent.test_deadline is None or s.result_date <= intent.test_deadline)
            ]
            chosen = max(feasible, key=lambda s: s.needed_per_arm) if feasible else intent.test_schedules[0]
            est_cost = chosen.cost_usd
            fits_budget = est_cost <= unallocated_budget_usd
            fits_deadline = (
                chosen.result_date <= intent.test_deadline
                if intent.test_deadline is not None
                else None
            )
            prop: dict[str, Any] = {
                "status": "proposed",
                "comparison_id": None,
                "arms": [f"Control ({chosen.name})", "Treatment (isolated creative edit)"],
                "varied": ["Single proposed creative/copy element"],
                "held_fixed": ["Audience", "Placement", "Offer", "CTA", "Spend per arm"],
                "estimated_cost_usd": _fmt_num(est_cost),
                "available_for_test_usd": _fmt_num(unallocated_budget_usd),
                "fits_budget": fits_budget,
                "decision_rule": (
                    f"Switch only if treatment improves {req.objective} while keeping "
                    f"{req.secondary_metric} {req.secondary_operator} {req.secondary_limit_pct}% after settlement."
                ),
            }
            if fits_deadline is not None:
                prop["fits_deadline"] = fits_deadline and chosen.has_enough_inventory
                prop["result_date"] = chosen.result_date.isoformat()
            proposed_list.append(prop)
        else:
            prop = {
                "status": "proposed",
                "comparison_id": None,
                "arms": ["Control (current creative)", "Treatment (isolated edit)"],
                "varied": ["Single proposed creative element"],
                "held_fixed": ["Eligible audience", "Placement", "Offer", "CTA", "Spend per arm"],
                "decision_rule": (
                    f"Adopt the treatment if it improves {req.objective} and keeps "
                    f"{req.secondary_metric} {req.secondary_operator} {req.secondary_limit_pct}% after settlement."
                ),
            }
            if intent.test_per_arm_usd is not None:
                est_cost = intent.test_per_arm_usd * 2 + intent.test_setup_fee_usd
                prop["estimated_cost_usd"] = _fmt_num(est_cost)
                prop["available_for_test_usd"] = _fmt_num(unallocated_budget_usd)
                prop["fits_budget"] = est_cost <= unallocated_budget_usd
            proposed_list.append(prop)

    # Keep analyzed first, then proposed (matches sample_output.csv ordering)
    return analyzed_list + proposed_list, cited_comp_ids
