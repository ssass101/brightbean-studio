"""Sumar como cliente a alguien que ya aprueba otra marca de la misma organización."""

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.members.models import Invitation, OrgMembership, WorkspaceMembership
from apps.organizations.models import Organization
from apps.workspaces.models import Workspace

CLIENT = WorkspaceMembership.WorkspaceRole.CLIENT


class InviteExistingClientTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Agencia")
        self.ws_a = Workspace.objects.create(organization=self.org, name="San Eliseo")
        self.ws_b = Workspace.objects.create(organization=self.org, name="Brisas de Brandsen")
        self.owner = User.objects.create_user(email="owner@example.com", password="x", tos_accepted_at=timezone.now())
        OrgMembership.objects.create(user=self.owner, organization=self.org, org_role=OrgMembership.OrgRole.OWNER)
        for ws in (self.ws_a, self.ws_b):
            WorkspaceMembership.objects.create(
                user=self.owner, workspace=ws, workspace_role=WorkspaceMembership.WorkspaceRole.OWNER
            )
        self.client_user = User.objects.create_user(
            email="Aprobador@example.com", password="x", tos_accepted_at=timezone.now()
        )
        OrgMembership.objects.create(
            user=self.client_user, organization=self.org, org_role=OrgMembership.OrgRole.MEMBER
        )
        WorkspaceMembership.objects.create(user=self.client_user, workspace=self.ws_a, workspace_role=CLIENT)
        self.client.force_login(self.owner)

    def _invite(self, ws, email):
        return self.client.post(
            reverse("client_portal_admin:invite_client", kwargs={"workspace_id": ws.id}),
            {"email": email},
            HTTP_HX_REQUEST="true",
        )

    def test_client_of_another_workspace_is_added_directly(self):
        resp = self._invite(self.ws_b, "aprobador@example.com")
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp.headers.get("HX-Refresh"), "true")
        self.assertTrue(
            WorkspaceMembership.objects.filter(
                user=self.client_user, workspace=self.ws_b, workspace_role=CLIENT
            ).exists()
        )
        self.assertFalse(Invitation.objects.exists())

    def test_duplicate_in_same_workspace_is_refused(self):
        resp = self._invite(self.ws_a, "aprobador@example.com")
        self.assertEqual(resp.status_code, 422)
        self.assertIn("ya es cliente de este espacio", resp.content.decode())

    def test_team_member_is_not_demoted(self):
        WorkspaceMembership.objects.create(
            user=self.client_user, workspace=self.ws_b, workspace_role=WorkspaceMembership.WorkspaceRole.EDITOR
        )
        resp = self._invite(self.ws_b, "aprobador@example.com")
        self.assertEqual(resp.status_code, 422)
        self.assertEqual(
            WorkspaceMembership.objects.get(user=self.client_user, workspace=self.ws_b).workspace_role,
            WorkspaceMembership.WorkspaceRole.EDITOR,
        )

    def test_pending_invitation_is_extended_to_second_workspace(self):
        self._invite(self.ws_a, "nuevo@example.com")
        resp = self._invite(self.ws_b, "nuevo@example.com")
        self.assertEqual(resp.status_code, 200, resp.content)
        inv = Invitation.objects.get(email="nuevo@example.com")
        ws_ids = {a["workspace_id"] for a in inv.workspace_assignments}
        self.assertEqual(ws_ids, {str(self.ws_a.id), str(self.ws_b.id)})
        self.assertContains(resp, "nuevo@example.com")
