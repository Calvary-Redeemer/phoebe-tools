"""The video thumbnail from the first page of Sunday's slides. Plain code: no AI, no network.

The website job (Job H) has already downloaded the slides into website/inbox/, so this reads
that copy and needs no Drive key and no website password.

A PDF is untrusted input, so it is drawn in its own process with no credentials in its
environment, a memory cap and a time limit.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

from PIL import Image

from servers.youtube.thumbnail import SIZE

_MAX_BYTES = 2_000_000                  # YouTube's limit for a thumbnail
_MEMORY_BYTES = 1024 * 1024 * 1024
_SECONDS = 120


def find(state: Path, sunday: date) -> dict | None:
    """That Sunday's slides as Job H saved them ({path, sha256, name, id}), or None."""
    inbox = state / "website" / "inbox"
    try:
        manifest = json.loads((inbox / "manifest.json").read_text())
        slides = manifest["slides"]
        path = (inbox / slides["file"]).resolve()
        if manifest["sunday"] != sunday.isoformat() or not path.is_relative_to(inbox.resolve()) \
                or hashlib.sha256(path.read_bytes()).hexdigest() != slides["sha256"]:
            return None
        return {"path": path, "sha256": slides["sha256"], "name": str(slides["name"]), "id": str(slides.get("id", ""))}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def link(slides: dict) -> str:
    """The slides' name for a Slack post, linked to Drive so the approver can see page one."""
    name = re.sub(r"[<>|\n]", " ", slides["name"])
    if not re.fullmatch(r"[\w-]+", slides["id"]):
        return name
    return f"<https://drive.google.com/file/d/{slides['id']}/view|{name}>"


def render(path: Path) -> bytes:
    """Page one as a 1280 x 720 PNG under 2 MB. Raises if it can't be drawn."""
    with tempfile.TemporaryDirectory() as folder:
        target = Path(folder, "page.png")
        done = subprocess.run(
            [sys.executable, "-m", "servers.youtube.slides", str(path), str(target)], cwd=folder,
            env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "PYTHONPATH": str(Path(__file__).resolve().parents[2])},
            capture_output=True, timeout=_SECONDS)
        if done.returncode != 0:
            why = done.stderr.decode(errors="replace").strip().splitlines()
            raise RuntimeError(f"drawing the slide stopped ({done.returncode}): {why[-1] if why else 'no message'}")
        return target.read_bytes()


def _work(source: str, target: str) -> None:
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(source)
    try:
        page = pdf[0]
        width, height = page.get_size()
        scale = min(SIZE[0] / width, SIZE[1] / height)
        drawn = page.render(scale=scale * 2).to_pil().convert("RGB")      # twice the size, then smoothed down
    finally:
        pdf.close()
    drawn.thumbnail(SIZE, Image.LANCZOS)
    image = Image.new("RGB", SIZE)                                        # black bars if it isn't 16:9
    image.paste(drawn, ((SIZE[0] - drawn.width) // 2, (SIZE[1] - drawn.height) // 2))
    out = io.BytesIO()
    image.save(out, "PNG", optimize=True)
    if out.tell() >= _MAX_BYTES:                                          # a textured or photo background
        out = io.BytesIO()
        image.quantize(256, method=Image.Quantize.MEDIANCUT).save(out, "PNG", optimize=True)
    Path(target).write_bytes(out.getvalue())


def _cap_memory() -> None:
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (_MEMORY_BYTES, _MEMORY_BYTES))
    except (ImportError, OSError, ValueError):      # macOS refuses; the NAS is Linux
        pass


if __name__ == "__main__":
    _cap_memory()
    _work(sys.argv[1], sys.argv[2])
