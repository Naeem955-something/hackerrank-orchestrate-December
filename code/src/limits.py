"""C4: Eligibility and version-resolved spend cap resolver."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from .ingest import AdLimit, CaseScope, DatasetIndex


@dataclass(frozen=True)
class CandidateLimits:
    scope_id: str
    ad_id: str
    eligible: bool
    scope_cap_usd: Decimal | None
    ad_limit: AdLimit | None
    ad_cap_usd: Decimal | None
    effective_cap_usd: Decimal | None  # min(scope_cap, ad_cap) ignoring None; None = uncapped
    blocked_reason: str | None


def resolve_ad_limit(
    idx: DatasetIndex, scope_id: str, ad_id: str, as_of: date
) -> AdLimit | None:
    """Latest ad_limits row per (scope_id, ad_id) with effective_on <= as_of and reported_on <= as_of."""
    rows = idx.limits_by_scope_ad.get((scope_id, ad_id), [])
    valid = [r for r in rows if r.effective_on <= as_of and r.reported_on <= as_of]
    if not valid:
        return None
    valid.sort(key=lambda r: (r.effective_on, r.reported_on, r.limit_id))
    return valid[-1]


def resolve_candidate_limits(
    scope: CaseScope,
    ad_id: str,
    as_of: date,
    idx: DatasetIndex,
) -> CandidateLimits:
    """Resolve eligibility and caps for `(ad_id, scope_id)` without ever using `remaining_capacity` as USD."""
    if scope.eligible != 1:
        return CandidateLimits(
            scope_id=scope.scope_id,
            ad_id=ad_id,
            eligible=False,
            scope_cap_usd=scope.max_spend_usd,
            ad_limit=None,
            ad_cap_usd=None,
            effective_cap_usd=Decimal("0"),
            blocked_reason=f"Scope {scope.scope_id} has eligible={scope.eligible}.",
        )

    ad_lim = resolve_ad_limit(idx, scope.scope_id, ad_id, as_of)
    ad_cap = ad_lim.max_spend_usd if ad_lim is not None else None
    scope_cap = scope.max_spend_usd

    if ad_cap == Decimal("0"):
        return CandidateLimits(
            scope_id=scope.scope_id,
            ad_id=ad_id,
            eligible=False,
            scope_cap_usd=scope_cap,
            ad_limit=ad_lim,
            ad_cap_usd=ad_cap,
            effective_cap_usd=Decimal("0"),
            blocked_reason=ad_lim.reason if ad_lim else "Blocked by ad_limits max_spend_usd=0.",
        )

    caps = [c for c in (scope_cap, ad_cap) if c is not None]
    eff_cap = min(caps) if caps else None

    return CandidateLimits(
        scope_id=scope.scope_id,
        ad_id=ad_id,
        eligible=True,
        scope_cap_usd=scope_cap,
        ad_limit=ad_lim,
        ad_cap_usd=ad_cap,
        effective_cap_usd=eff_cap,
        blocked_reason=None,
    )
