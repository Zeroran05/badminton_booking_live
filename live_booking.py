from __future__ import annotations

import logging
import os
import re
import time
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from playwright.async_api import Page, TimeoutError as PlaywrightTimeoutError

from models import Availability, BookingAttemptResult, BookingError, BookingStatus, SlotStatus
from slider_captcha import slider_visible, solve_slider


EXPECTED_SLOTS = [f"{hour:02d}:00-{hour + 1:02d}:00" for hour in range(8, 22)]
MAX_BOOKING_SLIDER_ATTEMPTS = 5


class _SliderRequired(Exception):
    pass


@dataclass(slots=True)
class SubmissionRequestTemplate:
    """In-memory clone of the website's authenticated booking request."""

    url: str
    headers: dict[str, str]
    payload: dict[str, Any]


def is_release_not_open_message(message: str) -> bool:
    """Return True only for the server's temporary release-gate rejection."""
    normalized = re.sub(r"\s+", " ", message).strip()
    mentions_release_time = any(marker in normalized for marker in ("8:00", "8点"))
    return mentions_release_time and "开放预约" in normalized and "再试" in normalized


def is_daily_limit_message(message: str) -> bool:
    return "每天最多预约" in message and "超出限额" in message


def is_rate_limit_message(message: str) -> bool:
    normalized = re.sub(r"\s+", "", message)
    return "操作过于频繁" in normalized and "分钟后再试" in normalized


def is_transient_selection_conflict_message(message: str) -> bool:
    """Detect the form/session residue seen after release-gate retries."""
    normalized = re.sub(r"\s+", " ", message).strip()
    return "时间已被选中" in normalized and "选择其他时间" in normalized


def should_capture_submission_result(
    success: bool,
    message: str,
    capture_gate_rejection: bool,
) -> bool:
    """Keep final evidence while skipping repetitive release-gate screenshots."""
    return success or not is_release_not_open_message(message) or capture_gate_rejection


def slot_to_input_value(slot: str) -> str:
    return slot.split("-", 1)[0] + ":00"


async def _venue_option(page: Page, venue: int):
    locator = page.get_by_text(f"{venue}号羽毛球场", exact=True).first
    if not await locator.count():
        raise BookingError(BookingStatus.VENUE_NOT_FOUND, f"Venue {venue} not found")
    return locator


async def _click_venue_and_wait(page: Page, venue: int) -> None:
    option = await _venue_option(page, venue)
    target_input = option.locator("xpath=ancestor::label[1]//input[@type='radio']")
    if await target_input.count() and await target_input.is_checked():
        # Vue does not emit a change event when the already-selected radio is clicked.
        # Move to another venue first so a fresh availability request is guaranteed.
        for alternate in range(1, 7):
            if alternate == venue:
                continue
            alternate_option = await _venue_option(page, alternate)
            try:
                async with page.expect_response(
                    lambda response: "getOptionalTime" in response.url,
                    timeout=15_000,
                ):
                    await alternate_option.click()
                break
            except PlaywrightTimeoutError:
                continue
    try:
        async with page.expect_response(
            lambda response: "getOptionalTime" in response.url,
            timeout=15_000,
        ):
            await option.click()
    except PlaywrightTimeoutError as exc:
        raise BookingError(
            BookingStatus.NETWORK_ERROR,
            f"Venue {venue} availability request timed out",
        ) from exc
    await page.wait_for_timeout(30)


