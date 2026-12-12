import logging
import os
from datetime import datetime, timedelta
from pathlib import Path

from main import remove_old_screenshots


def test_removes_only_old_pngs_inside_screenshot_directory(tmp_path) -> None:
    now = datetime.now().astimezone()
    captures = tmp_path / "screenshots"
    captures.mkdir()
    old_capture = captures / "before_submit_old.png"
    recent_capture = captures / "submit_result_recent.png"
    unrelated = captures / "notes.txt"
    outside = tmp_path / "outside.png"
    for path in (old_capture, recent_capture, unrelated, outside):
        path.write_text("test")
    old_time = (now - timedelta(days=8)).timestamp()
    os.utime(old_capture, (old_time, old_time))
    os.utime(unrelated, (old_time, old_time))
    os.utime(outside, (old_time, old_time))

    removed = remove_old_screenshots(tmp_path, logging.getLogger("screenshot-test"), now)

    assert removed == 1
    assert not old_capture.exists()
    assert recent_capture.exists()
    assert unrelated.exists()
    assert outside.exists()


def test_cleanup_ignores_missing_files_but_reports_permission_errors(tmp_path, monkeypatch, caplog):
    captures = tmp_path / "screenshots"
    captures.mkdir()
    for name in ("gone.png", "protected.png", "old.png"):
        path = captures / name
        path.touch()
        os.utime(path, (1, 1))

    unlink = Path.unlink

    def concurrent_unlink(path):
        if path.name == "gone.png":
            unlink(path)  # Simulate another task deleting it first.
        if path.name == "protected.png":
            raise PermissionError("permission denied")
        unlink(path)

    monkeypatch.setattr(Path, "unlink", concurrent_unlink)
    removed = remove_old_screenshots(tmp_path, logging.getLogger("screenshot-test"))

    assert removed == 1
    assert "gone.png" not in caplog.text
    assert "protected.png" in caplog.text
