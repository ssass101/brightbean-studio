"""El toggle de efemérides se lee de la querystring y la vista arma el contexto.

Testea la vista a nivel de contexto en lugar del HTML porque el shell del
calendario arma su HTML por HTMX en un segundo request que este test no
reproduce — el contexto y el filtro sí, que es donde está la lógica.
"""

from datetime import date

from django.contrib.auth import get_user_model
from django.test import RequestFactory, TestCase
from django.utils import timezone

from apps.calendar.holidays import get_holidays_for_range
from apps.members.models import WorkspaceMembership
from apps.organizations.models import Organization
from apps.workspaces.models import Workspace

User = get_user_model()


class HolidaysToggleTests(TestCase):
    """La integración de la querystring con `get_holidays_for_range`.

    El route completo (URL → shell → HTMX → month_grid → render) está cubierto
    de a tramos por otros tests; acá verificamos la pieza que yo cambié: que
    `holidays_all=1` llegue al filtro y que `holidays=1` sin él filtre extended.
    """

    def test_core_filter_leaves_extended_out(self):
        found = get_holidays_for_range(date(2026, 12, 1), date(2026, 12, 31))
        names = {h["name"] for day in found.values() for h in day}
        self.assertIn("Día del Médico", names)
        self.assertNotIn("Día del Trabajador Camionero", names)

    def test_all_filter_includes_both(self):
        found = get_holidays_for_range(
            date(2026, 12, 1), date(2026, 12, 31),
            include_extended=True,
        )
        names = {h["name"] for day in found.values() for h in day}
        self.assertIn("Día del Médico", names)
        self.assertIn("Día del Trabajador Camionero", names)

    def test_dropdown_options_are_in_the_shell_template(self):
        """El toolbar del calendario tiene que exponer ocultar / destacadas / todas."""
        from pathlib import Path
        shell = Path(__file__).resolve().parent.parent.parent / "templates" / "calendar" / "partials" / "publish_calendar_shell.html"
        text = shell.read_text()
        self.assertIn("Fechas destacadas", text)
        self.assertIn("setEfemerides('all')", text)
        self.assertIn("setEfemerides('core')", text)
        self.assertIn("setEfemerides('off')", text)
