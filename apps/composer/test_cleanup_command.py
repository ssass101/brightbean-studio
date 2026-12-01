"""The cleanup command must only remove junk, and must not delete by default."""

from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase

from apps.composer.models import PlatformPost, Post, PostMedia
from apps.media_library.models import MediaAsset
from apps.organizations.models import Organization
from apps.social_accounts.models import SocialAccount
from apps.workspaces.models import Workspace

User = get_user_model()


class CleanupEmptyDraftsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.org = Organization.objects.create(name="Canvas")
        cls.ws = Workspace.objects.create(name="San Eliseo Golf", organization=cls.org)
        cls.other = Workspace.objects.create(name="JT Inmobiliaria", organization=cls.org)
        cls.user = User.objects.create_user(email="sergio@canvas.test", password="x")
        cls.account = SocialAccount.objects.create(
            workspace=cls.ws, platform="instagram", account_name="San Eliseo",
            account_handle="saneliseo",
            connection_status=SocialAccount.ConnectionStatus.CONNECTED,
        )

    def _junk(self, ws=None):
        """What the duplicated autosave left behind."""
        return Post.objects.create(workspace=ws or self.ws, author=self.user)

    def _with_caption(self):
        return Post.objects.create(workspace=self.ws, author=self.user, caption="Texto real")

    def _with_media(self):
        post = Post.objects.create(workspace=self.ws, author=self.user)
        asset = MediaAsset.objects.create(workspace=self.ws, uploaded_by=self.user, media_type="image")
        PostMedia.objects.create(post=post, media_asset=asset, position=0)
        return post

    def _sent_for_approval(self):
        post = Post.objects.create(workspace=self.ws, author=self.user)
        PlatformPost.objects.create(post=post, social_account=self.account, status="pending_client")
        return post

    def _run(self, *args):
        out = StringIO()
        call_command("limpiar_borradores_vacios", *args, stdout=out, stderr=out)
        return out.getvalue()

    def test_lists_without_deleting_by_default(self):
        self._junk()
        self._junk()

        out = self._run()

        self.assertEqual(Post.objects.count(), 2, "Borró sin que se lo pidieran")
        self.assertIn("--confirmar", out)

    def test_deletes_only_with_the_flag(self):
        self._junk()
        self._junk()

        self._run("--confirmar")

        self.assertEqual(Post.objects.count(), 0)

    def test_leaves_anything_with_content_alone(self):
        keep = [self._with_caption(), self._with_media(), self._sent_for_approval()]
        self._junk()

        self._run("--confirmar")

        self.assertEqual(Post.objects.count(), len(keep))
        for post in keep:
            post.refresh_from_db()  # raises if deleted

    def test_can_be_limited_to_one_client(self):
        self._junk(self.ws)
        self._junk(self.other)

        self._run("--workspace", "JT Inmobiliaria", "--confirmar")

        self.assertEqual(Post.objects.filter(workspace=self.other).count(), 0)
        self.assertEqual(Post.objects.filter(workspace=self.ws).count(), 1)

    def test_says_so_when_there_is_nothing_to_clean(self):
        self._with_caption()
        out = self._run()
        self.assertIn("No hay borradores vacíos", out)
