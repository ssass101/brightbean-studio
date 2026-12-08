"""In-app AI buttons: caption proposals and brand voice from history."""

import json
from types import SimpleNamespace
from unittest import mock

from django.test import override_settings
from django.urls import reverse

from apps.ai_writer import services
from tests.test_member_role_authorization import RoleAuthorizationBase


def _fake_response(payload, stop_reason="end_turn"):
    return SimpleNamespace(
        stop_reason=stop_reason,
        content=[SimpleNamespace(type="text", text=json.dumps(payload))],
    )


def _fake_client(payload, **kw):
    create = mock.Mock(return_value=_fake_response(payload, **kw))
    return SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create))), create


CAPTIONS = {"options": [{"caption": "Hola mundo", "angle": "Directo"}, {"caption": "Otra", "angle": "Emotivo"}]}
VOICE = {
    "tone": "Cercano",
    "audience": "Familias",
    "caption_style": "Cortos",
    "emoji_usage": "Pocos",
    "keywords": ["pan"],
    "hashtags": ["artesanal"],
    "avoid": "Precios",
}


@override_settings(ANTHROPIC_API_KEY="sk-ant-test")
class CaptionsViewTests(RoleAuthorizationBase):
    def _url(self):
        return reverse("ai_writer:captions", kwargs={"workspace_id": self.ws.id})

    def _post(self, body):
        return self.client.post(self._url(), data=json.dumps(body), content_type="application/json")

    def test_returns_options_and_sends_brand_context(self):
        self.ws.brand_tone = "Divertido"
        self.ws.save()
        self._as("editor")
        client, create = _fake_client(CAPTIONS)
        with mock.patch.object(services, "_client", return_value=client):
            r = self._post({"draft": "idea", "instructions": "corto", "platforms": ["Instagram"]})
        assert r.status_code == 200
        assert [o["caption"] for o in r.json()["options"]] == ["Hola mundo", "Otra"]
        kwargs = create.call_args.kwargs
        text = kwargs["messages"][0]["content"][-1]["text"]
        assert "Divertido" in text and "idea" in text and "corto" in text and "Instagram" in text
        assert kwargs["output_config"]["format"]["type"] == "json_schema"

    def test_needs_something_to_start_from(self):
        self._as("editor")
        client, create = _fake_client(CAPTIONS)
        with mock.patch.object(services, "_client", return_value=client):
            r = self._post({})
        assert r.status_code == 502
        create.assert_not_called()

    def test_refusal_is_reported(self):
        self._as("editor")
        client, _ = _fake_client({}, stop_reason="refusal")
        with mock.patch.object(services, "_client", return_value=client):
            r = self._post({"draft": "x"})
        assert r.status_code == 502
        assert "no quiso" in r.json()["error"]

    def test_client_role_cannot_generate(self):
        self._as("client")
        assert self._post({"draft": "x"}).status_code == 403

    @override_settings(ANTHROPIC_API_KEY="")
    def test_not_configured(self):
        self._as("editor")
        r = self._post({"draft": "x"})
        assert r.status_code == 503
        assert "ANTHROPIC_API_KEY" in r.json()["error"]


@override_settings(ANTHROPIC_API_KEY="sk-ant-test")
class BrandVoiceViewTests(RoleAuthorizationBase):
    def _url(self):
        return reverse("ai_writer:brand_voice", kwargs={"workspace_id": self.ws.id})

    def test_proposes_without_saving(self):
        from apps.composer.models import PlatformPost, Post

        for i in range(4):
            post = Post.objects.create(workspace=self.ws, author=self.author, caption=f"Caption {i}")
            PlatformPost.objects.create(post=post, social_account=self.account, status="published")
        self._as("owner")
        client, create = _fake_client(VOICE)
        with mock.patch.object(services, "_client", return_value=client):
            r = self.client.post(self._url())
        assert r.status_code == 200
        proposal = r.json()["proposal"]
        assert proposal["tone"] == "Cercano"
        assert proposal["hashtags"] == ["#artesanal"]
        assert proposal["sample_count"] == 4
        assert "Caption 3" in create.call_args.kwargs["messages"][0]["content"][0]["text"]
        self.ws.refresh_from_db()
        assert self.ws.brand_tone == ""

    def test_too_few_posts(self):
        self._as("owner")
        r = self.client.post(self._url())
        assert r.status_code == 502
        assert "pocas publicaciones" in r.json()["error"]

    def test_editor_cannot(self):
        self._as("editor")
        assert self.client.post(self._url()).status_code == 403


class AiButtonsRenderTests(RoleAuthorizationBase):
    def test_settings_shows_history_button(self):
        self._as("owner")
        r = self.client.get(reverse("workspaces:settings", kwargs={"workspace_id": self.ws.id}))
        assert "Obtener del historial con IA" in r.content.decode()

    def test_composer_shows_ai_button(self):
        post, _ = self._post()
        self._as("owner")
        r = self.client.get(reverse("composer:compose_edit", kwargs={"workspace_id": self.ws.id, "post_id": post.id}))
        assert r.status_code == 200
        assert "Escribir con IA" in r.content.decode()
