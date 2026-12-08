import asyncio
import logging
from datetime import date

import pytest

from availability import build_availability, classify_slot, normalize_slot
from booking_page import submission_blocked
from models import Availability, BookingPlan, SlotStatus
from main import (
    booking_record_matches,
    is_ambiguous_submission_timeout,
    should_parallelize_plan,
)
from models import BookingAttemptResult
from strategy import choose_continuation_plan, choose_plan
from browser import NetworkObserver
from live_booking import count_available_venues, has_consecutive_pair, scan_all_venues, slot_to_input_value
from scheduler import next_daily_run
from datetime import datetime
from zoneinfo import ZoneInfo


GROUPS = [
    {"name": "afternoon", "priority": 1, "slots": ["15:00-16:00", "16:00-17:00"]},
    {"name": "evening_early", "priority": 2, "slots": ["19:00-20:00", "20:00-21:00"]},
    {"name": "evening_late", "priority": 3, "slots": ["20:00-21:00", "21:00-22:00"]},
    {"name": "morning", "priority": 4, "slots": ["10:00-11:00", "11:00-12:00"]},
]
VENUES = [2, 3, 1, 4, 5, 6]


def record(venue: int, available: set[str]) -> Availability:
    return Availability(
        venue,
        f"{venue}号羽毛球场",
        "2026-09-24",
        {slot: SlotStatus.AVAILABLE for slot in available},
    )


def test_consecutive_pair_beats_single_hour_in_higher_priority_window() -> None:
    plan = choose_plan(
        [record(6, {"15:00-16:00"}), record(2, {"19:00-20:00", "20:00-21:00"})],
        GROUPS,
        VENUES,
    )
    assert plan is not None
    assert plan.selections == [(2, "19:00-20:00"), (2, "20:00-21:00")]


def test_evening_late_pair_is_accepted() -> None:
    plan = choose_plan(
        [record(2, {"20:00-21:00", "21:00-22:00"})],
        GROUPS,
        VENUES,
    )
    assert plan is not None
    assert plan.selections == [(2, "20:00-21:00"), (2, "21:00-22:00")]


def test_single_hour_keeps_time_then_venue_priority() -> None:
    plan = choose_plan(
        [record(6, {"15:00-16:00"}), record(2, {"20:00-21:00"})],
        GROUPS,
        VENUES,
    )
    assert plan is not None
    assert plan.selections == [(6, "15:00-16:00")]


def test_same_venue_consecutive_is_preferred() -> None:
    plan = choose_plan(
        [record(2, {"15:00-16:00"}), record(3, {"15:00-16:00", "16:00-17:00"})],
        GROUPS,
        VENUES,
    )
    assert plan is not None
    assert plan.selections == [(3, "15:00-16:00"), (3, "16:00-17:00")]


def test_different_venues_can_make_consecutive_pair() -> None:
    plan = choose_plan(
        [record(2, {"15:00-16:00"}), record(3, {"16:00-17:00"})],
        GROUPS,
        VENUES,
    )
    assert plan is not None
    assert plan.selections == [(2, "15:00-16:00"), (3, "16:00-17:00")]


def test_continuation_uses_another_venue_before_other_time_windows() -> None:
    plan = choose_continuation_plan(
        [
            record(2, {"10:00-11:00", "11:00-12:00"}),
            record(4, {"16:00-17:00"}),
        ],
        ["16:00-17:00"],
        VENUES,
        preferred_venue=2,
    )
    assert plan is not None
    assert plan.selections == [(4, "16:00-17:00")]


def test_continuation_prefers_the_original_venue() -> None:
    plan = choose_continuation_plan(
        [record(2, {"16:00-17:00"}), record(6, {"16:00-17:00"})],
        ["16:00-17:00"],
        VENUES,
        preferred_venue=6,
    )
    assert plan is not None
    assert plan.selections == [(6, "16:00-17:00")]


def test_continuation_scans_original_venue_before_early_stop(monkeypatch) -> None:
    scanned = []

    async def scan_venue(page, venue, target_date):
        scanned.append(venue)
        return record(venue, {"15:00-16:00"})

    monkeypatch.setattr("live_booking.scan_venue", scan_venue)
    records = asyncio.run(scan_all_venues(
        None, [3, 2, 4, 1, 5, 6], "2026-12-02", logging.getLogger("continuation-scan"),
        early_stop_slots=["15:00-16:00"], preferred_venue=6,
    ))
    assert scanned == [6]
    assert [item.venue for item in records] == [6]


def test_first_booking_waits_for_two_courts_before_early_stop(monkeypatch) -> None:
    scanned = []

    async def scan_venue(page, venue, target_date):
        scanned.append(venue)
        available = {"14:00-15:00", "15:00-16:00"} if venue in {3, 6} else set()
        return record(venue, available)

    monkeypatch.setattr("live_booking.scan_venue", scan_venue)
    target_slots = {"14:00-15:00", "15:00-16:00"}
    records = asyncio.run(scan_all_venues(
        None, [3, 2, 4, 1, 5, 6], "2026-12-02", logging.getLogger("first-scan"),
        early_stop_slots=list(target_slots), minimum_available_venues=2,
        target_slots=target_slots,
    ))
    assert scanned == [3, 2, 4, 1, 5, 6]
    assert count_available_venues(records, target_slots) == 2
    assert count_available_venues(records[:-1], target_slots) == 1


