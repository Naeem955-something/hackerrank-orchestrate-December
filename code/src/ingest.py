"""C1: Dataset ingestion and indexing for all CSVs, campaign briefs, and SQLite databases."""

from __future__ import annotations

import csv
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional


def parse_date(value: Optional[str]) -> Optional[date]:
    if value is None or value == "":
        return None
    return date.fromisoformat(value.strip())


def parse_decimal(value: Optional[str | int | float]) -> Optional[Decimal]:
    if value is None or value == "":
        return None
    return Decimal(str(value).strip())


@dataclass(frozen=True)
class MarketingRequest:
    case_id: str
    campaign_id: str
    question: str
    as_of: date
    decision_deadline: date
    budget_usd: Decimal
    objective: str
    success_event: str
    outcome_value_usd: Optional[Decimal]
    incentive_cost_usd: Optional[Decimal]
    secondary_metric: str
    secondary_operator: str
    secondary_limit_pct: Decimal


@dataclass(frozen=True)
class CaseScope:
    scope_id: str
    case_id: Optional[str]
    country: str
    region: Optional[str]
    audience: str
    platform: str
    channel: str
    device: Optional[str]
    os: Optional[str]
    language: Optional[str]
    age_band: Optional[str]
    eligible: Optional[int]
    max_spend_usd: Optional[Decimal]


@dataclass(frozen=True)
class AdRecord:
    ad_id: str
    campaign_id: str
    ad_copy: Optional[str]
    cta: Optional[str]
    media_paths: tuple[str, ...]
    ad_source: str
    brand: str


@dataclass(frozen=True)
class DeliveryRecord:
    delivery_id: str
    scope_id: str
    delivery_date: date
    impressions: int
    clicks: int
    interactions: Optional[int]
    video_starts: Optional[int]
    spend_usd: Decimal
    ad_id: str


@dataclass(frozen=True)
class OutcomeReport:
    report_id: str
    delivery_id: str
    event: str
    stage: str
    count: Optional[int]
    reported_on: date
    settles_on: Optional[date]
    measurement_definition: Optional[str]


@dataclass(frozen=True)
class SecondaryReport:
    report_id: str
    delivery_id: str
    metric: str
    numerator: Optional[int]
    denominator: Optional[int]
    window_days: int
    reported_on: date
    settles_on: Optional[date]


@dataclass(frozen=True)
class AdLimit:
    limit_id: str
    scope_id: str
    ad_id: str
    max_spend_usd: Optional[Decimal]
    remaining_capacity: Optional[int]
    effective_on: date
    reported_on: date
    reason: str


@dataclass(frozen=True)
class AbTestRow:
    comparison_id: str
    arm_id: str
    delivery_id: str
    assignment_method: str
    changed_element: str
    held_fixed: str
    reported_on: date


@dataclass(frozen=True)
class VideoSegmentMetric:
    segment_report_id: str
    delivery_id: str
    segment_start_ms: int
    segment_end_ms: int
    playbacks_at_start: int
    playbacks_at_end: int
    cta_clicks: Optional[int]
    reported_on: date


@dataclass
class DatasetIndex:
    dataset_dir: Path
    scored_requests: list[MarketingRequest]
    sample_requests: list[MarketingRequest]
    requests_by_id: dict[str, MarketingRequest]
    sample_output_rows: list[dict[str, str]]
    brief_by_campaign: dict[str, str]
    brief_text_by_campaign: dict[str, str]

    scopes_by_id: dict[str, CaseScope]
    scopes_by_case: dict[str, list[CaseScope]]
    peer_scopes: list[CaseScope]

    ads_by_id: dict[str, AdRecord]
    ads_by_campaign: dict[str, list[AdRecord]]

    deliveries_by_id: dict[str, DeliveryRecord]
    deliveries_by_scope: dict[str, list[DeliveryRecord]]

    outcomes_by_id: dict[str, OutcomeReport]
    outcomes_by_delivery: dict[str, list[OutcomeReport]]

    secondary_by_id: dict[str, SecondaryReport]
    secondary_by_delivery: dict[str, list[SecondaryReport]]

    limits_by_id: dict[str, AdLimit]
    limits_by_scope_ad: dict[tuple[str, str], list[AdLimit]]
    limits_by_scope: dict[str, list[AdLimit]]

    abtests_by_id: dict[str, list[AbTestRow]]
    abtest_by_delivery: dict[str, list[AbTestRow]]

    segments_by_id: dict[str, VideoSegmentMetric]
    segments_by_delivery: dict[str, list[VideoSegmentMetric]]

    valid_source_ids: dict[str, tuple[str, Any]] = field(default_factory=dict)
    media_files_present: bool = False
    media_paths_on_disk: set[str] = field(default_factory=set)


