import asyncio
import logging

import pytest

from booking_page import wait_for_booking_identity
from models import BookingError


class FakePage:
    def __init__(self, states):
        self.states = iter(states)
        self.current = None
        self.waits = 0

    async def evaluate(self, script, labels):
        try:
            self.current = next(self.states)
        except StopIteration:
            pass
        return dict(zip(labels, self.current))

    async def wait_for_timeout(self, milliseconds):
        self.waits += 1


def test_waits_for_delayed_profile_without_waiting_when_ready() -> None:
    page = FakePage([(False, False, False), (False, True, False), (True, True, True)])
    asyncio.run(wait_for_booking_identity(page, logging.getLogger("identity-test")))
    assert page.waits == 2

    ready_page = FakePage([(True, True, True)])
    asyncio.run(wait_for_booking_identity(ready_page, logging.getLogger("identity-test")))
    assert ready_page.waits == 0


def test_missing_profile_prevents_submission() -> None:
    page = FakePage([(False, False, False)])
    with pytest.raises(BookingError, match="Applicant profile fields did not load"):
        asyncio.run(wait_for_booking_identity(page, logging.getLogger("identity-test"), timeout_ms=0))
