"""Videos sent from the browser straight to the bucket, then finalized in the app."""

from datetime import timedelta

import pytest
from background_task.models import Task
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.composer.models import Post
from apps.media_library import storage as ml_storage
from apps.media_library import views as ml_views
from apps.media_library.models import MediaAsset, PendingUpload
from apps.members.models import OrgMembership, WorkspaceMembership
from apps.organizations.models import Organization
from apps.workspaces.models import Workspace

pytestmark = pytest.mark.django_db

MP4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
SIZE = 5_000_000


def make_user(org, workspace, email):
    user = User.objects.create_user(email=email, password="pw", tos_accepted_at=timezone.now())
    OrgMembership.objects.create(user=user, organization=org, org_role=OrgMembership.OrgRole.OWNER)
    WorkspaceMembership.objects.create(
        user=user, workspace=workspace, workspace_role=WorkspaceMembership.WorkspaceRole.OWNER
    )
    return user


@pytest.fixture
def workspace():
    org = Organization.objects.create(name="Org")
    return Workspace.objects.create(organization=org, name="WS")


@pytest.fixture
def user(workspace):
    return make_user(workspace.organization, workspace, "owner@example.com")


@pytest.fixture
def web(client, user):
    client.force_login(user)
    return client


@pytest.fixture
def bucket(monkeypatch):
    """A bucket holding one well-formed video under whatever key is asked for."""
    state = {"size": SIZE, "head": MP4, "deleted": [], "signed": []}

    def presign_put(key, **kwargs):
        state["signed"].append((key, kwargs))
        return {"method": "PUT", "url": f"https://bucket.example/{key}", "headers": {"Content-Type": "video/mp4"}}

    monkeypatch.setattr(ml_views, "is_s3_backend", lambda: True)
    monkeypatch.setattr(ml_storage, "presign_put", presign_put)
    monkeypatch.setattr(ml_storage, "head_object_size", lambda key: state["size"])
    monkeypatch.setattr(ml_storage, "read_object_head_bytes", lambda key, n=32: state["head"])
    monkeypatch.setattr(ml_storage, "delete_object", state["deleted"].append)
    return state


def start(web, workspace, filename="clip.mp4", size=SIZE):
    url = reverse("media_library:direct_upload_start", kwargs={"workspace_id": workspace.id})
    return web.post(url, {"filename": filename, "size": size})


def finalize(web, workspace, upload_id, route="composer:upload_media"):
    return web.post(reverse(route, kwargs={"workspace_id": workspace.id}), {"upload_id": upload_id})


def test_without_a_bucket_the_browser_is_told_to_use_the_app(web, workspace):
    assert start(web, workspace).json() == {"direct": False}
    assert not PendingUpload.objects.exists()


def test_start_signs_the_declared_size_and_outlives_the_hourly_sweep(web, workspace, bucket):
    body = start(web, workspace, filename="CLIP.MOV").json()
    pending = PendingUpload.objects.get(id=body["upload_id"])
    key, signed = bucket["signed"][0]
    assert body["direct"] is True
    assert key == pending.storage_key
    assert signed["size"] == SIZE
    assert signed["content_type"] == "video/quicktime"
    assert pending.expires_at > timezone.now() + timedelta(hours=2)


@pytest.mark.parametrize(
    ("filename", "size"),
    [("page.html", 10), ("photo.jpg", 10), ("clip", 10), ("clip.mp4", 0), ("clip.mp4", 2 * 1024**3), ("clip.mp4", "x")],
)
def test_start_refuses_what_could_never_be_stored(web, workspace, bucket, filename, size):
    assert start(web, workspace, filename, size).status_code == 400
    assert not bucket["signed"]


@pytest.mark.parametrize("route", ["composer:upload_media", "composer:idea_upload_media", "media_library:upload"])
def test_every_upload_route_finalizes_and_queues_processing(web, workspace, bucket, route):
    upload_id = start(web, workspace).json()["upload_id"]
    response = finalize(web, workspace, upload_id, route)
    assert response.status_code == 200
    asset = MediaAsset.objects.get()
    assert (asset.filename, asset.file_size, asset.media_type) == ("clip.mp4", SIZE, "video")
    assert asset.file.name == PendingUpload.objects.get().storage_key
    assert Task.objects.filter(task_name="apps.media_library.tasks.process_media_asset").count() == 1


def test_finalize_attaches_to_an_existing_post(web, workspace, user, bucket):
    post = Post.objects.create(workspace=workspace, author=user, caption="hi")
    upload_id = start(web, workspace).json()["upload_id"]
    url = reverse("composer:upload_media_post", kwargs={"workspace_id": workspace.id, "post_id": post.id})
    assert web.post(url, {"upload_id": upload_id}).status_code == 200
    assert post.media_attachments.get().media_asset == MediaAsset.objects.get()


def test_an_upload_is_consumed_once(web, workspace, bucket):
    upload_id = start(web, workspace).json()["upload_id"]
    assert finalize(web, workspace, upload_id).status_code == 200
    assert finalize(web, workspace, upload_id).status_code == 400
    assert MediaAsset.objects.count() == 1


def test_another_member_cannot_finalize_it(web, client, workspace, bucket):
    upload_id = start(web, workspace).json()["upload_id"]
    client.force_login(make_user(workspace.organization, workspace, "other@example.com"))
    assert finalize(client, workspace, upload_id).status_code == 400
    assert not MediaAsset.objects.exists()


@pytest.mark.parametrize("route", ["composer:upload_media", "media_library:upload"])
def test_disguised_content_is_refused_and_deleted(web, workspace, bucket, route):
    bucket["head"] = b"<html><body>not a video</body></html>"
    upload_id = start(web, workspace).json()["upload_id"]
    assert finalize(web, workspace, upload_id, route).status_code == 400
    assert bucket["deleted"] == [PendingUpload.objects.get().storage_key]
    assert not MediaAsset.objects.exists()


@pytest.mark.parametrize("upload_id", ["not-a-uuid", "00000000-0000-0000-0000-000000000000"])
def test_unknown_upload_id_is_a_400(web, workspace, bucket, upload_id):
    assert finalize(web, workspace, upload_id).status_code == 400


def test_missing_object_and_expired_upload_are_refused(web, workspace, bucket):
    upload_id = start(web, workspace).json()["upload_id"]
    bucket["size"] = None
    assert finalize(web, workspace, upload_id).status_code == 400
    bucket["size"] = SIZE
    PendingUpload.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    assert finalize(web, workspace, upload_id).status_code == 400
    assert not MediaAsset.objects.exists()
