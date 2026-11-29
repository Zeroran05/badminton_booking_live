import asyncio
import logging

import pytest
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

import live_booking
from live_booking import submit_selected_booking
from models import BookingError


class FakeResponse:
    def __init__(self, payload: dict) -> None:
        self.payload = payload

    async def json(self) -> dict:
        return self.payload


class FakeResponseInfo:
    def __init__(self, payload: dict) -> None:
        self.response = FakeResponse(payload)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback) -> None:
        return None

    @property
    def value(self):
        async def get_response():
            return self.response

        return get_response()


class FakeSubmit:
    @property
    def first(self):
        return self

    def filter(self, **kwargs):
        return self

    async def count(self) -> int:
        return 1

    async def is_enabled(self) -> bool:
        return True

    async def click(self) -> None:
        return None


class FakePage:
    def __init__(self, payload: dict) -> None:
        self.payload = payload
        self.submit = FakeSubmit()
        self.screenshots: list[str] = []
        self.waits: list[int] = []
        self.listeners: dict[str, list] = {}

    def on(self, event: str, callback) -> None:
        self.listeners.setdefault(event, []).append(callback)

    def remove_listener(self, event: str, callback) -> None:
        if callback in self.listeners.get(event, []):
            self.listeners[event].remove(callback)

    def locator(self, selector: str) -> FakeSubmit:
        assert selector == "button"
        return self.submit

    def expect_response(self, predicate, timeout: int) -> FakeResponseInfo:
        assert timeout == 2_000
        return FakeResponseInfo(self.payload)

    def expect_request(self, predicate, timeout: int) -> FakeResponseInfo:
        assert timeout == 300
        return FakeResponseInfo(self.payload)

    async def screenshot(self, path: str, full_page: bool) -> None:
        assert full_page
        self.screenshots.append(path)

    async def wait_for_timeout(self, milliseconds: int) -> None:
        self.waits.append(milliseconds)


def test_repeated_gate_probe_skips_screenshots_and_fixed_wait(tmp_path) -> None:
    page = FakePage(
        {"code": 500, "msg": "次日场地每天 8:00 起开放预约，请 8:00 后再试"}
    )

    result = asyncio.run(
        submit_selected_booking(
            page,
            2,
            "2026-11-12",
            "15:00-16:00",
            tmp_path,
            logging.getLogger("test"),
            capture_before=False,
            capture_gate_rejection=False,
        )
    )

    assert not result.success
    assert page.screenshots == []
    assert page.waits == []


def test_success_still_keeps_result_evidence_and_settle_wait(tmp_path) -> None:
    page = FakePage({"code": 0, "msg": "success"})

    result = asyncio.run(
        submit_selected_booking(
            page,
            2,
            "2026-11-12",
            "15:00-16:00",
            tmp_path,
            logging.getLogger("test"),
            capture_before=False,
            capture_gate_rejection=False,
        )
    )

    assert result.success
    assert len(page.screenshots) == 1
    assert page.waits == [500]


def test_slider_submission_waits_for_request_after_drag(monkeypatch, tmp_path) -> None:
    class RequestInfo(FakeResponseInfo):
        async def __aexit__(self, exc_type, exc, traceback) -> None:
            raise PlaywrightTimeoutError("slider intercepted the first click")

    class SliderPage(FakePage):
        def __init__(self) -> None:
            super().__init__({"code": 0, "msg": "success"})
            self.request_count = 0

        def expect_response(self, predicate, timeout: int) -> FakeResponseInfo:
            assert timeout in (2_000, 12_000)
            return FakeResponseInfo(self.payload)

        def expect_request(self, predicate, timeout: int) -> FakeResponseInfo:
            self.request_count += 1
            if self.request_count == 1:
                assert timeout == 300
                return RequestInfo(self.payload)
            assert timeout == 2_000
            return FakeResponseInfo(self.payload)

    page = SliderPage()
    drags = []

    async def visible(_page):
        return True

    async def drag(_page, _logger):
        drags.append(True)

    monkeypatch.setattr(live_booking, "slider_visible", visible)
    monkeypatch.setattr(live_booking, "solve_slider", drag)
    result = asyncio.run(
        submit_selected_booking(
            page, 4, "2026-11-29", "08:00-09:00", tmp_path,
            logging.getLogger("slider-test"), capture_before=False, success_wait_ms=0,
        )
    )
    assert result.success
    assert page.request_count == 2
    assert drags == [True]


