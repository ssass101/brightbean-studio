"""Downscaled JPEG previews of library media, for AI vision input."""

from __future__ import annotations

import io

# Long edge Claude's vision models work at best; larger images are
# downscaled by the model anyway, so sending more only costs bandwidth.
PREVIEW_MAX_EDGE = 1568
# Don't pull huge originals into the web worker's memory for a preview.
PREVIEW_MAX_SOURCE_BYTES = 40 * 1024 * 1024


def preview_source(asset):
    """Return ``(field_file, is_thumbnail)`` to preview ``asset``, or ``(None, False)``.

    Images and GIFs preview from the original (or the thumbnail when the
    original is too large); videos and anything else from their thumbnail.
    """
    from apps.media_library.models import MediaAsset

    if asset.media_type in (MediaAsset.MediaType.IMAGE, MediaAsset.MediaType.GIF) and asset.file:
        if asset.file_size and asset.file_size > PREVIEW_MAX_SOURCE_BYTES:
            return (asset.thumbnail, True) if asset.thumbnail else (None, False)
        return asset.file, False
    if asset.thumbnail:
        return asset.thumbnail, True
    return None, False


def render_preview_jpeg(field_file, max_edge: int = PREVIEW_MAX_EDGE) -> bytes:
    """Read an image from storage and return it as a downscaled RGB JPEG."""
    from PIL import Image, ImageOps

    with field_file.open("rb") as fh:
        img = Image.open(fh)
        img = ImageOps.exif_transpose(img)
        img.thumbnail((max_edge, max_edge))
        if img.mode not in ("RGB", "L"):
            background = Image.new("RGB", img.size, (255, 255, 255))
            rgba = img.convert("RGBA")
            background.paste(rgba, mask=rgba.split()[-1])
            img = background
        out = io.BytesIO()
        img.convert("RGB").save(out, format="JPEG", quality=85)
    return out.getvalue()
