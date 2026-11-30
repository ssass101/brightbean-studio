from urllib.parse import urlparse

from .base import *  # noqa: F401, F403

DEBUG = False

# Security
SECURE_SSL_REDIRECT = True
SECURE_HSTS_SECONDS = 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_REDIRECT_EXEMPT = [r"^health/$"]

# Django compara el header Origin de cada POST contra este listado. Sin él,
# el único origen aceptado es el que Django deduce del request, y basta con
# que el proxy no reenvíe X-Forwarded-Proto en alguna ruta para que lo arme
# como http:// y rechace el POST con 403. Le pasó a un cliente al entrar por
# el magic link, que es justo donde más caro sale: la persona no tiene
# sesión, no entiende el error y no puede hacer nada.
#
# Se arma solo con APP_URL y ALLOWED_HOSTS para no sumar otra variable de
# entorno que haya que acordarse de configurar al mover el dominio.
CSRF_TRUSTED_ORIGINS = sorted(
    {
        f"https://{host.lstrip('.')}" if not host.startswith(".") else f"https://*{host}"
        for host in [urlparse(APP_URL).hostname or "", *ALLOWED_HOSTS]  # noqa: F405
        if host and host not in {"*", "localhost", "127.0.0.1"}
    }
    | set(env.list("CSRF_TRUSTED_ORIGINS", default=[]))  # noqa: F405
)

# Lax y no Strict: el cliente llega al portal desde un link en su correo, que
# para el navegador es una navegación entre sitios. Con Strict la cookie no
# viaja en ese primer salto y la verificación falla en el paso siguiente.
CSRF_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_SAMESITE = "Lax"

# Página propia en vez del "Prohibido (403)" pelado de Django: quien la ve es
# un cliente, no alguien del equipo.
CSRF_FAILURE_VIEW = "apps.client_portal.views.csrf_failure"

# Logging
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": "{levelname} {asctime} {module} {message}",
            "style": "{",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "verbose",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": "WARNING",
    },
    "loggers": {
        "django": {
            "handlers": ["console"],
            "level": "WARNING",
            "propagate": False,
        },
        "apps": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": False,
        },
        "gunicorn.error": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": False,
        },
    },
}
