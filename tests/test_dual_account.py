from pathlib import Path

import pytest
import yaml

import dual_account


def test_window_and_isolated_worker_configs(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(dual_account, "ROOT", tmp_path)
    monkeypatch.setattr(dual_account, "load_config", lambda: {
        "portal": {"login_wait_seconds": 600},
        "booking": {"venue_priority": [2, 3], "parallel_consecutive_bookings": True,
                    "max_successful_bookings": 2},
        "browser": {"profile_dir": "data/edge_profile"},
    })
    settings = {"release_delay_seconds": 0, "venue_priority": [3, 2], "time_groups": [
        {"enabled": True, "slots": ["14:00-15:00", "15:00-16:00"]}
    ]}
    slots = dual_account.selected_window(settings, None)
    first, second = dual_account.write_lane_configs(settings, slots)
    first_config = yaml.safe_load(first.read_text())
    second_config = yaml.safe_load(second.read_text())
    assert first_config["booking"]["time_groups"][0]["slots"] == ["14:00-15:00"]
    assert second_config["booking"]["time_groups"][0]["slots"] == ["15:00-16:00"]
    assert first_config["browser"]["profile_dir"] != second_config["browser"]["profile_dir"]
    assert first_config["booking"]["max_successful_bookings"] == 1
    assert second_config["booking"]["parallel_consecutive_bookings"] is False
    assert first_config["portal"]["login_wait_seconds"] == 60


def test_second_account_env_does_not_inherit_first_credentials(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(dual_account, "ROOT", tmp_path)
    monkeypatch.setenv("PORTAL_USERNAME", "first-user")
    path = Path(tmp_path / ".env.second")
    path.write_text("PORTAL_USERNAME=second-user\nPORTAL_PASSWORD=private\nCONTACT_PHONE=123\n")
    env = dual_account.account_environment(path, "second", False)
    assert env["PORTAL_USERNAME"] == "second-user"
    assert env["BOOKING_LOG_DIR"].endswith("data/dual_account/second/logs")
    assert env["BOOKING_SKIP_SCREENSHOT_CLEANUP"] == "1"
    assert dual_account.account_environment(path, "first", False)["BOOKING_SKIP_SCREENSHOT_CLEANUP"] == "0"
    assert "LIVE_BOOKING_CONFIRM" not in env
    with pytest.raises(ValueError):
        dual_account.parse_window("14:00-18:00")


def test_takeover_requires_one_clear_success_and_one_clear_failure(tmp_path) -> None:
    assert dual_account.takeover_candidate(
        [0, 5], [["BOOKING_SUCCESS"], ["No booking was obtained within the retry window"]]
    ) == (0, 1)
    assert dual_account.takeover_candidate(
        [0, 2], [["BOOKING_SUCCESS"], ["Submission response timed out (request_sent=true)"]]
    ) is None
    assert dual_account.takeover_candidate([5, 5], [[], []]) is None

    first = tmp_path / "first.yaml"
    second = tmp_path / "second.yaml"
    first.write_text(yaml.safe_dump({"browser": {"profile_dir": "first-profile"}}))
    second.write_text(yaml.safe_dump({"browser": {"profile_dir": "second-profile"}}))
    takeover = dual_account.write_takeover_config(second, first)
    assert yaml.safe_load(takeover.read_text())["browser"]["profile_dir"] == "first-profile"
