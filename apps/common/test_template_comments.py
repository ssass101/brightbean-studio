"""No `{# ... #}` comment may span lines.

Django's `{# #}` is single-line only. Opened on one line and closed on the
next, it is not a comment at all — the text renders to the page. This has
shipped four times now, most recently into the client approval portal, where
a client reviewing posts saw a note about scrollHeight sitting in the middle
of the caption.

A grep is the whole fix: `{% comment %}` is the multi-line form.
"""

import pathlib

from django.conf import settings
from django.test import SimpleTestCase


def _template_dirs():
    dirs = []
    for engine in settings.TEMPLATES:
        dirs.extend(pathlib.Path(d) for d in engine.get("DIRS", []))
    return [d for d in dirs if d.exists()]


class TemplateCommentTests(SimpleTestCase):
    def test_no_multiline_hash_comments(self):
        offenders = []
        for root in _template_dirs():
            for path in sorted(root.rglob("*.html")):
                for lineno, line in enumerate(path.read_text().splitlines(), 1):
                    _, _, after_open = line.partition("{#")
                    if after_open and "#}" not in after_open:
                        offenders.append(f"{path}:{lineno}: {line.strip()[:90]}")

        self.assertEqual(
            offenders,
            [],
            "A {# #} comment left open at end of line renders as visible text. "
            "Use {% comment %}…{% endcomment %} instead:\n  " + "\n  ".join(offenders),
        )
