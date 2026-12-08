"""MCP tools for workspaces (clients/brands), brand voice, draft edits and
image previews.

These sit beside ``apps.mcp.handlers`` and follow the same rules: every
handler reads the caller from ``context`` (already re-scoped by the
transport when the call names a ``workspace_id``), re-checks permissions
the way the web UI and REST do, and returns MCP content blocks.
"""

from __future__ import annotations

import base64
import io
import json
import logging
from typing import Any

from django.db.models import Q
from django.utils import timezone
from ninja.errors import HttpError
from pydantic import ValidationError

from apps.mcp.handlers import (
    _get_post_for_key,
    _require_perm,
    _serialize_media,
    _serialize_post,
    _visible_media_qs,
    _visible_posts_qs,
    _wrap_text,
)
from apps.mcp.protocol import INVALID_PARAMS, JsonRpcError
from apps.mcp.tools import Tool, register_tool

LOG = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _workspace_icon_url(workspace) -> str | None:
    if not workspace.icon:
        return None
    try:
        return workspace.icon.url
    except Exception:  # storage misconfiguration must not break the tool
        return None


def _serialize_workspace_summary(workspace, *, role: str | None, is_current: bool) -> dict:
    return {
        "id": str(workspace.id),
        "name": workspace.name,
        "description": workspace.description,
        "role": role,
        "is_current": is_current,
        "icon_url": _workspace_icon_url(workspace),
    }


# ---------------------------------------------------------------------------
# Tool: list_workspaces
# ---------------------------------------------------------------------------


def _list_workspaces(args: dict, context: dict[str, Any]) -> dict:
    from apps.members.models import WorkspaceMembership

    actor = context["api_key"]
    current_id = str(actor.workspace_id)
    if not getattr(actor, "is_oauth", False):
        # A bb_studio_ key is bound to one workspace; that's all it can see.
        ws = actor.workspace
        return _wrap_text(
            {"workspaces": [_serialize_workspace_summary(ws, role=None, is_current=True)], "can_switch": False}
        )

    memberships = (
        WorkspaceMembership.objects.select_related("workspace")
        .filter(user_id=actor.issued_by_id, workspace__is_archived=False)
        .order_by("workspace__name")
    )
    query = (args.get("query") or "").strip().lower()
    items = []
    for m in memberships:
        if query and query not in m.workspace.name.lower():
            continue
        items.append(
            _serialize_workspace_summary(
                m.workspace, role=m.workspace_role, is_current=str(m.workspace_id) == current_id
            )
        )
    return _wrap_text({"workspaces": items, "can_switch": True})


register_tool(
    Tool(
        name="list_workspaces",
        description=(
            "List the workspaces (one per client/brand) this connection can act on. "
            "Pass a workspace's id as workspace_id to any other tool to work on that client; "
            "without it, tools use the workspace marked is_current (the one last opened in the web app)."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Optional case-insensitive filter on the name."},
            },
            "additionalProperties": False,
        },
        handler=_list_workspaces,
        read_only=True,
        workspace_scoped=False,
    )
)


# ---------------------------------------------------------------------------
# Tool: get_workspace — brand context
# ---------------------------------------------------------------------------


def _get_workspace(args: dict, context: dict[str, Any]) -> dict:
    workspace = context["api_key"].workspace
    accounts = [
        {
            "id": str(sa.id),
            "platform": sa.platform,
            "account_name": sa.account_name,
            "connection_status": sa.connection_status,
        }
        for sa in context["api_key"].social_accounts.all()
    ]
    return _wrap_text(
        {
            "id": str(workspace.id),
            "name": workspace.name,
            "description": workspace.description,
            "timezone": workspace.effective_timezone,
            "primary_color": workspace.primary_color,
            "secondary_color": workspace.secondary_color,
            "default_hashtags": list(workspace.default_hashtags or []),
            "default_first_comment": workspace.default_first_comment,
            "approval_workflow_mode": workspace.approval_workflow_mode,
            "icon_url": _workspace_icon_url(workspace),
            "brand_voice": workspace.brand_voice,
            "social_accounts": accounts,
        }
    )


