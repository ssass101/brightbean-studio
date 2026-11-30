"""The magic link must survive a real browser POST behind Railway's proxy.

A client hit "Prohibido (403) — La verificación CSRF falló" opening the portal
from her email. Production had no CSRF_TRUSTED_ORIGINS, so the only accepted
Origin was the one Django infers from the request — and that depends on the
proxy forwarding X-Forwarded-Proto on every path.

These run under the production settings on purpose: the bug only exists there.
"""

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, modify_settings, override_settings
from django.urls import reverse

from apps.client_portal.models import MagicLinkToken
from apps.members.models import WorkspaceMembership
from apps.organizations.models import Organization
from apps.workspaces.models import Workspace

User = get_user_model()

HOST = "sm.canvasde.com"

# What production sets, reproduced here so the test fails if any of it is
# dropped. SECURE_SSL_REDIRECT stays off: it would turn every request into a
# 301 and hide what is being tested.
PROD_CSRF = dict(
    ALLOWED_HOSTS=[HOST],
    CSRF_TRUSTED_ORIGINS=[f"https://{HOST}"],
    CSRF_COOKIE_SECURE=True,
    CSRF_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=True,
    SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO", "https"),
    CSRF_FAILURE_VIEW="apps.client_portal.views.csrf_failure",
)


@override_settings(**PROD_CSRF)
@modify_settings(MIDDLEWARE={"remove": ["django.middleware.security.SecurityMiddleware"]})
class MagicLinkCsrfTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.org = Organization.objects.create(name="Canvas")
        cls.ws = Workspace.objects.create(name="Brisas Eventos", organization=cls.org)
        cls.client_user = User.objects.create_user(email="cliente@brisas.test", password="x")
        WorkspaceMembership.objects.create(
            user=cls.client_user, workspace=cls.ws,
            workspace_role=WorkspaceMembership.WorkspaceRole.CLIENT,
        )

    def _fresh_token(self):
        return MagicLinkToken.objects.create(user=self.client_user, workspace=self.ws).token

    def _browser(self):
        """A client that checks CSRF, like a real browser does."""
        return Client(enforce_csrf_checks=True, headers={"host": HOST})

    def _secure(self, **extra):
        """Headers a browser + Railway's proxy would send."""
        return {
            "secure": True,
            "HTTP_X_FORWARDED_PROTO": "https",
            "HTTP_ORIGIN": f"https://{HOST}",
            "HTTP_REFERER": f"https://{HOST}/portal/",
            **extra,
        }

    def test_client_can_enter_the_portal_from_the_emailed_link(self):
        token = self._fresh_token()
        browser = self._browser()
        url = reverse("client_portal:magic_link_entry", kwargs={"token": token})

        # 1. Opening the link renders the confirm page and sets the CSRF cookie.
        page = browser.get(url, **self._secure())
        self.assertEqual(page.status_code, 200)
        self.assertIn("csrftoken", browser.cookies)

        # 2. Pressing the button posts it back. This is what was 403-ing.
        resp = browser.post(
            url,
            {"csrfmiddlewaretoken": browser.cookies["csrftoken"].value},
            **self._secure(),
        )
        self.assertEqual(resp.status_code, 302, "El POST del magic link fue rechazado")
        self.assertEqual(resp["Location"], reverse("client_portal:dashboard"))

    def test_origin_is_accepted_even_if_the_proxy_drops_the_scheme_header(self):
        """The failure mode that bit us.

        Without X-Forwarded-Proto, Django builds its own origin as
        http://host, which no longer matches the browser's https Origin.
        CSRF_TRUSTED_ORIGINS is what keeps the POST alive.
        """
        token = self._fresh_token()
        browser = self._browser()
        url = reverse("client_portal:magic_link_entry", kwargs={"token": token})

        browser.get(url, **self._secure())
        resp = browser.post(
            url,
            {"csrfmiddlewaretoken": browser.cookies["csrftoken"].value},
            # Sin secure ni X-Forwarded-Proto: Django cree que la conexión es
            # http y arma su origen como http://host, que ya no coincide con
            # el Origin https que manda el navegador. Es exactamente lo que
            # pasa cuando el proxy no reenvía el header.
            HTTP_ORIGIN=f"https://{HOST}",
        )
        self.assertEqual(
            resp.status_code, 302,
            "Sin CSRF_TRUSTED_ORIGINS, un Origin https contra un request que "
            "Django ve como http se rechaza con 403.",
        )

    def test_a_rejected_post_shows_our_page_and_not_djangos(self):
        token = self._fresh_token()
        browser = self._browser()
        url = reverse("client_portal:magic_link_entry", kwargs={"token": token})
        browser.get(url, **self._secure())

        resp = browser.post(url, {"csrfmiddlewaretoken": "no-es-el-token"}, **self._secure())

        self.assertEqual(resp.status_code, 403)
        body = resp.content.decode()
        self.assertIn("No pudimos abrir tu sesión", body)
        self.assertIn("Volvé a tu correo", body)
        # Nada de jerga ni del 403 pelado de Django.
        self.assertNotIn("CSRF", body)
