import asyncio

from main import booking_form_visible


class FakeLocator:
    def __init__(self, visible: bool) -> None:
        self.visible = visible

    @property
    def first(self):
        return self

    def filter(self, **kwargs):
        return self

    async def count(self):
        return 1

    async def is_visible(self):
        return self.visible


class FakePage:
    def __init__(self, contact_visible: bool) -> None:
        self.submit = FakeLocator(True)
        self.contact = FakeLocator(contact_visible)

    def locator(self, selector):
        return self.submit

    def get_by_text(self, text, exact):
        return self.contact


def test_old_submit_button_without_contact_is_not_ready_form():
    assert not asyncio.run(booking_form_visible(FakePage(contact_visible=False)))
    assert asyncio.run(booking_form_visible(FakePage(contact_visible=True)))
