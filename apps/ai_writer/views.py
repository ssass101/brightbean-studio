"""JSON endpoints behind the in-app AI buttons."""

from __future__ import annotations

import json
import logging

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import JsonResponse
from django.views.decorators.http import require_POST

from apps.members.decorators import require_permission
from apps.members.models import WorkspaceMembership

from . import services

LOG = logging.getLogger(__name__)


def _body(request) -> dict:
    try:
        data = json.loads(request.body or b"{}")
    except (ValueError, UnicodeDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _error(message: str, status: int = 400) -> JsonResponse:
    return JsonResponse({"error": message}, status=status)


@login_required
@require_POST
@require_permission("create_posts")
def captions(request, workspace_id):
    from apps.media_library.models import MediaAsset

    workspace = request.workspace_membership.workspace
    data = _body(request)
    media_ids = [m for m in (data.get("media_ids") or []) if isinstance(m, str)][: services.MAX_IMAGES]
    assets = []
    if media_ids:
        found = {
            str(a.id): a
            for a in MediaAsset.objects.for_workspace_with_shared(
                workspace_id=workspace.id, organization_id=workspace.organization_id
            ).filter(id__in=media_ids)
        }
        assets = [found[m] for m in media_ids if m in found]
    platforms = [p for p in (data.get("platforms") or []) if isinstance(p, str)][:10]
    try:
        result = services.generate_captions(
            workspace=workspace,
            draft=str(data.get("draft") or "")[:10_000],
            instructions=str(data.get("instructions") or "")[:1000],
            platforms=platforms,
            assets=assets,
        )
    except services.AiNotConfiguredError as exc:
        return _error(str(exc), 503)
    except services.AiUnavailableError as exc:
        return _error(str(exc), 502)
    return JsonResponse(
        {
            "options": [{"caption": o.caption, "angle": o.angle} for o in result.options],
            "seen": result.seen,
            "media_seen": result.media_seen,
        }
    )


@login_required
@require_POST
def brand_voice(request, workspace_id):
    membership = request.workspace_membership
    if membership is None:
        raise PermissionDenied
    can_edit = membership.workspace_role in (
        WorkspaceMembership.WorkspaceRole.OWNER,
        WorkspaceMembership.WorkspaceRole.MANAGER,
    ) or membership.effective_permissions.get("manage_workspace_settings", False)
    if not can_edit:
        raise PermissionDenied("You do not have permission to change workspace settings.")
    try:
        proposal = services.propose_brand_voice(membership.workspace)
    except services.AiNotConfiguredError as exc:
        return _error(str(exc), 503)
    except services.AiUnavailableError as exc:
        return _error(str(exc), 502)
    return JsonResponse({"proposal": proposal})


@login_required
@require_POST
@require_permission("create_posts")
def ideas(request, workspace_id):
    """Propose post ideas from past captions and add them to the first board column."""
    from django.db import transaction

    from apps.common.validators import parse_and_truncate_tag_string
    from apps.composer.models import Idea, IdeaGroup
    from apps.composer.views import _idea_columns, _sync_tags_to_model

    workspace = request.workspace_membership.workspace
    data = _body(request)
    existing = list(
        Idea.objects.for_workspace(workspace.id).order_by("-created_at").values_list("title", flat=True)[:60]
    )
    try:
        result = services.propose_ideas(
            workspace, instructions=str(data.get("instructions") or "")[:1000], existing_titles=existing
        )
    except services.AiNotConfiguredError as exc:
        return _error(str(exc), 503)
    except services.AiUnavailableError as exc:
        return _error(str(exc), 502)

    group = IdeaGroup.objects.for_workspace(workspace.id).order_by("position", "created_at").first()
    if group is None:
        _idea_columns(workspace)  # creates the default columns
        group = IdeaGroup.objects.for_workspace(workspace.id).order_by("position", "created_at").first()
    all_tags = set()
    with transaction.atomic():
        # Reverse so the first idea ends up on top (same position, newest first).
        for item in reversed(result.ideas):
            tags = parse_and_truncate_tag_string(item["pillar"].replace(",", " "))
            all_tags.update(tags)
            Idea.objects.create(
                workspace=workspace,
                author=request.user,
                title=item["title"],
                description=item["description"],
                tags=tags,
                group=group,
                status=Idea.Status.UNASSIGNED,
                position=0,
            )
    _sync_tags_to_model(workspace, sorted(all_tags))
    return JsonResponse(
        {
            "created": len(result.ideas),
            "group": group.name if group else "",
            "pillars": result.pillars,
            "missing_pillars": result.missing_pillars,
            "sample_count": result.sample_count,
            "tags": sorted(all_tags),
        }
    )
