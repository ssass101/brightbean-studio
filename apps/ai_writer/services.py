"""In-app AI writing: caption proposals and brand voice from past posts.

One Claude call per action, with structured JSON output. The API key lives
in the ``ANTHROPIC_API_KEY`` environment variable; without it every entry
point raises ``AiNotConfiguredError`` and the UI hides or disables its buttons.
"""

from __future__ import annotations

import base64
import contextlib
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


def _call_json(*, system: str, content: list, schema: dict, max_tokens: int = 4000, effort: str = "low") -> dict:
    """One structured-output request; returns the parsed JSON object."""
    import anthropic

    client = _client()
    try:
        response = client.beta.messages.create(
            model=settings.AI_MODEL,
            max_tokens=max_tokens,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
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
        "seen": {"type": "string"},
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
        },
    },
    "required": ["seen", "options"],
    "additionalProperties": False,
}

_CAPTION_SYSTEM = f"""Sos el redactor de redes sociales de una agencia argentina y escribís captions listos para publicar para una marca cliente.

Cómo trabajás:
1. Primero mirá la pieza (las imágenes o los fotogramas del video, en orden) y describí en "seen", en 2 a 4 oraciones, qué se ve concretamente: qué producto, objeto, lugar o persona aparece, materiales, colores, textos sobreimpresos, qué pasa en el video. Esa descripción es la base del caption.
2. Después escribí {CAPTION_OPTIONS} captions distintos entre sí, cada uno con un enfoque breve ("angle", de 2 a 5 palabras).

Reglas:
- Cada caption tiene que hablar de lo que se ve en esta pieza puntual: nombrá el producto o la situación, sus detalles visibles y para qué sirve. Si alguien lee el caption sin ver la imagen, tiene que poder imaginarla.
- Prohibido el relleno genérico que serviría para cualquier marca: "Te presentamos…", "Lo pensamos con cuidado…", "Hay cosas que se eligen…", "Mirá cada detalle", "forme parte de tu día a día". Si una frase podría ir en el post de otra marca, reescribila.
- Copiá la voz de la marca: tono, largo, estructura, emojis, hashtags y llamados a la acción como en sus publicaciones anteriores (si te las paso, son la mejor referencia).
- El pedido del usuario es una pista de qué destacar, no un texto para copiar literal.
- No inventes precios, promociones, medidas, fechas ni datos que no estén en la pieza, el texto actual o el contexto de la marca.
- Español rioplatense, salvo que la marca escriba distinto. Respetá el largo y el formato de cada red indicada."""

# 16 frames at 576px wide: a 9:16 reel frame is 576x1024, about 790 image
# tokens, so one video costs ~12.6k input tokens (6 frames at 768px was ~8.4k).
VIDEO_FRAMES = 16
VIDEO_MAX_BYTES = 300 * 1024 * 1024
FRAME_WIDTH = 576


@dataclass
class CaptionOption:
    caption: str
    angle: str


@dataclass
class CaptionResult:
    options: list
    seen: str
    media_seen: int


def _jpeg_block(data: bytes) -> dict:
    return {
        "type": "image",
        "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(data).decode()},
    }


def _video_frames(asset, count: int = VIDEO_FRAMES) -> list[bytes]:
    """Download a video and pull ``count`` evenly spaced frames from it."""
    import os
    import tempfile

    from apps.media_library.services import extract_video_frames, extract_video_metadata
    from apps.media_library.storage import download_to_path

    if not asset.file or (asset.file_size and asset.file_size > VIDEO_MAX_BYTES):
        return []
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=f".{asset.file_extension or 'mp4'}", delete=False) as tmp:
            tmp_path = tmp.name
        download_to_path(asset.file, tmp_path)
        duration = asset.duration or extract_video_metadata(tmp_path).get("duration_seconds") or 0
        if not duration:
            return []
        timestamps = [round(duration * (i + 0.5) / count, 3) for i in range(count)]
        return [f for f in extract_video_frames(tmp_path, timestamps, width=FRAME_WIDTH, timeout=30) if f]
    except Exception:
        LOG.warning("AI captions: could not read video %s", asset.id, exc_info=True)
        return []
    finally:
        if tmp_path:
            with contextlib.suppress(OSError):
                os.unlink(tmp_path)


