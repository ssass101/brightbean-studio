from django.contrib.auth.decorators import login_required
from django.db.models import Case, IntegerField, Value, When
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from .models import (
    ACTION_REQUIRED_EVENTS,
    Channel,
    EventType,
    Notification,
    NotificationPreference,
    QuietHours,
)


@login_required
@require_GET
def notification_drawer(request):
    """HTMX partial: renders the 50 most recent notifications for the drawer."""
    # select_related: cada fila muestra el nombre del cliente, y sin esto son
    # 50 queries extra al abrir la campana.
    #
    # Mismo orden que la página: primero lo que pide acción tuya. En un panel
    # de 50 filas importa todavía más, porque no hay paginación donde buscar.
    notifications = list(
        Notification.objects.filter(user=request.user)
        .select_related("workspace")
        .annotate(
            _needs_action=Case(
                When(event_type__in=list(ACTION_REQUIRED_EVENTS), then=Value(0)),
                default=Value(1),
                output_field=IntegerField(),
            )
        )
        .order_by("_needs_action", "-created_at")[:50]
    )
    return render(
        request,
        "notifications/partials/drawer.html",
        {
            "notifications": notifications,
            "action_items": [n for n in notifications if n.needs_action],
            "news_items": [n for n in notifications if not n.needs_action],
        },
    )


def _workspaces_with_notifications(user):
    """Clients this person actually has notifications from, by name.

    Drives the client filter. Built from the notifications themselves rather
    than from the person's memberships so the dropdown never offers a client
    that would return an empty list.
    """
    from apps.workspaces.models import Workspace

    ids = (
        Notification.objects.filter(user=user, workspace__isnull=False)
        .values_list("workspace_id", flat=True)
        .distinct()
    )
    return Workspace.objects.filter(id__in=list(ids)).order_by("name").values("id", "name")


@login_required
@require_GET
def notification_list(request):
    """Full notification history page with filtering."""
    event_type = request.GET.get("event_type", "")
    read_status = request.GET.get("read_status", "")
    workspace_id = request.GET.get("workspace", "")

    # Los mensajes de redes (DMs, SLA) viven en Bandeja social, no en la
    # campana — se excluyen para no duplicar.
    INBOX_EVENTS = ["new_inbox_message", "inbox_sla_overdue"]
    qs = (
        Notification.objects.filter(user=request.user)
        .exclude(event_type__in=INBOX_EVENTS)
        # Cada fila muestra de qué cliente es, así que la traemos con la
        # notificación en vez de una query por fila.
        .select_related("workspace")
    )

    if event_type:
        qs = qs.filter(event_type=event_type)
    if read_status == "read":
        qs = qs.filter(is_read=True)
    elif read_status == "unread":
        qs = qs.filter(is_read=False)
    if workspace_id:
        # El filtro por cliente es opt-in: la campana es global porque quien la
        # usa lleva ~20 cuentas y esconder un aviso por tener otro cliente
        # abierto obligaría a entrar a los 20 para enterarse de que algo falló.
        qs = qs.filter(workspace_id=workspace_id)

    # Lo que pide acción tuya va primero, y se ordena en la consulta —no al
    # armar la página— para que no quede una urgente escondida en la página 2
    # solo por ser más vieja que treinta avisos de "se publicó bien".
    qs = qs.annotate(
        _needs_action=Case(
            When(event_type__in=list(ACTION_REQUIRED_EVENTS), then=Value(0)),
            default=Value(1),
            output_field=IntegerField(),
        )
    ).order_by("_needs_action", "-created_at")

    # Pagination
    page = int(request.GET.get("page", 1))
    per_page = 30
    offset = (page - 1) * per_page
    notifications = list(qs[offset : offset + per_page])
    total = qs.count()
    has_next = total > offset + per_page
    has_prev = page > 1

    # Partidas en dos para que la plantilla dibuje un encabezado por grupo.
    action_items = [n for n in notifications if n.needs_action]
    news_items = [n for n in notifications if not n.needs_action]

    context = {
        "notifications": notifications,
        "action_items": action_items,
        "news_items": news_items,
        "event_types": EventType.choices,
        "selected_event_type": event_type,
        "selected_read_status": read_status,
        "selected_workspace": workspace_id,
        # Solo los clientes que realmente aparecen en las notificaciones de
        # esta persona: listar los 20 del workspace llenaría el desplegable de
        # opciones que no filtran nada.
        "workspaces": _workspaces_with_notifications(request.user),
        "page": page,
        "has_next": has_next,
        "has_prev": has_prev,
        "total": total,
    }

    if request.htmx:
        return render(request, "notifications/partials/history_list.html", context)
    return render(request, "notifications/history.html", context)


