"""Card references: own usual value for counts, published typical for the rate."""

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.analytics import references, services
from apps.analytics.models import AccountInsightsSnapshot
from apps.organizations.models import Organization
from apps.social_accounts.models import SocialAccount
from apps.workspaces.models import Workspace


@pytest.fixture
def account(db):
    org = Organization.objects.create(name="Refs Org")
    workspace = Workspace.objects.create(organization=org, name="Refs WS")
    return SocialAccount.objects.create(
        workspace=workspace,
        platform="facebook",
        account_platform_id="fb-refs",
        account_name="Refs",
        oauth_access_token="token",
        connection_status=SocialAccount.ConnectionStatus.CONNECTED,
    )


def _fill(account, metric, value, days_back):
    today = timezone.now().date()
    for i in days_back:
        AccountInsightsSnapshot.objects.create(
            social_account=account, metric_key=metric, date=today - timedelta(days=i), value=value
        )


def _refs(account, days):
    bundle = services.account_analytics_bundle(account, days)
    cards = services.hero_cards(account, days, bundle=bundle)
    engagement = services.engagement_card(account, days, bundle=bundle)
    return references.card_references(account, days, cards=cards, engagement=engagement, bundle=bundle)


def test_no_full_earlier_period_gives_no_usual_value(account):
    _fill(account, "views", 10, range(27))
    refs = _refs(account, 30)
    assert refs["by_metric"]["views"].value is None
    assert refs["has_previous"] is False
    assert refs["available_from"] == timezone.now().date() - timedelta(days=26) + timedelta(days=59)


def test_usual_is_the_average_of_earlier_full_periods(account):
    _fill(account, "views", 10, range(7))
    _fill(account, "views", 20, range(7, 21))
    ref = _refs(account, 7)["by_metric"]["views"]
    assert (ref.value, ref.verdict) == (140, "por debajo")


def test_unreported_window_is_not_a_drop(account):
    _fill(account, "reach", 20, range(7, 21))
    assert _refs(account, 7)["by_metric"]["reach"].verdict == "sin datos recientes"


@pytest.mark.parametrize(
    ("views", "comments", "verdict"),
    [(10, 0, "pocas views para comparar"), (1000, 4, "en línea"), (1000, 10, "por encima"), (1000, 1, "por debajo")],
)
def test_rate_is_compared_with_the_published_typical(account, views, comments, verdict):
    _fill(account, "views", views, range(7))
    _fill(account, "comments", comments, range(7))
    ref = _refs(account, 7)["by_metric"]["engagement"]
    assert (ref.value, ref.verdict) == (0.4, verdict)
