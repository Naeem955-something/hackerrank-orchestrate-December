"""C5: Deterministic metric engine (pooling across deliveries, primary & secondary metrics)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from typing import Sequence

from .evidence import DeliveryEvidence
from .ingest import MarketingRequest, OutcomeReport, SecondaryReport


@dataclass(frozen=True)
class CandidateMetrics:
    ad_id: str
    scope_id: str
    spend_usd: Decimal
    qualifying_outcomes: int | None
    primary_status: str
    primary_value: Decimal | None
    primary_unit: str
    secondary_status: str
    secondary_value: Decimal | None
    secondary_numerator: int | None
    secondary_denominator: int | None
    secondary_meets_limit: bool | None
    expected_settles_on: date | None
    rank_score: Decimal | None  # score to optimize (lower is better for cost_per_outcome; higher for others)
    outcome_report_ids: tuple[str, ...]
    secondary_report_ids: tuple[str, ...]
    delivery_ids: tuple[str, ...]


def _round2(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def compute_candidate_metrics(
    req: MarketingRequest,
    ad_id: str,
    scope_id: str,
    deliveries: Sequence[DeliveryEvidence],
    contribution_per_unit: Decimal | None = None,
) -> CandidateMetrics:
    """Compute pooled primary & secondary metrics across deliveries of `(ad_id, scope_id)`."""
    delivery_ids = tuple(d.delivery.delivery_id for d in deliveries)
    total_spend = sum((d.delivery.spend_usd for d in deliveries), Decimal("0"))

    # Outcome pooling
    out_statuses = [d.outcome_status.status for d in deliveries]
    out_rep_ids = tuple(
        d.outcome_status.report.report_id
        for d in deliveries
        if d.outcome_status.report is not None
    )
    out_settle_dates = [
        d.outcome_status.expected_settles_on
        for d in deliveries
        if d.outcome_status.expected_settles_on is not None
    ]

    if all(s == "confirmed" for s in out_statuses) and deliveries:
        outcomes_total = sum(
            int(d.outcome_status.report.count)  # type: ignore[union-attr,arg-type]
            for d in deliveries
        )
        primary_status = "confirmed"
    elif "pending" in out_statuses:
        outcomes_total = None
        primary_status = "pending"
    elif "partial_window" in out_statuses:
        outcomes_total = None
        primary_status = "partial_window"
    else:
        outcomes_total = None
        primary_status = "unavailable"

    # Secondary pooling
    sec_statuses = [d.secondary_status.status for d in deliveries]
    sec_rep_ids = tuple(
        d.secondary_status.report.report_id
        for d in deliveries
        if d.secondary_status.report is not None
    )
    sec_settle_dates = [
        d.secondary_status.expected_settles_on
        for d in deliveries
        if d.secondary_status.expected_settles_on is not None
    ]

    if all(s == "confirmed" for s in sec_statuses) and deliveries:
        sec_num = sum(
            int(d.secondary_status.report.numerator)  # type: ignore[union-attr,arg-type]
            for d in deliveries
        )
        sec_den = sum(
            int(d.secondary_status.report.denominator)  # type: ignore[union-attr,arg-type]
            for d in deliveries
        )
        if sec_den == 0:
            sec_status = "unavailable"
            sec_val = None
            meets_limit = None
        else:
            sec_status = "confirmed"
            sec_val = _round2((Decimal(sec_num) / Decimal(sec_den)) * Decimal("100"))
            exact_pct = (Decimal(sec_num) / Decimal(sec_den)) * Decimal("100")
            if req.secondary_operator == "<=":
                meets_limit = exact_pct <= req.secondary_limit_pct
            else:
                meets_limit = exact_pct >= req.secondary_limit_pct
    elif "pending" in sec_statuses:
        sec_status = "pending"
        sec_num = None
        sec_den = None
        sec_val = None
        meets_limit = None
    else:
        sec_status = "unavailable"
        sec_num = None
        sec_den = None
        sec_val = None
        meets_limit = None

    # Primary value & ranking score
    unit_val = contribution_per_unit if contribution_per_unit is not None else req.outcome_value_usd
    inc_cost = req.incentive_cost_usd or Decimal("0")

    if req.objective == "cost_per_outcome":
        primary_unit = "USD"
        if primary_status == "confirmed" and outcomes_total is not None and outcomes_total > 0:
            exact_cpo = total_spend / Decimal(outcomes_total)
            primary_value = _round2(exact_cpo)
            rank_score = exact_cpo
        else:
            if primary_status == "confirmed" and outcomes_total == 0:
                primary_status = "unavailable"
            primary_value = None
            rank_score = None
    elif req.objective == "max_confirmed_outcomes":
        primary_unit = "count"
        if primary_status == "confirmed" and outcomes_total is not None:
            primary_value = Decimal(outcomes_total)
            rank_score = (Decimal(outcomes_total) / total_spend) if total_spend > 0 else None
        else:
            primary_value = None
            rank_score = None
    elif req.objective == "net_value":
        primary_unit = "USD"
        if primary_status == "confirmed" and outcomes_total is not None and unit_val is not None:
            net = Decimal(outcomes_total) * (unit_val - inc_cost) - total_spend
            primary_value = _round2(net)
            rank_score = (net / total_spend) if total_spend > 0 else None
        else:
            primary_value = None
            rank_score = None
    else:
        raise ValueError(f"Unknown objective: {req.objective}")

    all_settle = out_settle_dates + sec_settle_dates
    expected_settle = max(all_settle) if all_settle else None

    return CandidateMetrics(
        ad_id=ad_id,
        scope_id=scope_id,
        spend_usd=_round2(total_spend),
        qualifying_outcomes=outcomes_total,
        primary_status=primary_status,
        primary_value=primary_value,
        primary_unit=primary_unit,
        secondary_status=sec_status,
        secondary_value=sec_val,
        secondary_numerator=sec_num,
        secondary_denominator=sec_den,
        secondary_meets_limit=meets_limit,
        expected_settles_on=expected_settle,
        rank_score=rank_score,
        outcome_report_ids=out_rep_ids,
        secondary_report_ids=sec_rep_ids,
        delivery_ids=delivery_ids,
    )
