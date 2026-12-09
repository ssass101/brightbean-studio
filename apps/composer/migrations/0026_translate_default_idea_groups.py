"""Rename the default Idea columns (and the intro idea) to Spanish.

Workspaces created before the UI was translated got their default Kanban
columns seeded with English names ("Unassigned", "To Do", ...) and an English
intro card. Only rows that still carry the exact original text are touched,
so a column or idea the user already renamed is left alone.
"""

from django.db import migrations

GROUP_NAMES = {
    "Unassigned": "Sin asignar",
    "To Do": "Por hacer",
    "In Progress": "En proceso",
    "Done": "Listo",
}

INTRO_EN_TITLE = "This is a place to plan ✍️ your content"
INTRO_EN_DESC = (
    "Save your Ideas before converting them into posts. Brainstorm, plan ahead, "
    "and keep everything organized in one place."
)
INTRO_ES_TITLE = "Este es tu espacio para planificar ✍️ tu contenido"
INTRO_ES_DESC = (
    "Guarda tus ideas antes de convertirlas en publicaciones. Haz lluvia de ideas, "
    "planifica con tiempo y ten todo organizado en un solo lugar."
)


def _apply(apps, names, old_title, old_desc, new_title, new_desc):
    IdeaGroup = apps.get_model("composer", "IdeaGroup")
    Idea = apps.get_model("composer", "Idea")
    for old, new in names.items():
        IdeaGroup.objects.filter(name=old).update(name=new)
    Idea.objects.filter(title=old_title).update(title=new_title)
    Idea.objects.filter(description=old_desc).update(description=new_desc)


def forwards(apps, schema_editor):
    _apply(apps, GROUP_NAMES, INTRO_EN_TITLE, INTRO_EN_DESC, INTRO_ES_TITLE, INTRO_ES_DESC)


def backwards(apps, schema_editor):
    _apply(
        apps,
        {v: k for k, v in GROUP_NAMES.items()},
        INTRO_ES_TITLE,
        INTRO_ES_DESC,
        INTRO_EN_TITLE,
        INTRO_EN_DESC,
    )


class Migration(migrations.Migration):
    dependencies = [
        ("composer", "0025_platformpost_inherits_approval"),
    ]

    operations = [migrations.RunPython(forwards, backwards)]
