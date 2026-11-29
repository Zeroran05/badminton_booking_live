"""Solve the HITsz image slider shown before a booking is submitted."""

from __future__ import annotations

import logging
import base64

import cv2
import numpy as np
from playwright.async_api import Page


def detect_slider_offset(image_bytes: bytes) -> int:
    """Find the two outlined puzzle circles in a 320 by 160 challenge image."""
    image = cv2.imdecode(np.frombuffer(image_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError("Captcha image could not be decoded")
    image = cv2.resize(image, (320, 160))
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    circles = cv2.HoughCircles(
        cv2.GaussianBlur(gray, (5, 5), 1),
        cv2.HOUGH_GRADIENT,
        dp=1,
        minDist=35,
        param1=90,
        param2=23,
        minRadius=22,
        maxRadius=29,
    )
    if circles is None:
        raise ValueError("Captcha puzzle circles were not detected")
    candidates = sorted(circles[0], key=lambda circle: circle[0])
    # The movable piece starts at x=26. Both outlined circles share one row.
    source = min(candidates, key=lambda circle: abs(circle[0] - 26))
    if abs(source[0] - 26) > 12:
        raise ValueError("Captcha movable piece was not found")
    targets = [
        circle for circle in candidates
        if circle[0] - source[0] >= 35 and abs(circle[1] - source[1]) <= 9
    ]
    if len(targets) != 1:
        raise ValueError("Captcha target circle is ambiguous")
    return round(float(targets[0][0] - source[0]))


def detect_login_slider_offset(big_bytes: bytes, small_bytes: bytes) -> tuple[int, int]:
    """Locate the photo puzzle outline using the movable piece's alpha boundary."""
    big = cv2.imdecode(np.frombuffer(big_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
    small = cv2.imdecode(np.frombuffer(small_bytes, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
    if big is None or small is None or small.ndim != 3 or small.shape[2] != 4:
        raise ValueError("Login slider images could not be decoded")
    if abs(big.shape[0] - small.shape[0]) > 2 or big.shape[1] <= small.shape[1]:
        raise ValueError(f"Login slider image dimensions changed: big={big.shape} small={small.shape}")
    common_height = min(big.shape[0], small.shape[0])
    big = big[:common_height]
    small = small[:common_height]
    alpha = (small[:, :, 3] > 128).astype(np.uint8)
    boundary = (alpha > 0) & (cv2.erode(alpha, np.ones((3, 3), np.uint8)) == 0)
    if int(boundary.sum()) < 50:
        raise ValueError("Login puzzle piece boundary was not found")
    # The challenge draws a bright one-pixel outline around the target. Canny
    # sees both sides of that stroke and can choose the neighboring pixel;
    # matching the bright stroke itself gives a more precise position.
    width = small.shape[1]
    for outline, minimum, margin in (
        (np.min(big, axis=2) > 210, 0.45, 0.10),
        (cv2.Canny(big, 70, 150) > 0, 0.25, 0.05),
    ):
        scores = [
            float(outline[:, x:x + width][boundary].mean())
            for x in range(big.shape[1] - width + 1)
        ]
        target = int(np.argmax(scores))
        competing = max(
            (score for x, score in enumerate(scores) if abs(x - target) > 15),
            default=0.0,
        )
        if scores[target] >= minimum and scores[target] - competing >= margin:
            return target, big.shape[1]
    raise ValueError("Login puzzle target could not be located confidently")


def _decode_data_image(source: str | None) -> bytes:
    if not source or not source.startswith("data:image/png;base64,"):
        raise ValueError("Login slider image source is missing")
    return base64.b64decode(source.split(",", 1)[1])


async def slider_visible(page: Page) -> bool:
    login = page.locator("#captcha-id")
    if await login.count() and await login.is_visible():
        return bool(await page.locator("#sliderDiv .slider").count())
    title = page.get_by_text("安全验证", exact=True)
    hint = page.get_by_text("向右拖动滑块填充拼图", exact=True)
    return bool(await title.count() and await title.first.is_visible() and await hint.count())


async def solve_slider(page: Page, logger: logging.Logger) -> int:
    """Drag the live slider using the image's measured circle separation."""
    if not await slider_visible(page):
        raise ValueError("Slider captcha is not visible")
    login = page.locator("#captcha-id")
    if await login.count() and await login.is_visible():
        return await _solve_login_slider(page, logger)
    puzzle = None
    bounds = None
    for index in range(await page.locator("img").count()):
        candidate = page.locator("img").nth(index)
        box = await candidate.bounding_box()
        if box and 315 <= box["width"] <= 325 and 155 <= box["height"] <= 165:
            puzzle, bounds = candidate, box
            break
    if puzzle is None or bounds is None:
        raise ValueError("Captcha image structure changed")
    offset = detect_slider_offset(await puzzle.screenshot(scale="css"))
    start_x = bounds["x"] + 20
    start_y = bounds["y"] + bounds["height"] + 32
    await page.mouse.move(start_x, start_y)
    await page.mouse.down()
    await page.mouse.move(start_x + offset, start_y, steps=12)
    await page.mouse.up()
    logger.info("Slider captcha dragged by %d px", offset)
    return offset


async def _solve_login_slider(page: Page, logger: logging.Logger) -> int:
    knob = page.locator("#sliderDiv .slider")
    await knob.wait_for(state="visible", timeout=3_000)
    knob_box = await knob.bounding_box()
    canvas_box = await page.locator("#sliderDiv canvas").first.bounding_box()
    if knob_box is None or canvas_box is None:
        raise ValueError("Login slider layout changed")
    big = _decode_data_image(await page.locator("#slider-img1").get_attribute("src"))
    small = _decode_data_image(await page.locator("#slider-img2").get_attribute("src"))
    image_offset, image_width = detect_login_slider_offset(big, small)
    offset = round(image_offset * canvas_box["width"] / image_width)
    start_x = knob_box["x"] + knob_box["width"] / 2
    start_y = knob_box["y"] + knob_box["height"] / 2
    await page.mouse.move(start_x, start_y)
    await page.mouse.down()
    for step in range(1, 13):
        fraction = step / 12
        movement = round(offset * (1 - (1 - fraction) ** 1.4))
        vertical = (0, 1, 1, 0, -1, -1)[step % 6]
        await page.mouse.move(start_x + movement, start_y + vertical)
        await page.wait_for_timeout(26)
    await page.mouse.move(start_x + offset, start_y)
    await page.mouse.up()
    logger.info("Login slider dragged by %d px", offset)
    return offset
