"""Borra los borradores vacíos que dejó el autosave al duplicarse.

El tick de autosave no recibía el id del borrador en curso, así que creaba uno
nuevo cada 30 segundos. Subir un carrusel tarda más que eso, de modo que cada
pieza cargada dejó varios posts sin texto, sin media y sin cuentas.

Por defecto solo lista lo que borraría. Para borrar de verdad hay que pasar
--confirmar.
"""

from django.core.management.base import BaseCommand
from django.db.models import Count, Q

from apps.composer.models import Post
from apps.workspaces.models import Workspace


class Command(BaseCommand):
    help = "Lista (o borra con --confirmar) los borradores vacíos que dejó el autosave duplicado."

    def add_arguments(self, parser):
        parser.add_argument(
            "--workspace",
            help="Nombre o id de un cliente. Sin esto, mira todos.",
        )
        parser.add_argument(
            "--confirmar",
            action="store_true",
            help="Borra de verdad. Sin este flag solo muestra qué borraría.",
        )

    def handle(self, *args, **options):
        qs = Post.objects.all()

        if options["workspace"]:
            ws = (
                Workspace.objects.filter(name__iexact=options["workspace"]).first()
                or Workspace.objects.filter(id=options["workspace"]).first()
            )
            if not ws:
                self.stderr.write(self.style.ERROR(f"No encontré el cliente {options['workspace']!r}"))
                return
            qs = qs.filter(workspace=ws)

        # Vacío de verdad: sin texto de ninguna clase, sin media y sin ninguna
        # cuenta destino que haya salido de borrador. Un post con cualquiera de
        # esas cosas es trabajo de alguien y no se toca.
        vacios = (
            qs.annotate(
                n_media=Count("media_attachments", distinct=True),
                n_vivos=Count(
                    "platform_posts",
                    filter=~Q(platform_posts__status="draft"),
                    distinct=True,
                ),
            )
            .filter(
                n_media=0,
                n_vivos=0,
                title="",
                caption="",
                first_comment="",
                internal_notes="",
            )
            .select_related("workspace")
            .order_by("workspace__name", "created_at")
        )

        total = vacios.count()
        if not total:
            self.stdout.write(self.style.SUCCESS("No hay borradores vacíos para limpiar."))
            return

        por_cliente = {}
        for p in vacios:
            por_cliente.setdefault(p.workspace.name, []).append(p)

        for nombre, posts in sorted(por_cliente.items()):
            self.stdout.write(f"\n{nombre}: {len(posts)}")
            for p in posts[:5]:
                self.stdout.write(f"    {p.created_at:%Y-%m-%d %H:%M}  {p.id}")
            if len(posts) > 5:
                self.stdout.write(f"    … y {len(posts) - 5} más")

        if not options["confirmar"]:
            self.stdout.write(
                self.style.WARNING(
                    f"\n{total} borradores vacíos. Esto fue solo una lista: "
                    "volvé a correrlo con --confirmar para borrarlos."
                )
            )
            return

        borrados, _ = Post.objects.filter(pk__in=[p.pk for p in vacios]).delete()
        self.stdout.write(self.style.SUCCESS(f"\nBorrados {total} borradores vacíos."))
