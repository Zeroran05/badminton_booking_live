import asyncio
import logging

import portal


def test_portal_entry_can_appear_after_login_redirect(monkeypatch) -> None:
    class Page:
        url = "https://dxcdp.hitsz.edu.cn/portal/"
        main_frame = object()

    class Entry:
        async def click(self):
            return None

    page = Page()
    entry = Entry()
    calls = []

    async def find_entry(*args):
        calls.append(1)
        return None if len(calls) == 1 else (page.main_frame, entry)

    async def target(*args):
        return page, "current_page_navigation"

    async def describe(*args):
        return "booking entry"

    monkeypatch.setattr(portal, "_find_entry", find_entry)
    monkeypatch.setattr(portal, "_wait_for_booking_target", target)
    monkeypatch.setattr(portal, "describe_locator", describe)
    result = asyncio.run(portal.open_booking_page(
        type("Context", (), {"pages": [page]})(), page, "羽毛球场地预约",
        logging.getLogger("portal-entry-test"), open_timeout_seconds=1,
    ))
    assert len(calls) == 2
    assert result.page is page