def _load_requests(csv_path: Path) -> list[MarketingRequest]:
    rows: list[MarketingRequest] = []
    with csv_path.open("r", encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            rows.append(
                MarketingRequest(
                    case_id=r["case_id"],
                    campaign_id=r["campaign_id"],
                    question=r["question"],
                    as_of=parse_date(r["as_of"]),  # type: ignore[arg-type]
                    decision_deadline=parse_date(r["decision_deadline"]),  # type: ignore[arg-type]
                    budget_usd=parse_decimal(r["budget_usd"]),  # type: ignore[arg-type]
                    objective=r["objective"],
                    success_event=r["success_event"],
                    outcome_value_usd=parse_decimal(r["outcome_value_usd"]),
                    incentive_cost_usd=parse_decimal(r["incentive_cost_usd"]),
                    secondary_metric=r["secondary_metric"],
                    secondary_operator=r["secondary_operator"],
                    secondary_limit_pct=parse_decimal(r["secondary_limit_pct"]),  # type: ignore[arg-type]
                )
            )
    return rows


def load_dataset(dataset_dir: Path | str | None = None) -> DatasetIndex:
    if dataset_dir is None:
        dataset_dir = Path(__file__).resolve().parents[2] / "dataset"
    ds = Path(dataset_dir)

    scored_requests = _load_requests(ds / "marketing_requests.csv")
    sample_requests = _load_requests(ds / "sample_marketing_requests.csv")
    requests_by_id = {r.case_id: r for r in (*scored_requests, *sample_requests)}

    with (ds / "sample_output.csv").open("r", encoding="utf-8", newline="") as f:
        sample_output_rows = list(csv.DictReader(f))

    brief_by_campaign: dict[str, str] = {}
    brief_text_by_campaign: dict[str, str] = {}
    for md_path in sorted((ds / "campaign_briefs").glob("*.md")):
        txt = md_path.read_text(encoding="utf-8")
        for line in txt.splitlines():
            if "**Campaign ID**" in line and "`" in line:
                cid = line.split("`")[1].strip()
                brief_by_campaign[cid] = md_path.name
                brief_text_by_campaign[cid] = txt
                break

    # case_scopes.sqlite
    scopes_by_id: dict[str, CaseScope] = {}
    scopes_by_case: dict[str, list[CaseScope]] = defaultdict(list)
    peer_scopes: list[CaseScope] = []
    with sqlite3.connect(ds / "case_scopes.sqlite") as conn:
        for row in conn.execute(
            "SELECT scope_id, case_id, country, region, audience, platform, channel, device, os, language, age_band, eligible, max_spend_usd FROM case_scopes"
        ):
            sc = CaseScope(
                scope_id=row[0],
                case_id=row[1],
                country=row[2],
                region=row[3],
                audience=row[4],
                platform=row[5],
                channel=row[6],
                device=row[7],
                os=row[8],
                language=row[9],
                age_band=row[10],
                eligible=row[11],
                max_spend_usd=parse_decimal(row[12]),
            )
            scopes_by_id[sc.scope_id] = sc
            if sc.case_id is not None:
                scopes_by_case[sc.case_id].append(sc)
            else:
                peer_scopes.append(sc)

    # ads.sqlite (split multi-line media_path values by newline)
    ads_by_id: dict[str, AdRecord] = {}
    ads_by_campaign: dict[str, list[AdRecord]] = defaultdict(list)
    with sqlite3.connect(ds / "ads.sqlite") as conn:
        for row in conn.execute(
            "SELECT ad_id, campaign_id, ad_copy, cta, media_path, ad_source, brand FROM ads"
        ):
            raw_mp = row[4] or ""
            paths = tuple(
                line.strip().replace("\\", "/")
                for line in raw_mp.splitlines()
                if line.strip()
            )
            ad = AdRecord(
                ad_id=row[0],
                campaign_id=row[1],
                ad_copy=row[2],
                cta=row[3],
                media_paths=paths,
                ad_source=row[5],
                brand=row[6],
            )
            ads_by_id[ad.ad_id] = ad
            ads_by_campaign[ad.campaign_id].append(ad)

    # delivery_report.sqlite
    deliveries_by_id: dict[str, DeliveryRecord] = {}
    deliveries_by_scope: dict[str, list[DeliveryRecord]] = defaultdict(list)
    with sqlite3.connect(ds / "delivery_report.sqlite") as conn:
        for row in conn.execute(
            "SELECT delivery_id, scope_id, delivery_date, impressions, clicks, interactions, video_starts, spend_usd, ad_id FROM delivery_report"
        ):
            dr = DeliveryRecord(
                delivery_id=row[0],
                scope_id=row[1],
                delivery_date=parse_date(row[2]),  # type: ignore[arg-type]
                impressions=int(row[3]),
                clicks=int(row[4]),
                interactions=int(row[5]) if row[5] is not None else None,
                video_starts=int(row[6]) if row[6] is not None else None,
                spend_usd=parse_decimal(row[7]),  # type: ignore[arg-type]
                ad_id=row[8],
            )
            deliveries_by_id[dr.delivery_id] = dr
            deliveries_by_scope[dr.scope_id].append(dr)

    # outcome_reports.sqlite
    outcomes_by_id: dict[str, OutcomeReport] = {}
    outcomes_by_delivery: dict[str, list[OutcomeReport]] = defaultdict(list)
    with sqlite3.connect(ds / "outcome_reports.sqlite") as conn:
        for row in conn.execute(
            "SELECT report_id, delivery_id, event, stage, count, reported_on, settles_on, measurement_definition FROM outcome_reports"
        ):
            rep = OutcomeReport(
                report_id=row[0],
                delivery_id=row[1],
                event=row[2],
                stage=row[3],
                count=int(row[4]) if row[4] is not None else None,
                reported_on=parse_date(row[5]),  # type: ignore[arg-type]
                settles_on=parse_date(row[6]),
                measurement_definition=row[7],
            )
            outcomes_by_id[rep.report_id] = rep
            outcomes_by_delivery[rep.delivery_id].append(rep)

    # secondary_reports.sqlite
    secondary_by_id: dict[str, SecondaryReport] = {}
    secondary_by_delivery: dict[str, list[SecondaryReport]] = defaultdict(list)
    with sqlite3.connect(ds / "secondary_reports.sqlite") as conn:
        for row in conn.execute(
            "SELECT report_id, delivery_id, metric, numerator, denominator, window_days, reported_on, settles_on FROM secondary_reports"
        ):
            rep = SecondaryReport(
                report_id=row[0],
                delivery_id=row[1],
                metric=row[2],
                numerator=int(row[3]) if row[3] is not None else None,
                denominator=int(row[4]) if row[4] is not None else None,
                window_days=int(row[5]),
                reported_on=parse_date(row[6]),  # type: ignore[arg-type]
                settles_on=parse_date(row[7]),
            )
            secondary_by_id[rep.report_id] = rep
            secondary_by_delivery[rep.delivery_id].append(rep)

    # ad_limits.sqlite
    limits_by_id: dict[str, AdLimit] = {}
    limits_by_scope_ad: dict[tuple[str, str], list[AdLimit]] = defaultdict(list)
    limits_by_scope: dict[str, list[AdLimit]] = defaultdict(list)
    with sqlite3.connect(ds / "ad_limits.sqlite") as conn:
        for row in conn.execute(
            "SELECT limit_id, scope_id, ad_id, max_spend_usd, remaining_capacity, effective_on, reported_on, reason FROM ad_limits"
        ):
            lim = AdLimit(
                limit_id=row[0],
                scope_id=row[1],
                ad_id=row[2],
                max_spend_usd=parse_decimal(row[3]),
                remaining_capacity=int(row[4]) if row[4] is not None else None,
                effective_on=parse_date(row[5]),  # type: ignore[arg-type]
                reported_on=parse_date(row[6]),  # type: ignore[arg-type]
                reason=row[7],
            )
            limits_by_id[lim.limit_id] = lim
            limits_by_scope_ad[(lim.scope_id, lim.ad_id)].append(lim)
            limits_by_scope[lim.scope_id].append(lim)

    # ab_tests.sqlite
    abtests_by_id: dict[str, list[AbTestRow]] = defaultdict(list)
    abtest_by_delivery: dict[str, list[AbTestRow]] = defaultdict(list)
    with sqlite3.connect(ds / "ab_tests.sqlite") as conn:
        for row in conn.execute(
            "SELECT comparison_id, arm_id, delivery_id, assignment_method, changed_element, held_fixed, reported_on FROM ab_tests"
        ):
            ab = AbTestRow(
                comparison_id=row[0],
                arm_id=row[1],
                delivery_id=row[2],
                assignment_method=row[3],
                changed_element=row[4],
                held_fixed=row[5],
                reported_on=parse_date(row[6]),  # type: ignore[arg-type]
            )
            abtests_by_id[ab.comparison_id].append(ab)
            abtest_by_delivery[ab.delivery_id].append(ab)

    # video_segment_metrics.sqlite
    segments_by_id: dict[str, VideoSegmentMetric] = {}
    segments_by_delivery: dict[str, list[VideoSegmentMetric]] = defaultdict(list)
    with sqlite3.connect(ds / "video_segment_metrics.sqlite") as conn:
        for row in conn.execute(
            "SELECT segment_report_id, delivery_id, segment_start_ms, segment_end_ms, playbacks_at_start, playbacks_at_end, cta_clicks, reported_on FROM video_segment_metrics"
        ):
            seg = VideoSegmentMetric(
                segment_report_id=row[0],
                delivery_id=row[1],
                segment_start_ms=int(row[2]),
                segment_end_ms=int(row[3]),
                playbacks_at_start=int(row[4]),
                playbacks_at_end=int(row[5]),
                cta_clicks=int(row[6]) if row[6] is not None else None,
                reported_on=parse_date(row[7]),  # type: ignore[arg-type]
            )
            segments_by_id[seg.segment_report_id] = seg
            segments_by_delivery[seg.delivery_id].append(seg)

    # Build valid_source_ids index
    valid_source_ids: dict[str, tuple[str, Any]] = {}
    for cid, req in requests_by_id.items():
        valid_source_ids[cid] = ("request", req)
    for cid, bname in brief_by_campaign.items():
        valid_source_ids[cid] = ("campaign_brief", bname)
    for sid, sc in scopes_by_id.items():
        valid_source_ids[sid] = ("scope", sc)
    for aid, ad in ads_by_id.items():
        valid_source_ids[aid] = ("ad", ad)
    for did, dr in deliveries_by_id.items():
        valid_source_ids[did] = ("delivery", dr)
    for rid, rep in outcomes_by_id.items():
        valid_source_ids[rid] = ("outcome_report", rep)
    for rid, rep in secondary_by_id.items():
        valid_source_ids[rid] = ("secondary_report", rep)
    for lid, lim in limits_by_id.items():
        valid_source_ids[lid] = ("ad_limit", lim)
    for comp_id, rows in abtests_by_id.items():
        valid_source_ids[comp_id] = ("ab_test", rows)
    for seg_id, seg in segments_by_id.items():
        valid_source_ids[seg_id] = ("video_segment", seg)

    # Check local media presence
    media_dir = ds / "media"
    media_paths_on_disk: set[str] = set()
    media_files_present = media_dir.exists()
    if media_files_present:
        for p in media_dir.rglob("*"):
            if p.is_file():
                rel = p.relative_to(ds).as_posix()
                media_paths_on_disk.add(rel)

    return DatasetIndex(
        dataset_dir=ds,
        scored_requests=scored_requests,
        sample_requests=sample_requests,
        requests_by_id=requests_by_id,
        sample_output_rows=sample_output_rows,
        brief_by_campaign=brief_by_campaign,
        brief_text_by_campaign=brief_text_by_campaign,
        scopes_by_id=scopes_by_id,
        scopes_by_case=dict(scopes_by_case),
        peer_scopes=peer_scopes,
        ads_by_id=ads_by_id,
        ads_by_campaign=dict(ads_by_campaign),
        deliveries_by_id=deliveries_by_id,
        deliveries_by_scope=dict(deliveries_by_scope),
        outcomes_by_id=outcomes_by_id,
        outcomes_by_delivery=dict(outcomes_by_delivery),
        secondary_by_id=secondary_by_id,
        secondary_by_delivery=dict(secondary_by_delivery),
        limits_by_id=limits_by_id,
        limits_by_scope_ad=dict(limits_by_scope_ad),
        limits_by_scope=dict(limits_by_scope),
        abtests_by_id=dict(abtests_by_id),
        abtest_by_delivery=dict(abtest_by_delivery),
        segments_by_id=segments_by_id,
        segments_by_delivery=dict(segments_by_delivery),
        valid_source_ids=valid_source_ids,
        media_files_present=media_files_present,
        media_paths_on_disk=media_paths_on_disk,
    )
