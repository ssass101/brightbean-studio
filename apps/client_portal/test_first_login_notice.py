"""The team gets told the first time a client opens the portal.

This shipped broken: it named a WorkspaceRole.ADMIN that does not exist, so
every call raised AttributeError inside the caller's try/except and the notice
never went out. Nothing failed visibly — only a line in the log.
"""

from django.contrib.auth import get_user_model
from django.test import TestCase

from apps.client_portal.services import _notify_team_of_first_client_login
from apps.members.models import WorkspaceMembership
from apps.notifications.models import EventType, Notification
from apps.organizations.models import Organization
from apps.workspaces.models import Workspace

User = get_user_model()
Role = WorkspaceMembership.WorkspaceRole


class FirstClientLoginNoticeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.org = Organization.objects.create(name="Canvas")
        cls.ws = Workspace.objects.create(name="San Eliseo Golf", organization=cls.org)

        cls.owner = User.objects.create_user(email="sergio@canvas.test", password="x")
        cls.manager = User.objects.create_user(email="manager@canvas.test", password="x")
        cls.viewer = User.objects.create_user(email="viewer@canvas.test", password="x")
        cls.client_user = User.objects.create_user(
            email="jorge@saneliseo.test", password="x", name="Jorge"
        )

        for user, role in [
            (cls.owner, Role.OWNER),
            (cls.manager, Role.MANAGER),
            (cls.viewer, Role.VIEWER),
            (cls.client_user, Role.CLIENT),
        ]:
            WorkspaceMembership.objects.create(user=user, workspace=cls.ws, workspace_role=role)

    def test_owner_and_manager_are_told(self):
        _notify_team_of_first_client_login(self.client_user, self.ws)

        told = set(
            Notification.objects.filter(
                event_type=EventType.CLIENT_PORTAL_FIRST_LOGIN
            ).values_list("user__email", flat=True)
        )
        self.assertEqual(told, {"sergio@canvas.test", "manager@canvas.test"})

    def test_viewer_and_the_client_are_not_told(self):
        _notify_team_of_first_client_login(self.client_user, self.ws)

        told = set(Notification.objects.values_list("user__email", flat=True))
        self.assertNotIn("viewer@canvas.test", told)
        self.assertNotIn("jorge@saneliseo.test", told)

    def test_notice_names_the_client_and_the_workspace(self):
        _notify_team_of_first_client_login(self.client_user, self.ws)

        n = Notification.objects.filter(user=self.owner).first()
        self.assertIn("Jorge", n.title)
        self.assertIn("San Eliseo Golf", n.body)
        # And it is filed under the right client, so the global bell can label it.
        self.assertEqual(n.workspace_id, self.ws.id)
