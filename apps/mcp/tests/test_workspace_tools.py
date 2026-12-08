"""Workspace switching, brand context, brand voice, draft edits and image
previews over MCP."""

from __future__ import annotations

import base64
import io
import json

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.utils import timezone

from apps.api_keys import services
from apps.mcp.protocol import INVALID_PARAMS
from apps.mcp.tests.test_oauth_auth import _make_user_with_workspace, _mint_oauth_token
from apps.members.models import PERMISSION_KEYS, WorkspaceMembership

MCP_URL = "/api/v1/mcp/"


class _SecureClient(Client):
    def generic(self, method, path, *args, **kwargs):
        kwargs["secure"] = True
        return super().generic(method, path, *args, **kwargs)


def _call(client, name, arguments=None, *, id_=1):
    body = {"jsonrpc": "2.0", "id": id_, "method": "tools/call", "params": {"name": name, "arguments": arguments or {}}}
    r = client.post(MCP_URL, data=json.dumps(body), content_type="application/json")
    return r.json()


def _payload(body):
    assert "result" in body, body
    return json.loads(body["result"]["content"][0]["text"])


def _add_workspace(user, org, name, role=WorkspaceMembership.WorkspaceRole.OWNER, *, archived=False):
    from apps.social_accounts.models import SocialAccount
    from apps.workspaces.models import Workspace

    ws = Workspace.objects.create(name=name, organization=org, is_archived=archived)
    WorkspaceMembership.objects.create(user=user, workspace=ws, workspace_role=role)
    sa = SocialAccount.objects.create(
        workspace=ws,
        platform="instagram",
        account_platform_id=f"ig-{name}",
        account_name=f"IG {name}",
        connection_status="connected",
    )
    return ws, sa


@pytest.fixture
def oauth_setup(db):
    user, ws, sa = _make_user_with_workspace("owner@example.com", WorkspaceMembership.WorkspaceRole.OWNER)
    client = _SecureClient(HTTP_AUTHORIZATION=f"Bearer {_mint_oauth_token(user)}")
    return user, ws, sa, client


def _png_bytes(size=(40, 30), color=(200, 30, 30)):
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, format="PNG")
    return out.getvalue()


