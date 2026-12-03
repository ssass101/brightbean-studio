"""Cambiar la hora de una pieza esperando aprobación guarda sin romper.

Sergio describió el caso: pieza en pending_client, cambió la hora, no hay
un botón "guardar" claro, tocó Enviar a aprobación y salió el error
"No hay nada para enviar a aprobación: la publicación ya está programada".
Dos cosas separadas a arreglar:

1. Enviar a aprobación no debe aparecer cuando no hay drafts.
2. El botón principal, en vez de "Programar", debe ofrecer "Guardar
   cambios" y persistir la hora nueva como propuesta sin tocar el estado.
"""

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.composer.models import PlatformPost, Post
from apps.members.models import WorkspaceMembership
from apps.organizations.models import Organization
from apps.social_accounts.models import SocialAccount
from apps.workspaces.models import Workspace

User = get_user_model()


class SaveEditsInReviewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.org = Organization.objects.create(
            name="Canvas", default_timezone="America/Argentina/Buenos_Aires"
        )
        cls.ws = Workspace.objects.create(
            name="Brisas",
            organization=cls.org,
            approval_workflow_mode=Workspace.ApprovalWorkflowMode.REQUIRED_INTERNAL_AND_CLIENT,
        )
        cls.owner = User.objects.create_user(email="sergio@canvas.test", password="x")
        cls.owner.tos_accepted_at = timezone.now()
        cls.owner.save()
        WorkspaceMembership.objects.create(
            user=cls.owner,
            workspace=cls.ws,
            workspace_role=WorkspaceMembership.WorkspaceRole.OWNER,
        )
        # Facebook en vez de Instagram: Instagram pide media sí o sí y acá la
        # pieza empieza sólo con caption. El workflow de approval no depende
        # de la red, así que el bug se reproduce igual.
        cls.account = SocialAccount.objects.create(
            workspace=cls.ws,
            platform="facebook",
            account_name="Brisas",
            account_handle="brisas",
            connection_status=SocialAccount.ConnectionStatus.CONNECTED,
        )

    def setUp(self):
        self.client.force_login(self.owner)

    def _piece_waiting_client(self):
        post = Post.objects.create(
            workspace=self.ws, author=self.owner, caption="Original"
        )
        PlatformPost.objects.create(
            post=post, social_account=self.account, status="pending_client"
        )
        return post

    def _composer_html(self, post):
        resp = self.client.get(
            reverse("composer:compose_edit", kwargs={"workspace_id": self.ws.id, "post_id": post.id})
        )
        self.assertEqual(resp.status_code, 200)
        return resp.content.decode()

    def test_submit_button_hidden_when_nothing_is_draft(self):
        """La pieza ya se envió: no hay nada que enviar de nuevo."""
        html = self._composer_html(self._piece_waiting_client())
        self.assertNotIn('value="submit_for_approval"', html)

    def test_primary_button_says_save_changes(self):
        html = self._composer_html(self._piece_waiting_client())
        self.assertIn("Guardar cambios", html)
        self.assertNotIn(">Programar<", html)

    def test_schedule_action_in_review_saves_as_proposed_without_transition(self):
        """Tocar 'Guardar cambios' no debe programar ni romper el circuito."""
        post = self._piece_waiting_client()
        url = reverse("composer:save_post_edit", kwargs={"workspace_id": self.ws.id, "post_id": post.id})
        resp = self.client.post(url, {
            "caption": "Editado",
            "selected_accounts": str(self.account.id),
            "action": "schedule",
            "scheduled_date": "2027-02-15",
            "scheduled_time": "15:00",
        }, HTTP_HX_REQUEST="true")

        # No importa el status code exacto — importa que NO devuelva 400
        # con el mensaje de "ya está programada".
        self.assertNotEqual(resp.status_code, 400, resp.content[:300])

        post.refresh_from_db()
        pp = post.platform_posts.get()
        # El estado del hijo no cambió: sigue esperando al cliente.
        self.assertEqual(pp.status, "pending_client")
        # La hora propuesta se guardó.
        self.assertIsNotNone(post.proposed_publish_at)
        # scheduled_at NO se seteó (no se puede programar sin aprobación).
        self.assertIsNone(post.scheduled_at)
        # El caption también.
        self.assertEqual(post.caption, "Editado")
