import asyncio
import logging
from datetime import datetime, timedelta

import main
from live_booking import SubmissionRequestTemplate, submit_booking_via_api
from models import BookingAttemptResult, BookingError, BookingPlan, BookingStatus


def test_api_parallel_submits_both_hours_after_gate_probe(monkeypatch, tmp_path) -> None:
    page = object()
    plan = BookingPlan(
        "2026-11-15",
        [(5, "10:00-11:00"), (5, "11:00-12:00")],
        "morning:same_venue",
    )
    submitted: list[str] = []

    async def prepare(*args, **kwargs):
        return None

    async def initial_submit(*args, **kwargs):
        kwargs["request_template_sink"].append(
            SubmissionRequestTemplate(
                "https://example.test/confirmBdmInfo",
                {"content-type": "application/json;charset=UTF-8"},
                {"bookingDate": "2026-11-15", "bookingTime": "10:00:00"},
            )
        )
        return BookingAttemptResult(
            False,
            5,
            "10:00-11:00",
            "2026-11-15",
            "次日场地每天 8:00 起开放预约，请 8:00 后再试",
            500,
        )

    async def api_submit(page, template, venue, target_date, slot, logger):
        submitted.append(slot)
        return BookingAttemptResult(True, venue, slot, target_date, "success", 0)

    monkeypatch.setattr(main, "prepare_booking_selection", prepare)
    monkeypatch.setattr(main, "submit_selected_booking", initial_submit)
    monkeypatch.setattr(main, "submit_booking_via_api", api_submit)

    results = asyncio.run(
        main.attempt_api_parallel_pair(
            page,
            plan,
            "2026-11-15",
            "13800000000",
            logging.getLogger("api-parallel-test"),
            datetime.now().astimezone() + timedelta(seconds=5),
            0.1,
        )
    )

    assert results is not None
    assert sorted(submitted) == ["10:00-11:00", "11:00-12:00"]
    assert all(item[3].success for item in results)


def test_first_browser_probe_timeout_switches_to_serial_fallback(monkeypatch) -> None:
    async def prepare(*args, **kwargs):
        return None

    async def initial_submit(*args, **kwargs):
        raise BookingError(BookingStatus.NETWORK_ERROR, "Slider verification failed after 5 attempts")

    async def not_confirmed(*args, **kwargs):
        return False

    monkeypatch.setattr(main, "prepare_booking_selection", prepare)
    monkeypatch.setattr(main, "submit_selected_booking", initial_submit)
    monkeypatch.setattr(main, "confirm_booking_in_progress", not_confirmed)
    results = asyncio.run(main.attempt_api_parallel_pair(
        object(),
        BookingPlan("2026-11-29", [(4, "08:00-09:00"), (4, "09:00-10:00")], "morning:same_venue"),
        "2026-11-29", "13800000000", logging.getLogger("api-fallback-test"),
        datetime.now().astimezone() + timedelta(seconds=5), 0.1,
    ))
    assert results is None


def test_daily_booking_limit_stops_before_second_api_request(monkeypatch) -> None:
    async def prepare(*args, **kwargs):
        return None

    async def initial_submit(*args, **kwargs):
        return BookingAttemptResult(
            False, 4, "10:00-11:00", "2026-11-30",
            "每人每天最多预约 2 个时段：您当天已约 2 个时段，本次申请 1 个，超出限额",
            500,
        )

    async def api_must_not_run(*args, **kwargs):
        raise AssertionError("The API must not retry a known daily quota rejection")

    monkeypatch.setattr(main, "prepare_booking_selection", prepare)
    monkeypatch.setattr(main, "submit_selected_booking", initial_submit)
    monkeypatch.setattr(main, "submit_booking_via_api", api_must_not_run)
    results = asyncio.run(main.attempt_api_parallel_pair(
        object(),
        BookingPlan("2026-11-30", [(4, "10:00-11:00"), (4, "11:00-12:00")], "morning:same_venue"),
        "2026-11-30", "13800000000", logging.getLogger("quota-test"),
        datetime.now().astimezone() + timedelta(seconds=5), 0.1,
    ))
    assert results is not None
    assert all(not item[3].success for item in results)
    assert all("超出限额" in item[3].message for item in results)


def test_api_timeout_checks_progress_before_browser_fallback(monkeypatch) -> None:
    async def prepare(*args, **kwargs):
        return None

    async def initial_submit(*args, **kwargs):
        kwargs["request_template_sink"].append(
            SubmissionRequestTemplate(
                "https://example.test/confirmBdmInfo",
                {"content-type": "application/json"},
                {"bookingDate": "2026-11-29", "bookingTime": "08:00:00"},
            )
        )
        return BookingAttemptResult(True, 4, "08:00-09:00", "2026-11-29", "success", 0)

    async def api_timeout(*args, **kwargs):
        raise BookingError(BookingStatus.NETWORK_ERROR, "API submission response timed out")

    progress_checks: list[str] = []

    async def not_confirmed(page, venue, target_date, slot, logger):
        progress_checks.append(slot)
        return False

    monkeypatch.setattr(main, "prepare_booking_selection", prepare)
    monkeypatch.setattr(main, "submit_selected_booking", initial_submit)
    monkeypatch.setattr(main, "submit_booking_via_api", api_timeout)
    monkeypatch.setattr(main, "confirm_booking_in_progress", not_confirmed)
    results = asyncio.run(main.attempt_api_parallel_pair(
        object(),
        BookingPlan("2026-11-29", [(4, "08:00-09:00"), (4, "09:00-10:00")], "morning:same_venue"),
        "2026-11-29", "13800000000", logging.getLogger("api-fallback-test"),
        datetime.now().astimezone() + timedelta(seconds=5), 0.1,
    ))
    assert results is not None
    assert results[0][3].success
    assert not results[1][3].success
    assert main.is_ambiguous_submission_timeout(results[1][3])
    assert progress_checks == ["09:00-10:00"]


