"""In-app AI writing: caption proposals and brand voice from past posts.

One Claude call per action, with structured JSON output. The API key lives
in the ``ANTHROPIC_API_KEY`` environment variable; without it every entry
point raises ``AiNotConfiguredError`` and the UI hides or disables its buttons.
"""

from __future__ import annotations

import base64
import json
import logging
from dataclasses import dataclass

from django.conf import settings

LOG = logging.getLogger(__name__)

MAX_IMAGES = 5
CAPTION_OPTIONS = 3
VOICE_SAMPLE_POSTS = 40


class AiNotConfiguredError(RuntimeError):
    """No API key is set for the AI assistant."""


class AiUnavailableError(RuntimeError):
    """The AI call failed or was declined; the message is safe to show."""


def is_configured() -> bool:
    return bool(getattr(settings, "ANTHROPIC_API_KEY", ""))


def _client():
    if not is_configured():
        raise AiNotConfiguredError("Falta configurar la clave de la IA (ANTHROPIC_API_KEY).")
    import anthropic

    return anthropic.Anthropic(api_key=settings.ANTHROPIC_API_KEY, timeout=90.0)


def _brand_context(workspace) -> str:
    voice = workspace.brand_voice
    lines = [f"Marca: {workspace.name}"]
    if workspace.description:
        lines.append(f"Descripción: {workspace.description}")
    labels = {
        "tone": "Tono",
        "audience": "Público",
        "caption_style": "Estilo de captions",
        "emoji_usage": "Uso de emojis",
        "avoid": "Qué evitar",
    }
    for key, label in labels.items():
        if voice.get(key):
            lines.append(f"{label}: {voice[key]}")
    if voice.get("keywords"):
        lines.append("Palabras clave: " + ", ".join(voice["keywords"]))
    if voice.get("hashtags"):
        lines.append("Hashtags frecuentes: " + " ".join(voice["hashtags"]))
    return "\n".join(lines)


def _call_json(*, system: str, content: list, schema: dict, max_tokens: int = 4000) -> dict:
    """One structured-output request; returns the parsed JSON object."""
    import anthropic

    client = _client()
    try:
        response = client.beta.messages.create(
            model=settings.AI_MODEL,
            max_tokens=max_tokens,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}},
            system=system,
            messages=[{"role": "user", "content": content}],
        )
    except anthropic.AuthenticationError as exc:
        raise AiUnavailableError("La clave de la IA no es válida. Revisala en Railway (ANTHROPIC_API_KEY).") from exc
    except anthropic.PermissionDeniedError as exc:
        raise AiUnavailableError("La cuenta de la IA no tiene permiso o se quedó sin crédito.") from exc
    except anthropic.RateLimitError as exc:
        raise AiUnavailableError("La IA está saturada en este momento. Probá de nuevo en un minuto.") from exc
    except anthropic.BadRequestError as exc:
        LOG.warning("AI request rejected: %s", exc)
        if "credit" in str(exc).lower():
            raise AiUnavailableError(
                "La cuenta de la IA se quedó sin crédito. Cargá saldo en console.anthropic.com."
            ) from exc
        raise AiUnavailableError("La IA no pudo procesar el pedido.") from exc
    except (anthropic.APIStatusError, anthropic.APIConnectionError) as exc:
        LOG.warning("AI request failed: %s", exc)
        raise AiUnavailableError("No se pudo conectar con la IA. Probá de nuevo.") from exc

    if response.stop_reason == "refusal":
        raise AiUnavailableError("La IA no quiso responder este pedido.")
    if response.stop_reason == "max_tokens":
        raise AiUnavailableError("La respuesta de la IA quedó cortada. Probá de nuevo.")
    text = next((b.text for b in response.content if b.type == "text"), "")
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise AiUnavailableError("La IA devolvió una respuesta que no se pudo leer.") from exc


# ---------------------------------------------------------------------------
# Captions
# ---------------------------------------------------------------------------

