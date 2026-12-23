"""Shared by the tests: synthesised frames (strobe-lit floor, sensor noise, a bright ball) and waiting."""

import os
import random
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))   # this checkout, not an installed copy

W, H = 1280, 192
REST = (166, 142)  # ball rest position in px, as on the real launch board


def _backgrounds(count=4, seed=1):
    """A few noisy floor frames (brighter towards the bottom, like the strobe)."""
    rng = random.Random(seed)
    base = bytearray()
    for y in range(H):
        base += bytes([20 + y // 4]) * W
    out = []
    for _ in range(count):
        noise = rng.randbytes(W * H)
        out.append(bytearray(min(255, b + (n & 7)) for b, n in zip(base, noise)))
    return out


BACKGROUNDS = _backgrounds()


def frame(t, ball=REST, brightness=230, level=0):
    """Frame number t with a ball (ellipse 28x12 px) at `ball`, or no ball if None."""
    f = bytearray(BACKGROUNDS[t % len(BACKGROUNDS)])
    if level:
        f = bytearray(min(255, v + level) for v in f)
    if ball is not None:
        bx, by = ball
        for y in range(by - 6, by + 7):
            for x in range(bx - 14, bx + 15):
                if 0 <= x < W and 0 <= y < H and ((x - bx) / 14) ** 2 + ((y - by) / 6) ** 2 <= 1:
                    f[y * W + x] = brightness
    return bytes(f)


def shot_frames(contact=35, n=71, speed=4, glow=False):
    """Ball at rest until `contact`, then rolling right `speed` px per frame.
    glow=True brightens the resting ball before contact, like light from the
    approaching club (what fooled the original block-based detector)."""
    frames = []
    for t in range(n):
        x = REST[0] + max(0, t - contact) * speed
        brightness = 230
        if glow and 10 <= t <= contact:
            brightness = 200 + min(55, (t - 10) * 3)
        frames.append(frame(t, (x, REST[1]), brightness))
    return frames


def wait_for(cond, timeout=5):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False