def test_progress_page_reuses_form_only_with_loaded_profile(monkeypatch) -> None:
    class FakePage:
        def __init__(self) -> None:
            self.screen = "progress"
            self.reloads = 0

        def is_closed(self):
            return False

        async def reload(self, **kwargs):
            self.reloads += 1

        @property
        def first(self):
            return self

        def get_by_text(self, text, exact):
            if text == "联系方式":
                return FormLocator(self)
            assert text == "羽毛球场地预约"
            return self

        async def count(self):
            return 1

        async def is_visible(self):
            return True

        async def click(self):
            self.screen = "booking"

    class FormLocator:
        def __init__(self, page):
            self.page = page

        def filter(self, **kwargs):
            return self

        @property
        def first(self):
            return self

        async def count(self):
            return int(self.page.screen == "booking")

        async def is_visible(self):
            return self.page.screen == "booking"

    page = FakePage()
    page.locator = lambda selector: FormLocator(page)

    async def noop(*args, **kwargs):
        return None

    monkeypatch.setattr(main, "ensure_service_login", noop)
    monkeypatch.setattr(main, "accept_notice_if_present", noop)
    monkeypatch.setattr(main, "wait_for_booking_identity", noop)
    recovered = asyncio.run(main.reset_booking_form_after_rejection(
        page, {"portal": {}}, logging.getLogger("form-recovery-test"), "", ""
    ))
    assert recovered
    assert page.reloads == 1
    assert page.screen == "booking"

    async def missing_profile(*args, **kwargs):
        raise BookingError(BookingStatus.NETWORK_ERROR, "Applicant profile fields did not load")

    page.screen = "progress"
    monkeypatch.setattr(main, "wait_for_booking_identity", missing_profile)
    recovered = asyncio.run(main.reset_booking_form_after_rejection(
        page, {"portal": {}}, logging.getLogger("form-recovery-test"), "", ""
    ))
    assert not recovered
    assert page.reloads == 2
    assert page.screen == "booking"


def test_return_to_form_rejects_missing_profile(monkeypatch) -> None:
    class Form:
        def is_closed(self):
            return False

        def locator(self, selector):
            return self

        def filter(self, **kwargs):
            return self

        @property
        def first(self):
            return self

        async def count(self):
            return 1

        async def is_visible(self):
            return True

    async def missing_profile(*args, **kwargs):
        raise BookingError(BookingStatus.NETWORK_ERROR, "Applicant profile fields did not load")

    monkeypatch.setattr(main, "wait_for_booking_identity", missing_profile)
    assert not asyncio.run(main.return_to_booking_form(Form(), logging.getLogger("form-test")))


def test_missing_contact_after_first_booking_reopens_service(monkeypatch) -> None:
    class ClosingPage:
        def is_closed(self):
            return True

    old_page = ClosingPage()
    fresh_page = object()
    opened = []

    async def ready(*args, **kwargs):
        return None

    async def missing_contact(*args, **kwargs):
        raise BookingError(BookingStatus.CONTACT_INPUT_NOT_FOUND)

    async def portal(*args, **kwargs):
        opened.append("portal")
        return object()

    async def service(*args, **kwargs):
        opened.append("service")
        return fresh_page

    monkeypatch.setattr(main, "wait_for_booking_identity", ready)
    monkeypatch.setattr(main, "fill_contact", missing_contact)
    monkeypatch.setattr(main, "prepare_portal_page", portal)
    monkeypatch.setattr(main, "open_booking_service", service)
    page, form_ready = asyncio.run(main.prepare_serial_booking_form(
        old_page, object(), {}, logging.getLogger("contact-recovery-test"), "", "", "123"
    ))
    assert page is fresh_page
    assert not form_ready
    assert opened == ["portal", "service"]


class FakeApiRequest:
    def __init__(self) -> None:
        self.payload = None

    async def post(self, url, data, headers, timeout):
        self.payload = data

        class Response:
            async def json(self):
                return {"code": 0, "msg": "success"}

        return Response()


class FakeContext:
    def __init__(self) -> None:
        self.request = FakeApiRequest()


class FakePage:
    def __init__(self) -> None:
        self.context = FakeContext()


def test_api_submission_clones_template_and_changes_only_target_time() -> None:
    page = FakePage()
    template = SubmissionRequestTemplate(
        "https://example.test/confirmBdmInfo",
        {"authorization": "memory-only"},
        {
            "bdmId": "venue-id",
            "bookingDate": "2026-11-15",
            "bookingTime": "10:00:00",
        },
    )

    result = asyncio.run(
        submit_booking_via_api(
            page,
            template,
            5,
            "2026-11-16",
            "11:00-12:00",
            logging.getLogger("api-template-test"),
        )
    )

    assert result.success
    assert page.context.request.payload["bookingDate"] == "2026-11-16"
    assert page.context.request.payload["bookingTime"] == "11:00:00"
    assert template.payload["bookingTime"] == "10:00:00"
