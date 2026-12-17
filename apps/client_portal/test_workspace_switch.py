"""Aprobador de varias cuentas: selector tras el login y cambio de cuenta."""

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.client_portal.models import MagicLinkToken
from apps.members.models import WorkspaceMembership
from apps.organizations.models import Organization
from apps.workspaces.models import Workspace

CLIENT = WorkspaceMembership.WorkspaceRole.CLIENT


class WorkspaceSwitchTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Org")
        self.ws_a = Workspace.objects.create(organization=self.org, name="San Eliseo")
        self.ws_b = Workspace.objects.create(organization=self.org, name="Brisas de Brandsen")
        self.ws_other = Workspace.objects.create(organization=self.org, name="Ajena")
        self.user = User.objects.create_user(
            email="aprobador@example.com", password="x", tos_accepted_at=timezone.now()
        )
        WorkspaceMembership.objects.create(user=self.user, workspace=self.ws_a, workspace_role=CLIENT)
        self.token = MagicLinkToken.objects.create(user=self.user, workspace=self.ws_a)

    def _login(self):
        return self.client.post(reverse("client_portal:magic_link_entry", args=[self.token.token]))

    def test_single_workspace_goes_straight_to_dashboard(self):
        resp = self._login()
        self.assertRedirects(resp, reverse("client_portal:dashboard"), fetch_redirect_response=False)

    def test_multiple_workspaces_land_on_selector(self):
        WorkspaceMembership.objects.create(user=self.user, workspace=self.ws_b, workspace_role=CLIENT)
        resp = self._login()
        self.assertRedirects(resp, reverse("client_portal:select_workspace"), fetch_redirect_response=False)
        page = self.client.get(reverse("client_portal:select_workspace"))
        self.assertContains(page, "San Eliseo")
        self.assertContains(page, "Brisas de Brandsen")
        self.assertNotContains(page, "Ajena")

    def test_switch_changes_active_workspace(self):
        WorkspaceMembership.objects.create(user=self.user, workspace=self.ws_b, workspace_role=CLIENT)
        self._login()
        resp = self.client.post(reverse("client_portal:switch_workspace", args=[self.ws_b.id]))
        self.assertRedirects(resp, reverse("client_portal:dashboard"), fetch_redirect_response=False)
        self.assertEqual(self.client.session["portal_workspace_id"], str(self.ws_b.id))
        dash = self.client.get(reverse("client_portal:dashboard"))
        self.assertContains(dash, "Brisas de Brandsen")
        self.assertContains(dash, "Cambiar cuenta")

    def test_cannot_switch_to_workspace_without_client_role(self):
        self._login()
        resp = self.client.post(reverse("client_portal:switch_workspace", args=[self.ws_other.id]))
        self.assertEqual(resp.status_code, 404)
        self.assertEqual(self.client.session["portal_workspace_id"], str(self.ws_a.id))

    def test_single_workspace_has_no_switch_link(self):
        self._login()
        dash = self.client.get(reverse("client_portal:dashboard"))
        self.assertNotContains(dash, "Cambiar cuenta")

    def test_selector_requires_portal_session(self):
        resp = self.client.get(reverse("client_portal:select_workspace"))
        self.assertRedirects(resp, reverse("client_portal:magic_link_expired"), fetch_redirect_response=False)