async def scan_venue(page: Page, venue: int, target_date: str) -> Availability:
    await _click_venue_and_wait(page, venue)
    date_input = page.locator(f'input[type="radio"][value="{target_date}"]')
    if not await date_input.count() or await date_input.is_disabled():
        return Availability(
            venue,
            f"{venue}号羽毛球场",
            target_date,
            {slot: SlotStatus.UNAVAILABLE for slot in EXPECTED_SLOTS},
        )

    await date_input.check()
    if not await date_input.is_checked():
        raise BookingError(
            BookingStatus.TARGET_DATE_NOT_AVAILABLE,
            f"Could not select {target_date} for venue {venue}",
        )

    # Read every time radio in one browser round-trip. The previous per-slot
    # count/disabled/checked calls multiplied latency across 14 slots x 6 venues.
    input_states = await page.locator('input[type="radio"]').evaluate_all(
        """elements => elements.map(element => ({
            value: element.value,
            disabled: element.disabled,
            checked: element.checked
        }))"""
    )
    by_value = {str(item["value"]): item for item in input_states}
    slots: dict[str, SlotStatus] = {}
    for slot in EXPECTED_SLOTS:
        state = by_value.get(slot_to_input_value(slot))
        if state is None:
            slots[slot] = SlotStatus.UNKNOWN
        elif state["disabled"]:
            slots[slot] = SlotStatus.UNAVAILABLE
        elif state["checked"]:
            slots[slot] = SlotStatus.SELECTED
        else:
            slots[slot] = SlotStatus.AVAILABLE
    return Availability(venue, f"{venue}号羽毛球场", target_date, slots)


def has_consecutive_pair(
    records: list[Availability],
    slots: list[str],
    venue_priority: list[int],
    allow_different_venues: bool,
) -> bool:
    selectable = {SlotStatus.AVAILABLE, SlotStatus.SELECTED}
    by_venue = {record.venue: record for record in records}
    if any(
        venue in by_venue
        and all(by_venue[venue].slots.get(slot) in selectable for slot in slots)
        for venue in venue_priority
    ):
        return True
    return allow_different_venues and all(
        any(
            venue in by_venue
            and by_venue[venue].slots.get(slot) in selectable
            for venue in venue_priority
        )
        for slot in slots
    )


def count_available_venues(records: list[Availability], target_slots: set[str]) -> int:
    """Count distinct courts offering at least one acceptable hour."""
    return sum(
        any(record.slots.get(slot) == SlotStatus.AVAILABLE for slot in target_slots)
        for record in records
    )


async def scan_all_venues(
    page: Page,
    venue_priority: list[int],
    target_date: str,
    logger: logging.Logger,
    completed: set[tuple[int, str]] | None = None,
    early_stop_slots: list[str] | None = None,
    allow_different_venues: bool = True,
    preferred_venue: int | None = None,
    minimum_available_venues: int = 1,
    target_slots: set[str] | None = None,
) -> list[Availability]:
    started = time.perf_counter()
    records: list[Availability] = []
    completed = completed or set()
    scan_order = list(venue_priority)
    if preferred_venue in scan_order:
        scan_order.remove(preferred_venue)
        scan_order.insert(0, preferred_venue)
    for venue in scan_order:
        record = await scan_venue(page, venue, target_date)
        # Once an hour has been booked, do not book the same person into another
        # venue during that hour. Continue looking for the complementary hour.
        for _, completed_slot in completed:
            record.slots[completed_slot] = SlotStatus.UNAVAILABLE
        records.append(record)
        summary = [slot for slot, status in record.slots.items() if status == SlotStatus.AVAILABLE]
        logger.info("Venue %d available target slots: %s", venue, summary)
        if early_stop_slots and has_consecutive_pair(
            records,
            early_stop_slots,
            venue_priority,
            allow_different_venues,
        ) and count_available_venues(records, target_slots or set(early_stop_slots)) >= minimum_available_venues:
            logger.info("Priority target found; stopping scan early")
            break
    logger.info("Availability scan completed in %.3f seconds", time.perf_counter() - started)
    return records


async def select_booking_choice(page: Page, venue: int, target_date: str, slot: str) -> None:
    await _click_venue_and_wait(page, venue)
    date_input = page.locator(f'input[type="radio"][value="{target_date}"]')
    if not await date_input.count() or await date_input.is_disabled():
        raise BookingError(BookingStatus.TARGET_DATE_NOT_AVAILABLE)
    await date_input.check()

    time_input = page.locator(
        f'input[type="radio"][value="{slot_to_input_value(slot)}"]'
    )
    if not await time_input.count() or await time_input.is_disabled():
        raise BookingError(
            BookingStatus.SUBMISSION_FAILED,
            f"{venue}号场 {slot} became unavailable",
        )
    await time_input.check()
    if not await date_input.is_checked() or not await time_input.is_checked():
        raise BookingError(BookingStatus.PAGE_STRUCTURE_CHANGED, "Booking choice did not remain selected")


