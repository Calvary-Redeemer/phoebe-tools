"""Make an oversized slide PDF small enough for ChurchCo. Plain code: no AI, no network.

Step 1 loses nothing: Canva embeds the same background once per page, so identical images
are merged into one. Step 2, only if that isn't enough, re-saves the large pictures as JPEG,
gentlest setting first. Text is never touched.
"""
from __future__ import annotations

import hashlib
import io

import pikepdf
from PIL import Image

# (JPEG quality, longest side in pixels), gentlest first
_JPEG_STEPS = [(92, None), (85, None), (85, 2400), (80, 1920)]
_MAX_PIXELS = 50_000_000    # a larger picture isn't decoded: a small file can declare a huge one


def shrink(data: bytes, limit: int) -> tuple[bytes, bool] | None:
    """(the smaller PDF, whether pictures were recompressed), or None if it can't get under `limit`.

    The same input gives the same bytes, so a file doesn't look new each time it is read."""
    for step in [None, *_JPEG_STEPS]:
        with pikepdf.open(io.BytesIO(data)) as pdf:     # from the original: never re-JPEG a JPEG
            _merge_duplicate_images(pdf)
            if step:
                _recompress(pdf, *step)
            pdf.remove_unreferenced_resources()
            out = io.BytesIO()
            pdf.save(out, deterministic_id=True, object_stream_mode=pikepdf.ObjectStreamMode.generate)
        if out.tell() <= limit:
            return out.getvalue(), step is not None
    return None


def _fingerprint(obj, memo: dict) -> str:
    """Describe an object by content, so two copies in different places match. Each indirect
    object is hashed once, however often it is referred to."""
    if not isinstance(obj, pikepdf.Object):
        return repr(obj)
    if obj.is_indirect:
        if obj.objgen in memo:
            return memo[obj.objgen]
        memo[obj.objgen] = f"cycle {obj.objgen}"      # seen again before it is finished
    if isinstance(obj, pikepdf.Array):
        body = "[" + ",".join(_fingerprint(v, memo) for v in obj) + "]"
    elif isinstance(obj, (pikepdf.Dictionary, pikepdf.Stream)):
        body = "{" + ",".join(f"{k}={_fingerprint(obj[k], memo)}" for k in sorted(obj.keys()) if k != "/Length") + "}"
        if isinstance(obj, pikepdf.Stream):
            body += hashlib.sha256(obj.read_raw_bytes()).hexdigest()
    else:
        body = repr(obj)
    if obj.is_indirect:
        body = memo[obj.objgen] = hashlib.sha256(body.encode()).hexdigest()
    return body


def _images(pdf):
    for obj in pdf.objects:
        if isinstance(obj, pikepdf.Stream) and obj.get("/Subtype") == pikepdf.Name.Image:
            yield obj


def _merge_duplicate_images(pdf) -> None:
    first, replace, memo = {}, {}, {}
    for image in _images(pdf):
        keeper = first.setdefault(_fingerprint(image, memo), image)
        if keeper.objgen != image.objgen:
            replace[image.objgen] = keeper

    def repoint(node):
        for key in range(len(node)) if isinstance(node, pikepdf.Array) else list(node.keys()):
            value = node[key]
            if not isinstance(value, pikepdf.Object):
                continue
            if value.is_indirect:
                if value.objgen in replace:
                    node[key] = replace[value.objgen]
            elif isinstance(value, (pikepdf.Array, pikepdf.Dictionary)):
                repoint(value)

    for obj in pdf.objects:
        if isinstance(obj, (pikepdf.Array, pikepdf.Dictionary, pikepdf.Stream)):
            repoint(obj)


def _recompress(pdf, quality: int, max_side: int | None) -> None:
    for obj in _images(pdf):
        # Masks, unusual formats and small graphics such as logos are left alone.
        if obj.get("/BitsPerComponent") != 8 or "/Mask" in obj or "/Decode" in obj:
            continue
        size = len(obj.read_raw_bytes())
        if size < 200_000:
            continue
        if int(obj.Width) * int(obj.Height) > _MAX_PIXELS:
            continue
        picture = pikepdf.PdfImage(obj).as_pil_image()
        if picture.mode not in ("RGB", "L"):
            continue
        if max_side and max(picture.size) > max_side:
            picture.thumbnail((max_side, max_side), Image.LANCZOS)
        out = io.BytesIO()
        picture.save(out, "JPEG", quality=quality, subsampling=0)
        if out.tell() < size:
            obj.write(out.getvalue(), filter=pikepdf.Name.DCTDecode)
            obj.Width, obj.Height = picture.size