def test_same_venue_pair_uses_parallel_path() -> None:
    plan = BookingPlan(
        "2026-11-12",
        [(2, "15:00-16:00"), (2, "16:00-17:00")],
        "afternoon:same_venue",
    )
    assert should_parallelize_plan(plan, set(), effective_max=2, enabled=True)


def test_parallel_path_rejects_different_venues_or_existing_success() -> None:
    different = BookingPlan(
        "2026-11-12",
        [(2, "15:00-16:00"), (3, "16:00-17:00")],
        "afternoon:different_venues",
    )
    same = BookingPlan(
        "2026-11-12",
        [(2, "15:00-16:00"), (2, "16:00-17:00")],
        "afternoon:same_venue",
    )
    assert not should_parallelize_plan(different, set(), effective_max=2, enabled=True)
    assert not should_parallelize_plan(
        same, {(2, "14:00-15:00")}, effective_max=2, enabled=True
    )
    assert not should_parallelize_plan(same, set(), effective_max=2, enabled=False)


def test_progress_row_confirms_ambiguous_parallel_success() -> None:
    row = "3号羽毛球场 2026-11-13 16点--17点 个人 成功预约"
    assert booking_record_matches(row, 3, "2026-11-13", "16:00-17:00")
    assert not booking_record_matches(row, 3, "2026-11-13", "15:00-16:00")
    assert not booking_record_matches(row.replace("成功预约", "审批中"), 3, "2026-11-13", "16:00-17:00")


def test_response_less_submission_is_treated_as_ambiguous_timeout() -> None:
    timed_out = BookingAttemptResult(
        False,
        4,
        "15:00-16:00",
        "2026-11-14",
        "Submission response timed out (request_sent=true)",
        None,
    )
    occupied = BookingAttemptResult(
        False, 4, "15:00-16:00", "2026-11-14", "该时段已被预约", 500
    )
    not_sent = BookingAttemptResult(
        False,
        4,
        "15:00-16:00",
        "2026-11-14",
        "Submission request was not sent (request_sent=false)",
        None,
    )
    assert is_ambiguous_submission_timeout(timed_out)
    assert is_ambiguous_submission_timeout(not_sent)
    assert not is_ambiguous_submission_timeout(occupied)


def test_early_stop_detects_highest_priority_pair() -> None:
    records = [
        record(2, {"15:00-16:00"}),
        record(3, {"16:00-17:00"}),
    ]
    assert has_consecutive_pair(
        records,
        ["15:00-16:00", "16:00-17:00"],
        VENUES,
        allow_different_venues=True,
    )
    assert not has_consecutive_pair(
        records,
        ["15:00-16:00", "16:00-17:00"],
        VENUES,
        allow_different_venues=False,
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("08点-09点", "08:00-09:00"), ("15:00至16:00", "15:00-16:00"), ("21时—22时", "21:00-22:00")],
)
def test_normalize_slot(raw: str, expected: str) -> None:
    assert normalize_slot(raw) == expected


def test_status_uses_semantics_not_color() -> None:
    assert classify_slot({"text": "15点-16点", "attrs": {"aria-disabled": "true"}}) == SlotStatus.DISABLED
    assert classify_slot({"text": "15点-16点 可预约", "attrs": {"style": "color:gray"}}) == SlotStatus.AVAILABLE


def test_build_availability_always_has_all_fourteen_slots() -> None:
    result = build_availability(2, date(2026, 9, 24), [{"text": "15点-16点 可预约", "attrs": {}, "interactive": True}])
    assert len(result.slots) == 14
    assert result.slots["15:00-16:00"] == SlotStatus.AVAILABLE


def test_submission_is_unconditionally_blocked() -> None:
    with pytest.raises(RuntimeError, match="blocked in dry-run"):
        submission_blocked()


def test_network_log_strips_query_values(tmp_path) -> None:
    class FakeRequest:
        resource_type = "xhr"
        method = "GET"
        url = "https://example.test/availability?token=secret&venue=2"
        post_data = None

    import logging

    observer = NetworkObserver(logging.getLogger("test"), tmp_path / "network.json")
    observer.on_request(FakeRequest())
    assert observer.events[0]["url"] == "https://example.test/availability"
    assert observer.events[0]["parameter_names"] == ["venue"]


def test_slot_to_input_value() -> None:
    assert slot_to_input_value("15:00-16:00") == "15:00:00"


def test_scheduler_uses_next_day_after_release() -> None:
    timezone = ZoneInfo("Asia/Shanghai")
    now = datetime(2026, 9, 23, 8, 0, 1, tzinfo=timezone)
    target = next_daily_run(now, "08:00:00")
    assert target == datetime(2026, 9, 24, 8, 0, 0, tzinfo=timezone)


def test_scheduler_run_now() -> None:
    timezone = ZoneInfo("Asia/Shanghai")
    now = datetime(2026, 9, 23, 19, 0, 0, tzinfo=timezone)
    assert next_daily_run(now, "08:00:00", run_now=True) == now
