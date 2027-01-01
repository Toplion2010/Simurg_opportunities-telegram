from datetime import datetime, timezone

import pytest

from src.core.pause import PAUSE_FILE, paused_until

UNTIL = "2027-01-03T15:00:00+05:00"


@pytest.mark.parametrize(
    ("text", "now", "paused"),
    [
        (UNTIL, datetime(2027, 1, 3, 9, 59, tzinfo=timezone.utc), True),
        (UNTIL, datetime(2027, 1, 3, 10, 0, tzinfo=timezone.utc), False),
        ("", datetime(2027, 1, 1, tzinfo=timezone.utc), False),
    ],
)
def test_pause_window(tmp_path, text, now, paused):
    path = tmp_path / "pause.txt"
    path.write_text(text + "\n")
    assert (paused_until(path, now) is not None) is paused


def test_missing_file_is_no_pause(tmp_path):
    assert paused_until(tmp_path / "none.txt") is None


def test_committed_file_is_valid():
    paused_until(PAUSE_FILE)
