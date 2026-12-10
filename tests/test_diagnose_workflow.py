import pytest

from diagnose_workflow import analyze_log, validate_live_pair


def test_historical_timeline_separates_runs_and_measures_second_booking():
    log = """2026-12-01 08:00:00,000 [INFO] Starting Microsoft Edge
2026-12-01 08:00:17,137 [INFO] Submission result venue=6 slot=14:00-15:00 code=0 message=success
2026-12-01 08:00:17,306 [INFO] API submission result venue=6 slot=15:00-16:00 code=500 message=操作过于频繁，请 1 分钟后再试
2026-12-01 08:00:20,000 [WARNING] Booking form identity is not ready: Applicant profile fields did not load: 申请人, 学号, 所属学院
2026-12-01 08:00:24,441 [INFO] Submission result venue=3 slot=15:00-16:00 code=0 message=success
2026-12-02 08:00:00,000 [INFO] Starting Microsoft Edge
2026-12-02 08:00:05,000 [INFO] Submission result venue=2 slot=10:00-11:00 code=0 message=success
"""
    report = analyze_log(log)
    assert report["runs_with_a_first_and_second_attempt"] == 1
    assert report["second_attempt_rate_limited"] == 1
    assert report["cases"][0]["next_attempt_delay_seconds"] == 0.169
    assert report["cases"][0]["second_success_delay_seconds"] == 7.304
    assert report["cases"][0]["profile_not_loaded_events"] == 1


def test_live_test_rejects_nonconsecutive_or_wrong_day():
    from live_booking import tomorrow_iso

    with pytest.raises(ValueError, match="consecutive"):
        validate_live_pair(tomorrow_iso(), 6, ["14:00-15:00", "16:00-17:00"])
    with pytest.raises(ValueError, match="tomorrow"):
        validate_live_pair("2020-01-01", 6, ["14:00-15:00", "15:00-16:00"])
