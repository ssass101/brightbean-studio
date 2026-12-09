from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_POST

from apps.ai_writer.services import is_configured as ai_is_configured
from apps.media_library.validators import image_upload_name
from apps.members.decorators import require_org_role
from apps.members.models import OrgMembership, WorkspaceMembership

from .models import Workspace


@login_required
def workspace_list(request):
    memberships = WorkspaceMembership.objects.filter(user=request.user).select_related("workspace")
    workspaces = [m.workspace for m in memberships if not m.workspace.is_archived]
    return render(request, "workspaces/list.html", {"workspaces": workspaces})


@login_required
@require_POST
@require_org_role(OrgMembership.OrgRole.ADMIN)
def workspace_create(request):
    """Create a new workspace in the user's organization."""
    name = request.POST.get("name", "").strip()
    if not name:
        return redirect("dashboard")

    if not request.org:
        return redirect("dashboard")

    workspace = Workspace.objects.create(
        organization=request.org,
        name=name,
    )

    WorkspaceMembership.objects.create(
        user=request.user,
        workspace=workspace,
        workspace_role=WorkspaceMembership.WorkspaceRole.OWNER,
    )

    # Set as current workspace
    request.user.last_workspace_id = workspace.id
    request.user.save(update_fields=["last_workspace_id"])

    return redirect("calendar:calendar", workspace_id=workspace.id)


def _split_list(raw: str, *, max_items: int = 50) -> list[str]:
    """Split a comma / newline separated field into a clean, de-duplicated list."""
    import re

    items: list[str] = []
    for part in re.split(r"[,\n]", raw or ""):
        part = part.strip()
        if part and part not in items:
            items.append(part[:100])
    return items[:max_items]


def _save_brand_voice(workspace, data) -> None:
    from django.utils import timezone

    tracked = [*Workspace.BRAND_VOICE_TEXT_FIELDS, "brand_keywords", "default_hashtags"]
    before = [getattr(workspace, f) for f in tracked]
    for field in Workspace.BRAND_VOICE_TEXT_FIELDS:
        setattr(workspace, field, (data.get(field) or "").strip()[:2000])
    workspace.brand_keywords = _split_list(data.get("brand_keywords", ""))
    hashtags = _split_list((data.get("default_hashtags") or "").replace(" ", ","))
    workspace.default_hashtags = [h if h.startswith("#") else f"#{h}" for h in hashtags]
    if [getattr(workspace, f) for f in tracked] == before:
        return
    workspace.brand_voice_updated_at = timezone.now()
    workspace.save(
        update_fields=[
            *Workspace.BRAND_VOICE_TEXT_FIELDS,
            "brand_keywords",
            "default_hashtags",
            "brand_voice_updated_at",
            "updated_at",
        ]
    )


