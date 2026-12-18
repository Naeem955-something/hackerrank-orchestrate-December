"""C2: Deterministic question & ad-limit rule parser producing CaseIntent and Checklist."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from .ingest import DatasetIndex, MarketingRequest
from .limits import resolve_ad_limit


@dataclass(frozen=True)
class TestScheduleOption:
    name: str
    cost_usd: Decimal
    start_date: date
    needed_per_arm: int
    available_per_arm: int
    assignable_per_day: int
    review_days: int
    delivery_days: int
    result_date: date
    has_enough_inventory: bool


@dataclass(frozen=True)
class FixedBundleOption:
    name: str
    allocations: tuple[tuple[str, str, Decimal], ...]
    outcomes: int
    installs: int
    uninstalls: int
    exclusive_group: str


@dataclass(frozen=True)
class SharedAdGroupCap:
    ad_ids: frozenset[str]
    cap_usd: Decimal
    effective_on: date


@dataclass(frozen=True)
class WorstCaseAuditOverride:
    ad_id_hint_region_or_lang: str  # e.g., "Spanish"
    adjudicated_misroutes: int
    adjudicated_count: int
    unresolved_count: int
    denominator: int
    best_case_pct: Decimal
    worst_case_pct: Decimal
    max_additional_tolerable: int
    passes_worst_case: bool


@dataclass(frozen=True)
class CaseIntent:
    case_id: str
    min_confirmed_outcomes: int | None
    per_ad_contributions: dict[str, Decimal]
    shared_ad_cap: SharedAdGroupCap | None
    conditional_zero_test_ad: str | None
    worst_case_override: WorstCaseAuditOverride | None
    allocation_mode: str  # "greedy" | "single_block" | "bundle_knapsack"
    bundle_options: tuple[FixedBundleOption, ...]
    test_per_arm_usd: Decimal | None
    test_setup_fee_usd: Decimal
    test_deadline: date | None
    test_schedules: tuple[TestScheduleOption, ...]
    wants_analyzed_ab: bool
    wants_proposed_ab: bool
    wants_creative_rec: bool
    checklist: tuple[str, ...] = field(default_factory=tuple)
    question_block_price_usd: Decimal | None = None  # explicit "$125 block" price from the question


_MONTHS = {
    "january": 1, "jan": 1,
    "february": 2, "feb": 2,
    "march": 3, "mar": 3,
    "april": 4, "apr": 4,
    "may": 5,
    "june": 6, "jun": 6,
    "july": 7, "jul": 7,
    "august": 8, "aug": 8,
    "september": 9, "sep": 9, "sept": 9,
    "october": 10, "oct": 10,
    "november": 11, "nov": 11,
    "december": 12, "dec": 12,
}


def _parse_month_day(text: str, default_year: int) -> date | None:
    m_iso = re.search(r"(\d{4}-\d{2}-\d{2})", text)
    if m_iso:
        return date.fromisoformat(m_iso.group(1))
    m_md = re.search(
        r"\b(January|February|March|April|May|June|July|August|September|October|November|December|"
        r"Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\s+(\d{1,2})\b",
        text,
        re.I,
    )
    if m_md:
        mon = _MONTHS[m_md.group(1).lower()]
        day = int(m_md.group(2))
        return date(default_year, mon, day)
    return None


def _parse_shared_ad_cap(req: MarketingRequest) -> SharedAdGroupCap | None:
    q = req.question
    m_ads = re.search(r"The shared cap covers\s+(ad_\d+)\s+and\s+(ad_\d+)\s+together", q, re.I)
    if not m_ads:
        return None
    ad_ids = frozenset({m_ads.group(1), m_ads.group(2)})
    versions: list[tuple[date, Decimal]] = []
    for m in re.finditer(
        r"The shared cap published and effective on\s+(\d{4}-\d{2}-\d{2})\s+(?:was|is)\s+\$(\d+(?:\.\d+)?)",
        q,
        re.I,
    ):
        eff = date.fromisoformat(m.group(1))
        if eff <= req.as_of:
            versions.append((eff, Decimal(m.group(2))))
    if not versions:
        return None
    versions.sort(key=lambda x: x[0])
    latest_eff, latest_cap = versions[-1]
    return SharedAdGroupCap(ad_ids=ad_ids, cap_usd=latest_cap, effective_on=latest_eff)


def _parse_per_ad_contributions(req: MarketingRequest, idx: DatasetIndex) -> dict[str, Decimal]:
    out: dict[str, Decimal] = {}
    q = req.question

    # Pattern 1: "The signed contribution terms published and effective on YYYY-MM-DD are $22 per qualifying unit for ad_09 and $25 for ad_11."
    m_terms = re.search(
        r"signed contribution terms published and effective on\s+(\d{4}-\d{2}-\d{2})\s+are\s+([^.]+)\.",
        q,
        re.I,
    )
    if m_terms:
        eff = date.fromisoformat(m_terms.group(1))
        if eff <= req.as_of:
            clause = m_terms.group(2)
            for m in re.finditer(r"\$(\d+(?:\.\d+)?)\s*(?:per\s+[\w\s-]+?)?\s*for\s+(ad_\d+)", clause, re.I):
                out[m.group(2)] = Decimal(m.group(1))

    # Pattern 2: ad_limits.reason "Contribution is $9.20 per qualifying order"
    for sc in idx.scopes_by_case.get(req.case_id, []):
        seen_ads = {dr.ad_id for dr in idx.deliveries_by_scope.get(sc.scope_id, [])}
        for lim in idx.limits_by_scope.get(sc.scope_id, []):
            seen_ads.add(lim.ad_id)
        for aid in seen_ads:
            eff_lim = resolve_ad_limit(idx, sc.scope_id, aid, req.as_of)
            if eff_lim is None:
                continue
            m_c = re.search(r"Contribution\s+is\s+\$(\d+(?:\.\d+)?)\s+per", eff_lim.reason, re.I)
            if m_c:
                out.setdefault(aid, Decimal(m_c.group(1)))
    return out


def _parse_worst_case_override(req: MarketingRequest) -> WorstCaseAuditOverride | None:
    q = req.question
    m = re.search(
        r"covers a fixed (\d+)-checkout cohort:\s*(\d+)\s+have been adjudicated and\s+(two|\d+)\s+are unresolved.*?"
        r"denominator stays\s+(\d+)\.\s*The audit handoff records\s+(\d+)\s+misroutes among the\s+(\d+)\s+adjudicated",
        q,
        re.I,
    )
    if not m:
        return None
    denom = int(m.group(4))
    adj_cnt = int(m.group(2))
    unres_raw = m.group(3).lower()
    unres = 2 if unres_raw == "two" else int(unres_raw)
    misroutes = int(m.group(5))

    best_pct = (Decimal(misroutes) / Decimal(denom)) * Decimal("100")
    worst_pct = (Decimal(misroutes + unres) / Decimal(denom)) * Decimal("100")
    max_allowed_total = int((req.secondary_limit_pct / Decimal("100")) * Decimal(denom))
    max_add = max(0, max_allowed_total - misroutes)
    passes = worst_pct <= req.secondary_limit_pct
    return WorstCaseAuditOverride(
        ad_id_hint_region_or_lang="es" if "spanish" in q.lower() else "",
        adjudicated_misroutes=misroutes,
        adjudicated_count=adj_cnt,
        unresolved_count=unres,
        denominator=denom,
        best_case_pct=best_pct,
        worst_case_pct=worst_pct,
        max_additional_tolerable=max_add,
        passes_worst_case=passes,
    )


def _parse_test_schedules(req: MarketingRequest, idx: DatasetIndex) -> tuple[TestScheduleOption, ...]:
    schedules: list[TestScheduleOption] = []
    yr = req.as_of.year
    for sc in idx.scopes_by_case.get(req.case_id, []):
        seen_ads = {lim.ad_id for lim in idx.limits_by_scope.get(sc.scope_id, [])}
        for aid in sorted(seen_ads):
            eff = resolve_ad_limit(idx, sc.scope_id, aid, req.as_of)
            if eff is None:
                continue
            txt = eff.reason
            if "per arm" not in txt.lower():
                continue

            if "Standard costs" in txt and "Accelerated costs" in txt:
                start = _parse_month_day(txt.split("Start", 1)[1].split(".", 1)[0], yr)
                m_rev = re.search(r"allow\s+(two|\d+)\s+more\s+days", txt, re.I)
                rev_days = 2 if (m_rev and m_rev.group(1).lower() == "two") else (int(m_rev.group(1)) if m_rev else 2)
                for opt_name, pat in (
                    (
                        "Standard",
                        r"Standard costs \$(\d+(?:\.\d+)?) total, needs (\d+) assigned users per arm, has (\d+) available per arm in total, and delivers (\d+) per arm per day",
                    ),
                    (
                        "Accelerated",
                        r"Accelerated costs \$(\d+(?:\.\d+)?) total, needs (\d+) per arm, can deliver (\d+) per arm per day, and has (\d+) approved unique users per arm",
                    ),
                ):
                    m = re.search(pat, txt, re.I)
                    if m and start:
                        cost = Decimal(m.group(1))
                        needed = int(m.group(2))
                        if opt_name == "Standard":
                            avail = int(m.group(3))
                            per_day = int(m.group(4))
                        else:
                            per_day = int(m.group(3))
                            avail = int(m.group(4))
                        deliv_days = math.ceil(needed / per_day)
                        res_date = start + timedelta(days=deliv_days + rev_days)
                        schedules.append(
                            TestScheduleOption(
                                name=opt_name,
                                cost_usd=cost,
                                start_date=start,
                                needed_per_arm=needed,
                                available_per_arm=avail,
                                assignable_per_day=per_day,
                                review_days=rev_days,
                                delivery_days=deliv_days,
                                result_date=res_date,
                                has_enough_inventory=(needed <= avail),
                            )
                        )
                continue

            # Single-slot schedule (case_50, case_88, case_138, case_426)
            m_start = re.search(r"(?:test slot is|begins)\s+([A-Za-z]+\s+\d{1,2}|\d{4}-\d{2}-\d{2})", txt, re.I)
            start = _parse_month_day(m_start.group(1), yr) if m_start else None
            m_media = re.search(r"(?:media floor is|Media is)\s+\$(\d+(?:\.\d+)?)\s+(?:for each|per)\s+arm", txt, re.I)
            m_setup = re.search(r"setup is \$(\d+(?:\.\d+)?)", txt, re.I)
            m_need = re.search(r"(?:book|takes)\s+(\d+)\s+(?:distinct|unique)\s+eligible\s+(?:recipients|people)", txt, re.I)
            m_avail = re.search(r"(\d+)\s+available per arm", txt, re.I)
            m_day = re.search(r"(\d+)\s+(?:assigned )?per arm (?:per|each) day", txt, re.I)
            m_rev = re.search(r"Allow\s+(two|\d+)\s+days\s+after\s+delivery", txt, re.I)
            if start and m_media and m_need and m_avail and m_day:
                media_per_arm = Decimal(m_media.group(1))
                setup = Decimal(m_setup.group(1)) if m_setup else Decimal("0")
                needed = int(m_need.group(1))
                avail = int(m_avail.group(1))
                per_day = int(m_day.group(1))
                rev_days = 2 if (m_rev and m_rev.group(1).lower() == "two") else (int(m_rev.group(1)) if m_rev else 2)
                deliv_days = math.ceil(needed / per_day)
                res_date = start + timedelta(days=deliv_days + rev_days)
                schedules.append(
                    TestScheduleOption(
                        name=f"{aid}@{sc.scope_id}",
                        cost_usd=media_per_arm * 2 + setup,
                        start_date=start,
                        needed_per_arm=needed,
                        available_per_arm=avail,
                        assignable_per_day=per_day,
                        review_days=rev_days,
                        delivery_days=deliv_days,
                        result_date=res_date,
                        has_enough_inventory=(needed <= avail),
                    )
                )
    return tuple(schedules)


def _parse_bundle_options(req: MarketingRequest) -> tuple[FixedBundleOption, ...]:
    q = req.question
    if "fixed booking options" not in q.lower():
        return ()
    opts: list[FixedBundleOption] = []
    for m in re.finditer(
        r"([A-Za-z\s-]+?):\s*spend\s+\$(\d+(?:\.\d+)?)\s+on\s+(ad_\d+)\s+in\s+([A-Za-z\s-]+?)\s+for\s+(\d+)\s+qualifying orders from\s+(\d+)\s+installs with\s+(\d+)\s+expected uninstalls",
        q,
        re.I,
    ):
        opts.append(
            FixedBundleOption(
                name=m.group(1).strip(),
                allocations=((m.group(3), m.group(4).strip(), Decimal(m.group(2))),),
                outcomes=int(m.group(5)),
                installs=int(m.group(6)),
                uninstalls=int(m.group(7)),
                exclusive_group=m.group(1).strip(),
            )
        )
    m_b = re.search(
        r"Two-market bundle:\s*spend\s+\$(\d+(?:\.\d+)?)\s+on\s+([A-Za-z\s-]+?)\s+(ad_\d+)\s+for\s+(\d+)\s+qualifying orders\s+and\s+\$(\d+(?:\.\d+)?)\s+on\s+([A-Za-z\s-]+?)\s+(ad_\d+)\s+for\s+(\d+)\.\s*The bundle projects\s+(\d+)\s+uninstall\s+from\s+(\d+)\s+[A-Za-z\s-]+?installs\s+and\s+(\d+)\s+from\s+(\d+)",
        q,
        re.I,
    )
    if m_b:
        opts.append(
            FixedBundleOption(
                name="Two-market bundle",
                allocations=(
                    (m_b.group(3), m_b.group(2).strip(), Decimal(m_b.group(1))),
                    (m_b.group(7), m_b.group(6).strip(), Decimal(m_b.group(5))),
                ),
                outcomes=int(m_b.group(4)) + int(m_b.group(8)),
                installs=int(m_b.group(10)) + int(m_b.group(12)),
                uninstalls=int(m_b.group(9)) + int(m_b.group(11)),
                exclusive_group="bundle_overlaps_all",
            )
        )
    return tuple(opts)


def parse_case_intent(req: MarketingRequest, idx: DatasetIndex) -> CaseIntent:
    q = req.question
    ql = q.lower()

    m_min = re.search(r"require at least (\d+) confirmed", ql)
    min_outcomes = int(m_min.group(1)) if m_min else None

    shared_cap = _parse_shared_ad_cap(req)
    per_ad_contrib = _parse_per_ad_contributions(req, idx)
    worst_override = _parse_worst_case_override(req)
    bundles = _parse_bundle_options(req)
    schedules = _parse_test_schedules(req, idx)

    m_cond = re.search(
        r"Recommend a follow-up creative test for\s+(ad_\d+)\s+only if the current cohort has a settled count of zero",
        q,
        re.I,
    )
    cond_zero_ad = m_cond.group(1) if m_cond else None

    has_limit_block = any(
        "indivisible" in lim.reason.lower() or "no partial" in lim.reason.lower()
        for sc in idx.scopes_by_case.get(req.case_id, [])
        for lim in idx.limits_by_scope.get(sc.scope_id, [])
        if lim.effective_on <= req.as_of and lim.reported_on <= req.as_of
    )
    # Explicit fixed-price block in the question, e.g. "one more $125 block" /
    # "run one more $155 block" (net_value family; amounts already reflect credits).
    # Narrow pattern on purpose: bare word "block" also appears in delivery-block
    # comparison questions (case_219/412/513) that are NOT reservation blocks.
    m_qblock = re.search(r"\$\s?(\d+(?:\.\d+)?)\s+block\b", q, re.I)
    question_block_price = Decimal(m_qblock.group(1)) if m_qblock else None

    if bundles:
        mode = "bundle_knapsack"
    elif (
        question_block_price is not None
        or req.incentive_cost_usd is not None
        or has_limit_block
        or "no partial blocks" in ql
        or "full-budget alternatives" in ql
    ):
        mode = "single_block"
    else:
        mode = "greedy"

    m_arm = re.search(r"\$(\d+(?:\.\d+)?)\s+(?:of\s+media\s+)?(?:for each|per)\s+arm", q, re.I)
    per_arm = Decimal(m_arm.group(1)) if m_arm else None
    m_setup = re.search(r"(?:one-time\s+\$(\d+(?:\.\d+)?)\s+setup|\$(\d+(?:\.\d+)?)\s+setup\s+fee)", q, re.I)
    setup_fee = Decimal(m_setup.group(1) or m_setup.group(2)) if m_setup else Decimal("0")

    m_tdl = re.search(
        r"(?:by|settle by|report by|result by|readout by|have a result by)\s+((?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2})",
        q,
        re.I,
    )
    test_deadline = _parse_month_day(m_tdl.group(1), req.as_of.year) if m_tdl else None
    if test_deadline is None and schedules:
        test_deadline = req.decision_deadline

    has_ab_rows = any(
        ab.reported_on <= req.as_of
        for sc in idx.scopes_by_case.get(req.case_id, [])
        for dr in idx.deliveries_by_scope.get(sc.scope_id, [])
        for ab in idx.abtest_by_delivery.get(dr.delivery_id, [])
    )
    wants_analyzed = has_ab_rows and any(
        w in ql
        for w in ("comparison", "a/b", "ab ", "trial", "what changed", "both completed arms", "credit", "claim", "readout", "challenger")
    )
    wants_proposed = any(
        w in ql
        for w in (
            "propose",
            "draft a",
            "design a",
            "follow-up",
            "next test",
            "test that",
            "test slot",
            "opening-shot test",
            "opening edit",
            "recommend a",
            "suggest a",
            "controlled test",
            "separate test",
            "separate new york test",
            "separate experiment",
            "experiment",
            "rerun",
            "testable ",
            "justify switching",
            "test the second variant",
        )
    ) or bool(re.search(r"separate\b[^.]{0,30}\btest", ql))
    wants_creative = wants_proposed or any(
        w in ql
        for w in (
            "creative edit",
            "edit to test",
            "new creative",
            "creative brief",
            "opening-shot",
            "opening edit",
            "testable sentence",
            "rewrite",
            "move the",
            "put the ",
            "with a timestamp",
            "give its timestamp",
            "suggest one idea from the peer",
            "peer creative",
            "next creative test",
            "exact cue",
            "must be displayed",
            "remain in the artwork",
        )
    )

    checklist: list[str] = ["allocation_and_budget"]
    if shared_cap is not None:
        checklist.append("shared_ad_cap")
    if cond_zero_ad is not None:
        checklist.append("conditional_zero_count_check")
    if worst_override is not None:
        checklist.append("worst_case_rate_and_tolerance")
    if wants_analyzed:
        checklist.append("analyzed_ab_comparison")
    if wants_proposed:
        checklist.append("proposed_ab_test")
    if per_arm is not None or schedules:
        checklist.append("test_cost_and_budget_check")
    if schedules or test_deadline is not None:
        checklist.append("test_deadline_feasibility")
    if wants_creative:
        checklist.append("creative_inspection_and_citation")
    if "pending" in ql or "tomorrow" in ql or "arrives" in ql or "deadline" in ql:
        checklist.append("pending_vs_deadline_check")

    return CaseIntent(
        case_id=req.case_id,
        min_confirmed_outcomes=min_outcomes,
        per_ad_contributions=per_ad_contrib,
        shared_ad_cap=shared_cap,
        conditional_zero_test_ad=cond_zero_ad,
        worst_case_override=worst_override,
        allocation_mode=mode,
        bundle_options=bundles,
        test_per_arm_usd=per_arm,
        test_setup_fee_usd=setup_fee,
        test_deadline=test_deadline,
        test_schedules=schedules,
        wants_analyzed_ab=wants_analyzed,
        wants_proposed_ab=wants_proposed,
        wants_creative_rec=wants_creative,
        checklist=tuple(checklist),
        question_block_price_usd=question_block_price,
    )
