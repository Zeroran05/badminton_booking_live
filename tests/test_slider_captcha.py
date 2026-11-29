import cv2
import numpy as np

from slider_captcha import detect_login_slider_offset, detect_slider_offset


def test_detect_slider_offset_from_two_outlined_circles() -> None:
    image = np.full((160, 320, 3), (100, 130, 150), dtype=np.uint8)
    cv2.circle(image, (26, 86), 25, (220, 220, 220), 1)
    cv2.circle(image, (94, 86), 25, (25, 25, 25), -1)
    cv2.circle(image, (94, 86), 25, (220, 220, 220), 1)
    encoded, png = cv2.imencode(".png", image)
    assert encoded
    assert abs(detect_slider_offset(png.tobytes()) - 68) <= 1


def test_detect_login_puzzle_outline() -> None:
    big = np.full((360, 590, 3), 60, dtype=np.uint8)
    small = np.zeros((360, 93, 4), dtype=np.uint8)
    cv2.circle(big, (130 + 45, 185), 28, (255, 255, 255), 1)
    alpha = np.zeros((360, 93), dtype=np.uint8)
    cv2.circle(alpha, (45, 185), 28, 255, -1)
    small[:, :, 3] = alpha
    _, big_png = cv2.imencode(".png", big)
    _, small_png = cv2.imencode(".png", small)
    offset, width = detect_login_slider_offset(big_png.tobytes(), small_png.tobytes())
    assert width == 590
    assert abs(offset - 130) <= 1
    _, shorter_small_png = cv2.imencode(".png", small[:-1])
    shorter_offset, shorter_width = detect_login_slider_offset(
        big_png.tobytes(), shorter_small_png.tobytes()
    )
    assert shorter_width == 590
    assert abs(shorter_offset - 130) <= 1
