"""In-app AI buttons: caption proposals and brand voice from history."""

import json
import shutil
from types import SimpleNamespace
from unittest import mock

import pytest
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

    def test_video_goes_in_as_frames_and_reports_what_it_saw(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        from apps.media_library.models import MediaAsset

        video = MediaAsset.objects.create(
            organization=self.ws.organization,
            workspace=self.ws,
            uploaded_by=self.author,
            file=SimpleUploadedFile("reel.mp4", b"x", content_type="video/mp4"),
            filename="reel.mp4",
            media_type="video",
            mime_type="video/mp4",
            file_size=1,
        )
        self._as("editor")
        client, create = _fake_client({**CAPTIONS, "seen": "Una taza de cerámica verde"})
        with (
            mock.patch.object(services, "_client", return_value=client),
            mock.patch.object(services, "_video_frames", return_value=[b"a", b"b", b"c"]),
        ):
            r = self._post({"instructions": "elproducto", "media_ids": [str(video.id)]})
        assert r.status_code == 200
        assert r.json()["seen"] == "Una taza de cerámica verde"
        assert r.json()["media_seen"] == 1
        blocks = create.call_args.kwargs["messages"][0]["content"]
        assert sum(b["type"] == "image" for b in blocks) == 3
        assert "video" in blocks[0]["text"]

    def test_instructions_alone_are_not_enough(self):
        self._as("editor")
        client, create = _fake_client(CAPTIONS)
        with mock.patch.object(services, "_client", return_value=client):
            r = self._post({"instructions": "elproducto"})
        assert r.status_code == 502
        assert "imagen o el video" in r.json()["error"]
        create.assert_not_called()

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


IDEAS = {
    "pillars": [{"name": "Recetas", "description": "Recetas con sus productos"}],
    "missing_pillars": [{"name": "Detrás de escena", "why": "Nunca muestra el taller"}],
    "ideas": [
        {"title": "Reel: pan de masa madre", "description": "Paso a paso.", "pillar": "Recetas", "new_pillar": False},
        {"title": "Un día en el taller", "description": "Historias.", "pillar": "Detrás de escena", "new_pillar": True},
    ],
}


@override_settings(ANTHROPIC_API_KEY="sk-ant-test")
class IdeasViewTests(RoleAuthorizationBase):
    def _url(self):
        return reverse("ai_writer:ideas", kwargs={"workspace_id": self.ws.id})

    def _seed_posts(self, n=4):
        from apps.composer.models import PlatformPost, Post

        for i in range(n):
            post = Post.objects.create(workspace=self.ws, author=self.author, caption=f"Caption {i}")
            PlatformPost.objects.create(post=post, social_account=self.account, status="published")

    def test_adds_ideas_to_first_column_with_pillar_tags(self):
        from apps.composer.models import Idea, IdeaGroup, Tag

        self._seed_posts()
        first = IdeaGroup.objects.create(workspace=self.ws, name="Sin asignar", position=0)
        IdeaGroup.objects.create(workspace=self.ws, name="Por hacer", position=1)
        Idea.objects.create(workspace=self.ws, title="Idea vieja", group=first)
        self._as("editor")
        client, create = _fake_client(IDEAS)
        with mock.patch.object(services, "_client", return_value=client):
            r = self.client.post(
                self._url(), data=json.dumps({"instructions": "Navidad"}), content_type="application/json"
            )
        assert r.status_code == 200
        body = r.json()
        assert body["created"] == 2 and body["group"] == "Sin asignar"
        assert body["missing_pillars"][0]["name"] == "Detrás de escena"
        text = create.call_args.kwargs["messages"][0]["content"][0]["text"]
        assert "Caption 3" in text and "Idea vieja" in text and "Navidad" in text
        new = list(Idea.objects.filter(group=first).exclude(title="Idea vieja").order_by("position", "-created_at"))
        assert [i.title for i in new] == ["Reel: pan de masa madre", "Un día en el taller"]
        assert new[0].tags == ["Recetas"]
        assert set(Tag.objects.filter(workspace=self.ws).values_list("name", flat=True)) >= {
            "Recetas",
            "Detrás de escena",
        }

    def test_creates_default_columns_if_missing(self):
        from apps.composer.models import Idea

        self._seed_posts()
        self._as("owner")
        client, _ = _fake_client(IDEAS)
        with mock.patch.object(services, "_client", return_value=client):
            r = self.client.post(self._url(), data="{}", content_type="application/json")
        assert r.status_code == 200
        assert r.json()["group"] == "Sin asignar"
        assert Idea.objects.filter(workspace=self.ws, group__name="Sin asignar", title="Un día en el taller").exists()

    def test_too_few_posts_and_no_brand(self):
        self._as("editor")
        r = self.client.post(self._url(), data="{}", content_type="application/json")
        assert r.status_code == 502
        assert "pocas publicaciones" in r.json()["error"]

    def test_client_role_cannot_generate(self):
        self._as("client")
        assert self.client.post(self._url(), data="{}", content_type="application/json").status_code == 403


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

    def test_ideas_board_shows_ai_button(self):
        self._as("owner")
        r = self.client.get(reverse("composer:create_landing", kwargs={"workspace_id": self.ws.id}))
        assert r.status_code == 200
        assert "Generar ideas con IA" in r.content.decode()


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
@pytest.mark.django_db
def test_video_frames_are_extracted(settings, tmp_path):
    import subprocess

    from django.core.files.base import ContentFile

    from apps.media_library.models import MediaAsset
    from tests.test_member_role_authorization import _user

    settings.MEDIA_ROOT = tmp_path
    src = tmp_path / "src.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=320x240:rate=10",
            "-t",
            "2",
            "-pix_fmt",
            "yuv420p",
            "-y",
            str(src),
        ],
        check=True,
    )
    user = _user("v@x.test")
    from apps.workspaces.models import Workspace

    ws = Workspace.objects.filter(memberships__user=user).first()
    asset = MediaAsset(
        organization=ws.organization,
        workspace=ws,
        uploaded_by=user,
        filename="reel.mp4",
        media_type="video",
        mime_type="video/mp4",
        file_size=src.stat().st_size,
    )
    asset.file.save("reel.mp4", ContentFile(src.read_bytes()), save=True)
    frames = services._video_frames(asset, count=3)
    assert len(frames) == 3 and all(f[:2] == b"\xff\xd8" for f in frames)
