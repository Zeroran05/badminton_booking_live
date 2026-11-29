import asyncio
import logging

import auth


class FakePage:
    def __init__(self, attempts: list[bool]) -> None:
        self.attempts = attempts

    @property
    def url(self) -> str:
        return "https://ids.hit.edu.cn/login" if len(self.attempts) < 5 else "https://dxcdp.hitsz.edu.cn/portal/"

    async def goto(self, *args, **kwargs) -> None:
        return None

    async def wait_for_timeout(self, milliseconds: int) -> None:
        return None

    def locator(self, selector: str):
        assert selector == "input[type=password]"
        return self

    async def count(self) -> int:
        return int(len(self.attempts) < 5)


def test_portal_login_slider_can_attempt_five_times(monkeypatch) -> None:
    attempts: list[bool] = []
    page = FakePage(attempts)

    async def looks_logged_in(_page, _service_name):
        return len(attempts) >= 5

    async def autofill(*args, **kwargs):
        return True

    async def visible(_page):
        return True

    async def solve(_page, _logger):
        attempts.append(True)

    monkeypatch.setattr(auth, "_looks_logged_in", looks_logged_in)
    monkeypatch.setattr(auth, "autofill_login_form", autofill)
    monkeypatch.setattr(auth, "slider_visible", visible)
    monkeypatch.setattr(auth, "solve_slider", solve)
    asyncio.run(auth.ensure_login(
        page,
        {"portal": {"url": "https://example.test/portal", "service_name": "羽毛球场地预约"}},
        logging.getLogger("login-slider-test"),
        "username", "password",
    ))
    assert len(attempts) == 5


def test_service_login_slider_can_attempt_five_times(monkeypatch) -> None:
    attempts: list[bool] = []
    page = FakePage(attempts)

    async def autofill(*args, **kwargs):
        return True

    async def visible(_page):
        return True

    async def solve(_page, _logger):
        attempts.append(True)

    monkeypatch.setattr(auth, "autofill_login_form", autofill)
    monkeypatch.setattr(auth, "slider_visible", visible)
    monkeypatch.setattr(auth, "solve_slider", solve)
    asyncio.run(auth.ensure_service_login(
        page,
        {"portal": {"login_wait_seconds": 600}},
        logging.getLogger("service-slider-test"),
        "username", "password",
    ))
    assert len(attempts) == 5
