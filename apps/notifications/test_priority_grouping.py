"""Urgent notifications sort and group above routine ones.

A good week publishes dozens of posts and each files a "published" notice, so
the few things that needed doing were buried and the whole list had to be read
to find them.
"""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.notifications.models import ACTION_REQUIRED_EVENTS, EventType, Notification
from apps.organizations.models import Organization
from apps.workspaces.models import Workspace

User = get_user_model()


class ClassificationTests(TestCase):
    def test_the_events_sergio_called_urgent_are_urgent(self):
        for event in [
            EventType.POST_FAILED,
            EventType.SOCIAL_ACCOUNT_DISCONNECTED,
            EventType.POST_APPROVED,
            EventType.POST_REJECTED,
            EventType.POST_CHANGES_REQUESTED,
            EventType.APPROVAL_HOLD_REQUESTED,
            EventType.CLIENT_CONNECTED_ACCOUNTS,
            EventType.CLIENT_PORTAL_FIRST_LOGIN,
            EventType.POST_SUBMITTED,
            EventType.CLIENT_APPROVAL_REQUESTED,
            EventType.APPROVAL_REMINDER,
            EventType.APPROVAL_STALLED,
        ]:
            with self.subTest(event=event):
                self.assertIn(event, ACTION_REQUIRED_EVENTS)

    def test_routine_events_are_not(self):
        for event in [
            EventType.POST_PUBLISHED,
            EventType.REPORT_GENERATED,
            EventType.ENGAGEMENT_ALERT,
            EventType.TEAM_MEMBER_INVITED,
            # Sergio: "el comentario no sé, puede ser relevante, pero segundo plano".
            EventType.COMMENT_MENTION,
        ]:
            with self.subTest(event=event):
                self.assertNotIn(event, ACTION_REQUIRED_EVENTS)

    def test_needs_action_reads_the_classification(self):
        self.assertTrue(Notification(event_type=EventType.POST_FAILED).needs_action)
        self.assertFalse(Notification(event_type=EventType.POST_PUBLISHED).needs_action)


class OrderingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(email="sergio@canvas.test", password="x")
        cls.user.tos_accepted_at = timezone.now()
        cls.user.save()
        cls.org = Organization.objects.create(name="Canvas")
        cls.ws = Workspace.objects.create(name="San Eliseo Golf", organization=cls.org)

        now = timezone.now()
        # Thirty recent routine notices, and one old urgent one. Ordered by date
        # alone the urgent one lands on page two, which is the bug.
        for i in range(30):
            n = Notification.objects.create(
                user=cls.user, workspace=cls.ws,
                event_type=EventType.POST_PUBLISHED, title=f"Se publicó {i}",
            )
            Notification.objects.filter(pk=n.pk).update(created_at=now - timedelta(minutes=i))

        old = Notification.objects.create(
            user=cls.user, workspace=cls.ws,
            event_type=EventType.POST_FAILED, title="Falló la publicación",
        )
        Notification.objects.filter(pk=old.pk).update(created_at=now - timedelta(days=3))
        cls.old_urgent_id = old.pk

    def setUp(self):
        self.client.force_login(self.user)

    def test_old_urgent_item_is_on_the_first_page(self):
        resp = self.client.get(reverse("notifications:list"))
        ids = [n.id for n in resp.context["notifications"]]
        self.assertIn(self.old_urgent_id, ids)
        # And it is first, ahead of thirty newer routine ones.
        self.assertEqual(ids[0], self.old_urgent_id)

    def test_the_two_groups_are_split_for_the_template(self):
        resp = self.client.get(reverse("notifications:list"))
        action = resp.context["action_items"]
        news = resp.context["news_items"]

        self.assertEqual([n.id for n in action], [self.old_urgent_id])
        self.assertTrue(all(n.event_type == EventType.POST_PUBLISHED for n in news))
        self.assertEqual(len(action) + len(news), len(resp.context["notifications"]))

    def test_headings_render(self):
        resp = self.client.get(reverse("notifications:list"))
        self.assertContains(resp, "Requieren tu atención")
        self.assertContains(resp, "Novedades")

    def test_drawer_puts_urgent_first_too(self):
        resp = self.client.get(reverse("notifications:drawer"))
        ids = [n.id for n in resp.context["notifications"]]
        self.assertEqual(ids[0], self.old_urgent_id)
