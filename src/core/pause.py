"""Temporary stop for channel posts, ending on its own.

publish_pause_until.txt in the repo root holds an ISO time with a UTC offset.
Until then nothing is posted; approvals and collection carry on. An empty
file, a missing file or a past time means no pause. hackathon-watcher/main.py
reads the same file.
"""
from datetime import datetime, timezone
from pathlib import Path

PAUSE_FILE = Path(__file__).resolve().parents[2] / "publish_pause_until.txt"


def paused_until(path: Path = PAUSE_FILE, now: datetime | None = None) -> datetime | None:
    """The end of the current pause, or None when posting is allowed."""
    text = path.read_text(encoding="utf-8").strip() if path.exists() else ""
    if not text:
        return None
    until = datetime.fromisoformat(text)
    return until if (now or datetime.now(tz=timezone.utc)) < until else None