@pytest.mark.parametrize("failed_drags,expected_success", [(4, True), (5, False)])
def test_booking_slider_retries_at_most_five_times(
    monkeypatch, tmp_path, failed_drags, expected_success
) -> None:
    class TimedOutRequest(FakeResponseInfo):
        async def __aexit__(self, exc_type, exc, traceback) -> None:
            raise PlaywrightTimeoutError("no booking request after drag")

    class SliderPage(FakePage):
        def __init__(self) -> None:
            super().__init__({"code": 0, "msg": "success"})
            self.request_count = 0

        def expect_response(self, predicate, timeout: int) -> FakeResponseInfo:
            assert timeout in (2_000, 12_000)
            return FakeResponseInfo(self.payload)

        def expect_request(self, predicate, timeout: int) -> FakeResponseInfo:
            self.request_count += 1
            if self.request_count == 1:
                assert timeout == 300
                return TimedOutRequest(self.payload)
            assert timeout == 2_000
            if self.request_count <= failed_drags + 1:
                return TimedOutRequest(self.payload)
            return FakeResponseInfo(self.payload)

    page = SliderPage()
    drags = []

    async def visible(_page):
        return True

    async def drag(_page, _logger):
        drags.append(True)

    monkeypatch.setattr(live_booking, "slider_visible", visible)
    monkeypatch.setattr(live_booking, "solve_slider", drag)
    call = submit_selected_booking(
        page, 4, "2026-11-29", "08:00-09:00", tmp_path,
        logging.getLogger("slider-retry-test"), capture_before=False, success_wait_ms=0,
    )
    if expected_success:
        assert asyncio.run(call).success
    else:
        with pytest.raises(BookingError, match="after 5 attempts"):
            asyncio.run(call)
    assert len(drags) == 5
    assert page.request_count == 6


def test_booking_slider_never_retries_after_request_was_sent(monkeypatch, tmp_path) -> None:
    class TimedOutRequest(FakeResponseInfo):
        async def __aexit__(self, exc_type, exc, traceback) -> None:
            raise PlaywrightTimeoutError("initial click opened slider")

    class TimedOutResponse(FakeResponseInfo):
        async def __aexit__(self, exc_type, exc, traceback) -> None:
            raise PlaywrightTimeoutError("server response missing")

    class SliderPage(FakePage):
        def __init__(self) -> None:
            super().__init__({"code": 0, "msg": "success"})
            self.request_count = 0

        def expect_response(self, predicate, timeout: int) -> FakeResponseInfo:
            assert timeout in (2_000, 12_000)
            return TimedOutResponse(self.payload) if timeout == 12_000 else FakeResponseInfo(self.payload)

        def expect_request(self, predicate, timeout: int) -> FakeResponseInfo:
            self.request_count += 1
            return TimedOutRequest(self.payload) if self.request_count == 1 else FakeResponseInfo(self.payload)

    page = SliderPage()
    drags = []

    async def visible(_page):
        return True

    async def drag(_page, _logger):
        drags.append(True)

    monkeypatch.setattr(live_booking, "slider_visible", visible)
    monkeypatch.setattr(live_booking, "solve_slider", drag)
    with pytest.raises(BookingError, match="request_sent=true"):
        asyncio.run(submit_selected_booking(
            page, 4, "2026-11-29", "08:00-09:00", tmp_path,
            logging.getLogger("slider-response-test"), capture_before=False,
        ))
    assert page.request_count == 2
    assert drags == [True]
