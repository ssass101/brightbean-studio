"""Views for the Client Portal (F-1.4)."""

import logging
from collections import defaultdict

from django.db.models import F, Prefetch
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from apps.approvals import services as approval_services
from apps.approvals.models import ApprovalAction, PostComment
from apps.common.htmx import toast_response
from apps.composer.models import Post
from apps.members.models import WorkspaceMembership

from .decorators import portal_auth_required
from .services import (
    client_workspaces_for,
    consume_magic_link,
    create_portal_session,
    peek_magic_link,
    pending_counts_by_workspace,
)

logger = logging.getLogger(__name__)


def _portal_response(post_id, action, *, tone, title, body=""):
    """204 + HX-Trigger: refresh the portal list (portalAction) and show a toast."""
    return toast_response(
        tone=tone,
        title=title,
        body=body,
        events={"portalAction": {"postId": str(post_id), "action": action}},
    )


def _portal_error(request, message):
    """Feedback for a failed portal action: an error toast for htmx, 400 otherwise."""
    if request.htmx:
        return toast_response(tone="error", title="No se pudo completar", body=message)
    return HttpResponse(message, status=400)


# ---------------------------------------------------------------------------
# Magic Link Entry
# ---------------------------------------------------------------------------


@require_http_methods(["GET", "POST"])
def magic_link_entry(request, token):
    """Confirm and consume a magic link.

    GET renders a confirmation page without consuming the token, so email link
    scanners that prefetch the URL cannot burn the one-time token. POST consumes
    the token, creates the portal session, and redirects to the dashboard.
    """
    if request.method == "POST":
        user, workspace, is_valid = consume_magic_link(token)
        if not is_valid:
            return redirect("client_portal:magic_link_expired")
        create_portal_session(request, user, workspace)
        # Aprobador de varias cuentas: que elija con cuál trabajar.
        if client_workspaces_for(user).exclude(id=workspace.id).exists():
            return redirect("client_portal:select_workspace")
        return redirect("client_portal:dashboard")

    magic_token = peek_magic_link(token)
    if magic_token is None:
        return redirect("client_portal:magic_link_expired")
    return render(
        request,
        "client_portal/magic_link_confirm.html",
        {
            "token": token,
            "workspace": magic_token.workspace,
        },
    )


def _require_portal_user(request):
    """True si hay una sesión de portal activa (sin importar el workspace)."""
    return request.user.is_authenticated and request.session.get("is_portal_session")


@require_GET
def select_workspace(request):
    """Selector de cuentas para un aprobador que aprueba más de un workspace."""
    if not _require_portal_user(request):
        return redirect("client_portal:magic_link_expired")

    workspaces = list(client_workspaces_for(request.user))
    if not workspaces:
        return redirect("client_portal:magic_link_expired")
    if len(workspaces) == 1:
        request.session["portal_workspace_id"] = str(workspaces[0].id)
        return redirect("client_portal:dashboard")

    counts = pending_counts_by_workspace([ws.id for ws in workspaces])
    current_id = request.session.get("portal_workspace_id")
    items = [
        {
            "workspace": ws,
            "pending_count": counts.get(ws.id, 0),
            "is_current": str(ws.id) == current_id,
        }
        for ws in workspaces
    ]
    return render(
        request,
        "client_portal/select_workspace.html",
        {"items": items, "total_pending": sum(counts.values())},
    )


@require_POST
def switch_workspace(request, account_id):
    """Cambia la cuenta activa del portal sin pedir otro magic link.

    El parámetro no se llama workspace_id a propósito: ese nombre lo intercepta
    el middleware de members (403 y cambio de last_workspace_id).
    """
    if not _require_portal_user(request):
        return redirect("client_portal:magic_link_expired")

    workspace = client_workspaces_for(request.user).filter(id=account_id).first()
    if workspace is None:
        raise Http404
    request.session["portal_workspace_id"] = str(workspace.id)
    return redirect("client_portal:dashboard")


def magic_link_expired(request):
    """Show page for expired or invalid magic links."""
    return render(request, "client_portal/magic_link_expired.html")


