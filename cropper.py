"""Produce PNG views of one entry from its source page image.

The images are a navigation aid for the human reviewer, never an automated
input. An entry's position comes from layout.py (snapped to the printed ruled
sections) when available, else from Claude's crop_box. Both are fractional
(0..1). Crops are padded so handwriting that overflows the ruled space stays
visible. If the source image is missing we return None and the UI falls back
to "no image available".
"""

import io
from pathlib import Path

import config

try:
    from PIL import Image, ImageOps
    PIL_AVAILABLE = True
except Exception:  # pragma: no cover
    Image = ImageOps = None
    PIL_AVAILABLE = False


def _open_oriented(img_path):
    """Open applying EXIF orientation, so crops match what Claude read.

    Images normalised by `register prep` have no EXIF tag, so this is a no-op
    for them; un-prepped phone photos still display upright here.
    """
    return ImageOps.exif_transpose(Image.open(img_path)).convert("RGB")


def crop_png(source_page: str, box: dict, pad: float = config.CROP_PAD_FRAC) -> bytes | None:
    """Return PNG bytes for the padded crop, or None if unavailable."""
    if not PIL_AVAILABLE:
        return None

    img_path = _resolve_image(source_page)
    if img_path is None:
        return None

    try:
        with _open_oriented(img_path) as im:
            w, h = im.size
            pad_px = int(pad * h)

            left = max(0, int(box["x0"] * w) - pad_px)
            top = max(0, int(box["y0"] * h) - pad_px)
            right = min(w, int(box["x1"] * w) + pad_px)
            bottom = min(h, int(box["y1"] * h) + pad_px)
            if right <= left or bottom <= top:
                left, top, right, bottom = 0, 0, w, h

            crop = im.crop((left, top, right, bottom))
            buf = io.BytesIO()
            crop.save(buf, format="PNG")
            return buf.getvalue()
    except Exception:
        return None


def full_png(source_page: str, max_width: int = 1400) -> bytes | None:
    """Return the whole page (downscaled) as PNG bytes, for the fallback view."""
    if not PIL_AVAILABLE:
        return None
    img_path = _resolve_image(source_page)
    if img_path is None:
        return None
    try:
        with _open_oriented(img_path) as im:
            if im.width > max_width:
                ratio = max_width / im.width
                im = im.resize((max_width, int(im.height * ratio)))
            buf = io.BytesIO()
            im.save(buf, format="PNG")
            return buf.getvalue()
    except Exception:
        return None


def marked_png(source_page: str, box: dict, max_width: int = 1400) -> bytes | None:
    """Return the whole page with the entry's box drawn on it.

    This is the default review view: robust to imprecise coordinates because the
    full page is always visible and the rectangle just guides the eye.
    """
    if not PIL_AVAILABLE:
        return None
    img_path = _resolve_image(source_page)
    if img_path is None:
        return None
    try:
        from PIL import ImageDraw
        with _open_oriented(img_path) as im:
            if im.width > max_width:
                ratio = max_width / im.width
                im = im.resize((max_width, int(im.height * ratio)))
            w, h = im.size
            if box:
                d = ImageDraw.Draw(im)
                x0, y0 = int(box["x0"] * w), int(box["y0"] * h)
                x1, y1 = int(box["x1"] * w), int(box["y1"] * h)
                lw = max(2, h // 200)
                d.rectangle([x0, y0, x1, y1], outline=(232, 99, 90), width=lw)
            buf = io.BytesIO()
            im.save(buf, format="PNG")
            return buf.getvalue()
    except Exception:
        return None


REGION_PAD = 0.45      # pad a snapped crop by this share of a section's height


def region_crop_png(source_page: str, region: dict) -> bytes | None:
    """Crop to a snapped region, padded above and below by part of a section
    (people often write over the lines) and full width."""
    if not PIL_AVAILABLE:
        return None
    img_path = _resolve_image(source_page)
    if img_path is None:
        return None
    try:
        with _open_oriented(img_path) as im:
            w, h = im.size
            sec_h = (region["y1"] - region["y0"]) / max(1, region["span"])
            pad = REGION_PAD * sec_h
            top = max(0, int((region["y0"] - pad) * h))
            bottom = min(h, int((region["y1"] + pad) * h))
            if bottom <= top:
                return None
            crop = im.crop((0, top, w, bottom))
            buf = io.BytesIO()
            crop.save(buf, format="PNG")
            return buf.getvalue()
    except Exception:
        return None


def region_marked_png(source_page: str, region: dict, max_width: int = 1400) -> bytes | None:
    """Whole page with the entry's snapped region shaded, following the ruled
    lines (so tilted or curved pages are outlined accurately)."""
    if not PIL_AVAILABLE:
        return None
    img_path = _resolve_image(source_page)
    if img_path is None:
        return None
    try:
        from PIL import ImageDraw
        with _open_oriented(img_path) as im:
            if im.width > max_width:
                ratio = max_width / im.width
                im = im.resize((max_width, int(im.height * ratio)))
            w, h = im.size
            poly = [(x * w, y * h) for x, y in region["top"]] + \
                   [(x * w, y * h) for x, y in reversed(region["bottom"])]
            overlay = Image.new("RGBA", im.size, (0, 0, 0, 0))
            d = ImageDraw.Draw(overlay)
            d.polygon(poly, fill=(232, 99, 90, 50))
            lw = max(2, h // 250)
            d.line(poly + [poly[0]], fill=(232, 99, 90, 255), width=lw)
            im = Image.alpha_composite(im.convert("RGBA"), overlay).convert("RGB")
            buf = io.BytesIO()
            im.save(buf, format="PNG")
            return buf.getvalue()
    except Exception:
        return None


def _resolve_image(source_page: str) -> Path | None:
    """source_page is a filename; look for it under images/."""
    name = Path(source_page).name
    candidate = config.IMAGES_DIR / name
    if candidate.exists():
        return candidate
    # Fall back to any case-insensitive match.
    for p in config.IMAGES_DIR.glob("*"):
        if p.name.lower() == name.lower():
            return p
    return None
