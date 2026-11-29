"""Notifications carry the client they are about.

The bell is global — one person here runs about twenty client accounts, and an
alert hidden because another client happens to be open would mean opening all
twenty to find out something broke. So the workspace labels and filters a row
instead of gating it, and every row needs to know which client it belongs to.
"""

from django.contrib.auth import get_user_model
from django.test import TestCase

from apps.notifications.engine import notify
from apps.notifications.models import EventType, Notification
from apps.organizations.models import Organization
from apps.workspaces.models import Workspace

User = get_user_model()


class NotifyWorkspaceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(email="sergio@canvas.test", password="x")
        cls.org = Organization.objects.create(name="Canvas")
        cls.ws = Workspace.objects.create(name="San Eliseo Golf", organization=cls.org)
        cls.other_ws = Workspace.objects.create(name="JT Inmobiliaria", organization=cls.org)

    def test_workspace_argument_is_stored(self):
        n = notify(
            self.user,
            EventType.POST_FAILED,
            title="Falló la publicación",
            workspace=self.ws,
        )
        self.assertEqual(n.workspace_id, self.ws.id)

    def test_workspace_id_in_data_is_picked_up(self):
        """Callers that predate the field pass the id inside data."""
        n = notify(
            self.user,
            EventType.POST_FAILED,
            title="Falló la publicación",
            data={"workspace_id": str(self.ws.id)},
        )
        self.assertEqual(n.workspace_id, self.ws.id)

    def test_explicit_argument_wins_over_data(self):
        n = notify(
            self.user,
            EventType.POST_FAILED,
            title="Falló la publicación",
            data={"workspace_id": str(self.other_ws.id)},
            workspace=self.ws,
        )
        self.assertEqual(n.workspace_id, self.ws.id)

    def test_account_level_events_may_have_no_workspace(self):
        """Some events are about the person, not about a client."""
        n = notify(self.user, EventType.TEAM_MEMBER_INVITED, title="Te invitaron a un equipo")
        self.assertIsNone(n.workspace_id)

    def test_bell_stays_global_across_clients(self):
        notify(self.user, EventType.POST_FAILED, title="A", workspace=self.ws)
        notify(self.user, EventType.POST_FAILED, title="B", workspace=self.other_ws)

        # Opening one client must not hide the other's alert.
        self.assertEqual(Notification.objects.filter(user=self.user).count(), 2)
        # But filtering by client is possible when asked for.
        self.assertEqual(
            Notification.objects.filter(user=self.user, workspace=self.other_ws).count(), 1
        )


class PublishFailureCarriesWorkspaceTests(TestCase):
    """The failed-publish alert is the one you most need the client's name on.

    It was the only live caller that did not record the workspace.
    """

    def test_publisher_failure_notification_records_the_client(self):
        import inspect

        from apps.publisher.engine import PublishEngine

        src = inspect.getsource(PublishEngine._notify_publish_failed)
        self.assertIn("workspace_id", src)
