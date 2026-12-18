"""Phase 1: Pattern grouping across all 500 scored requests and media reconciliation."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .ingest import DatasetIndex, MarketingRequest, load_dataset


@dataclass(frozen=True)
class QuestionTags:
    case_id: str
    objective: str
    secondary_operator: str
    is_incentive_block: bool
    is_single_projection_block: bool
    is_bundle_knapsack: bool
    has_per_ad_value: bool
    min_confirmed_outcomes: int | None
    has_ab_test_or_proposal: bool
    has_test_pricing: bool
    has_test_timing_schedule: bool
    mentions_deadline_or_timing: bool
    has_video_creative: bool
    has_copy_or_image: bool
    asks_new_creative_brief: bool
    mentions_peer_benchmark: bool
    mentions_pending: bool
    asks_derived_calc: bool


def extract_question_tags(req: MarketingRequest, idx: DatasetIndex) -> QuestionTags:
    q = req.question
    ql = q.lower()

    case_scope_ids = {s.scope_id for s in idx.scopes_by_case.get(req.case_id, [])}
    limit_reasons = [
        lim.reason.lower()
        for sid in case_scope_ids
        for lim in idx.limits_by_scope.get(sid, [])
    ]
    has_limit_timing = any(
        "result date" in r or "per arm per day" in r or "per arm each day" in r
        for r in limit_reasons
    )
    has_limit_block = any(
        "indivisible" in r or "no partial" in r
        for r in limit_reasons
    )

    is_bundle = "fixed booking options" in ql or "cannot be prorated" in ql
    is_single_block = (
        req.incentive_cost_usd is not None
        or has_limit_block
        or "no partial blocks" in ql
        or "full-budget alternatives" in ql
    )

    min_match = re.search(r"require at least (\d+) confirmed", ql)
    min_outcomes = int(min_match.group(1)) if min_match else None

    return QuestionTags(
        case_id=req.case_id,
        objective=req.objective,
        secondary_operator=req.secondary_operator,
        is_incentive_block=req.incentive_cost_usd is not None,
        is_single_projection_block=is_single_block,
        is_bundle_knapsack=is_bundle,
        has_per_ad_value=bool(re.search(r"\$\d+[^\n]*ad_\d+", q, re.I)),
        min_confirmed_outcomes=min_outcomes,
        has_ab_test_or_proposal=any(
            w in ql
            for w in (
                "per arm",
                "each arm",
                "experiment",
                "a/b",
                "controlled test",
                "isolated test",
                "isolate",
                "follow-up test",
                "test slot",
                "draft a",
                "propose a test",
                "next edit",
                "design a test",
                "compare what the two",
            )
        ),
        has_test_pricing=bool(
            re.search(
                r"(\$[\d,]+.*arm|per arm|one-time|setup fee|test budget|reserve an experiment|test slot)",
                q,
                re.I,
            )
        ),
        has_test_timing_schedule=has_limit_timing,
        mentions_deadline_or_timing=any(
            w in ql
            for w in (
                "deadline",
                "in time",
                "settle",
                "result date",
                "readout",
                "arrives",
                "lands",
                "review date",
            )
        ),
        has_video_creative=any(
            w in ql
            for w in ("video", "timestamp", "opening", "playback", "segment", "clip", "frame", "footage")
        ),
        has_copy_or_image=any(
            w in ql
            for w in (
                "image",
                "photo",
                "still",
                "copy",
                "headline",
                "cta",
                "caption",
                "language",
                "wording",
                "sentence",
                "text ad",
                "creative",
            )
        ),
        asks_new_creative_brief=any(
            w in ql for w in ("new creative", "write a new", "creative brief", "suggest a new")
        ),
        mentions_peer_benchmark=any(
            w in ql for w in ("peer", "competitor", "benchmark", "another brand")
        ),
        mentions_pending=any(
            w in ql for w in ("pending", "not yet settled", "under review", "still open", "arrives")
        ),
        asks_derived_calc=any(
            w in ql
            for w in ("largest number of", "tolerate", "reversed", "per $100", "how much room")
        ),
    )


def summarize_patterns(idx: DatasetIndex) -> dict[str, Any]:
    tags = [extract_question_tags(r, idx) for r in idx.scored_requests]
    fields = [
        "is_incentive_block",
        "is_single_projection_block",
        "is_bundle_knapsack",
        "has_per_ad_value",
        "has_ab_test_or_proposal",
        "has_test_pricing",
        "has_test_timing_schedule",
        "mentions_deadline_or_timing",
        "has_video_creative",
        "has_copy_or_image",
        "asks_new_creative_brief",
        "mentions_peer_benchmark",
        "mentions_pending",
        "asks_derived_calc",
    ]
    counts = {f: sum(1 for t in tags if getattr(t, f)) for f in fields}
    counts["min_confirmed_outcomes_gate"] = sum(
        1 for t in tags if t.min_confirmed_outcomes is not None
    )
    counts["objective_cost_per_outcome"] = sum(
        1 for t in tags if t.objective == "cost_per_outcome"
    )
    counts["objective_net_value"] = sum(1 for t in tags if t.objective == "net_value")
    counts["objective_max_confirmed_outcomes"] = sum(
        1 for t in tags if t.objective == "max_confirmed_outcomes"
    )
    counts["secondary_operator_ge"] = sum(1 for t in tags if t.secondary_operator == ">=")

    media_db_paths = {p for ad in idx.ads_by_id.values() for p in ad.media_paths}
    return {
        "total_scored": len(tags),
        "feature_counts": counts,
        "timing_schedule_cases": sorted(t.case_id for t in tags if t.has_test_timing_schedule),
        "incentive_block_cases": sorted(t.case_id for t in tags if t.is_incentive_block),
        "single_projection_block_cases": sorted(
            t.case_id for t in tags if t.is_single_projection_block
        ),
        "bundle_knapsack_cases": sorted(t.case_id for t in tags if t.is_bundle_knapsack),
        "media_db_distinct_paths": len(media_db_paths),
        "media_files_present": idx.media_files_present,
        "media_disk_files": len(idx.media_paths_on_disk),
    }


def main() -> int:
    idx = load_dataset()
    summary = summarize_patterns(idx)
    print(f"Total scored requests: {summary['total_scored']}")
    print(
        f"Media paths in ads.sqlite (newline-split): {summary['media_db_distinct_paths']} "
        f"| on disk present={summary['media_files_present']} ({summary['media_disk_files']} files)"
    )
    print("\nPattern counts:")
    for k, v in summary["feature_counts"].items():
        print(f"  {k:36s}: {v}")
    print(f"\nTest-timing schedule cases ({len(summary['timing_schedule_cases'])}): {summary['timing_schedule_cases']}")
    print(f"Single-block projection cases ({len(summary['single_projection_block_cases'])}): {summary['single_projection_block_cases']}")
    print(f"Bundle knapsack cases ({len(summary['bundle_knapsack_cases'])}): {summary['bundle_knapsack_cases']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
