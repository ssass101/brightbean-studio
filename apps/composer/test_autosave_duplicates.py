"""Autosave must update one draft, not breed a new one every 30 seconds.

Sergio uploaded a carousel, sent it for approval, and found the slot filled
with empty duplicates. The hidden _autosave_post_id input lives outside
#composer-form (the form= attribute associates it for a native submit, but
htmx only collects descendants of the selector it is given), so the id never
reached the server and every tick took the "create a new draft" branch.
Uploading a carousel takes longer than 30 seconds, so it left a trail.
"""

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.composer.models import Post
from apps.members.models import WorkspaceMembership
from apps.organizations.models import Organization
from apps.social_accounts.models import SocialAccount
from apps.workspaces.models import Workspace

User = get_user_model()


class AutosaveDuplicateTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.org = Organization.objects.create(name="Canvas")
        cls.ws = Workspace.objects.create(name="San Eliseo Golf", organization=cls.org)
        cls.user = User.objects.create_user(email="sergio@canvas.test", password="x")
        cls.user.tos_accepted_at = timezone.now()
        cls.user.save()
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
        self.client.force_login(self.user)
        self.url = reverse("composer:autosave", kwargs={"workspace_id": self.ws.id})

    def _tick(self, **data):
        """One autosave tick, as htmx sends it."""
        return self.client.post(self.url, data, HTTP_HX_REQUEST="true")

    def test_repeated_ticks_reuse_the_same_draft(self):
        """The bug: three ticks left three posts."""
        self._tick(caption="Carrusel de Brisas")
        post = Post.objects.get()

        for _ in range(3):
            self._tick(caption="Carrusel de Brisas", _autosave_post_id=str(post.id))

        self.assertEqual(Post.objects.count(), 1, "El autosave creó borradores de más")

    def test_an_empty_composer_creates_nothing(self):
        """Belt and braces: even if the id goes missing again, no junk posts."""
        for _ in range(4):
            self._tick(caption="", title="")

        self.assertEqual(Post.objects.count(), 0)

    def test_the_first_real_keystroke_does_create_the_draft(self):
        self._tick(caption="", title="")
        self.assertEqual(Post.objects.count(), 0)

        self._tick(caption="Una buena celebración")
        self.assertEqual(Post.objects.count(), 1)
        self.assertEqual(Post.objects.get().caption, "Una buena celebración")

    def test_clearing_the_caption_of_an_existing_draft_still_saves(self):
        """Emptying the fields is a real edit, not a reason to skip the save."""
        self._tick(caption="Texto viejo")
        post = Post.objects.get()

        self._tick(caption="", _autosave_post_id=str(post.id))

        post.refresh_from_db()
        self.assertEqual(post.caption, "")
        self.assertEqual(Post.objects.count(), 1)

    def test_the_trigger_sends_the_id_to_the_server(self):
        """What actually broke: the template has to put the id on the wire.

        hx-include only collects descendants of #composer-form, and the input
        is outside it, so hx-vals is what carries the id.
        """
        post = Post.objects.create(workspace=self.ws, author=self.user, caption="x")
        resp = self.client.get(
            reverse("composer:compose_edit", kwargs={"workspace_id": self.ws.id, "post_id": post.id})
        )
        html = resp.content.decode()

        trigger = html[html.index('id="autosave-trigger"'):]
        trigger = trigger[: trigger.index("</div>")]
        self.assertIn("_autosave_post_id", trigger, "El tick no manda el id del borrador")
