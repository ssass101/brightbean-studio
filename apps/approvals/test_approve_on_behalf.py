"""Approving while the client still has the piece must not look like a routine OK.

In ``pending_review`` the Aprobar button is the reviewer's own step. In
``pending_client`` the internal step is already done and the piece is sitting
with the client, so the same button silently overrides a decision that hasn't
been made yet. It has to be named for what it does and ask before firing.

The states are reached through the real service, not set by hand: the approval
panel only renders once there is approval history, and the pending_client state
is itself produced by an internal approver submitting (their own step is taken
as given and the piece hops straight to the client).
"""

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.approvals.services import submit_for_review
from apps.composer.models import PlatformPost, Post
from apps.members.models import WorkspaceMembership
from apps.organizations.models import Organization
from apps.social_accounts.models import SocialAccount
from apps.workspaces.models import Workspace

User = get_user_model()


class ApproveOnBehalfOfClientTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.org = Organization.objects.create(name="Canvas")
        cls.ws = Workspace.objects.create(
            name="San Eliseo Golf",
            organization=cls.org,
            approval_workflow_mode=Workspace.ApprovalWorkflowMode.REQUIRED_INTERNAL_AND_CLIENT,
        )
        cls.owner = cls._member("sergio@canvas.test", WorkspaceMembership.WorkspaceRole.OWNER)
        cls.editor = cls._member("dise@canvas.test", WorkspaceMembership.WorkspaceRole.EDITOR)
        cls._member("cliente@saneliseo.test", WorkspaceMembership.WorkspaceRole.CLIENT)
        cls.account = SocialAccount.objects.create(
            workspace=cls.ws,
            platform="instagram",
            account_name="San Eliseo",
            account_handle="saneliseo",
            connection_status=SocialAccount.ConnectionStatus.CONNECTED,
        )

    @classmethod
    def _member(cls, email, role):
        user = User.objects.create_user(email=email, password="x")
        user.tos_accepted_at = timezone.now()
        user.save()
        WorkspaceMembership.objects.create(user=user, workspace=cls.ws, workspace_role=role)
        return user

    def _submitted_by(self, user):
        post = Post.objects.create(workspace=self.ws, author=user, caption="Una pieza")
        PlatformPost.objects.create(post=post, social_account=self.account, status="draft")
        submit_for_review(post, user, self.ws)
        post.refresh_from_db()
        return post

    def _composer_html_as_owner(self, post):
        self.client.force_login(self.owner)
        resp = self.client.get(
            reverse("composer:compose_edit", kwargs={"workspace_id": self.ws.id, "post_id": post.id})
        )
        self.assertEqual(resp.status_code, 200)
        return resp.content.decode()

    def test_an_internal_approver_submitting_lands_on_the_client(self):
        """Guards the premise: Sergio's own step is already taken when he submits."""
        post = self._submitted_by(self.owner)
        self.assertEqual(post.status, "pending_client")

    def test_waiting_on_the_client_names_the_override(self):
        html = self._composer_html_as_owner(self._submitted_by(self.owner))

        self.assertIn("Aprobar en nombre del cliente", html)
        self.assertIn("hx-confirm", html)

    def test_internal_review_keeps_the_plain_button(self):
        post = self._submitted_by(self.editor)
        self.assertEqual(post.status, "pending_review")

        html = self._composer_html_as_owner(post)

        self.assertIn(">Aprobar<", html)
        self.assertNotIn("Aprobar en nombre del cliente", html)

    def test_the_override_is_not_the_primary_button(self):
        """Same weight as the normal Aprobar is what made it easy to hit."""
        html = self._composer_html_as_owner(self._submitted_by(self.owner))

        at = html.index("Aprobar en nombre del cliente")
        self.assertNotIn("ui-btn--primary", html[at - 800 : at])
