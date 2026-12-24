"""Reference values for the analytics cards: is this number normal or off?

Two kinds of reference, never mixed:
  - the engagement rate is compared with a published typical value for the
    network, calculated with the same formula as ours (interactions ÷ views);
  - absolute counts have no comparable published standard, so they are compared
    with the account's own usual value (average of earlier equal-length periods).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from django.utils import timezone

from .models import AccountInsightsSnapshot, PostInsightsSnapshot

# Zernio Social Report, Aug-Oct 2026, median customer: likes, comments, shares
# and saves as % of views. https://zernio.com/social-report/<platform>
TYPICAL_RATE = {"facebook": 0.4, "instagram": 2.3, "instagram_login": 2.3}
TYPICAL_RATE_SOURCE = "Zernio Social Report, ago-oct 2026"

# Within ±30% of the reference reads as normal.
TOLERANCE = 0.3
# Below this many interactions (expected or actual scale) a gap is just noise.
MIN_COUNT = 5
MIN_EXPECTED_INTERACTIONS = 5
MAX_PERIODS = 3


@dataclass
class Reference:
    label: str
    value: float | None
    kind: str = "count"
    verdict: str = ""
    title: str = ""


def _verdict(value: float, reference: float, *, min_gap: float = 0) -> str:
    gap = value - reference
    if abs(gap) < min_gap or abs(gap) <= reference * TOLERANCE:
        return "en línea"
    return "por encima" if gap > 0 else "por debajo"


def first_data_day(account) -> date | None:
    days = [
        AccountInsightsSnapshot.objects.filter(social_account=account).order_by("date").values_list("date", flat=True),
        PostInsightsSnapshot.objects.filter(platform_post__social_account=account)
        .order_by("date")
        .values_list("date", flat=True),
    ]
    found = [first for first in (qs.first() for qs in days) if first]
    return min(found) if found else None


def card_references(account, days: int, *, cards, engagement, bundle) -> dict[str, Any]:
    """``{"by_metric": {key: Reference}, "available_from": date | None}``.

    ``available_from`` is set while there isn't one full earlier period yet.
    """
    from .services import account_analytics_bundle, platform_name

    if account.platform == "youtube":  # no derived YouTube metrics, by policy
        return {"by_metric": {}, "available_from": None, "has_previous": True}

    today = timezone.now().date()
    first = first_data_day(account)
    current_start = today - timedelta(days=days - 1)
    periods = max(0, min(MAX_PERIODS, (current_start - first).days // days)) if first else 0

    shown = list(cards) + (engagement["parts"] if engagement else [])
    by_metric: dict[str, Reference] = {}
    history = account_analytics_bundle(account, days * 2)["series_map"] if periods else {}
    for card in shown:
        if not periods:
            by_metric[card["metric"]] = Reference("Habitual", None)
            continue
        earlier = history[card["metric"]][-days * (periods + 1) : -days]
        usual = sum(earlier) / periods
        # The platform sent nothing for the whole window: that isn't a drop to 0.
        unreported = usual > 0 and all(v is None for v in card["derived"].series)
        by_metric[card["metric"]] = Reference(
            "Habitual",
            usual,
            verdict="sin datos recientes" if unreported else _verdict(card["derived"].value, usual, min_gap=MIN_COUNT),
            title=f"Promedio de los {periods} períodos anteriores de {days} días de esta cuenta",
        )

    typical = TYPICAL_RATE.get(account.platform)
    if engagement and typical and engagement["rate"].denominator == "views":
        views = sum(bundle["series_map"]["views"][-days:])
        small = views * typical / 100 < MIN_EXPECTED_INTERACTIONS
        by_metric["engagement"] = Reference(
            f"Típico en {platform_name(account)}",
            typical,
            kind="percent",
            verdict="pocas views para comparar" if small else _verdict(engagement["rate"].value, typical),
            title=f"{TYPICAL_RATE_SOURCE}: interacciones ÷ views, cuenta mediana",
        )
    return {
        "by_metric": by_metric,
        "has_previous": bool(periods),
        "available_from": first + timedelta(days=2 * days - 1) if first and not periods else None,
    }
