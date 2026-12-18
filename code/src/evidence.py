"""C3: as_of-aware evidence resolver (latest-snapshot selection & delivery resolution)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Sequence

from .ingest import (
    CaseScope,
    DatasetIndex,
    DeliveryRecord,
    MarketingRequest,
    OutcomeReport,
    SecondaryReport,
    VideoSegmentMetric,
)


@dataclass(frozen=True)
class SnapshotResult:
    status: str  # confirmed | pending | unavailable | partial_window
    report: OutcomeReport | SecondaryReport | None
    expected_settles_on: date | None
    note: str


@dataclass(frozen=True)
class DeliveryEvidence:
    delivery: DeliveryRecord
    scope: CaseScope
    outcome_status: SnapshotResult
    secondary_status: SnapshotResult
    funnel_reports: tuple[OutcomeReport, ...]
    video_segments: tuple[VideoSegmentMetric, ...]


def resolve_outcome_snapshot(
    reports: Sequence[OutcomeReport],
    event: str,
    stage: str,
    as_of: date,
) -> SnapshotResult:
    """Resolve status & latest snapshot as of `as_of` per §7.3 Rule 4 (never sums snapshots)."""
    matching = [r for r in reports if r.event == event and r.stage == stage]
    if not matching:
        return SnapshotResult("unavailable", None, None, "No outcome report exists for event.")

    visible = [r for r in matching if r.reported_on <= as_of]
    if not visible:
        future_settles = min((r.settles_on or r.reported_on) for r in matching)
        return SnapshotResult(
            "pending",
            None,
            future_settles,
            f"Only future-dated report exists (earliest {future_settles} > as_of {as_of}).",
        )

    visible.sort(key=lambda r: (r.reported_on, r.report_id))
    latest = visible[-1]
    future_later = [r for r in matching if r.reported_on > as_of]

    if latest.count is None:
        if latest.settles_on is not None or future_later:
            exp = latest.settles_on or min(r.reported_on for r in future_later)
            return SnapshotResult("pending", latest, exp, f"Outcome count pending (settles {exp}).")
        return SnapshotResult("unavailable", latest, None, "Outcome count missing without settlement date.")

    if latest.settles_on is not None and latest.settles_on > as_of:
        return SnapshotResult(
            "pending",
            latest,
            latest.settles_on,
            f"Report settles on {latest.settles_on} > as_of {as_of}.",
        )

    if latest.measurement_definition and "partial export" in latest.measurement_definition.lower():
        return SnapshotResult("partial_window", latest, None, latest.measurement_definition)

    return SnapshotResult("confirmed", latest, None, "Confirmed by cutoff.")


def resolve_secondary_snapshot(
    reports: Sequence[SecondaryReport],
    metric: str,
    as_of: date,
) -> SnapshotResult:
    """Resolve secondary metric snapshot & status as of `as_of` per §7.3 Rule 4."""
    matching = [r for r in reports if r.metric == metric]
    if not matching:
        return SnapshotResult("unavailable", None, None, "No secondary report exists for metric.")

    visible = [r for r in matching if r.reported_on <= as_of]
    if not visible:
        future_settles = min((r.settles_on or r.reported_on) for r in matching)
        return SnapshotResult(
            "pending",
            None,
            future_settles,
            f"Only future-dated secondary report exists ({future_settles} > {as_of}).",
        )

    visible.sort(key=lambda r: (r.reported_on, r.report_id))
    latest = visible[-1]
    future_later = [r for r in matching if r.reported_on > as_of]

    if latest.numerator is None or latest.denominator is None:
        if latest.settles_on is not None or future_later:
            exp = latest.settles_on or min(r.reported_on for r in future_later)
            return SnapshotResult(
                "pending", latest, exp, f"Secondary metric pending (expected {exp})."
            )
        return SnapshotResult("unavailable", latest, None, "Secondary metric missing without settlement date.")

    if latest.settles_on is not None and latest.settles_on > as_of:
        return SnapshotResult(
            "pending",
            latest,
            latest.settles_on,
            f"Secondary report settles on {latest.settles_on} > as_of {as_of}.",
        )

    if latest.denominator == 0:
        return SnapshotResult("unavailable", latest, None, "Secondary denominator is zero.")

    return SnapshotResult("confirmed", latest, None, "Confirmed by cutoff.")


def resolve_case_deliveries(
    req: MarketingRequest,
    idx: DatasetIndex,
) -> dict[tuple[str, str], list[DeliveryEvidence]]:
    """Group observed campaign deliveries for `req.case_id` keyed by `(ad_id, scope_id)`."""
    bundles: dict[tuple[str, str], list[DeliveryEvidence]] = {}
    for scope in idx.scopes_by_case.get(req.case_id, []):
        for dr in idx.deliveries_by_scope.get(scope.scope_id, []):
            ad = idx.ads_by_id.get(dr.ad_id)
            if ad is None or ad.campaign_id != req.campaign_id or ad.ad_source != "campaign":
                continue
            if dr.delivery_date > req.as_of:
                continue

            out_reps = idx.outcomes_by_delivery.get(dr.delivery_id, [])
            sec_reps = idx.secondary_by_delivery.get(dr.delivery_id, [])

            out_res = resolve_outcome_snapshot(out_reps, req.success_event, "outcome", req.as_of)
            sec_res = resolve_secondary_snapshot(sec_reps, req.secondary_metric, req.as_of)

            # Latest visible funnel reports per event
            funnel_by_event: dict[str, OutcomeReport] = {}
            for r in sorted(out_reps, key=lambda x: (x.reported_on, x.report_id)):
                if r.stage == "funnel" and r.reported_on <= req.as_of:
                    funnel_by_event[r.event] = r

            segs = tuple(
                sorted(
                    (
                        s
                        for s in idx.segments_by_delivery.get(dr.delivery_id, [])
                        if s.reported_on <= req.as_of
                    ),
                    key=lambda s: (s.segment_start_ms, s.segment_end_ms),
                )
            )

            bundles.setdefault((dr.ad_id, scope.scope_id), []).append(
                DeliveryEvidence(
                    delivery=dr,
                    scope=scope,
                    outcome_status=out_res,
                    secondary_status=sec_res,
                    funnel_reports=tuple(funnel_by_event.values()),
                    video_segments=segs,
                )
            )
    return bundles