register_tool(
    Tool(
        name="get_workspace",
        description=(
            "Get a workspace's brand context: description, timezone, brand colors, default hashtags "
            "and first comment, approval mode, connected accounts and the brand voice profile "
            "(tone, audience, caption style, emoji usage, keywords, things to avoid). "
            "Read this before writing captions so they match the client's voice. "
            "If brand_voice is empty, offer to build it with analyze_brand_voice."
        ),
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
        handler=_get_workspace,
        read_only=True,
    )
)


# ---------------------------------------------------------------------------
# Tool: update_draft
# ---------------------------------------------------------------------------

_UPDATE_FIELDS = ("caption", "title", "first_comment", "internal_notes", "media_asset_ids", "proposed_publish_at")


def _update_draft(args: dict, context: dict[str, Any]) -> dict:
    from apps.api.routers.posts import apply_post_update
    from apps.api.schemas import UpdatePostRequest

    _require_perm(context, "create_posts")
    post = _get_post_for_key(context["api_key"], args.get("post_id"))
    fields = {k: args[k] for k in _UPDATE_FIELDS if k in args}
    if not fields:
        raise JsonRpcError(INVALID_PARAMS, "Nothing to update: pass at least one field")
    try:
        payload = UpdatePostRequest(**fields)
    except ValidationError as exc:
        raise JsonRpcError(INVALID_PARAMS, f"Invalid arguments: {exc.errors()[0].get('msg', exc)}") from exc
    try:
        post = apply_post_update(context["request"], post, payload)
    except HttpError as exc:
        raise JsonRpcError(INVALID_PARAMS, str(exc.message)) from exc
    return _wrap_text(_serialize_post(post, context))


register_tool(
    Tool(
        name="update_draft",
        description=(
            "Edit an existing post that is still editable (draft, or scheduled but not yet published): "
            "caption, title, first comment, internal notes, attached media or proposed publish time. "
            "Only the fields you pass change. media_asset_ids replaces the whole attachment list, in order."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "post_id": {"type": "string", "format": "uuid"},
                "caption": {"type": "string", "maxLength": 10000},
                "title": {"type": "string", "maxLength": 255},
                "first_comment": {"type": "string", "maxLength": 10000},
                "internal_notes": {
                    "type": "string",
                    "maxLength": 10000,
                    "description": "Private team-only note. Never published.",
                },
                "media_asset_ids": {
                    "type": "array",
                    "items": {"type": "string", "format": "uuid"},
                    "description": "Replaces the attached media with these assets, in this order.",
                },
                "proposed_publish_at": {
                    "type": "string",
                    "description": "ISO-8601 UTC suggested publish time for a draft. Never queues it.",
                },
            },
            "required": ["post_id"],
            "additionalProperties": False,
        },
        handler=_update_draft,
    )
)


# ---------------------------------------------------------------------------
# Tool: view_media — the image itself, so the assistant can look at it
# ---------------------------------------------------------------------------

# Long edge Claude's vision models work at best; larger images are
# downscaled by the client anyway, so sending more only costs bandwidth.
_PREVIEW_MAX_EDGE = 1568
# Don't pull huge originals into the web worker's memory for a preview.
_PREVIEW_MAX_SOURCE_BYTES = 40 * 1024 * 1024


def _render_preview(field_file) -> tuple[str, str]:
    """Read an image from storage and return (base64 JPEG, mime type)."""
    from PIL import Image, ImageOps

    with field_file.open("rb") as fh:
        img = Image.open(fh)
        img = ImageOps.exif_transpose(img)
        img.thumbnail((_PREVIEW_MAX_EDGE, _PREVIEW_MAX_EDGE))
        if img.mode not in ("RGB", "L"):
            background = Image.new("RGB", img.size, (255, 255, 255))
            rgba = img.convert("RGBA")
            background.paste(rgba, mask=rgba.split()[-1])
            img = background
        out = io.BytesIO()
        img.convert("RGB").save(out, format="JPEG", quality=85)
    return base64.b64encode(out.getvalue()).decode("ascii"), "image/jpeg"