# ---------------------------------------------------------------------------
# Workspace switching
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestWorkspaceSwitching:
    def test_list_workspaces_shows_memberships_and_current(self, oauth_setup):
        user, ws, _sa, client = oauth_setup
        other, _ = _add_workspace(user, ws.organization, "Cliente B")
        archived, _ = _add_workspace(user, ws.organization, "Archivado", archived=True)

        data = _payload(_call(client, "list_workspaces"))
        by_id = {w["id"]: w for w in data["workspaces"]}
        expected = {
            str(m.workspace_id) for m in WorkspaceMembership.objects.filter(user=user, workspace__is_archived=False)
        }
        assert set(by_id) == expected
        assert {str(ws.id), str(other.id)} <= set(by_id)
        assert str(archived.id) not in by_id
        assert sum(w["is_current"] for w in data["workspaces"]) == 1
        assert by_id[str(ws.id)]["is_current"] is True
        assert by_id[str(other.id)]["is_current"] is False
        assert data["can_switch"] is True

    def test_list_workspaces_query_filter(self, oauth_setup):
        user, ws, _sa, client = oauth_setup
        _add_workspace(user, ws.organization, "Panadería Sol")
        data = _payload(_call(client, "list_workspaces", {"query": "panad"}))
        assert [w["name"] for w in data["workspaces"]] == ["Panadería Sol"]

    def test_workspace_id_switches_scope(self, oauth_setup):
        user, ws, sa, client = oauth_setup
        other, other_sa = _add_workspace(user, ws.organization, "Cliente B")

        default = _payload(_call(client, "list_accounts"))
        switched = _payload(_call(client, "list_accounts", {"workspace_id": str(other.id)}))
        ids = lambda d: {a["id"] for a in (d["accounts"] if isinstance(d, dict) else d)}  # noqa: E731
        assert ids(default) == {str(sa.id)}
        assert ids(switched) == {str(other_sa.id)}

    def test_create_draft_in_other_workspace(self, oauth_setup):
        from apps.composer.models import Post

        user, ws, _sa, client = oauth_setup
        other, other_sa = _add_workspace(user, ws.organization, "Cliente B")
        body = _call(
            client,
            "create_draft",
            {"workspace_id": str(other.id), "social_account_id": str(other_sa.id), "caption": "hola"},
        )
        post = Post.objects.get(id=_payload(body)["id"])
        assert post.workspace_id == other.id

    def test_switch_uses_that_workspaces_role(self, oauth_setup):
        user, ws, _sa, client = oauth_setup
        other, other_sa = _add_workspace(
            user, ws.organization, "Solo lectura", WorkspaceMembership.WorkspaceRole.CLIENT
        )
        body = _call(
            client,
            "create_draft",
            {"workspace_id": str(other.id), "social_account_id": str(other_sa.id), "caption": "x"},
        )
        assert body["error"]["code"] == INVALID_PARAMS
        assert "create_posts" in body["error"]["message"]

    def test_foreign_and_archived_workspaces_are_not_found(self, oauth_setup):
        user, ws, _sa, client = oauth_setup
        archived, _ = _add_workspace(user, ws.organization, "Arch", archived=True)
        stranger, foreign_ws, _ = _make_user_with_workspace("other@example.com", "owner")
        for target in (archived.id, foreign_ws.id):
            body = _call(client, "list_accounts", {"workspace_id": str(target)})
            assert body["error"]["code"] == INVALID_PARAMS
            assert "workspace not found" in body["error"]["message"]

    def test_invalid_workspace_id(self, oauth_setup):
        *_, client = oauth_setup
        body = _call(client, "list_accounts", {"workspace_id": "nope"})
        assert body["error"]["code"] == INVALID_PARAMS

    def test_tools_list_advertises_workspace_id(self, oauth_setup):
        *_, client = oauth_setup
        r = client.post(
            MCP_URL,
            data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}),
            content_type="application/json",
        )
        tools = {t["name"]: t for t in r.json()["result"]["tools"]}
        assert "workspace_id" in tools["create_draft"]["inputSchema"]["properties"]
        assert "workspace_id" not in tools["list_workspaces"]["inputSchema"]["properties"]

    def test_batch_does_not_leak_switch_to_next_message(self, oauth_setup):
        user, ws, sa, client = oauth_setup
        other, other_sa = _add_workspace(user, ws.organization, "Cliente B")
        batch = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "list_accounts", "arguments": {"workspace_id": str(other.id)}},
            },
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "get_workspace", "arguments": {}}},
        ]
        r = client.post(MCP_URL, data=json.dumps(batch), content_type="application/json")
        second = next(x for x in r.json() if x["id"] == 2)
        assert json.loads(second["result"]["content"][0]["text"])["id"] == str(ws.id)


@pytest.mark.django_db
class TestApiKeyWorkspaceBinding:
    @pytest.fixture
    def key_client(self, oauth_setup):
        user, ws, sa, _ = oauth_setup
        key = services.issue_api_key(
            workspace=ws, social_accounts=[sa], issued_by=user, name="k", permissions=list(PERMISSION_KEYS)
        )
        return user, ws, _SecureClient(HTTP_AUTHORIZATION=f"Bearer {key.plaintext_token}")

    def test_key_can_name_its_own_workspace(self, key_client):
        _user, ws, client = key_client
        assert "result" in _call(client, "list_accounts", {"workspace_id": str(ws.id)})

    def test_key_cannot_switch(self, key_client):
        user, ws, client = key_client
        other, _ = _add_workspace(user, ws.organization, "Cliente B")
        body = _call(client, "list_accounts", {"workspace_id": str(other.id)})
        assert body["error"]["code"] == INVALID_PARAMS

    def test_key_lists_only_its_workspace(self, key_client):
        user, ws, client = key_client
        _add_workspace(user, ws.organization, "Cliente B")
        data = _payload(_call(client, "list_workspaces"))
        assert [w["id"] for w in data["workspaces"]] == [str(ws.id)]
        assert data["can_switch"] is False


