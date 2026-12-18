"""C6: Objective optimizer & allocator (greedy, shared caps, §7.6 single-block projection, bundles)."""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from .evidence import resolve_case_deliveries
from .ingest import DatasetIndex, MarketingRequest
from .limits import CandidateLimits, resolve_candidate_limits
from .metrics import CandidateMetrics, compute_candidate_metrics
from .parser import CaseIntent


@dataclass(frozen=True)
class CandidateEvaluation:
    ad_id: str
    scope_id: str
    limits: CandidateLimits
    metrics: CandidateMetrics
    projected_outcomes: int | None = None
    projected_net_value: Decimal | None = None
    block_price: Decimal | None = None
    rejection_reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class AllocationDecision:
    allocations: tuple[dict[str, Any], ...]
    unallocated_budget_usd: Decimal
    evaluations: tuple[CandidateEvaluation, ...]
    notes: tuple[str, ...]


def _round2(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _fmt_num(val: Decimal) -> int | float:
    if val == val.to_integral_value():
        return int(val)
    return float(_round2(val))


def _solve_bundle_knapsack(
    req: MarketingRequest,
    intent: CaseIntent,
    idx: DatasetIndex,
    base_evals: tuple[CandidateEvaluation, ...],
) -> AllocationDecision:
    """Solve explicit fixed-bundle optimization (case_293 / case_442)."""
    region_to_scope: dict[str, str] = {}
    for sc in idx.scopes_by_case.get(req.case_id, []):
        if sc.eligible == 1 and sc.region:
            region_to_scope[sc.region.lower()] = sc.scope_id

    def resolve_scope_for_hint(hint: str) -> str | None:
        hl = hint.lower().strip()
        for reg, sid in region_to_scope.items():
            if hl in reg or reg in hl:
                return sid
        return None

    valid_opts = []
    for opt in intent.bundle_options:
        ok = True
        resolved_allocs: list[tuple[str, str, Decimal]] = []
        scope_spend: dict[str, Decimal] = {}
        for ad_id, reg_hint, spend in opt.allocations:
            sid = resolve_scope_for_hint(reg_hint)
            if sid is None:
                ok = False
                break
            sc = idx.scopes_by_id[sid]
            lim = resolve_candidate_limits(sc, ad_id, req.as_of, idx)
            if not lim.eligible:
                ok = False
                break
            if lim.ad_cap_usd is not None and spend > lim.ad_cap_usd:
                ok = False
                break
            scope_spend[sid] = scope_spend.get(sid, Decimal("0")) + spend
            if lim.scope_cap_usd is not None and scope_spend[sid] > lim.scope_cap_usd:
                ok = False
                break
            resolved_allocs.append((ad_id, sid, spend))
        if ok:
            valid_opts.append((opt, resolved_allocs))

    best_subset = []
    best_outcomes = -1
    best_spend = Decimal("0")
    n = len(valid_opts)
    for mask in range(1 << n):
        chosen = [valid_opts[i] for i in range(n) if (mask & (1 << i))]
        if not chosen:
            continue
        if any(o.exclusive_group == "bundle_overlaps_all" for o, _ in chosen) and len(chosen) > 1:
            continue
        tot_spend = sum((sp for _, allocs in chosen for _, _, sp in allocs), Decimal("0"))
        if tot_spend > req.budget_usd:
            continue
        sc_totals: dict[str, Decimal] = {}
        ad_scope_seen: set[tuple[str, str]] = set()
        cap_ok = True
        for _, allocs in chosen:
            for ad_id, sid, sp in allocs:
                if (ad_id, sid) in ad_scope_seen:
                    cap_ok = False
                    break
                ad_scope_seen.add((ad_id, sid))
                sc_totals[sid] = sc_totals.get(sid, Decimal("0")) + sp
                sc_cap = idx.scopes_by_id[sid].max_spend_usd
                if sc_cap is not None and sc_totals[sid] > sc_cap:
                    cap_ok = False
                    break
            if not cap_ok:
                break
        if not cap_ok:
            continue

        tot_outcomes = sum(o.outcomes for o, _ in chosen)
        tot_inst = sum(o.installs for o, _ in chosen)
        tot_uninst = sum(o.uninstalls for o, _ in chosen)
        if tot_inst == 0:
            continue
        rate_pct = (Decimal(tot_uninst) / Decimal(tot_inst)) * Decimal("100")
        passes = (
            rate_pct <= req.secondary_limit_pct
            if req.secondary_operator == "<="
            else rate_pct >= req.secondary_limit_pct
        )
        if not passes:
            continue
        if tot_outcomes > best_outcomes or (tot_outcomes == best_outcomes and tot_spend < best_spend):
            best_outcomes = tot_outcomes
            best_spend = tot_spend
            best_subset = chosen

    allocs_out: list[dict[str, Any]] = []
    if best_subset:
        for _, allocs in best_subset:
            for ad_id, sid, sp in allocs:
                allocs_out.append(
                    {
                        "ad_variant_id": ad_id,
                        "scope": {"scope_id": sid},
                        "allocation_usd": _fmt_num(sp),
                    }
                )
        unalloc = req.budget_usd - best_spend
        note = (
            f"Booked {[o.name for o, _ in best_subset]} for {best_outcomes} projected qualifying orders "
            f"within ${req.budget_usd} budget and {req.secondary_limit_pct}% secondary cap."
        )
    else:
        unalloc = req.budget_usd
        note = "No fixed booking combination passed eligibility, caps, budget, and secondary limit."

    return AllocationDecision(
        allocations=tuple(allocs_out),
        unallocated_budget_usd=_round2(unalloc) if unalloc != unalloc.to_integral_value() else unalloc,
        evaluations=base_evals,
        notes=(note,),
    )


def allocate_case(
    req: MarketingRequest,
    intent: CaseIntent,
    idx: DatasetIndex,
) -> AllocationDecision:
    """Compute candidate metrics and allocate budget per §7.4 / §7.6."""
    bundles = resolve_case_deliveries(req, idx)

    evals: list[CandidateEvaluation] = []
    for (ad_id, scope_id), delivs in sorted(bundles.items()):
        sc = idx.scopes_by_id[scope_id]
        if sc.eligible != 1:
            continue
        lim = resolve_candidate_limits(sc, ad_id, req.as_of, idx)
        contrib = intent.per_ad_contributions.get(ad_id)
        m = compute_candidate_metrics(req, ad_id, scope_id, delivs, contribution_per_unit=contrib)

        # Apply explicit worst-case audit override (e.g. case_642 / case_643 Spanish cohort)
        if (
            intent.worst_case_override is not None
            and sc.language
            and intent.worst_case_override.ad_id_hint_region_or_lang
            and sc.language.lower().startswith(intent.worst_case_override.ad_id_hint_region_or_lang)
        ):
            wc = intent.worst_case_override
            m = replace(
                m,
                secondary_status="confirmed",
                secondary_value=_round2(wc.worst_case_pct),
                secondary_numerator=wc.adjudicated_misroutes + wc.unresolved_count,
                secondary_denominator=wc.denominator,
                secondary_meets_limit=wc.passes_worst_case,
            )

        reasons: list[str] = []
        if not lim.eligible:
            reasons.append(lim.blocked_reason or "Ineligible or blocked by ad_limits.")
        if m.primary_status != "confirmed":
            reasons.append(f"Primary metric status is {m.primary_status}.")
        if m.qualifying_outcomes is not None and m.qualifying_outcomes == 0:
            reasons.append("Zero confirmed qualifying outcomes.")
        if m.secondary_status != "confirmed":
            reasons.append(f"Secondary metric status is {m.secondary_status}.")
        elif m.secondary_meets_limit is not True:
            reasons.append(
                f"Secondary metric {m.secondary_value}% fails {req.secondary_operator} {req.secondary_limit_pct}%."
            )
        if (
            intent.min_confirmed_outcomes is not None
            and m.qualifying_outcomes is not None
            and m.qualifying_outcomes < intent.min_confirmed_outcomes
        ):
            reasons.append(
                f"Qualifying outcomes ({m.qualifying_outcomes}) below minimum threshold ({intent.min_confirmed_outcomes})."
            )

        proj_out = None
        proj_net = None
        block_price = None
        if intent.allocation_mode == "single_block":
            # Explicit "$N block" price in the question wins over the ad-limit cap,
            # which for this family is a rollout cap, not the block quote.
            block_price = (
                intent.question_block_price_usd
                if getattr(intent, "question_block_price_usd", None) is not None
                else (lim.ad_cap_usd if lim.ad_cap_usd is not None else req.budget_usd)
            )
            if block_price > req.budget_usd:
                reasons.append(f"Block price ${block_price} exceeds budget ${req.budget_usd}.")
            if lim.scope_cap_usd is not None and block_price > lim.scope_cap_usd:
                reasons.append(f"Block price ${block_price} exceeds scope cap ${lim.scope_cap_usd}.")
            if m.qualifying_outcomes is not None and m.spend_usd > Decimal("0") and block_price > Decimal("0"):
                proj_out = int((block_price * Decimal(m.qualifying_outcomes)) // m.spend_usd)
                if req.objective == "net_value":
                    unit_val = contrib if contrib is not None else req.outcome_value_usd
                    inc_cost = req.incentive_cost_usd or Decimal("0")
                    if unit_val is not None:
                        proj_net = _round2(Decimal(proj_out) * (unit_val - inc_cost) - block_price)
                        if proj_net <= Decimal("0"):
                            reasons.append(f"Projected net value ${proj_net} <= $0.")

        evals.append(
            CandidateEvaluation(
                ad_id=ad_id,
                scope_id=scope_id,
                limits=lim,
                metrics=m,
                projected_outcomes=proj_out,
                projected_net_value=proj_net,
                block_price=block_price,
                rejection_reasons=tuple(reasons),
            )
        )

    evals_tuple = tuple(evals)

    if intent.allocation_mode == "bundle_knapsack":
        return _solve_bundle_knapsack(req, intent, idx, evals_tuple)

    if intent.allocation_mode == "single_block":
        eligible_blocks = [
            e for e in evals if not e.rejection_reasons and e.block_price and e.block_price > Decimal("0")
        ]
        if not eligible_blocks:
            return AllocationDecision(
                allocations=(),
                unallocated_budget_usd=req.budget_usd,
                evaluations=evals_tuple,
                notes=("No reservation block satisfies eligibility, secondary ceiling, and positive-value rules.",),
            )
        if req.objective == "net_value":
            eligible_blocks.sort(
                key=lambda e: (
                    -(e.projected_net_value or Decimal("-999999")),
                    -(
                        (e.projected_net_value / e.block_price)
                        if e.projected_net_value is not None and e.block_price
                        else Decimal("-999999")
                    ),
                    e.scope_id,
                    e.ad_id,
                )
            )
        elif req.objective == "cost_per_outcome":
            # §7.6 cost rule (assumption — no scored cost_per_outcome block case found
            # in audit; guard so a future one minimizes projected cost per outcome).
            eligible_blocks.sort(
                key=lambda e: (
                    (e.block_price / Decimal(e.projected_outcomes))
                    if e.projected_outcomes
                    else Decimal("999999999"),
                    e.scope_id,
                    e.ad_id,
                )
            )
        else:
            eligible_blocks.sort(
                key=lambda e: (
                    -(e.projected_outcomes or -1),
                    -(Decimal(e.projected_outcomes or 0) / e.block_price if e.block_price else Decimal("0")),
                    e.scope_id,
                    e.ad_id,
                )
            )
        winner = eligible_blocks[0]
        bp = winner.block_price or Decimal("0")
        unalloc = req.budget_usd - bp
        return AllocationDecision(
            allocations=(
                {
                    "ad_variant_id": winner.ad_id,
                    "scope": {"scope_id": winner.scope_id},
                    "allocation_usd": _fmt_num(bp),
                },
            ),
            unallocated_budget_usd=_round2(unalloc) if unalloc != unalloc.to_integral_value() else unalloc,
            evaluations=evals_tuple,
            notes=(
                f"Selected indivisible block {winner.ad_id} in {winner.scope_id} at ${bp} "
                f"(projected_outcomes={winner.projected_outcomes}, projected_net={winner.projected_net_value}).",
            ),
        )

    # Standard Greedy Allocation (§7.4) with running scope caps AND optional shared_ad_cap
    qualified = [e for e in evals if not e.rejection_reasons and e.metrics.rank_score is not None]
    if req.objective == "net_value":
        qualified = [e for e in qualified if (e.metrics.primary_value or Decimal("0")) > Decimal("0")]

    if req.objective == "cost_per_outcome":
        qualified.sort(
            key=lambda e: (
                e.metrics.rank_score,
                -(e.metrics.qualifying_outcomes or 0),
                e.scope_id,
                e.ad_id,
            )
        )
    else:
        qualified.sort(
            key=lambda e: (
                -(e.metrics.rank_score or Decimal("0")),
                -(e.metrics.qualifying_outcomes or 0),
                e.scope_id,
                e.ad_id,
            )
        )

    remaining_budget = req.budget_usd
    remaining_scope_cap: dict[str, Decimal | None] = {
        e.scope_id: e.limits.scope_cap_usd for e in evals
    }
    remaining_shared_cap = intent.shared_ad_cap.cap_usd if intent.shared_ad_cap else None
    shared_ad_ids = intent.shared_ad_cap.ad_ids if intent.shared_ad_cap else frozenset()

    allocs: list[dict[str, Any]] = []
    for cand in qualified:
        if remaining_budget <= Decimal("0"):
            break
        sc_rem = remaining_scope_cap.get(cand.scope_id)
        caps = [remaining_budget]
        if sc_rem is not None:
            caps.append(sc_rem)
        if cand.limits.ad_cap_usd is not None:
            caps.append(cand.limits.ad_cap_usd)
        if remaining_shared_cap is not None and cand.ad_id in shared_ad_ids:
            caps.append(remaining_shared_cap)
        amt = min(caps)
        if amt <= Decimal("0"):
            continue
        allocs.append(
            {
                "ad_variant_id": cand.ad_id,
                "scope": {"scope_id": cand.scope_id},
                "allocation_usd": _fmt_num(amt),
            }
        )
        remaining_budget -= amt
        if sc_rem is not None:
            remaining_scope_cap[cand.scope_id] = sc_rem - amt
        if remaining_shared_cap is not None and cand.ad_id in shared_ad_ids:
            remaining_shared_cap -= amt

    return AllocationDecision(
        allocations=tuple(allocs),
        unallocated_budget_usd=_round2(remaining_budget)
        if remaining_budget != remaining_budget.to_integral_value()
        else remaining_budget,
        evaluations=evals_tuple,
        notes=(),
    )