def _view_media(args: dict, context: dict[str, Any]) -> dict:
    from apps.media_library.models import MediaAsset

    media_ids = args.get("media_ids") or []
    if not media_ids:
        raise JsonRpcError(INVALID_PARAMS, "media_ids must list at least one id")
    qs = _visible_media_qs(context["api_key"])
    assets = {str(a.id): a for a in qs.filter(id__in=media_ids)}

    content: list[dict] = []
    for mid in media_ids:
        asset = assets.get(mid)
        if asset is None:
            content.append({"type": "text", "text": f"{mid}: media asset not found"})
            continue
        meta = _serialize_media(asset)
        source = None
        is_thumbnail = False
        note = ""
        if asset.media_type in (MediaAsset.MediaType.IMAGE, MediaAsset.MediaType.GIF) and asset.file:
            if asset.file_size and asset.file_size > _PREVIEW_MAX_SOURCE_BYTES:
                if asset.thumbnail:
                    source, is_thumbnail = asset.thumbnail, True
                else:
                    note = "image too large to preview"
            else:
                source = asset.file
        elif asset.thumbnail:
            # Videos (and anything else with a poster frame): show the thumbnail.
            source, is_thumbnail = asset.thumbnail, True
        if source is None and not note:
            note = "no preview available for this media type"
        info = {
            "id": meta["id"],
            "filename": meta["filename"],
            "media_type": meta["media_type"],
            "width": meta["width"],
            "height": meta["height"],
            "alt_text": meta["alt_text"],
            "title": meta["title"],
            "tags": meta["tags"],
            "preview": "thumbnail" if is_thumbnail else ("full image" if source is not None else None),
            "note": note or None,
        }
        content.append({"type": "text", "text": json.dumps(info, default=str)})
        if source is None:
            continue
        try:
            data, mime = _render_preview(source)
        except Exception:
            LOG.warning("view_media: could not render preview for asset %s", asset.id, exc_info=True)
            content.append({"type": "text", "text": f"{mid}: could not load the image"})
            continue
        content.append({"type": "image", "data": data, "mimeType": mime})
    return {"content": content, "isError": False}


register_tool(
    Tool(
        name="view_media",
        description=(
            "Look at media from the library: returns each image (or a video's thumbnail) as an image "
            "you can see, downscaled to 1568px, plus its metadata. Use it to write captions or alt text "
            "from what the piece actually shows. Accepts up to 5 ids (see search_media or a post's media)."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "media_ids": {
                    "type": "array",
                    "items": {"type": "string", "format": "uuid"},
                    "minItems": 1,
                    "maxItems": 5,
                },
            },
            "required": ["media_ids"],
            "additionalProperties": False,
        },
        handler=_view_media,
        read_only=True,
    )
)


# ---------------------------------------------------------------------------
# Tool: analyze_brand_voice — past captions for the assistant to study
# ---------------------------------------------------------------------------

_BRAND_VOICE_INSTRUCTIONS = (
    "Study these captions and propose a brand voice profile with: tone, audience, caption_style "
    "(length, structure, line breaks, calls to action), emoji_usage, keywords (recurring words or "
    "phrases), hashtags (the ones used most) and avoid (what this brand never does). "
    "Show the proposal to the user and let them edit it. Save it with update_brand_voice only "
    "after they confirm."
)


