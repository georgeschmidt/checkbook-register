"""Normalise register photos to a horizontal (landscape) upright orientation.

Phone photos carry an EXIF orientation tag, and a register page is often shot
sideways. This module bakes a correct horizontal orientation into the image so
that BOTH Claude (when it reads the handwriting) and the review-UI cropper see
the same pixels — which is what keeps each entry's crop_box aligned.

Rotation modes (`register prep --rotate <mode>`):
  auto  (default) trust raw pixels if already landscape (drops a misleading EXIF
        tag); otherwise apply EXIF orientation and rotate portrait -> landscape.
  exif  apply the camera EXIF orientation only.
  cw    EXIF, then rotate 90 clockwise.
  ccw   EXIF, then rotate 90 counter-clockwise.
  180   EXIF, then rotate 180.
  raw   keep raw pixels exactly, just drop the EXIF tag.

Originals are backed up to images/originals/ before the file is overwritten.
"""

import shutil

import config

try:
    from PIL import Image, ImageOps
    PIL_AVAILABLE = True
except Exception:  # pragma: no cover
    Image = ImageOps = None
    PIL_AVAILABLE = False


def _oriented(path, mode: str):
    raw = Image.open(path)

    if mode == "raw":
        return raw.convert("RGB")

    if mode == "auto":
        w, h = raw.size
        if w >= h:
            # Raw pixels are already landscape: trust them, drop any EXIF tag
            # (which on some cameras wrongly rotates a correct image).
            return raw.convert("RGB")
        t = ImageOps.exif_transpose(raw)
        if t.height > t.width:
            t = t.transpose(Image.Transpose.ROTATE_270)  # CW to landscape
        return t.convert("RGB")

    base = ImageOps.exif_transpose(raw)
    if mode == "exif":
        return base.convert("RGB")
    if mode == "cw":
        return base.transpose(Image.Transpose.ROTATE_270).convert("RGB")
    if mode == "ccw":
        return base.transpose(Image.Transpose.ROTATE_90).convert("RGB")
    if mode == "180":
        return base.transpose(Image.Transpose.ROTATE_180).convert("RGB")
    raise ValueError(f"unknown rotate mode: {mode}")


def prep_images(rotate: str = "auto", backup: bool = True, only=None) -> list[dict]:
    """Normalise every top-level image in images/, or just the file names in
    `only`. Returns a per-file report."""
    if not PIL_AVAILABLE:
        raise RuntimeError("Pillow not installed. Run: pip install -r requirements.txt")

    config.ensure_dirs()
    originals = config.IMAGES_DIR / "originals"
    report = []

    for p in sorted(config.IMAGES_DIR.glob("*")):
        if p.is_dir() or p.suffix.lower() not in config.IMAGE_EXTS:
            continue
        if only is not None and p.name not in only:
            continue
        before = Image.open(p).size
        out = _oriented(p, rotate)

        if backup:
            originals.mkdir(exist_ok=True)
            bak = originals / p.name
            if not bak.exists():
                shutil.copy2(p, bak)

        # Re-save WITHOUT the exif block so the baked orientation is canonical.
        save_kwargs = {}
        if p.suffix.lower() in (".jpg", ".jpeg"):
            save_kwargs = {"quality": 92}
        out.save(p, **save_kwargs)

        report.append({"file": p.name, "before": before, "after": out.size,
                       "changed": before != out.size})
    return report
