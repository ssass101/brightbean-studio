"""The month card must print the hour the user typed, in the client's zone.

Reproduces Sergio's piece exactly: San Eliseo Golf (Buenos Aires, UTC-3),
scheduled from the composer for 20:30 local, which the composer correctly
stores as 23:30 UTC in ``proposed_publish_at`` — the piece is waiting on the
client, so there is no committed ``scheduled_at`` anywhere.

The calendar card showed 22:30.
"""

import datetime as dt
import re

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.composer.models import PlatformPost, Post
from apps.members.models import WorkspaceMembership
from apps.organizations.models import Organization
from apps.social_accounts.models import SocialAccount
from apps.workspaces.models import Workspace

User = get_user_model()

BA = "America/Argentina/Buenos_Aires"


class MonthCardTimeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.org = Organization.objects.create(name="Canvas", default_timezone=BA)
        cls.ws = Workspace.objects.create(name="San Eliseo Golf", organization=cls.org, timezone="")
        cls.user = User.objects.create_user(email="sergio@canvas.test", password="x")
        cls.user.tos_accepted_at = timezone.now()
        cls.user.save()
        WorkspaceMembership.objects.create(
            user=cls.user, workspace=cls.ws, workspace_role=WorkspaceMembership.WorkspaceRole.OWNER
        )
        cls.account = SocialAccount.objects.create(
            workspace=cls.ws, platform="instagram", account_name="San Eliseo",
            account_handle="saneliseo",
            connection_status=SocialAccount.ConnectionStatus.CONNECTED,
        )

    def setUp(self):
        self.client.force_login(self.user)

    def _piece_at_utc(self, when_utc):
        """A piece awaiting the client: only proposed_publish_at is set."""
        post = Post.objects.create(
            workspace=self.ws, author=self.user,
            caption="Hace 20 años, Canning era campo y quintas.",
            proposed_publish_at=when_utc,
        )
        PlatformPost.objects.create(post=post, social_account=self.account, status="pending_client")
        return post

    def _month_html(self, year, month):
        resp = self.client.get(
            reverse("calendar:calendar", kwargs={"workspace_id": self.ws.id}),
            {"year": year, "month": month},
        )
        self.assertEqual(resp.status_code, 200)
        return resp.content.decode()

    def _card_times(self, html):
        return re.findall(r'class="cal-card-time">([^<]+)<', html)

    def test_evening_piece_shows_the_hour_the_user_typed(self):
        # 20:30 in Buenos Aires is 23:30 UTC — what the composer stored.
        self._piece_at_utc(dt.datetime(2026, 12, 1, 23, 30, tzinfo=dt.timezone.utc))

        times = self._card_times(self._month_html(2026, 12))

        self.assertEqual(times, ["20:30"], "La tarjeta no muestra la hora del cliente")

    def test_morning_piece_too(self):
        # 08:30 in Buenos Aires is 11:30 UTC.
        self._piece_at_utc(dt.datetime(2026, 12, 1, 11, 30, tzinfo=dt.timezone.utc))

        times = self._card_times(self._month_html(2026, 12))

        self.assertEqual(times, ["08:30"])

    def test_a_piece_that_crosses_midnight_in_utc_stays_on_its_local_day(self):
        """22:00 local on Dec 1 is 01:00 UTC on Dec 2 — it belongs to Dec 1."""
        self._piece_at_utc(dt.datetime(2026, 12, 2, 1, 0, tzinfo=dt.timezone.utc))

        times = self._card_times(self._month_html(2026, 12))

        self.assertEqual(times, ["22:00"])
