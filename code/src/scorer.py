"""Strict golden-set scorer (§10) comparing candidate output against dataset/sample_output.csv."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from .ingest import DatasetIndex, load_dataset


@dataclass
class CaseScoreDiff:
    case_id: str
    alloc_match: bool
    unalloc_match: bool
    metrics_match: bool
    comparisons_match: bool
    creative_presence_match: bool
    source_id_recall: float
    details: list[str] = field(default_factory=list)

    @property
    def exact_decision_match(self) -> bool:
        return self.alloc_match and self.unalloc_match and self.metrics_match


@dataclass
class GoldenScoreReport:
    total_cases: int
    alloc_matches: int
    unalloc_matches: int
    metrics_matches: int
    comparison_matches: int
    creative_presence_matches: int
    mean_source_id_recall: float
    case_diffs: list[CaseScoreDiff]

    @property
    def all_allocations_exact(self) -> bool:
        return self.alloc_matches == self.total_cases and self.unalloc_matches == self.total_cases


def _alloc_set(raw: str) -> set[tuple[str, str, Decimal]]:
    items = json.loads(raw)
    out: set[tuple[str, str, Decimal]] = set()
    for a in items:
        out.add(
            (
                str(a["ad_variant_id"]),
                str(a["scope"]["scope_id"]),
                Decimal(str(a["allocation_usd"])).quantize(Decimal("0.01")),
            )
        )
    return out


def _metric_map(raw: str) -> dict[tuple[str, str], dict[str, Any]]:
    items = json.loads(raw)
    return {
        (str(m["ad_variant_id"]), str(m["scope"]["scope_id"])): m
        for m in items
    }


def _close_num(a: Any, b: Any, tol: Decimal = Decimal("0.02")) -> bool:
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    return abs(Decimal(str(a)) - Decimal(str(b))) <= tol


def _comp_signature(raw: str) -> list[tuple[str, str | None]]:
    items = json.loads(raw)
    sig = [(str(c.get("status")), c.get("comparison_id")) for c in items]
    return sorted(sig, key=lambda x: (x[0], x[1] or ""))


def score_against_golden(
    candidate_rows: list[dict[str, str]],
    idx: DatasetIndex,
) -> GoldenScoreReport:
    golden_by_id = {r["case_id"]: r for r in idx.sample_output_rows}
    cand_by_id = {r["case_id"]: r for r in candidate_rows}

    diffs: list[CaseScoreDiff] = []
    for cid, gold in golden_by_id.items():
        if cid not in cand_by_id:
            diffs.append(
                CaseScoreDiff(
                    case_id=cid,
                    alloc_match=False,
                    unalloc_match=False,
                    metrics_match=False,
                    comparisons_match=False,
                    creative_presence_match=False,
                    source_id_recall=0.0,
                    details=["Missing from candidate output"],
                )
            )
            continue

        cand = cand_by_id[cid]
        details: list[str] = []

        g_alloc = _alloc_set(gold["allocations_json"])
        c_alloc = _alloc_set(cand["allocations_json"])
        alloc_match = g_alloc == c_alloc
        if not alloc_match:
            details.append(f"alloc mismatch: got={sorted(c_alloc)} gold={sorted(g_alloc)}")

        g_unalloc = Decimal(str(gold["unallocated_budget_usd"])).quantize(Decimal("0.01"))
        c_unalloc = Decimal(str(cand["unallocated_budget_usd"])).quantize(Decimal("0.01"))
        unalloc_match = g_unalloc == c_unalloc
        if not unalloc_match:
            details.append(f"unalloc mismatch: got={c_unalloc} gold={g_unalloc}")

        g_metrics = _metric_map(gold["decision_metrics_json"])
        c_metrics = _metric_map(cand["decision_metrics_json"])
        metrics_match = True
        for key, gm in g_metrics.items():
            cm = c_metrics.get(key)
            if cm is None:
                metrics_match = False
                details.append(f"metric missing key {key}")
                continue
            gp, cp = gm["primary"], cm["primary"]
            gs, cs = gm["secondary"], cm["secondary"]
            if (
                gp.get("status") != cp.get("status")
                or not _close_num(gp.get("value"), cp.get("value"))
                or gs.get("status") != cs.get("status")
                or not _close_num(gs.get("value"), cs.get("value"))
                or gs.get("meets_limit") != cs.get("meets_limit")
            ):
                metrics_match = False
                details.append(
                    f"metric mismatch {key}: got=({cp.get('value')},{cp.get('status')},{cs.get('value')},{cs.get('status')},{cs.get('meets_limit')}) "
                    f"gold=({gp.get('value')},{gp.get('status')},{gs.get('value')},{gs.get('status')},{gs.get('meets_limit')})"
                )

        g_comp = _comp_signature(gold["comparisons_json"])
        c_comp = _comp_signature(cand["comparisons_json"])
        comparisons_match = g_comp == c_comp
        if not comparisons_match:
            details.append(f"comparison signature mismatch: got={c_comp} gold={g_comp}")

        g_cr_nonempty = len(json.loads(gold["creative_recommendations_json"])) > 0
        c_cr_nonempty = len(json.loads(cand["creative_recommendations_json"])) > 0
        creative_presence_match = g_cr_nonempty == c_cr_nonempty
        if not creative_presence_match:
            details.append(
                f"creative presence mismatch: got={c_cr_nonempty} gold={g_cr_nonempty}"
            )

        g_refs = {str(r["source_id"]) for r in json.loads(gold["evidence_refs_json"])}
        c_refs = {str(r["source_id"]) for r in json.loads(cand["evidence_refs_json"])}
        recall = (len(g_refs & c_refs) / len(g_refs)) if g_refs else 1.0

        diffs.append(
            CaseScoreDiff(
                case_id=cid,
                alloc_match=alloc_match,
                unalloc_match=unalloc_match,
                metrics_match=metrics_match,
                comparisons_match=comparisons_match,
                creative_presence_match=creative_presence_match,
                source_id_recall=recall,
                details=details,
            )
        )

    n = len(diffs)
    return GoldenScoreReport(
        total_cases=n,
        alloc_matches=sum(1 for d in diffs if d.alloc_match),
        unalloc_matches=sum(1 for d in diffs if d.unalloc_match),
        metrics_matches=sum(1 for d in diffs if d.metrics_match),
        comparison_matches=sum(1 for d in diffs if d.comparisons_match),
        creative_presence_matches=sum(1 for d in diffs if d.creative_presence_match),
        mean_source_id_recall=(sum(d.source_id_recall for d in diffs) / n) if n else 0.0,
        case_diffs=diffs,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Strict §10 Golden Sample Scorer")
    parser.add_argument("csv_path", type=Path, help="Path to sample candidate CSV")
    parser.add_argument("--strict", action="store_true", help="Exit non-zero unless 37/37 allocations match")
    parser.add_argument("--dataset-dir", type=Path, default=None)
    args = parser.parse_args(argv)

    idx = load_dataset(args.dataset_dir)
    with args.csv_path.open("r", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))

    rep = score_against_golden(rows, idx)
    print(
        f"Golden Score ({rep.total_cases} cases): "
        f"alloc={rep.alloc_matches}/{rep.total_cases}, "
        f"unalloc={rep.unalloc_matches}/{rep.total_cases}, "
        f"metrics={rep.metrics_matches}/{rep.total_cases}, "
        f"comparisons={rep.comparison_matches}/{rep.total_cases}, "
        f"creative_presence={rep.creative_presence_matches}/{rep.total_cases}, "
        f"mean_source_recall={rep.mean_source_id_recall:.3f}"
    )
    for d in rep.case_diffs:
        if d.details:
            print(f"  DIFF {d.case_id}: " + " | ".join(d.details))

    if args.strict and not rep.all_allocations_exact:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
