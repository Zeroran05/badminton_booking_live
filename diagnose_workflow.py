"""Inspect booking history; optionally probe or test the current service.

The default and --probe modes never submit a booking. --live-pair requires
an exact target and an explicit real-booking confirmation environment value.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from dotenv import load_dotenv
from playwright.async_api import async_playwright

from browser import create_browser, install_dry_run_network_guard
from live_booking import (
    is_daily_limit_message,
    is_rate_limit_message,
    scan_all_venues,
    scan_venue,
    submit_booking_via_api,
    submit_selected_booking,
    tomorrow_iso,
)
from main import (
    confirm_booking_in_progress,
    load_config,
    open_booking_service,
    prepare_booking_selection,
    prepare_portal_page,
    return_to_booking_form,
)
from models import BookingAttemptResult, BookingError, SlotStatus


ROOT = Path(__file__).resolve().parent
LOG_LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3}) \[\w+\] (.*)$")
RESULT = re.compile(
    r"^(API submission result|Submission result) venue=(\d+) "
    r"slot=([\d:]+-[\d:]+) code=(\S+) message=(.*)$"
)


def classify_message(message: str, code: str) -> str:
    if code == "0":
        return "success"
    if "操作过于频繁" in message:
        return "rate_limit"
    if "每天最多预约" in message or "超出限额" in message:
        return "daily_limit"
    if "个人信息" in message or "申请人" in message:
        return "profile_rejected"
    if "已被选中" in message or "已被预约" in message:
        return "slot_conflict"
    if "开放预约" in message and "再试" in message:
        return "release_not_open"
    return "other_rejection"


def analyze_log(text: str) -> dict[str, Any]:
    runs: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    for line in text.splitlines():
        match = LOG_LINE.match(line)
        if not match:
            continue
        timestamp = datetime.strptime(match.group(1), "%Y-%m-%d %H:%M:%S,%f")
        message = match.group(2)
        if "Starting Microsoft Edge" in message:
            if current:
                runs.append(current)
            current = []
        result = RESULT.match(message)
        if result:
            source, venue, slot, code, server_message = result.groups()
            current.append({
                "at": timestamp,
                "source": "api" if source.startswith("API") else "browser",
                "venue": int(venue),
                "slot": slot,
                "application_code": code,
                "category": classify_message(server_message, code),
            })
        elif "Applicant profile fields did not load" in message:
            current.append({"at": timestamp, "category": "profile_not_loaded"})
    if current:
        runs.append(current)

    observed = []
    for events in runs:
        first_success = next((event for event in events if event["category"] == "success"), None)
        if first_success is None:
            continue
        later = [
            event for event in events
            if event["at"] > first_success["at"]
            and event.get("slot")
            and event["slot"] != first_success["slot"]
        ]
        if not later:
            continue
        second_success = next((event for event in later if event["category"] == "success"), None)
        rate_rejections = [event for event in later if event["category"] == "rate_limit"]
        profile_failures = sum(
            event["category"] == "profile_not_loaded"
            and event["at"] > first_success["at"]
            and (second_success is None or event["at"] < second_success["at"])
            for event in events
        )
        observed.append({
            "date": first_success["at"].date().isoformat(),
            "first_slot": first_success["slot"],
            "first_source": first_success["source"],
            "next_attempt_delay_seconds": round((later[0]["at"] - first_success["at"]).total_seconds(), 3),
            "next_attempt_source": later[0]["source"],
            "next_attempt_result": later[0]["category"],
            "rate_limit_rejections": len(rate_rejections),
            "profile_not_loaded_events": profile_failures,
            "second_success_delay_seconds": (
                round((second_success["at"] - first_success["at"]).total_seconds(), 3)
                if second_success else None
            ),
            "second_success_source": second_success["source"] if second_success else None,
        })
    return {
        "runs_with_a_first_and_second_attempt": len(observed),
        "second_attempt_rate_limited": sum(
            item["next_attempt_result"] == "rate_limit" for item in observed
        ),
        "cases": observed,
    }


def validate_live_pair(date: str, venue: int, slots: list[str]) -> None:
    """Require an exact, adjacent, next-day pair before any real submission."""
    if date != tomorrow_iso():
        raise ValueError("Live diagnostic date must be tomorrow")
    if venue not in range(1, 7) or len(slots) != 2:
        raise ValueError("Choose one venue (1–6) and exactly two slots")
    starts = []
    for slot in slots:
        match = re.fullmatch(r"(\d\d):00-(\d\d):00", slot)
        if not match:
            raise ValueError(f"Invalid slot: {slot}")
        start, end = map(int, match.groups())
        if not 8 <= start < 22 or end != start + 1:
            raise ValueError(f"Slot must be one hour between 08:00 and 22:00: {slot}")
        starts.append(start)
    if starts[1] != starts[0] + 1:
        raise ValueError("The two slots must be consecutive and in time order")


def compact_result(result: BookingAttemptResult) -> dict[str, Any]:
    return {
        "at": datetime.now().astimezone().isoformat(),
        "success": result.success,
        "venue": result.venue,
        "slot": result.slot,
        "application_code": result.response_code,
        "category": classify_message(result.message, str(result.response_code)),
        # The server text can include account details; keep only the known category.
    }


async def diagnose_live_pair(
    date: str, venue: int, slots: list[str], trace: dict[str, Any]
) -> None:
    """Create at most two bookings, observing browser, API, and browser fallback."""
    config = load_config()
    if config["booking"].get("live_enabled") is not True:
        raise ValueError("booking.live_enabled must be true")
    if os.getenv("LIVE_BOOKING_CONFIRM") != "I_UNDERSTAND_THIS_CREATES_REAL_BOOKINGS":
        raise ValueError("Set LIVE_BOOKING_CONFIRM to enable the controlled live test")
    load_dotenv(ROOT / ".env", override=False)
    username = os.getenv("PORTAL_USERNAME", "")
    password = os.getenv("PORTAL_PASSWORD", "")
    phone = os.getenv("CONTACT_PHONE", "")
    if not phone:
        raise ValueError("CONTACT_PHONE is missing")
    logger = logging.getLogger("workflow_live")
    logger.setLevel(logging.INFO)
    logger.addHandler(logging.StreamHandler())
    artifact_root = ROOT / "data" / "diagnostics"
    (artifact_root / "screenshots").mkdir(parents=True, exist_ok=True)
    trace.update({"date": date, "venue": venue, "slots": slots, "steps": [], "booking_http_responses": []})

    async with async_playwright() as playwright:
        context = await create_browser(playwright, config, ROOT, logger)
        response_tasks: set[asyncio.Task] = set()

        async def capture_booking_response(response) -> None:
            if "confirmBdmInfo" not in urlsplit(response.url).path:
                return
            item = {
                "at": datetime.now().astimezone().isoformat(),
                "http_status": response.status,
                "method": response.request.method,
            }
            try:
                body = await response.json()
                if isinstance(body, dict):
                    item["application_code"] = body.get("code")
                    item["category"] = classify_message(
                        str(body.get("msg", "")), str(body.get("code"))
                    )
            except Exception:
                item["body"] = "unreadable"
            trace["booking_http_responses"].append(item)

        def on_response(response) -> None:
            task = asyncio.create_task(capture_booking_response(response))
            response_tasks.add(task)
            task.add_done_callback(response_tasks.discard)

        context.on("response", on_response)
        try:
            portal = await prepare_portal_page(context, config, logger, username, password)
            page = await open_booking_service(
                context, portal, config, logger, username, password
            )
            record = await scan_venue(page, venue, date)
            availability = {slot: str(record.slots.get(slot)) for slot in slots}
            trace["initial_availability"] = availability
            if any(record.slots.get(slot) != SlotStatus.AVAILABLE for slot in slots):
                trace["stopped_reason"] = "One or both exact slots are unavailable"
                return

            captured = []
            await prepare_booking_selection(page, phone, venue, date, slots[0], logger)
            trace["steps"].append({"at": datetime.now().astimezone().isoformat(), "action": "first_browser_submit_started"})
            first = await submit_selected_booking(
                page, venue, date, slots[0], artifact_root, logger,
                request_template_sink=captured,
            )
            trace["steps"].append({"action": "first_browser_result", **compact_result(first)})
            if not first.success:
                trace["stopped_reason"] = "First submission did not succeed"
                return

            if captured:
                trace["template_field_names"] = sorted(captured[-1].payload)
                trace["steps"].append({"at": datetime.now().astimezone().isoformat(), "action": "second_api_submit_started"})
                try:
                    second = await submit_booking_via_api(
                        page, captured[-1], venue, date, slots[1], logger,
                        response_trace=trace["booking_http_responses"],
                    )
                except Exception as exc:
                    trace["steps"].append({
                        "at": datetime.now().astimezone().isoformat(),
                        "action": "second_api_error",
                        "error_type": type(exc).__name__,
                    })
                    confirmed = await confirm_booking_in_progress(
                        page, venue, date, slots[1], logger
                    )
                    trace["second_confirmed_in_progress"] = confirmed
                    trace["stopped_reason"] = "Ambiguous API result; no duplicate submission"
                    return
                trace["steps"].append({"action": "second_api_result", **compact_result(second)})
                if second.success or is_daily_limit_message(second.message):
                    return
                if not is_rate_limit_message(second.message):
                    trace["stopped_reason"] = "API rejected for a reason other than rate limiting"
                    return
            else:
                trace["steps"].append({
                    "at": datetime.now().astimezone().isoformat(),
                    "action": "api_template_missing",
                })

            # One immediate browser attempt tests whether a fresh form changes
            # the result. A second try happens only after ten seconds and only
            # for the server's explicit rate-limit response.
            for attempt in range(1, 3):
                if attempt == 2:
                    await asyncio.sleep(10)
                    # Deliberately start the last attempt from a new service
                    # entry so the report distinguishes page residue from a
                    # server-side rejection.
                    if not page.is_closed():
                        await page.close()
                    portal = await prepare_portal_page(
                        context, config, logger, username, password
                    )
                    page = await open_booking_service(
                        context, portal, config, logger, username, password
                    )
                    trace["steps"].append({
                        "at": datetime.now().astimezone().isoformat(),
                        "action": "service_reopened_before_second_browser_retry",
                    })
                elif not await return_to_booking_form(page, logger):
                    portal = await prepare_portal_page(
                        context, config, logger, username, password
                    )
                    page = await open_booking_service(
                        context, portal, config, logger, username, password
                    )
                    trace["steps"].append({
                        "at": datetime.now().astimezone().isoformat(),
                        "action": "service_reopened_before_browser_fallback",
                    })
                else:
                    trace["steps"].append({
                        "at": datetime.now().astimezone().isoformat(),
                        "action": "returned_to_existing_booking_form",
                    })
                try:
                    await prepare_booking_selection(page, phone, venue, date, slots[1], logger)
                except BookingError as exc:
                    # A successful first submit can replace the SPA form just
                    # after its old Submit button was observed. Do not treat
                    # that stale DOM as a usable follow-up form.
                    trace["steps"].append({
                        "at": datetime.now().astimezone().isoformat(),
                        "action": "stale_form_detected_before_second_submit",
                        "error_type": type(exc).__name__,
                    })
                    if not page.is_closed():
                        await page.close()
                    portal = await prepare_portal_page(
                        context, config, logger, username, password
                    )
                    page = await open_booking_service(
                        context, portal, config, logger, username, password
                    )
                    await prepare_booking_selection(page, phone, venue, date, slots[1], logger)
                trace["steps"].append({
                    "at": datetime.now().astimezone().isoformat(),
                    "action": "second_browser_submit_started",
                    "attempt": attempt,
                })
                try:
                    second = await submit_selected_booking(
                        page, venue, date, slots[1], artifact_root, logger,
                    )
                except Exception as exc:
                    trace["steps"].append({
                        "at": datetime.now().astimezone().isoformat(),
                        "action": "second_browser_error",
                        "error_type": type(exc).__name__,
                    })
                    trace["stopped_reason"] = "Browser result ambiguous; no duplicate submission"
                    return
                trace["steps"].append({
                    "action": "second_browser_result",
                    "attempt": attempt,
                    **compact_result(second),
                })
                if second.success or not is_rate_limit_message(second.message):
                    return
            trace["stopped_reason"] = "Second hour still rate limited after two browser attempts"
        finally:
            if response_tasks:
                await asyncio.gather(*response_tasks, return_exceptions=True)
            await context.close()


async def diagnose_browser_pair(
    date: str, venue: int, slots: list[str], trace: dict[str, Any]
) -> None:
    """Pre-arm two same-account tabs; give each submission a fresh slider proof."""
    config = load_config()
    if config["booking"].get("live_enabled") is not True:
        raise ValueError("booking.live_enabled must be true")
    if os.getenv("LIVE_BOOKING_CONFIRM") != "I_UNDERSTAND_THIS_CREATES_REAL_BOOKINGS":
        raise ValueError("Set LIVE_BOOKING_CONFIRM to enable the controlled live test")
    load_dotenv(ROOT / ".env", override=False)
    username = os.getenv("PORTAL_USERNAME", "")
    password = os.getenv("PORTAL_PASSWORD", "")
    phone = os.getenv("CONTACT_PHONE", "")
    if not phone:
        raise ValueError("CONTACT_PHONE is missing")
    logger = logging.getLogger("workflow_browser_pair")
    logger.setLevel(logging.INFO)
    logger.addHandler(logging.StreamHandler())
    artifact_root = ROOT / "data" / "diagnostics"
    (artifact_root / "screenshots").mkdir(parents=True, exist_ok=True)
    trace.update({"date": date, "venue": venue, "slots": slots, "steps": []})

    async with async_playwright() as playwright:
        context = await create_browser(playwright, config, ROOT, logger)
        try:
            portal = await prepare_portal_page(context, config, logger, username, password)
            first_page = await open_booking_service(
                context, portal, config, logger, username, password
            )
            second_page = await open_booking_service(
                context, portal, config, logger, username, password
            )
            first_record = await scan_venue(first_page, venue, date)
            second_record = await scan_venue(second_page, venue, date)
            trace["initial_availability"] = {
                slot: [str(first_record.slots.get(slot)), str(second_record.slots.get(slot))]
                for slot in slots
            }
            if any(
                record.slots.get(slot) != SlotStatus.AVAILABLE
                for record, slot in ((first_record, slots[0]), (second_record, slots[1]))
            ):
                trace["stopped_reason"] = "An exact slot was unavailable before submission"
                return
            await prepare_booking_selection(
                first_page, phone, venue, date, slots[0], logger
            )
            await prepare_booking_selection(
                second_page, phone, venue, date, slots[1], logger
            )
            trace["steps"].append({
                "at": datetime.now().astimezone().isoformat(),
                "action": "both_browser_forms_ready",
            })
            trace["steps"].append({
                "at": datetime.now().astimezone().isoformat(),
                "action": "first_browser_submit_started",
            })
            first = await submit_selected_booking(
                first_page, venue, date, slots[0], artifact_root, logger,
                success_wait_ms=0,
            )
            trace["steps"].append({"action": "first_browser_result", **compact_result(first)})
            if not first.success:
                trace["stopped_reason"] = "First browser submission did not succeed"
                return
            trace["steps"].append({
                "at": datetime.now().astimezone().isoformat(),
                "action": "second_browser_submit_started",
            })
            second = await submit_selected_booking(
                second_page, venue, date, slots[1], artifact_root, logger,
                success_wait_ms=0,
            )
            trace["steps"].append({"action": "second_browser_result", **compact_result(second)})
            if second.success or is_daily_limit_message(second.message):
                return
            if not is_rate_limit_message(second.message):
                trace["stopped_reason"] = "Second browser submit rejected for another reason"
                return
            # A fresh challenge in a separate tab has already been rejected.
            # One later attempt measures whether the server's apparent cooldown
            # clears; never repeat an ambiguous or successful submission.
            await asyncio.sleep(10)
            retry_page = await open_booking_service(
                context, portal, config, logger, username, password
            )
            await second_page.close()
            await prepare_booking_selection(
                retry_page, phone, venue, date, slots[1], logger
            )
            trace["steps"].append({
                "at": datetime.now().astimezone().isoformat(),
                "action": "second_browser_retry_started",
            })
            retry = await submit_selected_booking(
                retry_page, venue, date, slots[1], artifact_root, logger,
                success_wait_ms=0,
            )
            trace["steps"].append({"action": "second_browser_retry_result", **compact_result(retry)})
        finally:
            await context.close()


async def probe_service(account: str, timeout_seconds: int) -> dict[str, Any]:
    config = load_config()
    profile = "data/edge_profile" if account == "first" else "data/edge_profile_second"
    config["browser"]["profile_dir"] = profile
    load_dotenv(ROOT / (".env" if account == "first" else ".env.second"), override=True)
    username = os.getenv("PORTAL_USERNAME", "")
    password = os.getenv("PORTAL_PASSWORD", "")
    logger = logging.getLogger("workflow_probe")
    logger.setLevel(logging.INFO)
    logger.addHandler(logging.StreamHandler())
    network: list[dict[str, Any]] = []
    response_tasks: set[asyncio.Task] = set()

    async def capture_response(response) -> None:
        path = urlsplit(response.url).path
        if not any(name in path for name in ("getOptionalTime", "confirmBdmInfo")):
            return
        event = {
            "path": path,
            "http_status": response.status,
            "method": response.request.method,
        }
        try:
            body = await response.json()
            if isinstance(body, dict):
                code = body.get("code")
                event["application_code"] = code
                if "confirmBdmInfo" in path:
                    event["category"] = classify_message(str(body.get("msg", "")), str(code))
        except Exception:
            event["body"] = "unreadable"
        network.append(event)

    def on_response(response) -> None:
        task = asyncio.create_task(capture_response(response))
        response_tasks.add(task)
        task.add_done_callback(response_tasks.discard)

    async with async_playwright() as playwright:
        context = await create_browser(playwright, config, ROOT, logger)
        context.on("response", on_response)
        try:
            async def inspect() -> dict[str, Any]:
                portal = await prepare_portal_page(context, config, logger, username, password)
                page = await open_booking_service(
                    context, portal, config, logger, username, password
                )
                await install_dry_run_network_guard(context, config, logger)
                identity_present = await page.evaluate(
                    """() => Object.fromEntries(['申请人', '学号', '所属学院'].map(label => {
                        const row = [...document.querySelectorAll('.ant-form-item')].find(
                            item => item.querySelector('.ant-form-item-label')?.innerText.trim() === label);
                        return [label, Boolean(row?.querySelector('.ant-form-item-children input')?.value?.trim())];
                    }))"""
                )
                target_date = tomorrow_iso()
                records = await scan_all_venues(
                    page, [int(v) for v in config["booking"]["venue_priority"]],
                    target_date, logger,
                )
                return {
                    "account": account,
                    "target_date": target_date,
                    "identity_fields_present": identity_present,
                    "available_slots_by_venue": {
                        str(record.venue): [
                            slot for slot, state in record.slots.items() if state == "AVAILABLE"
                        ] for record in records
                    },
                }

            result = await asyncio.wait_for(inspect(), timeout=timeout_seconds)
            if response_tasks:
                await asyncio.gather(*response_tasks, return_exceptions=True)
            result["network"] = network
            return result
        finally:
            await context.close()


async def verify_progress(date: str, venue: int, slots: list[str]) -> dict[str, bool]:
    """Check the service's progress table without making a booking request."""
    config = load_config()
    load_dotenv(ROOT / ".env", override=True)
    logger = logging.getLogger("workflow_verify")
    logger.setLevel(logging.INFO)
    logger.addHandler(logging.StreamHandler())
    async with async_playwright() as playwright:
        context = await create_browser(playwright, config, ROOT, logger)
        try:
            portal = await prepare_portal_page(
                context, config, logger,
                os.getenv("PORTAL_USERNAME", ""),
                os.getenv("PORTAL_PASSWORD", ""),
            )
            page = await open_booking_service(
                context, portal, config, logger,
                os.getenv("PORTAL_USERNAME", ""),
                os.getenv("PORTAL_PASSWORD", ""),
            )
            return {
                slot: await confirm_booking_in_progress(page, venue, date, slot, logger)
                for slot in slots
            }
        finally:
            await context.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Booking workflow diagnosis")
    parser.add_argument("--probe", action="store_true", help="Open the live service and scan availability without submitting")
    parser.add_argument("--live-pair", action="store_true", help="Run one controlled two-booking test on the first account")
    parser.add_argument("--browser-pair", action="store_true", help="Pre-arm two same-account browser tabs for a controlled test")
    parser.add_argument("--verify-progress", action="store_true", help="Read the progress table for the exact pair")
    parser.add_argument("--date", help="Exact next-day date for --live-pair, YYYY-MM-DD")
    parser.add_argument("--venue", type=int, help="Exact venue number for --live-pair")
    parser.add_argument("--slots", nargs=2, help="Two consecutive one-hour slots for --live-pair")
    parser.add_argument("--account", choices=("first", "second"), default="first")
    parser.add_argument("--timeout-seconds", type=int, default=120)
    parser.add_argument("--log", type=Path, default=ROOT / "logs" / "latest.log")
    args = parser.parse_args()
    if sum((args.probe, args.live_pair, args.browser_pair, args.verify_progress)) > 1:
        parser.error("Choose only one active diagnostic mode")
    if args.live_pair or args.browser_pair or args.verify_progress:
        if args.account != "first" or not args.date or args.venue is None or not args.slots:
            parser.error("This mode requires --date, --venue and --slots on the first account")
        if args.live_pair or args.browser_pair:
            try:
                validate_live_pair(args.date, args.venue, args.slots)
            except ValueError as exc:
                parser.error(str(exc))
    report: dict[str, Any] = {
        "captured_at": datetime.now().astimezone().isoformat(),
        "history": analyze_log(args.log.read_text(encoding="utf-8")) if args.log.exists() else {},
    }
    if args.probe:
        try:
            report["read_only_probe"] = asyncio.run(
                probe_service(args.account, args.timeout_seconds)
            )
        except Exception as exc:
            report["read_only_probe_error"] = f"{type(exc).__name__}: {str(exc).splitlines()[0]}"
    if args.live_pair:
        report["live_pair"] = {}
        try:
            asyncio.run(diagnose_live_pair(
                args.date, args.venue, args.slots, report["live_pair"]
            ))
        except Exception as exc:
            report["live_pair"]["error"] = f"{type(exc).__name__}: {str(exc).splitlines()[0]}"
    if args.browser_pair:
        report["browser_pair"] = {}
        try:
            asyncio.run(diagnose_browser_pair(
                args.date, args.venue, args.slots, report["browser_pair"]
            ))
        except Exception as exc:
            report["browser_pair"]["error"] = f"{type(exc).__name__}: {str(exc).splitlines()[0]}"
    if args.verify_progress:
        try:
            report["progress_confirmed"] = asyncio.run(
                verify_progress(args.date, args.venue, args.slots)
            )
        except Exception as exc:
            report["progress_error"] = f"{type(exc).__name__}: {str(exc).splitlines()[0]}"
    output = ROOT / "data" / "diagnostics" / f"workflow_{datetime.now():%Y%m%d_%H%M%S}.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Diagnostic report: {output}")
    print(f"Historical second-attempt cases: {report['history'].get('runs_with_a_first_and_second_attempt', 0)}")
    print(f"Immediate rate-limit cases: {report['history'].get('second_attempt_rate_limited', 0)}")
    if "read_only_probe_error" in report:
        print(f"Read-only probe failed: {report['read_only_probe_error']}")
        return 1
    if args.live_pair:
        print(f"Live test steps recorded: {len(report['live_pair'].get('steps', []))}")
        if "error" in report["live_pair"]:
            print(f"Live test stopped: {report['live_pair']['error']}")
            return 1
    if args.browser_pair:
        print(f"Browser pair steps recorded: {len(report['browser_pair'].get('steps', []))}")
        if "error" in report["browser_pair"]:
            print(f"Browser pair stopped: {report['browser_pair']['error']}")
            return 1
    if args.verify_progress:
        print(f"Progress confirmed: {report.get('progress_confirmed', {})}")
        if "progress_error" in report:
            print(f"Progress check failed: {report['progress_error']}")
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