_CAPTION_SCHEMA = {
    "type": "object",
    "properties": {
        "options": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "caption": {"type": "string"},
                    "angle": {"type": "string"},
                },
                "required": ["caption", "angle"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["options"],
    "additionalProperties": False,
}

_CAPTION_SYSTEM = (
    "Sos redactor de redes sociales de una agencia argentina. Escribís captions listos para publicar, "
    "en español rioplatense neutro (salvo que la voz de la marca indique otra cosa), con la voz de la marca "
    "que te pasan. Usá lo que se ve en las imágenes, pero no inventes datos, precios, promociones ni "
    "afirmaciones que no estén en las imágenes, el borrador o el contexto de la marca. "
    "Respetá el largo y el formato propios de cada red indicada. "
    f"Devolvé {CAPTION_OPTIONS} opciones distintas entre sí, cada una con un enfoque breve (angle) de 2 a 5 palabras."
)


@dataclass
class CaptionOption:
    caption: str
    angle: str


def _image_blocks(assets) -> list:
    from apps.media_library.previews import preview_source, render_preview_jpeg

    blocks = []
    for asset in assets:
        if len(blocks) >= MAX_IMAGES:
            break
        source, _ = preview_source(asset)
        if source is None:
            continue
        try:
            data = render_preview_jpeg(source)
        except Exception:
            LOG.warning("AI captions: could not read media %s", asset.id, exc_info=True)
            continue
        blocks.append(
            {
                "type": "image",
                "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(data).decode()},
            }
        )
    return blocks


def generate_captions(
    *, workspace, draft: str = "", instructions: str = "", platforms=(), assets=()
) -> list[CaptionOption]:
    """Propose caption options for a post, looking at its images."""
    content = _image_blocks(assets)
    parts = [_brand_context(workspace)]
    if platforms:
        parts.append("Redes donde se publica: " + ", ".join(platforms))
    if draft.strip():
        parts.append("Borrador o texto actual (mejoralo, conservando los datos):\n" + draft.strip())
    else:
        parts.append("No hay texto todavía: escribilo a partir de las imágenes y la marca.")
    if instructions.strip():
        parts.append("Pedido del usuario: " + instructions.strip())
    if not content and not draft.strip() and not instructions.strip():
        raise AiUnavailableError("Subí una imagen o escribí una idea para que la IA tenga de dónde partir.")
    content.append({"type": "text", "text": "\n\n".join(parts)})
    data = _call_json(system=_CAPTION_SYSTEM, content=content, schema=_CAPTION_SCHEMA)
    options = [
        CaptionOption(caption=o["caption"].strip(), angle=o["angle"].strip())
        for o in data.get("options", [])
        if o.get("caption", "").strip()
    ]
    if not options:
        raise AiUnavailableError("La IA no devolvió propuestas. Probá de nuevo.")
    return options[:CAPTION_OPTIONS]


# ---------------------------------------------------------------------------
# Brand voice
# ---------------------------------------------------------------------------

_VOICE_SCHEMA = {
    "type": "object",
    "properties": {
        "tone": {"type": "string"},
        "audience": {"type": "string"},
        "caption_style": {"type": "string"},
        "emoji_usage": {"type": "string"},
        "keywords": {"type": "array", "items": {"type": "string"}},
        "hashtags": {"type": "array", "items": {"type": "string"}},
        "avoid": {"type": "string"},
    },
    "required": ["tone", "audience", "caption_style", "emoji_usage", "keywords", "hashtags", "avoid"],
    "additionalProperties": False,
}

_VOICE_SYSTEM = (
    "Analizás publicaciones pasadas de una marca y describís su voz para que un redactor pueda imitarla. "
    "Escribí en español, concreto y breve (una o dos oraciones por campo), basado solo en lo que muestran "
    "los textos: tono; público al que le habla; estilo de los captions (largo, estructura, saltos de línea, "
    "llamados a la acción); uso de emojis; palabras o frases que se repiten (keywords, máximo 12); "
    "hashtags más usados (máximo 12, con #); y qué evita la marca. Si algo no se puede deducir, dejalo vacío."
)


def recent_captions(workspace, limit: int = VOICE_SAMPLE_POSTS) -> list[str]:
    """Captions of the workspace's posts, published ones first."""
    from django.db.models import Exists, OuterRef

    from apps.composer.models import PlatformPost, Post

    published = PlatformPost.objects.filter(post_id=OuterRef("pk"), status="published")
    qs = (
        Post.objects.filter(workspace=workspace)
        .exclude(caption="")
        .annotate(is_published=Exists(published))
        .order_by("-is_published", "-created_at")
    )
    return [p.caption for p in qs[:limit]]


def propose_brand_voice(workspace) -> dict:
    """Read past captions and propose a brand voice profile (not saved)."""
    captions = recent_captions(workspace)
    if len(captions) < 3:
        raise AiUnavailableError("Este cliente tiene muy pocas publicaciones para deducir su voz. Completala a mano.")
    joined = "\n\n---\n\n".join(captions)
    text = f"Marca: {workspace.name}\n"
    if workspace.description:
        text += f"Descripción: {workspace.description}\n"
    text += f"\nPublicaciones ({len(captions)}):\n\n{joined}"
    data = _call_json(system=_VOICE_SYSTEM, content=[{"type": "text", "text": text}], schema=_VOICE_SCHEMA)
    data["hashtags"] = [h if h.startswith("#") else f"#{h}" for h in data.get("hashtags", []) if h.strip()]
    data["sample_count"] = len(captions)
    return data