def csrf_failure(request, reason=""):
    """Reemplaza el 'Prohibido (403)' de Django cuando falla la verificación.

    Quien lo ve suele ser un cliente entrando por un magic link: no tiene
    sesión, no sabe qué es CSRF y la página por defecto lo deja sin salida.
    Esta dice qué hacer —volver a abrir el link del correo— y, si venía del
    portal, le deja el botón para reintentar.

    El motivo se registra para que el equipo lo encuentre en los logs; al
    cliente no se le muestra, porque no le sirve de nada.
    """
    logger.warning("CSRF rechazado en %s: %s", request.path, reason)
    return render(
        request,
        "client_portal/csrf_failure.html",
        {"is_portal": request.path.startswith("/portal/")},
        status=403,
    )


# ---------------------------------------------------------------------------
# Portal Dashboard
# ---------------------------------------------------------------------------


@portal_auth_required
@require_GET
def portal_dashboard(request):
    """Portal landing page with summary counts and quick links."""
    workspace = request.portal_workspace

    pending_count = (
        Post.objects.for_workspace(workspace.id).filter(platform_posts__status="pending_client").distinct().count()
    )

    recent_published = (
        Post.objects.for_workspace(workspace.id)
        .filter(platform_posts__status="published")
        .distinct()
        .order_by("-published_at")[:5]
    )

    my_actions = ApprovalAction.objects.filter(
        user=request.user,
        post__workspace=workspace,
    ).order_by("-created_at")[:5]

    return render(
        request,
        "client_portal/dashboard.html",
        {
            "workspace": workspace,
            "pending_count": pending_count,
            "recent_published": recent_published,
            "my_actions": my_actions,
        },
    )


# ---------------------------------------------------------------------------
# Portal Approval Queue
# ---------------------------------------------------------------------------


@portal_auth_required
@require_GET
def portal_approval_queue(request):
    """Posts pending client approval, plus already-approved/held (pre-publish) posts."""
    workspace = request.portal_workspace

    base = (
        Post.objects.for_workspace(workspace.id)
        .select_related("author")
        .prefetch_related("platform_posts__social_account", "media_attachments__media_asset")
    )
    pending_posts = list(
        base.filter(platform_posts__status="pending_client").distinct().order_by("scheduled_at", "-created_at")
    )
    # nulls_first so approved-but-not-yet-scheduled posts (scheduled_at IS NULL)
    # are not the first rows dropped by the [:50] cap — they're exactly the ones a
    # client may still want to hold.
    decided_posts = list(
        base.filter(platform_posts__status__in=["approved", "on_hold"])
        .distinct()
        .order_by(F("scheduled_at").asc(nulls_first=True), "-created_at")[:50]
    )

    all_posts = pending_posts + decided_posts

    # Batch the external comments in one query instead of a per-post service call
    # (N+1). Portal users are clients, so they see EXTERNAL comments only.
    is_client = request.portal_membership.workspace_role == WorkspaceMembership.WorkspaceRole.CLIENT
    active_replies = PostComment.objects.filter(deleted_at__isnull=True).select_related("author")
    comment_qs = (
        PostComment.objects.filter(
            post_id__in=[p.id for p in all_posts],
            deleted_at__isnull=True,
            parent_comment__isnull=True,
        )
        .select_related("author")
        .prefetch_related(Prefetch("replies", queryset=active_replies))
        .order_by("created_at")
    )
    if is_client:
        comment_qs = comment_qs.filter(visibility=PostComment.Visibility.EXTERNAL)
    comments_by_post = defaultdict(list)
    for comment in comment_qs:
        comments_by_post[comment.post_id].append(comment)

    # Annotate each post with its comments and the client-facing affordance flags.
    # The flags follow the child platforms, not the derived Post.status: a
    # lower-ranked sibling (draft/changes_requested/on_hold) would otherwise mask a
    # pending_client child and hide the action buttons.
    for post in all_posts:
        post.visible_comments = comments_by_post.get(post.id, [])
        child_statuses = {pp.status for pp in post.platform_posts.all()}
        post.client_pending = "pending_client" in child_statuses
        post.client_on_hold = "on_hold" in child_statuses
        post.client_approved = "approved" in child_statuses

    return render(
        request,
        "client_portal/approval_queue.html",
        {
            "workspace": workspace,
            "pending_posts": pending_posts,
            "decided_posts": decided_posts,
        },
    )


