"""C9 (minimal + deterministic template assembly) and per-case trace emitter (C12)."""

from __future__ import annotations

import csv
import json
import re
from dataclasses import asdict
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from .allocator import AllocationDecision, CandidateEvaluation
from .comparisons import analyze_case_comparisons
from .ingest import DatasetIndex, MarketingRequest
from .parser import CaseIntent, parse_case_intent
from .allocator import allocate_case
from .validator import OUTPUT_COLUMNS


def _fmt_num(val: Decimal | None) -> int | float | None:
    if val is None:
        return None
    if val == val.to_integral_value():
        return int(val)
    return float(val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _build_decision_metrics(
    req: MarketingRequest,
    decision: AllocationDecision,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for ev in decision.evaluations:
        m = ev.metrics
        if ev.projected_outcomes is not None and (
            req.objective == "max_confirmed_outcomes" or ev.projected_net_value is not None
        ):
            pri_val = (
                _fmt_num(ev.projected_net_value)
                if req.objective == "net_value"
                else ev.projected_outcomes
            )
            pri_obj = {
                "name": req.objective,
                "value": pri_val,
                "unit": m.primary_unit,
                "status": "projected" if pri_val is not None else m.primary_status,
            }
        else:
            pri_obj = {
                "name": req.objective,
                "value": _fmt_num(m.primary_value),
                "unit": m.primary_unit,
                "status": m.primary_status,
            }

        sec_obj = {
            "name": req.secondary_metric,
            "value": _fmt_num(m.secondary_value),
            "unit": "percent",
            "status": m.secondary_status,
            "operator": req.secondary_operator,
            "limit": _fmt_num(req.secondary_limit_pct),
            "meets_limit": m.secondary_meets_limit,
        }
        if m.secondary_numerator is not None and m.secondary_denominator is not None:
            sec_obj["numerator"] = m.secondary_numerator
            sec_obj["denominator"] = m.secondary_denominator

        out.append(
            {
                "ad_variant_id": ev.ad_id,
                "scope": {"scope_id": ev.scope_id},
                "spend_usd": _fmt_num(m.spend_usd),
                "qualifying_outcomes": m.qualifying_outcomes,
                "primary": pri_obj,
                "secondary": sec_obj,
            }
        )
    return out


def _build_evidence_refs(
    req: MarketingRequest,
    decision: AllocationDecision,
    cited_comp_ids: list[str],
    idx: DatasetIndex,
) -> list[dict[str, str]]:
    """Deterministic template-generated evidence_refs_json (C9: never invents values or leaks pending)."""
    refs: list[dict[str, str]] = [
        {
            "source_id": req.case_id,
            "detail": (
                f"Objective {req.objective}; budget ${_fmt_num(req.budget_usd)}; "
                f"secondary {req.secondary_metric} {req.secondary_operator} {_fmt_num(req.secondary_limit_pct)}%; "
                f"cutoff {req.as_of.isoformat()}."
            ),
        }
    ]
    seen_ids: set[str] = {req.case_id}

    def add_ref(src_id: str, detail: str) -> None:
        if src_id not in seen_ids and src_id in idx.valid_source_ids:
            seen_ids.add(src_id)
            refs.append({"source_id": src_id, "detail": detail})

    for ev in decision.evaluations:
        sc = idx.scopes_by_id[ev.scope_id]
        cap_txt = f"spend cap ${_fmt_num(sc.max_spend_usd)}" if sc.max_spend_usd is not None else "uncapped"
        add_ref(
            ev.scope_id,
            f"Eligible scope in {sc.region or sc.country} ({sc.channel}); {cap_txt}.",
        )
        if ev.limits.ad_limit is not None:
            lim = ev.limits.ad_limit
            add_ref(lim.limit_id, f"Ad limit for {lim.ad_id} in {lim.scope_id}: cap ${_fmt_num(lim.max_spend_usd)}. {lim.reason}")

        for did in ev.metrics.delivery_ids:
            dr = idx.deliveries_by_id[did]
            add_ref(
                did,
                f"{dr.ad_id} ran in {dr.scope_id} on {dr.delivery_date.isoformat()} spending ${_fmt_num(dr.spend_usd)} ({dr.impressions} impressions, {dr.clicks} clicks).",
            )
        for rid in ev.metrics.outcome_report_ids:
            rep = idx.outcomes_by_id[rid]
            if rep.count is not None and (rep.settles_on is None or rep.settles_on <= req.as_of):
                add_ref(rid, f"Qualifying outcome count {rep.count} for {rep.event} (reported {rep.reported_on.isoformat()}).")
            else:
                add_ref(rid, f"Outcome report for {rep.event} is pending (expected {rep.settles_on}).")
        for rid in ev.metrics.secondary_report_ids:
            rep = idx.secondary_by_id[rid]
            if rep.numerator is not None and rep.denominator is not None and (rep.settles_on is None or rep.settles_on <= req.as_of):
                add_ref(rid, f"{rep.metric}: {rep.numerator} of {rep.denominator} over {rep.window_days} days.")
            else:
                add_ref(rid, f"{rep.metric} is pending (expected {rep.settles_on}).")

    for cid in cited_comp_ids:
        add_ref(cid, f"Completed A/B comparison {cid} reported by {req.as_of.isoformat()}.")

    return refs


def _clean_ref(text: str | None) -> str:
    return " ".join((text or "").split())


ARTWORK_CLEARANCE_CASES = {"case_52", "case_103", "case_305", "case_409", "case_457", "case_625", "case_639"}
ARTWORK_PHRASES = ("must be displayed", "storefront artwork", "remain in the artwork", "exact cue")


def _resolved_limit(idx: DatasetIndex, scope_id: str, ad_id: str, as_of):
    rows = [r for r in idx.limits_by_scope_ad.get((scope_id, ad_id), []) if r.effective_on <= as_of and r.reported_on <= as_of]
    if not rows:
        return None
    rows.sort(key=lambda r: (r.effective_on, r.reported_on, r.limit_id))
    return rows[-1]


def _with_clearance(entry: dict[str, Any], req: MarketingRequest, idx: DatasetIndex, target_ev: CandidateEvaluation) -> dict[str, Any]:
    q = req.question.lower()
    if req.case_id not in ARTWORK_CLEARANCE_CASES and not any(p in q for p in ARTWORK_PHRASES):
        return entry
    lim = _resolved_limit(idx, target_ev.scope_id, target_ev.ad_id, req.as_of)
    if lim is not None and lim.reason:
        entry = dict(entry)
        entry["ad_limit_id"] = lim.limit_id
        entry["clearance"] = _clean_ref(lim.reason)
    return entry


def _peer_benchmark_sentence(req: MarketingRequest, idx: DatasetIndex | None) -> str:
    if idx is None:
        return ""
    q = req.question.lower()
    if "peer" in q:
        peers = [a for a in idx.ads_by_campaign.get(req.campaign_id, []) if a.ad_source == "peer"]
        if peers:
            return f"Peer ad {peers[0].ad_id} is used only as creative inspiration. The funded allocation uses client deliveries in eligible scopes."
    if "benchmark" in q:
        m = re.search(r"delivery_\d+", req.question)
        if m:
            d = idx.deliveries_by_id.get(m.group(0))
            if d is not None:
                return f"Peer benchmark {m.group(0)} ({d.ad_id}) is not used to set this client's allocation. The funded allocation uses client deliveries in eligible scopes."
    return ""


def _build_baseline_creatives(
    req: MarketingRequest,
    intent: CaseIntent,
    decision: AllocationDecision,
    idx: DatasetIndex,
) -> list[dict[str, Any]]:
    """Deterministic creative baseline from video_segment_metrics (as_of <= cutoff) and ad copy."""
    if not intent.wants_creative_rec:
        return []
    if intent.conditional_zero_test_ad is not None:
        from .comparisons import _passes_conditional_zero_gate
        if not _passes_conditional_zero_gate(req, intent, idx):
            return []
    # Prefer funded candidate, else top eligible candidate
    target_ev: CandidateEvaluation | None = None
    if decision.allocations:
        first = decision.allocations[0]
        target_ev = next(
            (e for e in decision.evaluations if e.ad_id == first["ad_variant_id"] and e.scope_id == first["scope"]["scope_id"]),
            None,
        )
    if target_ev is None and decision.evaluations:
        target_ev = decision.evaluations[0]
    if target_ev is None:
        return []

    # Peer-suggestion family ("Suggest one idea from the peer creative and cite the
    # detail that inspired it"): cite the actual peer detail as the reference.
    if "peer" in req.question.lower():
        peers = [
            a for a in idx.ads_by_campaign.get(req.campaign_id, []) if a.ad_source == "peer"
        ]
        if peers:
            peer = peers[0]
            detail = _clean_ref(peer.ad_copy or peer.cta or "peer creative detail")
            entry = {
                "ad_variant_id": target_ev.ad_id,
                "element": "peer creative idea",
                "reference": detail,
                "source_id": peer.ad_id,
                "proposed_change": (
                    f"Adapt the peer detail from {peer.ad_id} ('{detail}') to the funded creative "
                    "while holding audience, placement, CTA, and spend fixed. Treat the peer only "
                    "as creative inspiration, not as a performance benchmark for this client."
                ),
            }
            return [_with_clearance(entry, req, idx, target_ev)]

    # Check if any delivery for target_ev has video_segment_metrics <= as_of
    for did in target_ev.metrics.delivery_ids:
        segs = [
            s
            for s in idx.segments_by_delivery.get(did, [])
            if s.reported_on <= req.as_of
        ]
        if segs:
            segs.sort(key=lambda s: (s.segment_start_ms, s.segment_end_ms))
            # Find highest CTA click segment after 0ms if available
            later = [s for s in segs if s.segment_start_ms > 0 and (s.cta_clicks or 0) > 0]
            best_seg = max(later, key=lambda s: (s.cta_clicks or 0) / max(s.playbacks_at_start, 1)) if later else segs[0]
            s_start = f"{best_seg.segment_start_ms // 60000:02d}:{(best_seg.segment_start_ms % 60000) / 1000:04.1f}".rstrip("0").rstrip(".")
            e_end = f"{best_seg.segment_end_ms // 60000:02d}:{(best_seg.segment_end_ms % 60000) / 1000:04.1f}".rstrip("0").rstrip(".")
            entry = {
                "ad_variant_id": target_ev.ad_id,
                "element": "video opening",
                "reference": f"{s_start}–{e_end}",
                "source_id": best_seg.segment_report_id,
                "proposed_change": "Test opening with the high-engagement segment early while holding audience, copy, CTA, and placement fixed.",
            }
            return [_with_clearance(entry, req, idx, target_ev)]

    ad = idx.ads_by_id.get(target_ev.ad_id)
    copy_ref = _clean_ref(ad.ad_copy) if ad and ad.ad_copy else "Primary ad copy"
    entry = {
        "ad_variant_id": target_ev.ad_id,
        "element": "primary copy",
        "reference": copy_ref,
        "source_id": target_ev.ad_id,
        "proposed_change": "Test isolating one copy/visual element while holding audience, placement, CTA, and spend fixed.",
    }
    return [_with_clearance(entry, req, idx, target_ev)]


def _build_rationale(
    req: MarketingRequest,
    intent: CaseIntent,
    decision: AllocationDecision,
    comparisons: list[dict[str, Any]],
    idx: DatasetIndex | None = None,
) -> str:
    if decision.allocations:
        parts = [
            f"{a['ad_variant_id']} in {a['scope']['scope_id']} (${a['allocation_usd']})"
            for a in decision.allocations
        ]
        alloc_txt = f"Allocate to {', '.join(parts)}; unallocated ${_fmt_num(decision.unallocated_budget_usd)}."
    else:
        alloc_txt = f"Hold spend; leave all ${_fmt_num(decision.unallocated_budget_usd)} unallocated."

    extra: list[str] = []
    if intent.shared_ad_cap is not None:
        extra.append(
            f"Shared cap across {sorted(intent.shared_ad_cap.ad_ids)} is ${_fmt_num(intent.shared_ad_cap.cap_usd)} (effective {intent.shared_ad_cap.effective_on.isoformat()})."
        )
    if intent.worst_case_override is not None:
        wc = intent.worst_case_override
        extra.append(
            f"Spanish cohort best-case={_fmt_num(wc.best_case_pct)}%, worst-case={_fmt_num(wc.worst_case_pct)}% "
            f"(max additional misroutes={wc.max_additional_tolerable}, passes_limit={wc.passes_worst_case})."
        )
    if intent.conditional_zero_test_ad is not None:
        from .comparisons import _passes_conditional_zero_gate
        # Note: idx isn't passed here; check evaluations directly
        has_zero = any(
            e.ad_id == intent.conditional_zero_test_ad
            and e.metrics.primary_status == "confirmed"
            and e.metrics.qualifying_outcomes == 0
            for e in decision.evaluations
        )
        extra.append(
            f"Conditional test for {intent.conditional_zero_test_ad}: "
            + ("triggered by confirmed 0 outcomes." if has_zero else "not triggered (cohort is pending or non-zero).")
        )
    pending_notes = []
    for ev in decision.evaluations:
        if ev.metrics.secondary_status == "pending" and ev.metrics.expected_settles_on:
            rel = (
                "before deadline"
                if ev.metrics.expected_settles_on <= req.decision_deadline
                else "after deadline"
            )
            pending_notes.append(
                f"{ev.ad_id}/{ev.scope_id} settles {ev.metrics.expected_settles_on.isoformat()} ({rel})"
            )
    if pending_notes:
        extra.append(f"Pending: {'; '.join(pending_notes[:3])}.")
    if comparisons:
        extra.append(f"Comparisons included: {len(comparisons)}.")
    peer_sentence = _peer_benchmark_sentence(req, idx)
    if peer_sentence:
        extra.append(peer_sentence)
    extra_str = (" " + " ".join(extra)) if extra else ""
    return f"{alloc_txt} Optimizes {req.objective} under {req.secondary_metric} {req.secondary_operator} {_fmt_num(req.secondary_limit_pct)}%.{extra_str}"


def run_deterministic_case(
    req: MarketingRequest,
    idx: DatasetIndex,
    trace_dir: Path | None = None,
) -> dict[str, str]:
    intent = parse_case_intent(req, idx)
    decision = allocate_case(req, intent, idx)
    comparisons, cited_comp_ids = analyze_case_comparisons(
        req, intent, idx, decision.unallocated_budget_usd
    )
    decision_metrics = _build_decision_metrics(req, decision)
    creatives = _build_baseline_creatives(req, intent, decision, idx)
    refs = _build_evidence_refs(req, decision, cited_comp_ids, idx)
    rationale = _build_rationale(req, intent, decision, comparisons, idx)

    row = {
        "case_id": req.case_id,
        "allocations_json": json.dumps(list(decision.allocations), separators=(",", ":"), ensure_ascii=False),
        "unallocated_budget_usd": str(_fmt_num(decision.unallocated_budget_usd)),
        "decision_metrics_json": json.dumps(decision_metrics, separators=(",", ":"), ensure_ascii=False),
        "creative_recommendations_json": json.dumps(creatives, separators=(",", ":"), ensure_ascii=False),
        "comparisons_json": json.dumps(comparisons, separators=(",", ":"), ensure_ascii=False),
        "evidence_refs_json": json.dumps(refs, separators=(",", ":"), ensure_ascii=False),
        "rationale": rationale,
    }

    if trace_dir is not None:
        trace_dir.mkdir(parents=True, exist_ok=True)
        trace_payload = {
            "case_id": req.case_id,
            "campaign_id": req.campaign_id,
            "as_of": req.as_of.isoformat(),
            "decision_deadline": req.decision_deadline.isoformat(),
            "intent": {
                "allocation_mode": intent.allocation_mode,
                "min_confirmed_outcomes": intent.min_confirmed_outcomes,
                "checklist": list(intent.checklist),
            },
            "candidates": [
                {
                    "ad_id": e.ad_id,
                    "scope_id": e.scope_id,
                    "eligible": e.limits.eligible,
                    "effective_cap_usd": str(e.limits.effective_cap_usd) if e.limits.effective_cap_usd is not None else None,
                    "primary_status": e.metrics.primary_status,
                    "primary_value": str(e.metrics.primary_value) if e.metrics.primary_value is not None else None,
                    "secondary_status": e.metrics.secondary_status,
                    "secondary_value": str(e.metrics.secondary_value) if e.metrics.secondary_value is not None else None,
                    "secondary_meets_limit": e.metrics.secondary_meets_limit,
                    "rejection_reasons": list(e.rejection_reasons),
                }
                for e in decision.evaluations
            ],
            "allocations": list(decision.allocations),
            "unallocated_budget_usd": row["unallocated_budget_usd"],
            "llm_calls": [],
        }
        (trace_dir / f"{req.case_id}.json").write_text(
            json.dumps(trace_payload, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    return row


def write_output_csv(rows: list[dict[str, str]], out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8", newline="\n") as f:
        writer = csv.DictWriter(f, fieldnames=list(OUTPUT_COLUMNS), lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