async def submit_selected_booking(
    page: Page,
    venue: int,
    target_date: str,
    slot: str,
    root: Path,
    logger: logging.Logger,
    capture_before: bool = True,
    capture_gate_rejection: bool = True,
    response_timeout_ms: int = 2_000,
    request_start_timeout_ms: int = 300,
    success_wait_ms: int = 500,
    request_template_sink: list[SubmissionRequestTemplate] | None = None,
) -> BookingAttemptResult:
    submit = page.locator("button").filter(has_text=re.compile(r"提\s*交")).first
    if not await submit.count() or not await submit.is_enabled():
        raise BookingError(BookingStatus.PAGE_STRUCTURE_CHANGED, "Submit button is missing or disabled")

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    if capture_before:
        await page.screenshot(
            path=str(root / "screenshots" / f"before_submit_{venue}_{slot[:2]}_{stamp}.png"),
            full_page=True,
        )
    request_observed = False
    post_request = lambda request: "confirmBdmInfo" in request.url and request.method == "POST"
    post_response = lambda response: post_request(response.request)
    try:
        try:
            async with page.expect_response(post_response, timeout=response_timeout_ms) as response_info:
                try:
                    async with page.expect_request(
                        post_request, timeout=request_start_timeout_ms
                    ) as request_info:
                        await submit.click()
                    submission_request = await request_info.value
                    request_observed = True
                except PlaywrightTimeoutError as exc:
                    if await slider_visible(page):
                        raise _SliderRequired from exc
                    if os.getenv("BOOKING_DEBUG_TRACE") == "1":
                        diagnostic = root / "screenshots" / (
                            f"debug_no_request_{venue}_{slot[:2]}_"
                            f"{datetime.now():%Y%m%d_%H%M%S_%f}.png"
                        )
                        try:
                            await page.screenshot(path=str(diagnostic), full_page=True)
                            logger.warning("No-request page screenshot saved: %s", diagnostic)
                        except Exception as screenshot_exc:
                            logger.warning("Could not capture no-request page: %s", screenshot_exc)
                    logger.warning(
                        "SUBMISSION_NOT_SENT venue=%d slot=%s timeout_ms=%d",
                        venue, slot, request_start_timeout_ms,
                    )
                    raise BookingError(
                        BookingStatus.NETWORK_ERROR,
                        "Submission request was not sent (request_sent=false)",
                    ) from exc
            response = await response_info.value
        except _SliderRequired:
            logger.info("Slider captcha appeared before submission")
            for slider_attempt in range(1, MAX_BOOKING_SLIDER_ATTEMPTS + 1):
                logger.info(
                    "Booking slider attempt %d/%d",
                    slider_attempt,
                    MAX_BOOKING_SLIDER_ATTEMPTS,
                )
                try:
                    async with page.expect_response(post_response, timeout=12_000) as response_info:
                        async with page.expect_request(post_request, timeout=2_000) as request_info:
                            await solve_slider(page, logger)
                        submission_request = await request_info.value
                        request_observed = True
                    response = await response_info.value
                    break
                except ValueError as captcha_exc:
                    logger.warning("Booking slider detection failed: %s", captcha_exc)
                except PlaywrightTimeoutError as captcha_exc:
                    if request_observed:
                        raise BookingError(
                            BookingStatus.NETWORK_ERROR,
                            "Submission response timed out (request_sent=true)",
                        ) from captcha_exc
                    logger.warning("Booking slider did not produce a request: %s", captcha_exc)

                if slider_attempt == MAX_BOOKING_SLIDER_ATTEMPTS:
                    raise BookingError(
                        BookingStatus.NETWORK_ERROR,
                        f"Slider verification failed after {MAX_BOOKING_SLIDER_ATTEMPTS} attempts",
                    )
                await page.wait_for_timeout(300)
                if not await slider_visible(page):
                    raise BookingError(
                        BookingStatus.NETWORK_ERROR,
                        "Slider disappeared without a booking request (request_sent=false)",
                    )
        if request_template_sink is not None:
            try:
                request_payload = submission_request.post_data_json
                headers = await submission_request.all_headers()
                allowed_headers = {
                    key: value for key, value in headers.items()
                    if key.lower() in {"authorization", "content-type", "origin", "referer", "token"}
                    or key.lower().startswith("x-")
                }
                if isinstance(request_payload, dict):
                    request_template_sink.append(
                        SubmissionRequestTemplate(
                            submission_request.url, allowed_headers, deepcopy(request_payload)
                        )
                    )
            except Exception as capture_exc:
                logger.warning("Could not capture submission template: %s", capture_exc)
        payload: Any = await response.json()
    except PlaywrightTimeoutError as exc:
        logger.warning(
            "SUBMISSION_TIMEOUT venue=%d slot=%s request_sent=%s timeout_ms=%d",
            venue,
            slot,
            request_observed,
            response_timeout_ms,
        )
        raise BookingError(
            BookingStatus.NETWORK_ERROR,
            f"Submission response timed out (request_sent={str(request_observed).lower()})",
        ) from exc

    code = payload.get("code") if isinstance(payload, dict) else None
    message = str(payload.get("msg", "")) if isinstance(payload, dict) else "Invalid response"
    success = code == 0
    logger.info(
        "Submission result venue=%d slot=%s code=%s message=%s",
        venue,
        slot,
        code,
        message,
    )
    release_gate_rejection = not success and is_release_not_open_message(message)
    if success:
        # The successful response normally navigates to the progress page.
        if success_wait_ms > 0:
            await page.wait_for_timeout(success_wait_ms)
    elif release_gate_rejection:
        # Do not pay a fixed 500 ms on every gate probe. Resume as soon as Vue
        # has re-enabled the existing submit button, with a short safety cap.
        ready_deadline = time.monotonic() + 0.25
        while time.monotonic() < ready_deadline:
            try:
                if await submit.count() and await submit.is_enabled():
                    break
            except Exception:
                break
            await page.wait_for_timeout(20)
    else:
        # Give a real rejection toast enough time to render for diagnostics.
        await page.wait_for_timeout(150)

    if should_capture_submission_result(
        success,
        message,
        capture_gate_rejection,
    ):
        await page.screenshot(
            path=str(root / "screenshots" / f"submit_result_{venue}_{slot[:2]}_{stamp}.png"),
            full_page=True,
        )
    return BookingAttemptResult(success, venue, slot, target_date, message, code)


