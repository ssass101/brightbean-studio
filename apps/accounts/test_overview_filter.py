"""La tarjeta KPI del resumen filtra las cuentas de abajo al hacer click.

El filtrado corre en el browser con Alpine (ver overview.html); acá
chequeamos que el template emita los atributos con los que trabaja ese
filtro: el x-data con `filter`, los x-show por cuenta con `showsAccount`, y
los x-show por cliente leyendo `row.counts`.

Sin estos, el click en el KPI no haría nada visible.
"""

from pathlib import Path

from django.test import SimpleTestCase


TEMPLATE = (
    Path(__file__).resolve().parent.parent.parent
    / "templates" / "accounts" / "overview.html"
)


class OverviewFilterMarkupTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.html = TEMPLATE.read_text()

    def test_kpis_toggle_the_filter(self):
        """Las cuatro tarjetas tienen que ser botones con toggle(status)."""
        for status in ("empty", "low", "disconnected", "ok"):
            self.assertIn(
                f"toggle('{status}')", self.html,
                f"Falta el click handler para {status}",
            )

    def test_each_account_row_is_hideable(self):
        self.assertIn('x-show="showsAccount', self.html)
        self.assertIn("{{ item.status }}", self.html)

    def test_each_client_card_hides_when_no_account_matches(self):
        """row.counts se usa para ocultar al cliente si ninguna de sus cuentas sobrevive al filtro."""
        self.assertIn("row.counts.empty", self.html)
        self.assertIn("row.counts.low", self.html)
        self.assertIn("row.counts.disconnected", self.html)
        self.assertIn("row.counts.ok", self.html)

    def test_there_is_a_way_out(self):
        """Un chip Mostrar todas evita que alguien quede con el filtro puesto sin darse cuenta."""
        self.assertIn("Mostrar todas", self.html)