@login_required
@require_POST
def mark_as_read(request, notification_id):
    """Mark a single notification as read."""
    Notification.objects.filter(id=notification_id, user=request.user, is_read=False).update(
        is_read=True, read_at=timezone.now()
    )

    if request.htmx:
        return render(request, "notifications/partials/empty.html")
    return JsonResponse({"ok": True})


@login_required
@require_POST
def mark_all_read(request):
    """Mark all notifications as read."""
    Notification.objects.filter(user=request.user, is_read=False).update(is_read=True, read_at=timezone.now())

    if request.htmx:
        return notification_drawer(request)
    return JsonResponse({"ok": True})


@login_required
@require_GET
def unread_count(request):
    """JSON endpoint for polling unread badge count."""
    count = Notification.objects.filter(user=request.user, is_read=False).count()
    return JsonResponse({"count": count})


@login_required
def preferences(request):
    """Notification preferences page - per event type / channel toggles + quiet hours."""
    if request.method == "POST":
        return _save_preferences(request)

    # Build preference matrix: event_type → channel → enabled
    prefs = NotificationPreference.objects.filter(user=request.user)
    pref_map = {}
    for p in prefs:
        pref_map[(p.event_type, p.channel)] = p.is_enabled

    from .engine import DEFAULT_CHANNELS

    matrix = []
    for event_value, event_label in EventType.choices:
        channel_toggles = []
        for ch_value, ch_label in Channel.choices:
            if (event_value, ch_value) in pref_map:
                enabled = pref_map[(event_value, ch_value)]
            else:
                enabled = DEFAULT_CHANNELS.get(event_value, {}).get(ch_value, False)
            channel_toggles.append(
                {
                    "channel": ch_value,
                    "label": ch_label,
                    "field_name": f"pref_{event_value}_{ch_value}",
                    "enabled": enabled,
                }
            )
        matrix.append(
            {
                "event_type": event_value,
                "event_label": event_label,
                "channel_toggles": channel_toggles,
            }
        )

    quiet_hours, _ = QuietHours.objects.get_or_create(user=request.user)

    context = {
        "matrix": matrix,
        "channel_choices": Channel.choices,
        "quiet_hours": quiet_hours,
    }
    return render(request, "notifications/preferences.html", context)


def _save_preferences(request):
    """Handle POST from preferences form."""
    user = request.user

    # Save channel toggles
    for event_value, _ in EventType.choices:
        for ch_value, _ in Channel.choices:
            field_name = f"pref_{event_value}_{ch_value}"
            is_enabled = field_name in request.POST

            NotificationPreference.objects.update_or_create(
                user=user,
                event_type=event_value,
                channel=ch_value,
                defaults={"is_enabled": is_enabled},
            )

    # Save quiet hours
    quiet_hours, _ = QuietHours.objects.get_or_create(user=user)
    quiet_hours.is_enabled = "quiet_hours_enabled" in request.POST
    from datetime import time as dt_time

    start = request.POST.get("quiet_hours_start", "").strip()
    end = request.POST.get("quiet_hours_end", "").strip()
    if start:
        parts = start.split(":")
        quiet_hours.start_time = dt_time(int(parts[0]), int(parts[1]))
    if end:
        parts = end.split(":")
        quiet_hours.end_time = dt_time(int(parts[0]), int(parts[1]))
    quiet_hours.timezone = request.POST.get("quiet_hours_timezone", "UTC").strip()
    quiet_hours.digest_mode = "digest_mode" in request.POST
    quiet_hours.save()

    from django.contrib import messages

    messages.success(request, "Preferencias de notificaciones guardadas.")

    return redirect("notifications:preferences")