async def submit_booking_via_api(
    page: Page,
    template: SubmissionRequestTemplate,
    venue: int,
    target_date: str,
    slot: str,
    logger: logging.Logger,
    timeout_ms: int = 2_000,
    response_trace: list[dict[str, Any]] | None = None,
) -> BookingAttemptResult:
    """Submit one booking through the same authenticated endpoint used by the SPA."""
    payload = deepcopy(template.payload)
    payload["bookingDate"] = target_date
    payload["bookingTime"] = slot_to_input_value(slot)
    try:
        response = await page.context.request.post(
            template.url,
            data=payload,
            headers=template.headers,
            timeout=timeout_ms,
        )
        if response_trace is not None:
            response_trace.append({
                "at": datetime.now().astimezone().isoformat(),
                "http_status": response.status,
                "source": "api",
            })
        body: Any = await response.json()
    except PlaywrightTimeoutError as exc:
        raise BookingError(
            BookingStatus.NETWORK_ERROR,
            "API submission response timed out",
        ) from exc
    except Exception as exc:
        raise BookingError(
            BookingStatus.NETWORK_ERROR,
            f"API submission failed: {type(exc).__name__}",
        ) from exc

    code = body.get("code") if isinstance(body, dict) else None
    message = str(body.get("msg", "")) if isinstance(body, dict) else "Invalid response"
    success = code == 0
    logger.info(
        "API submission result venue=%d slot=%s code=%s message=%s",
        venue,
        slot,
        code,
        message,
    )
    return BookingAttemptResult(success, venue, slot, target_date, message, code)


def tomorrow_iso() -> str:
    return (datetime.now().astimezone() + timedelta(days=1)).date().isoformat()
