"""Dropping a card on a time that already passed, and flagging overdue cards.

Sergio: moving a post to today left it at 09:00 at noon, with the same "all
good" colour as any other card, although that time was gone.
"""

import zoneinfo
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from django.urls import reverse

from apps.calendar.test_bulk_actions import BulkActionBase

FROZEN_NOW = datetime(2026, 12, 8, 14, 52, tzinfo=UTC)


class OverdueDropTests(BulkActionBase):
    def setUp(self):
        super().setUp()
        self.tz = zoneinfo.ZoneInfo(self.workspace.effective_timezone or "UTC")
        self.now_local = FROZEN_NOW.astimezone(self.tz)
        self.client.force_login(self.owner)

    def _drop(self, pp, local_dt):
        with patch("django.utils.timezone.now", return_value=FROZEN_NOW):
            return self.client.post(
                reverse("calendar:reschedule", kwargs={"workspace_id": self.workspace.id}),
                data={"platform_post_id": str(pp.id), "new_datetime": local_dt.strftime("%Y-%m-%dT%H:%M:%S")},
            )

    def test_drop_on_a_past_hour_today_moves_to_the_next_free_hour(self):
        pp = self._pp("approved", scheduled_at=FROZEN_NOW + timedelta(days=3))
        nine_today = self.now_local.replace(hour=9, minute=0, second=0, microsecond=0, tzinfo=None)

        response = self._drop(pp, nine_today)

        self.assertEqual(response.status_code, 204)
        pp.refresh_from_db()
        local = pp.scheduled_at.astimezone(self.tz)
        # 14:52 + 15 min margin, rounded up to the hour → 16:00 (in workspace time).
        expected = (self.now_local + timedelta(minutes=15)).replace(minute=0, second=0, microsecond=0) + timedelta(
            hours=1
        )
        self.assertEqual(local, expected)
        self.assertEqual(response["X-Rescheduled-To"], expected.strftime("%H:%M"))

    def test_drop_on_a_future_time_is_left_alone(self):
        pp = self._pp("approved", scheduled_at=FROZEN_NOW + timedelta(days=3))
        later = (self.now_local + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0, tzinfo=None)

        response = self._drop(pp, later)

        self.assertEqual(response.status_code, 204)
        self.assertNotIn("X-Rescheduled-To", response)
        pp.refresh_from_db()
        self.assertEqual(pp.scheduled_at.astimezone(self.tz).replace(tzinfo=None), later)

    def test_drop_on_a_past_day_is_refused(self):
        original = FROZEN_NOW + timedelta(days=3)
        pp = self._pp("scheduled", scheduled_at=original)
        yesterday = (self.now_local - timedelta(days=1)).replace(tzinfo=None)

        response = self._drop(pp, yesterday)

        self.assertEqual(response.status_code, 400)
        pp.refresh_from_db()
        self.assertEqual(pp.scheduled_at, original)


class IsOverdueTests(BulkActionBase):
    def test_waiting_statuses_past_their_time_are_overdue(self):
        past = FROZEN_NOW - timedelta(hours=3)
        with patch("django.utils.timezone.now", return_value=FROZEN_NOW):
            self.assertTrue(self._pp("approved", scheduled_at=past).is_overdue)
            self.assertTrue(self._pp("scheduled", scheduled_at=past).is_overdue)
            # "Publicar ahora" a couple of minutes ago: the publisher's turn, not overdue.
            self.assertFalse(self._pp("scheduled", scheduled_at=FROZEN_NOW - timedelta(minutes=2)).is_overdue)
            # An approved one never goes out by itself, so it flags at once.
            self.assertTrue(self._pp("approved", scheduled_at=FROZEN_NOW - timedelta(minutes=2)).is_overdue)
            self.assertFalse(self._pp("approved", scheduled_at=FROZEN_NOW + timedelta(hours=1)).is_overdue)
            # Drafts, done and failed rows are not flagged.
            self.assertFalse(self._pp("draft", scheduled_at=past).is_overdue)
            self.assertFalse(self._pp("published", scheduled_at=past).is_overdue)
            self.assertFalse(self._pp("failed", scheduled_at=past).is_overdue)