# ---------------------------------------------------------------------------
# Brand context + brand voice
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestBrandVoice:
    def test_get_workspace_returns_brand_context(self, oauth_setup):
        _user, ws, sa, client = oauth_setup
        ws.description = "Panadería artesanal"
        ws.default_hashtags = ["#pan"]
        ws.brand_tone = "Cálido"
        ws.save()
        data = _payload(_call(client, "get_workspace"))
        assert data["description"] == "Panadería artesanal"
        assert data["brand_voice"]["tone"] == "Cálido"
        assert data["brand_voice"]["hashtags"] == ["#pan"]
        assert [a["id"] for a in data["social_accounts"]] == [str(sa.id)]

    def test_update_brand_voice_partial(self, oauth_setup):
        _user, ws, _sa, client = oauth_setup
        ws.brand_audience = "Familias"
        ws.save()
        data = _payload(
            _call(
                client,
                "update_brand_voice",
                {"tone": " Divertido ", "keywords": ["masa madre", "masa madre", " "], "hashtags": ["pan", "#rico"]},
            )
        )
        ws.refresh_from_db()
        assert ws.brand_tone == "Divertido"
        assert ws.brand_audience == "Familias"  # untouched
        assert ws.brand_keywords == ["masa madre"]
        assert ws.default_hashtags == ["#pan", "#rico"]
        assert ws.brand_voice_updated_at is not None
        assert data["brand_voice"]["tone"] == "Divertido"

    def test_update_brand_voice_requires_permission(self, oauth_setup):
        user, ws, _sa, client = oauth_setup
        other, _ = _add_workspace(user, ws.organization, "Editor", WorkspaceMembership.WorkspaceRole.EDITOR)
        body = _call(client, "update_brand_voice", {"workspace_id": str(other.id), "tone": "x"})
        assert "manage_workspace_settings" in body["error"]["message"]

    def test_update_brand_voice_needs_a_field(self, oauth_setup):
        *_, client = oauth_setup
        assert _call(client, "update_brand_voice", {})["error"]["code"] == INVALID_PARAMS

    def test_analyze_brand_voice_returns_published_captions(self, oauth_setup):
        from apps.composer.services import create_post

        _user, ws, sa, client = oauth_setup
        published = create_post(workspace=ws, social_account=sa, caption="Publicado 🍞")
        published.platform_posts.update(status="published", published_at=timezone.now())
        create_post(workspace=ws, social_account=sa, caption="Borrador")
        create_post(workspace=ws, social_account=sa, caption="")

        data = _payload(_call(client, "analyze_brand_voice"))
        assert [s["caption"] for s in data["samples"]] == ["Publicado 🍞"]
        assert "update_brand_voice" in data["instructions"]

        with_drafts = _payload(_call(client, "analyze_brand_voice", {"include_drafts": True}))
        assert {s["caption"] for s in with_drafts["samples"]} == {"Publicado 🍞", "Borrador"}

    def test_analyze_brand_voice_without_posts(self, oauth_setup):
        *_, client = oauth_setup
        data = _payload(_call(client, "analyze_brand_voice"))
        assert data["sample_count"] == 0
        assert "describe" in data["instructions"]


