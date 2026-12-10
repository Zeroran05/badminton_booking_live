import asyncio
import logging

import pytest
from playwright.async_api import Error as PlaywrightError

import auth


class PortalPage:
    def __init__(self, failures: int) -> None:
        self.failures = failures
        self.attempts = 0
        self.waits = []

    async def goto(self, url, **kwargs):
        self.attempts += 1
        if self.attempts <= self.failures:
            raise PlaywrightError("Page.goto: net::ERR_TIMED_OUT")

    async def wait_for_timeout(self, milliseconds):
        self.waits.append(milliseconds)


def test_portal_navigation_recovers_after_transient_timeout(monkeypatch):
    page = PortalPage(failures=1)

    async def logged_in(_page, _service_name):
        return True

    monkeypatch.setattr(auth, "_looks_logged_in", logged_in)
    asyncio.run(auth.ensure_login(
        page,
        {"portal": {"url": "https://example.test/portal", "service_name": "羽毛球场地预约"}},
        logging.getLogger("portal-navigation-test"),
    ))
    assert page.attempts == 2
    assert page.waits == [500, 2_000]


def test_portal_navigation_stops_after_three_timeouts():
    page = PortalPage(failures=3)
    with pytest.raises(PlaywrightError, match="ERR_TIMED_OUT"):
        asyncio.run(auth.ensure_login(
            page,
            {"portal": {"url": "https://example.test/portal", "service_name": "羽毛球场地预约"}},
            logging.getLogger("portal-navigation-test"),
        ))
    assert page.attempts == 3