@login_required
@require_http_methods(["GET", "POST"])
def workspace_settings(request, workspace_id):
    try:
        workspace = Workspace.objects.get(id=workspace_id)
    except Workspace.DoesNotExist:
        raise Http404 from None

    membership = WorkspaceMembership.objects.filter(user=request.user, workspace=workspace).first()
    if not membership:
        raise Http404

    is_owner_or_manager = membership.workspace_role in (
        WorkspaceMembership.WorkspaceRole.OWNER,
        WorkspaceMembership.WorkspaceRole.MANAGER,
    )
    # Name and logo: owners and managers, plus any (custom) role granted
    # manage_workspace_settings. Archive and delete stay owner/manager only.
    can_edit_settings = is_owner_or_manager or membership.effective_permissions.get("manage_workspace_settings", False)

    if request.method == "POST":
        action = request.POST.get("action")

        if action == "archive_workspace" and is_owner_or_manager:
            with transaction.atomic():
                active_count = (
                    Workspace.objects.select_for_update()
                    .filter(organization=workspace.organization, is_archived=False)
                    .count()
                )
                if active_count <= 1:
                    messages.error(request, "No se puede archivar el último espacio de trabajo de la organización.")
                    return redirect("workspaces:settings", workspace_id=workspace.id)
                workspace.is_archived = True
                workspace.save(update_fields=["is_archived"])
            messages.success(request, f'Workspace "{workspace.name}" has been archived.')
            return redirect("organizations:workspaces")

        if action == "unarchive_workspace" and is_owner_or_manager:
            workspace.is_archived = False
            workspace.save(update_fields=["is_archived"])
            messages.success(request, f'Workspace "{workspace.name}" has been restored.')
            return redirect("workspaces:settings", workspace_id=workspace.id)

        if action == "delete_workspace" and is_owner_or_manager:
            with transaction.atomic():
                active_count = (
                    Workspace.objects.select_for_update()
                    .filter(organization=workspace.organization, is_archived=False)
                    .count()
                )
                if active_count <= 1 and not workspace.is_archived:
                    messages.error(request, "No se puede eliminar el último espacio de trabajo de la organización.")
                    return redirect("workspaces:settings", workspace_id=workspace.id)
                workspace_name = workspace.name
                workspace.delete()
            messages.success(request, f'Workspace "{workspace_name}" has been permanently deleted.')
            return redirect("organizations:workspaces")

        # Falling through to here used to let any member, viewers and portal
        # clients included, rename the workspace and replace its logo.
        if not can_edit_settings:
            raise PermissionDenied("You do not have permission to change workspace settings.")

        if action == "save_brand_voice":
            _save_brand_voice(workspace, request.POST)
            messages.success(request, "Voz de marca guardada.")
            return redirect(reverse("workspaces:settings", kwargs={"workspace_id": workspace.id}) + "#voz-de-marca")

        name = request.POST.get("name", "").strip()

        if name:
            workspace.name = name

        # Handle logo deletion
        if request.POST.get("delete_icon") == "1":
            if workspace.icon:
                workspace.icon.delete(save=False)
        # Handle logo upload
        elif "icon" in request.FILES:
            icon = request.FILES["icon"]

            # Validate file type by its bytes, not the client's Content-Type,
            # and store it under the extension those bytes justify.
            safe_name = image_upload_name(icon)
            if safe_name is None:
                messages.error(request, "El logo tiene que ser una imagen JPEG, PNG, WebP o GIF.")
                return redirect("workspaces:settings", workspace_id=workspace.id)
            icon.name = safe_name

            # Validate file size (2 MB max)
            max_size = 2 * 1024 * 1024
            if icon.size > max_size:
                messages.error(request, "El logo tiene que pesar menos de 2 MB.")
                return redirect("workspaces:settings", workspace_id=workspace.id)

            # Delete old icon before saving new one
            if workspace.icon:
                workspace.icon.delete(save=False)
            workspace.icon = icon

        workspace.save()
        # The general settings page saves everything with one button, so the
        # brand voice fields arrive with the name and logo.
        if "brand_tone" in request.POST:
            _save_brand_voice(workspace, request.POST)
        messages.success(request, "Cambios guardados.")
        return redirect("workspaces:settings", workspace_id=workspace.id)

    active_count = Workspace.objects.filter(organization=workspace.organization, is_archived=False).count()
    is_last_active = active_count <= 1 and not workspace.is_archived
    can_archive = is_owner_or_manager and not workspace.is_archived and not is_last_active
    can_delete = is_owner_or_manager and not is_last_active

    return render(
        request,
        "workspaces/settings.html",
        {
            "workspace": workspace,
            "settings_active": "general",
            "is_owner_or_manager": is_owner_or_manager,
            "can_edit_settings": can_edit_settings,
            "can_archive": can_archive,
            "can_delete": can_delete,
            "ai_enabled": ai_is_configured(),
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def approvals_settings(request, workspace_id):
    try:
        workspace = Workspace.objects.get(id=workspace_id)
    except Workspace.DoesNotExist:
        raise Http404 from None

    membership = WorkspaceMembership.objects.filter(user=request.user, workspace=workspace).first()
    if not membership:
        raise Http404

    is_owner_or_manager = membership.workspace_role in (
        WorkspaceMembership.WorkspaceRole.OWNER,
        WorkspaceMembership.WorkspaceRole.MANAGER,
    )

    if request.method == "POST":
        if not is_owner_or_manager:
            raise Http404

        mode = request.POST.get("approval_workflow_mode", "")
        valid_modes = Workspace.ApprovalWorkflowMode.values
        if mode not in valid_modes:
            messages.error(request, "Modo de flujo de aprobación no válido.")
            return redirect("workspaces:approvals_settings", workspace_id=workspace.id)

        workspace.approval_workflow_mode = mode
        workspace.save(update_fields=["approval_workflow_mode", "updated_at"])
        messages.success(request, "Flujo de aprobación actualizado.")
        return redirect("workspaces:approvals_settings", workspace_id=workspace.id)

    return render(
        request,
        "workspaces/approvals_settings.html",
        {
            "workspace": workspace,
            "settings_active": "approvals",
            "is_owner_or_manager": is_owner_or_manager,
            "approval_modes": Workspace.ApprovalWorkflowMode,
        },
    )