def _media_blocks(assets) -> tuple[list, int]:
    """Content blocks for the post's media, and how many pieces made it in.

    Videos go in as a few frames spread over their length, so the model
    sees what happens in the reel and not just its cover.
    """
    from apps.media_library.models import MediaAsset
    from apps.media_library.previews import preview_source, render_preview_jpeg

    blocks: list = []
    seen = 0
    for n, asset in enumerate(assets, start=1):
        if asset.media_type == MediaAsset.MediaType.VIDEO:
            frames = _video_frames(asset)
            if not frames and asset.thumbnail:
                with contextlib.suppress(Exception):
                    frames = [render_preview_jpeg(asset.thumbnail)]
            if frames:
                seen += 1
                blocks.append({"type": "text", "text": f"Pieza {n}: video, {len(frames)} fotogramas en orden."})
                blocks.extend(_jpeg_block(f) for f in frames)
            continue
        if seen >= MAX_IMAGES:
            continue
        source, _ = preview_source(asset)
        if source is None:
            continue
        try:
            data = render_preview_jpeg(source)
        except Exception:
            LOG.warning("AI captions: could not read media %s", asset.id, exc_info=True)
            continue
        seen += 1
        blocks.append({"type": "text", "text": f"Pieza {n}: imagen."})
        blocks.append(_jpeg_block(data))
    return blocks, seen


def _voice_examples(workspace, limit: int = 6) -> list[str]:
    return [c[:1200] for c in recent_captions(workspace, limit=limit)]


def generate_captions(*, workspace, draft: str = "", instructions: str = "", platforms=(), assets=()) -> CaptionResult:
    """Propose caption options for a post, looking at its images and video frames."""
    content, media_seen = _media_blocks(assets)
    if assets and not media_seen:
        raise AiUnavailableError("No pude abrir la imagen o el video de la publicación. Probá de nuevo en un rato.")
    if not media_seen and not draft.strip():
        raise AiUnavailableError("Subí la imagen o el video de la publicación para que la IA vea de qué se trata.")
    parts = [_brand_context(workspace)]
    examples = _voice_examples(workspace)
    if examples:
        parts.append(
            "Publicaciones anteriores de la marca (imitá su voz y formato, no su contenido):\n\n"
            + "\n\n---\n\n".join(examples)
        )
    if platforms:
        parts.append("Redes donde se publica: " + ", ".join(platforms))
    if draft.strip():
        parts.append("Texto actual de la publicación (mejoralo, conservando los datos):\n" + draft.strip())
    if instructions.strip():
        parts.append("Pista del usuario sobre qué destacar: " + instructions.strip())
    content.append({"type": "text", "text": "\n\n".join(parts)})
    data = _call_json(system=_CAPTION_SYSTEM, content=content, schema=_CAPTION_SCHEMA, effort="medium", max_tokens=8000)
    options = [
        CaptionOption(caption=o["caption"].strip(), angle=o["angle"].strip())
        for o in data.get("options", [])
        if o.get("caption", "").strip()
    ]
    if not options:
        raise AiUnavailableError("La IA no devolvió propuestas. Probá de nuevo.")
    return CaptionResult(
        options=options[:CAPTION_OPTIONS], seen=(data.get("seen") or "").strip(), media_seen=media_seen
    )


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


# ---------------------------------------------------------------------------
# Content ideas from past posts
# ---------------------------------------------------------------------------

IDEAS_COUNT = 8
IDEAS_FROM_NEW_PILLARS = 2

_IDEAS_SCHEMA = {
    "type": "object",
    "properties": {
        "pillars": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"name": {"type": "string"}, "description": {"type": "string"}},
                "required": ["name", "description"],
                "additionalProperties": False,
            },
        },
        "missing_pillars": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"name": {"type": "string"}, "why": {"type": "string"}},
                "required": ["name", "why"],
                "additionalProperties": False,
            },
        },
        "ideas": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "description": {"type": "string"},
                    "pillar": {"type": "string"},
                    "new_pillar": {"type": "boolean"},
                },
                "required": ["title", "description", "pillar", "new_pillar"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["pillars", "missing_pillars", "ideas"],
    "additionalProperties": False,
}

