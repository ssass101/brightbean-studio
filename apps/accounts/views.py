from django.contrib import messages
from django.contrib.auth import logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST


def health_check(request):
    """Health check endpoint at /health/."""
    return JsonResponse({"status": "ok"})


@login_required
def dashboard(request):
    """Página de inicio: resumen de publicaciones programadas por cuenta.

    Si el usuario no pertenece a ningún espacio de trabajo, muestra la pantalla
    para crear el primero.
    """
    from apps.accounts.overview import build_overview

    overview = build_overview(request.user)
    if not overview["rows"]:
        return render(request, "accounts/dashboard.html")

    return render(request, "accounts/overview.html", overview)


@login_required
@require_http_methods(["GET", "POST"])
def account_settings(request):
    user = request.user
    tab = request.GET.get("tab", "profile")
    settings_active = "preferences" if tab == "preferences" else "profile"

    if request.method == "POST":
        action = request.POST.get("action", "")

        if action == "update_photo":
            _handle_photo_update(request, user)
        elif action == "update_name":
            _handle_name_update(request, user)
        elif action == "update_password":
            _handle_password_update(request, user)
        elif action == "delete_account":
            return _handle_account_deletion(request, user)

        return redirect("accounts:settings")

    # Fetch the user's organization membership for role display
    from apps.members.models import OrgMembership

    org_membership = OrgMembership.objects.filter(user=user).select_related("organization").first()

    return render(
        request,
        "accounts/settings.html",
        {
            "settings_active": settings_active,
            "org_membership": org_membership,
        },
    )


def _handle_photo_update(request, user):
    """Handle avatar upload or deletion."""
    # Handle deletion
    if request.POST.get("delete_photo") == "1":
        if user.avatar:
            user.avatar.delete(save=False)
        # Named fields only: this instance was loaded at the start of the
        # request, and a full save would write back any column another request
        # changed meanwhile (e.g. review_banner_dismissed_at).
        user.save(update_fields=["avatar", "updated_at"])
        messages.success(request, "Foto eliminada.")
        return

    # Handle upload
    if "avatar" not in request.FILES:
        return

    avatar = request.FILES["avatar"]

    # Validate file type by its bytes, not the client's Content-Type, and store
    # it under the extension those bytes justify: a GIF/HTML polyglot named
    # "x.html" opens fine in Pillow, and would otherwise be served back as a
    # page on the app's origin.
    from apps.media_library.validators import image_upload_name

    safe_name = image_upload_name(avatar)
    if safe_name is None:
        messages.error(request, "La foto tiene que ser una imagen JPEG, PNG, WebP o GIF.")
        return
    avatar.name = safe_name

    # Validate file size (2 MB max)
    max_size = 2 * 1024 * 1024
    if avatar.size > max_size:
        messages.error(request, "La foto tiene que pesar menos de 2 MB.")
        return

    # Validate minimum dimensions (180x180)
    #
    # PIL is imported here rather than at module scope because config.urls
    # imports this module for ``health_check``, so a top-level import loaded
    # Pillow's _imaging extension into every web AND worker process at boot,
    # whether or not an avatar was ever touched. Matches how the rest of the
    # codebase imports PIL (apps.media_library.services, apps.intelligence.views).
    from PIL import Image

    try:
        with Image.open(avatar) as img:
            width, height = img.size
        if width < 180 or height < 180:
            messages.error(request, "La foto tiene que medir al menos 180×180 píxeles.")
            return
    except Exception:
        messages.error(request, "No se pudo leer el archivo de imagen.")
        return
    finally:
        avatar.seek(0)  # Reset file pointer after reading

    # Delete old avatar before saving new one
    if user.avatar:
        user.avatar.delete(save=False)

    user.avatar = avatar
    user.save(update_fields=["avatar", "updated_at"])
    messages.success(request, "Foto actualizada.")


def _handle_name_update(request, user):
    """Handle name change."""
    name = request.POST.get("name", "").strip()
    if not name:
        messages.error(request, "El nombre no puede estar vacío.")
        return

    user.name = name
    user.save(update_fields=["name"])
    messages.success(request, "Nombre actualizado.")


def _handle_password_update(request, user):
    """Handle password change."""
    current_password = request.POST.get("current_password", "")
    password = request.POST.get("password", "")
    password_confirm = request.POST.get("password_confirm", "")

    if not current_password:
        messages.error(request, "Ingresa tu contraseña actual.")
        return

    if not user.check_password(current_password):
        messages.error(request, "La contraseña actual es incorrecta.")
        return

    if not password:
        messages.error(request, "La nueva contraseña no puede estar vacía.")
        return

    if len(password) < 8:
        messages.error(request, "La nueva contraseña tiene que tener al menos 8 caracteres.")
        return

    if password != password_confirm:
        messages.error(request, "Las contraseñas nuevas no coinciden.")
        return

    user.set_password(password)
    user.save(update_fields=["password", "updated_at"])
    update_session_auth_hash(request, user)
    messages.success(request, "Contraseña actualizada.")


def _handle_account_deletion(request, user):
    """Handle account deletion with sole-owner safety check."""
    from apps.members.models import OrgMembership

    # Check if user is the sole owner of any organization
    owned_memberships = OrgMembership.objects.filter(user=user, org_role=OrgMembership.OrgRole.OWNER).select_related(
        "organization"
    )

    sole_owner_orgs = []
    for membership in owned_memberships:
        other_owners = (
            OrgMembership.objects.filter(
                organization=membership.organization,
                org_role=OrgMembership.OrgRole.OWNER,
            )
            .exclude(user=user)
            .exists()
        )
        if not other_owners:
            sole_owner_orgs.append(membership.organization.name)

    if sole_owner_orgs:
        org_names = ", ".join(sole_owner_orgs)
        messages.error(
            request,
            f"Eres el único propietario de: {org_names}. "
            "Transfiere la propiedad o elimina la organización antes de eliminar tu cuenta.",
        )
        return redirect("accounts:settings")

    # Safe to delete
    user.delete()
    logout(request)
    messages.success(request, "Tu cuenta fue eliminada.")
    return redirect("account_login")


@login_required
@require_http_methods(["GET", "POST"])
def accept_terms(request):
    """Terms of Service acceptance page for social signup users."""
    if request.user.tos_accepted_at is not None:
        return redirect("/")

    if request.method == "POST":
        if request.POST.get("agree"):
            request.user.tos_accepted_at = timezone.now()
            request.user.save(update_fields=["tos_accepted_at"])
            return redirect("/")
        messages.error(request, "Para continuar tienes que aceptar los Términos del servicio y la Política de privacidad.")

    return render(request, "account/accept_terms.html")


def logout_view(request):
    logout(request)
    return redirect("account_login")


@login_required
@require_POST
def dismiss_review_banner(request):
    """Hide the sidebar's Trustpilot card until the next login."""
    request.user.review_banner_dismissed_at = timezone.now()
    request.user.save(update_fields=["review_banner_dismissed_at"])
    return HttpResponse(status=204)