@portal_auth_required
@require_POST
def portal_approve(request, post_id):
    """Approve a post from the client portal."""
    workspace = request.portal_workspace
    post = get_object_or_404(Post, id=post_id, workspace=workspace)
    if not post.platform_posts.filter(status="pending_client").exists():
        raise Http404
    comment_text = request.POST.get("comment", "")

    try:
        # from_client=True: la aprobación del cliente cubre TODA la pieza, no
        # solo los PlatformPost que ya pasaron por aprobación interna. Si el
        # cliente dice OK a un Reel pensado para IG + FB + TikTok, los tres
        # quedan aprobados aunque el equipo solo hubiera firmado IG. "Las
        # publicaciones son iguales" — la firma del cliente es sobre la pieza.
        approval_services.approve_post(post, request.user, workspace, comment_text, from_client=True)
    except ValueError as e:
        return _portal_error(request, str(e))

    if request.htmx:
        return _portal_response(
            post.id, "approved", tone="success", title="Aprobada", body="Gracias, se programará para publicarse."
        )
    return redirect("client_portal:approval_queue")


@portal_auth_required
@require_POST
def portal_request_changes(request, post_id):
    """Request changes on a post from the client portal."""
    workspace = request.portal_workspace
    post = get_object_or_404(Post, id=post_id, workspace=workspace)
    if not post.platform_posts.filter(status="pending_client").exists():
        raise Http404
    comment_text = request.POST.get("comment", "")

    try:
        approval_services.request_changes(post, request.user, workspace, comment_text)
    except ValueError as e:
        return _portal_error(request, str(e))

    if request.htmx:
        return _portal_response(
            post.id, "changes_requested", tone="info", title="Comentarios enviados", body="El equipo los revisará."
        )
    return redirect("client_portal:approval_queue")


@portal_auth_required
@require_POST
def portal_reject(request, post_id):
    """Reject a post from the client portal."""
    workspace = request.portal_workspace
    post = get_object_or_404(Post, id=post_id, workspace=workspace)
    if not post.platform_posts.filter(status="pending_client").exists():
        raise Http404
    comment_text = request.POST.get("comment", "")

    try:
        approval_services.reject_post(post, request.user, workspace, comment_text)
    except ValueError as e:
        return _portal_error(request, str(e))

    if request.htmx:
        return _portal_response(
            post.id, "rejected", tone="error", title="Publicación rechazada", body="Se avisó al equipo."
        )
    return redirect("client_portal:approval_queue")


@portal_auth_required
@require_POST
def portal_request_hold(request, post_id):
    """Client requests a hold on an already-approved post (before it publishes)."""
    workspace = request.portal_workspace
    post = get_object_or_404(Post, id=post_id, workspace=workspace)
    if not post.platform_posts.filter(status="approved").exists():
        raise Http404
    comment_text = request.POST.get("comment", "")

    try:
        approval_services.request_hold(post, request.user, workspace, comment_text)
    except ValueError as e:
        return _portal_error(request, str(e))

    if request.htmx:
        return _portal_response(
            post.id,
            "on_hold",
            tone="warn",
            title="Espera solicitada",
            body="Se avisó al equipo. No se publica nada mientras esté en espera.",
        )
    return redirect("client_portal:approval_queue")


# ---------------------------------------------------------------------------
# Published Content
# ---------------------------------------------------------------------------


@portal_auth_required
@require_GET
def portal_published(request):
    """Chronological list of published posts."""
    workspace = request.portal_workspace

    posts = (
        Post.objects.for_workspace(workspace.id)
        .filter(platform_posts__status="published")
        .distinct()
        .select_related("author")
        .prefetch_related("platform_posts__social_account", "media_attachments__media_asset")
        .order_by("-published_at")
    )

    return render(
        request,
        "client_portal/published.html",
        {
            "workspace": workspace,
            "posts": posts,
        },
    )


# ---------------------------------------------------------------------------
# Activity Log
# ---------------------------------------------------------------------------


@portal_auth_required
@require_GET
def portal_activity(request):
    """Client's own approval actions."""
    workspace = request.portal_workspace

    actions = (
        ApprovalAction.objects.filter(
            user=request.user,
            post__workspace=workspace,
        )
        .select_related("post")
        .order_by("-created_at")
    )

    return render(
        request,
        "client_portal/activity.html",
        {
            "workspace": workspace,
            "actions": actions,
        },
    )


# ---------------------------------------------------------------------------
# Reports (Placeholder)
# ---------------------------------------------------------------------------


@portal_auth_required
@require_GET
def portal_reports(request):
    """Placeholder reports page."""
    workspace = request.portal_workspace

    return render(
        request,
        "client_portal/reports.html",
        {
            "workspace": workspace,
        },
    )