_IDEAS_SYSTEM = f"""Sos el estratega de contenido de una agencia argentina de redes sociales. Leés las publicaciones pasadas de una marca cliente y proponés ideas para sus próximos posts.

Cómo trabajás:
1. Detectá los pilares de contenido que la marca ya usa (entre 3 y 6): los temas o tipos de post que se repiten. Cada pilar con un nombre corto (1 a 3 palabras, sirve como etiqueta) y una descripción de una oración.
2. Detectá 1 o 2 pilares que la marca está omitiendo y le convendrían según su rubro y su público (por ejemplo: detrás de escena, testimonios, educativo, comunidad), con una oración de por qué.
3. Proponé {IDEAS_COUNT} ideas de publicaciones: unas {IDEAS_COUNT - IDEAS_FROM_NEW_PILLARS} repartidas entre los pilares que ya usa y {IDEAS_FROM_NEW_PILLARS} para los pilares omitidos (con "new_pillar" en true). En "pillar" poné el nombre exacto del pilar.

Reglas para cada idea:
- "title": qué se publica, concreto y en menos de 80 caracteres (ej.: "Reel: cómo se arma una caja de regalo paso a paso"). Indicá el formato si suma (reel, carrusel, historia, foto).
- "description": 2 o 3 oraciones con el enfoque, qué mostrar y un posible gancho o llamado a la acción. No escribas el caption completo.
- Que sean específicas de esta marca y sus productos, no consejos genéricos que servirían para cualquiera.
- No repitas publicaciones que ya hizo ni ideas que ya están en el tablero.
- No inventes precios, promociones, fechas ni datos que no aparezcan en el material.
- Español rioplatense, salvo que la marca escriba distinto."""


@dataclass
class IdeasResult:
    ideas: list
    pillars: list
    missing_pillars: list
    sample_count: int


def propose_ideas(workspace, *, instructions: str = "", existing_titles=()) -> IdeasResult:
    """Read past captions, detect content pillars and propose post ideas (not saved)."""
    captions = recent_captions(workspace)
    has_brand = bool(workspace.description or any(workspace.brand_voice.values()))
    if len(captions) < 3 and not has_brand:
        raise AiUnavailableError(
            "Este cliente tiene muy pocas publicaciones para detectar sus pilares. "
            "Completa la voz de marca en la configuración y vuelve a intentarlo."
        )
    parts = [_brand_context(workspace)]
    if captions:
        parts.append(
            f"Publicaciones anteriores ({len(captions)}, las más recientes primero):\n\n"
            + "\n\n---\n\n".join(c[:1500] for c in captions)
        )
    titles = [t for t in existing_titles if t][:60]
    if titles:
        parts.append("Ideas que ya están en el tablero (no las repitas):\n- " + "\n- ".join(titles))
    if instructions.strip():
        parts.append("Pedido del usuario para esta tanda de ideas: " + instructions.strip())
    data = _call_json(
        system=_IDEAS_SYSTEM,
        content=[{"type": "text", "text": "\n\n".join(parts)}],
        schema=_IDEAS_SCHEMA,
        effort="medium",
        max_tokens=8000,
    )
    ideas = [
        {
            "title": i["title"].strip()[:255],
            "description": (i.get("description") or "").strip(),
            "pillar": (i.get("pillar") or "").strip(),
            "new_pillar": bool(i.get("new_pillar")),
        }
        for i in data.get("ideas", [])
        if (i.get("title") or "").strip()
    ][: IDEAS_COUNT + 2]
    if not ideas:
        raise AiUnavailableError("La IA no devolvió ideas. Probá de nuevo.")
    return IdeasResult(
        ideas=ideas,
        pillars=[p for p in data.get("pillars", []) if (p.get("name") or "").strip()],
        missing_pillars=[p for p in data.get("missing_pillars", []) if (p.get("name") or "").strip()],
        sample_count=len(captions),
    )