def _analyze_brand_voice(args: dict, context: dict[str, Any]) -> dict:
    api_key = context["api_key"]
    limit = int(args.get("limit") or 30)
    qs = (
        _visible_posts_qs(api_key)
        .exclude(caption="")
        .prefetch_related("platform_posts__social_account")
        .order_by("-created_at")
    )
    if not args.get("include_drafts"):
        qs = qs.filter(Q(platform_posts__status="published")).distinct()
    posts = list(qs[:limit])
    samples = []
    for post in posts:
        pps = list(post.platform_posts.all())
        samples.append(
            {
                "post_id": str(post.id),
                "caption": post.caption,
                "first_comment": post.first_comment or None,
                "platforms": sorted({pp.social_account.platform for pp in pps}),
                "status": post.status,
                "published_at": post.published_at.isoformat() if post.published_at else None,
            }
        )
    workspace = api_key.workspace
    return _wrap_text(
        {
            "workspace": {"id": str(workspace.id), "name": workspace.name, "description": workspace.description},
            "current_brand_voice": workspace.brand_voice,
            "sample_count": len(samples),
            "samples": samples,
            "instructions": _BRAND_VOICE_INSTRUCTIONS
            if samples
            else "No captions to analyze yet. Ask the user to describe the brand's voice instead, "
            "then save it with update_brand_voice.",
        }
    )


register_tool(
    Tool(
        name="analyze_brand_voice",
        description=(
            "Start building a client's brand voice profile: returns the workspace's recent captions "
            "(published ones by default) and its current profile, for you to study and propose a "
            "profile (tone, audience, caption style, emojis, keywords, hashtags, things to avoid). "
            "Show the proposal to the user to edit, then save it with update_brand_voice."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 30},
                "include_drafts": {
                    "type": "boolean",
                    "default": False,
                    "description": "Also include drafts and scheduled posts, not just published ones.",
                },
            },
            "additionalProperties": False,
        },
        handler=_analyze_brand_voice,
        read_only=True,
    )
)


# ---------------------------------------------------------------------------
# Tool: update_brand_voice
# ---------------------------------------------------------------------------

_VOICE_TEXT_ARGS = {
    "tone": "brand_tone",
    "audience": "brand_audience",
    "caption_style": "brand_caption_style",
    "emoji_usage": "brand_emoji_usage",
    "avoid": "brand_avoid",
}


def _clean_list(values: list) -> list[str]:
    seen: list[str] = []
    for v in values:
        v = v.strip()
        if v and v not in seen:
            seen.append(v)
    return seen


def _update_brand_voice(args: dict, context: dict[str, Any]) -> dict:
    _require_perm(context, "manage_workspace_settings")
    from apps.workspaces.models import Workspace

    workspace = Workspace.objects.get(id=context["api_key"].workspace_id)
    update_fields: list[str] = []
    for arg, field in _VOICE_TEXT_ARGS.items():
        if arg in args:
            setattr(workspace, field, args[arg].strip())
            update_fields.append(field)
    if "keywords" in args:
        workspace.brand_keywords = _clean_list(args["keywords"])
        update_fields.append("brand_keywords")
    if "hashtags" in args:
        workspace.default_hashtags = [h if h.startswith("#") else f"#{h}" for h in _clean_list(args["hashtags"])]
        update_fields.append("default_hashtags")
    if not update_fields:
        raise JsonRpcError(INVALID_PARAMS, "Nothing to update: pass at least one field")
    workspace.brand_voice_updated_at = timezone.now()
    workspace.save(update_fields=[*update_fields, "brand_voice_updated_at", "updated_at"])
    return _wrap_text({"id": str(workspace.id), "name": workspace.name, "brand_voice": workspace.brand_voice})


register_tool(
    Tool(
        name="update_brand_voice",
        description=(
            "Save a workspace's brand voice profile. Only the fields you pass change; send an empty "
            "string or list to clear one. hashtags become the workspace's default hashtags. "
            "Only call this after the user has reviewed and confirmed the profile."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "tone": {"type": "string", "maxLength": 2000},
                "audience": {"type": "string", "maxLength": 2000},
                "caption_style": {"type": "string", "maxLength": 2000},
                "emoji_usage": {"type": "string", "maxLength": 1000},
                "keywords": {"type": "array", "items": {"type": "string", "maxLength": 100}, "maxItems": 50},
                "hashtags": {"type": "array", "items": {"type": "string", "maxLength": 100}, "maxItems": 50},
                "avoid": {"type": "string", "maxLength": 2000},
            },
            "additionalProperties": False,
        },
        handler=_update_brand_voice,
    )
)
