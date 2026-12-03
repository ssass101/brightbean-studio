"""Las efemérides vienen en dos niveles: "core" aparece por defecto, "extended"
se suma cuando el usuario pide "ver todas". Antes eran 44 entradas y faltaba
cualquier día del rubro (Médico, Contador, Arquitecto); Sergio pidió ampliar el
catálogo sin que se llene el calendario con todo de una.
"""

from datetime import date

from django.test import SimpleTestCase

from apps.calendar.holidays import _load_holidays, get_holidays_for_range, resolve_date


class HolidaysDatasetTests(SimpleTestCase):
    def test_every_entry_resolves_for_the_current_year(self):
        """Un typo en el JSON (mes 13, nth sin weekday) sale a la luz acá."""
        for entry in _load_holidays():
            d = resolve_date(entry, 2027)
            self.assertIsNotNone(d, f"No resolvió: {entry!r}")

    def test_every_entry_has_a_tier(self):
        """Taguear explícitamente evita que una omisión lo mande al tier equivocado."""
        for entry in _load_holidays():
            self.assertIn(entry.get("tier"), {"core", "extended"}, f"Sin tier: {entry!r}")

    def test_dia_del_medico_is_in_the_catalogue(self):
        """Caso puntual pedido por el usuario — y vive en core, no en extended."""
        found = get_holidays_for_range(date(2026, 12, 1), date(2026, 12, 31))
        names = [h["name"] for h in found.get("2026-12-03", [])]
        self.assertIn("Día del Médico", names)

    def test_navidad_and_dia_del_medico_both_show_by_default(self):
        """Core incluye tanto feriados como profesiones comunes."""
        found = get_holidays_for_range(date(2026, 12, 1), date(2026, 12, 31))
        all_names = {h["name"] for day in found.values() for h in day}
        self.assertIn("Navidad", all_names)
        self.assertIn("Día del Médico", all_names)
        self.assertIn("Día del Contador", all_names)


class HolidaysTierFilterTests(SimpleTestCase):
    def test_default_omits_extended(self):
        """El Día del Trabajador Camionero es extended: fuera del default."""
        found = get_holidays_for_range(date(2026, 12, 1), date(2026, 12, 31))
        names = {h["name"] for day in found.values() for h in day}
        self.assertNotIn("Día del Trabajador Camionero", names)

    def test_include_extended_adds_them(self):
        found = get_holidays_for_range(
            date(2026, 12, 1), date(2026, 12, 31),
            include_extended=True,
        )
        names = {h["name"] for day in found.values() for h in day}
        self.assertIn("Día del Trabajador Camionero", names)
        # Lo core sigue estando; el toggle suma, no reemplaza.
        self.assertIn("Día del Médico", names)
        self.assertIn("Navidad", names)

    def test_tier_arrives_in_the_entry(self):
        found = get_holidays_for_range(
            date(2026, 12, 3), date(2026, 12, 3),
            include_extended=True,
        )
        by_name = {h["name"]: h for h in found["2026-12-03"]}
        self.assertEqual(by_name["Día del Médico"]["tier"], "core")
