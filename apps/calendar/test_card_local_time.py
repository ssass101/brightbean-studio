"""The month card must print the scheduled time in the workspace's zone.

TIME_ZONE is UTC and no middleware activates the workspace zone, so a naive
``{{ card.effective_at|time }}`` renders UTC: a post set for 11:00 in Buenos
Aires showed as 14:00 on the calendar.
"""

import zoneinfo
from datetime import datetime

from django.test import TestCase

from apps.calendar.views import CalendarCard

BA = zoneinfo.ZoneInfo("America/Argentina/Buenos_Aires")
UTC = zoneinfo.ZoneInfo("UTC")


class _FakeAccount:
    platform = "instagram"
    account_name = "San Eliseo"
    account_handle = "saneliseo"


class _FakePlatformPost:
    def __init__(self, effective_at):
        self.effective_at = effective_at
        self.social_account = _FakeAccount()
        self.social_account_id = 1
        self.id = 1
        self.status = "scheduled"
        self.post = None
        self.platform_extra = {}


class CardLocalTimeTests(TestCase):
    def test_renders_in_display_timezone_not_utc(self):
        # Built in UTC, the way it comes back from the database — building it
        # in BA would pass even without the conversion and prove nothing.
        scheduled = datetime(2026, 11, 29, 14, 0, tzinfo=UTC)
        card = CalendarCard([_FakePlatformPost(scheduled)], display_tz=BA)

        self.assertEqual(card.local_time.strftime("%H:%M"), "11:00")
        # The raw value stays UTC, which is what day bucketing works from.
        self.assertEqual(card.effective_at.strftime("%H:%M"), "14:00")

    def test_falls_back_to_raw_value_without_a_timezone(self):
        scheduled = datetime(2026, 11, 29, 14, 0, tzinfo=UTC)
        card = CalendarCard([_FakePlatformPost(scheduled)])
        self.assertEqual(card.local_time, scheduled)

    def test_handles_a_post_with_no_date(self):
        card = CalendarCard([_FakePlatformPost(None)], display_tz=BA)
        self.assertIsNone(card.local_time)
