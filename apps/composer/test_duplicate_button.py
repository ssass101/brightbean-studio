"""Duplicar must be reachable from an approved post, not only from a broken one.

The button in the composer only appeared inside the "published", "failed" and
"client never answered" notices. The commonest case is the opposite — a reel
that was approved and is being reposted as a Historia — and that post shows
none of those notices, so there was no way to duplicate it from the composer.
"""

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.composer.models import PlatformPost, Post
from apps.members.models import WorkspaceMembership
from apps.organizations.models import Organization
from apps.social_accounts.models import SocialAccount
from apps.workspaces.models import Workspace

User = get_user_model()


class DuplicateButtonTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.org = Organization.objects.create(name="Canvas")
        cls.ws = Workspace.objects.create(name="San Eliseo Golf", organization=cls.org)
        cls.user = User.objects.create_user(email="sergio@canvas.test", password="x")
        WorkspaceMembership.objects.create(
            user=cls.user, workspace=cls.ws,
            workspace_role=WorkspaceMembership.WorkspaceRole.OWNER,
        )
        cls.account = SocialAccount.objects.create(
            workspace=cls.ws, platform="instagram", account_name="San Eliseo",
            account_handle="saneliseo",
            connection_status=SocialAccount.ConnectionStatus.CONNECTED,
        )

    def setUp(self):
        self.user.tos_accepted_at = self.user.tos_accepted_at or __import__("django.utils.timezone", fromlist=["now"]).now()
        self.user.save()
        self.client.force_login(self.user)

    def _post_with_status(self, status):
        post = Post.objects.create(workspace=self.ws, author=self.user, caption="Reel del hoyo 9")
        PlatformPost.objects.create(post=post, social_account=self.account, status=status)
        return post

    def _composer_html(self, post):
        url = reverse("composer:compose_edit", kwargs={"workspace_id": self.ws.id, "post_id": post.id})
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        return resp.content.decode()

    def test_button_is_there_for_an_approved_post(self):
        """The case Sergio could not find."""
        html = self._composer_html(self._post_with_status("approved"))
        self.assertIn("Duplicar", html)

    def test_button_is_there_for_a_scheduled_post(self):
        html = self._composer_html(self._post_with_status("scheduled"))
        self.assertIn("Duplicar", html)

    def test_button_is_there_for_a_draft(self):
        html = self._composer_html(self._post_with_status("draft"))
        self.assertIn("Duplicar", html)

    def test_button_posts_to_clone(self):
        post = self._post_with_status("approved")
        html = self._composer_html(post)
        expected = reverse("composer:clone_post", kwargs={"workspace_id": self.ws.id, "post_id": post.id})
        self.assertIn(expected, html)

    def test_duplicating_an_approved_post_carries_its_approval(self):
        """The whole point: the copy must not go back through the client."""
        post = self._post_with_status("approved")
        resp = self.client.post(
            reverse("composer:clone_post", kwargs={"workspace_id": self.ws.id, "post_id": post.id})
        )
        self.assertEqual(resp.status_code, 302)

        clone = Post.objects.exclude(pk=post.pk).get()
        children = list(clone.platform_posts.all())
        self.assertTrue(children)
        self.assertTrue(all(c.inherits_approval for c in children))

    def test_duplicating_a_draft_does_not_invent_an_approval(self):
        post = self._post_with_status("draft")
        self.client.post(
            reverse("composer:clone_post", kwargs={"workspace_id": self.ws.id, "post_id": post.id})
        )
        clone = Post.objects.exclude(pk=post.pk).get()
        self.assertFalse(any(c.inherits_approval for c in clone.platform_posts.all()))