# ---------------------------------------------------------------------------
# update_draft
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestUpdateDraft:
    def test_updates_caption_only(self, oauth_setup):
        from apps.composer.services import create_post

        _user, ws, sa, client = oauth_setup
        post = create_post(workspace=ws, social_account=sa, caption="viejo", first_comment="fc")
        data = _payload(_call(client, "update_draft", {"post_id": str(post.id), "caption": "nuevo"}))
        post.refresh_from_db()
        assert post.caption == "nuevo"
        assert post.first_comment == "fc"
        assert data["caption"] == "nuevo"

    def test_rejects_published_post(self, oauth_setup):
        from apps.composer.services import create_post

        _user, ws, sa, client = oauth_setup
        post = create_post(workspace=ws, social_account=sa, caption="x")
        post.platform_posts.update(status="published", published_at=timezone.now())
        body = _call(client, "update_draft", {"post_id": str(post.id), "caption": "y"})
        assert body["error"]["code"] == INVALID_PARAMS
        assert "not editable" in body["error"]["message"]

    def test_needs_a_field(self, oauth_setup):
        from apps.composer.services import create_post

        _user, ws, sa, client = oauth_setup
        post = create_post(workspace=ws, social_account=sa, caption="x")
        assert _call(client, "update_draft", {"post_id": str(post.id)})["error"]["code"] == INVALID_PARAMS

    def test_post_from_other_workspace_not_found(self, oauth_setup):
        from apps.composer.services import create_post

        user, ws, _sa, client = oauth_setup
        other, other_sa = _add_workspace(user, ws.organization, "Cliente B")
        post = create_post(workspace=other, social_account=other_sa, caption="x")
        body = _call(client, "update_draft", {"post_id": str(post.id), "caption": "y"})
        assert "Post not found" in body["error"]["message"]
        ok = _call(client, "update_draft", {"workspace_id": str(other.id), "post_id": str(post.id), "caption": "y"})
        assert _payload(ok)["caption"] == "y"


# ---------------------------------------------------------------------------
# view_media
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestViewMedia:
    def _asset(self, ws, user, **kw):
        from apps.media_library.models import MediaAsset

        defaults = {
            "organization": ws.organization,
            "workspace": ws,
            "uploaded_by": user,
            "file": SimpleUploadedFile("pieza.png", _png_bytes(), content_type="image/png"),
            "filename": "pieza.png",
            "media_type": "image",
            "mime_type": "image/png",
            "file_size": 100,
            "width": 40,
            "height": 30,
        }
        defaults.update(kw)
        return MediaAsset.objects.create(**defaults)

    def test_returns_image_block(self, oauth_setup, settings, tmp_path):
        settings.MEDIA_ROOT = tmp_path
        user, ws, _sa, client = oauth_setup
        asset = self._asset(ws, user)
        body = _call(client, "view_media", {"media_ids": [str(asset.id)]})
        content = body["result"]["content"]
        assert json.loads(content[0]["text"])["id"] == str(asset.id)
        assert content[1]["type"] == "image"
        assert content[1]["mimeType"] == "image/jpeg"
        assert base64.b64decode(content[1]["data"])[:2] == b"\xff\xd8"

    def test_unknown_and_foreign_ids(self, oauth_setup, settings, tmp_path):
        settings.MEDIA_ROOT = tmp_path
        user, ws, _sa, client = oauth_setup
        stranger, foreign_ws, _ = _make_user_with_workspace("other@example.com", "owner")
        foreign = self._asset(foreign_ws, stranger)
        body = _call(client, "view_media", {"media_ids": [str(foreign.id)]})
        content = body["result"]["content"]
        assert len(content) == 1
        assert "not found" in content[0]["text"]

    def test_video_without_thumbnail_has_no_image(self, oauth_setup, settings, tmp_path):
        settings.MEDIA_ROOT = tmp_path
        user, ws, _sa, client = oauth_setup
        asset = self._asset(
            ws,
            user,
            file=SimpleUploadedFile("clip.mp4", b"\x00" * 10, content_type="video/mp4"),
            filename="clip.mp4",
            media_type="video",
            mime_type="video/mp4",
        )
        content = _call(client, "view_media", {"media_ids": [str(asset.id)]})["result"]["content"]
        assert len(content) == 1
        assert "no preview" in json.loads(content[0]["text"])["note"]
