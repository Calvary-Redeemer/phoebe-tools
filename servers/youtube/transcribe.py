"""Step 2 of Job E: turn last Sunday's recording into text, on the NAS. No credentials, no
network: the speech model is already on disk, and the text never leaves the NAS.

    python -m servers.youtube.transcribe             (prints nothing)
    python -m servers.youtube.transcribe --download  fetch the speech model once, at install

Reads the recordings share (PHOEBE_RECORDINGS_DIR, default /opt/recordings, read-only) and
writes phoebe-state/cache/youtube_transcript.json. No recording is not an error.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from shared.cache import cache_path, write_json

FILE = "youtube_transcript.json"
MODEL = "small.en"
EXTENSIONS = (".mp4", ".mkv", ".mov", ".m4v", ".flv", ".ts", ".mp3", ".m4a", ".wav", ".aac")
ZONE = ZoneInfo("America/Denver")
_STAMP = re.compile(r"(\d{4})-(\d\d)-(\d\d)[ _T](\d\d)[-.h:](\d\d)[-.m:](\d\d)")
SETTLED_SECONDS = 300          # a file changed more recently than this may still be copying


def stamp_in_name(name: str) -> datetime | None:
    """The start time in a name like OBS's "2027-01-03 10-00-05.mkv"."""
    match = _STAMP.search(name)
    if not match:
        return None
    try:
        return datetime(*map(int, match.groups()), tzinfo=ZONE)
    except ValueError:
        return None


def find_recording(folder: Path, sunday: date, now: float) -> Path | None:
    """Sunday's recording: the largest media file named or last changed that day."""
    if not folder.is_dir():
        return None
    found = []
    for path in folder.rglob("*"):
        if path.suffix.lower() not in EXTENSIONS or path.name.startswith((".", "@")) or not path.is_file():
            continue
        info = path.stat()
        stamp = stamp_in_name(path.name) or datetime.fromtimestamp(info.st_mtime, ZONE)
        if stamp.date() == sunday and now - info.st_mtime >= SETTLED_SECONDS:
            found.append((info.st_size, path))
    return max(found)[1] if found else None


def model_dir() -> str:
    return str(Path(os.environ.get("PHOEBE_STATE_DIR", "/opt/data/phoebe-state")) / "models")


def load_model(offline: bool = True):
    from faster_whisper import WhisperModel
    return WhisperModel(MODEL, device="cpu", compute_type="int8", download_root=model_dir(),
                        local_files_only=offline)


def transcribe(path: Path, model) -> dict:
    segments, info = model.transcribe(str(path), language="en", vad_filter=True, beam_size=1)
    rows = [[round(s.start, 1), round(s.end, 1), s.text.strip()] for s in segments]
    duration = float(info.duration)
    start = stamp_in_name(path.name)
    if start is None:          # written as it was recorded: last change = end of recording
        start = datetime.fromtimestamp(path.stat().st_mtime, ZONE) - timedelta(seconds=duration)
    return {"recording": path.name, "size": path.stat().st_size, "started": start.isoformat(timespec="seconds"),
            "duration": duration, "segments": rows}


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        if "--download" in argv:
            load_model(offline=False)
            print("The speech model is on the NAS.")
            return 0
        now = datetime.now(ZONE)
        sunday = now.date() - timedelta(days=(now.weekday() + 1) % 7)
        folder = Path(os.environ.get("PHOEBE_RECORDINGS_DIR", "/opt/recordings"))
        path = find_recording(folder, sunday, time.time())
        if path is None:
            return 0
        try:
            saved = json.loads(cache_path(FILE).read_text())
            if (saved["recording"], saved["size"]) == (path.name, path.stat().st_size):
                return 0
        except (OSError, ValueError, KeyError):
            pass
        write_json(FILE, {"sunday": sunday.isoformat(), **transcribe(path, load_model())})
    except Exception as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
