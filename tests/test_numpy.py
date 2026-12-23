"""The numpy fast paths give exactly the pure-Python bytes."""

import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest

from helpers import H, REST, W, frame, shot_frames

from square_impact import imaging, shots


@unittest.skipUnless(imaging.np is not None, "numpy not installed: only the pure-Python path to test")
class NumpyMatchesPurePython(unittest.TestCase):
    """The numpy fast paths (#8) must give exactly the pure-Python bytes."""

    def both(self, fn, *args, **kwargs):
        from unittest import mock
        fast = fn(*args, **kwargs)
        with mock.patch.object(imaging, "np", None):
            slow = fn(*args, **kwargs)
        if fast != slow:   # not assertEqual: a diff of megabytes takes minutes
            self.fail(self.explain(fn, args, kwargs, fast, slow))

    def explain(self, fn, args, kwargs, fast, slow):
        """Where the two results differ, and whether each comes out the same
        again: a difference that doesn't repeat isn't in the arithmetic."""
        from unittest import mock
        fast_again = fn(*args, **kwargs)
        with mock.patch.object(imaging, "np", None):
            slow_again = fn(*args, **kwargs)
        where = f"{fast!r:.200} vs {slow!r:.200}"
        if isinstance(fast, list) and isinstance(slow, list) and len(fast) == len(slow):
            k = next(i for i, (a, b) in enumerate(zip(fast, slow)) if a != b)
            where = f"item {k}: {fast[k]!r:.200} vs {slow[k]!r:.200}"
            if isinstance(fast[k], bytes) and len(fast[k]) == len(slow[k]):
                px = [(i, a, b) for i, (a, b) in enumerate(zip(fast[k], slow[k])) if a != b]
                where = f"frame {k}, {len(px)} pixels, first (index, numpy, pure) {px[:5]}"
        params = [a for a in (*args, *kwargs.items()) if not isinstance(a, (bytes, list))]
        return (f"numpy and pure Python differ in {fn.__name__}{params!r:.400}: {where}. Run again: "
                f"numpy {'the same' if fast_again == fast else 'CHANGED'}, "
                f"pure Python {'the same' if slow_again == slow else 'CHANGED'}")

    def clips(self):
        rng = random.Random(8)
        yield 40, 6, [bytes(rng.randrange(256) for _ in range(240)) for _ in range(9)]      # full range
        yield 31, 5, [bytes(rng.randrange(0, 30) for _ in range(155)) for _ in range(5)]    # dark grain
        yield W, H, shot_frames(contact=4, n=9, speed=20)                                   # a real-ish shot

    def test_sharpen(self):
        for w, h, frames in self.clips():
            for amount, thr in ((None, None), (0, 0), (4.0, 0), (1.25, 2.5), (0.5, 40)):
                for f in frames:
                    self.both(imaging.sharpen, f, w, h, amount, thr)
        for w, h in ((2, 5), (5, 2), (3, 3)):   # tiny frames: returned as they are, or the smallest kernel
            self.both(imaging.sharpen, bytes(range(w * h)), w, h)

    def test_enhance(self):
        settings_cases = [imaging.DEFAULT_RENDER,
                          imaging.RenderSettings(sharpen_amount=0, motion_lo=0, motion_hi=1),
                          imaging.RenderSettings(sharpen_amount=4.0, sharpen_threshold=0, tone_median=200,
                                                 tone_median_still=5, tone_gamma_min=0.2),
                          imaging.RenderSettings(motion_lo=60, motion_hi=1)]   # lo above hi
        curves = (bytes(range(255, -1, -1)), bytes(range(256)))                # moving darker than still
        for w, h, frames in self.clips():
            for rs in settings_cases:
                self.both(imaging.enhance, frames, w, h, parallel=False, rs=rs)
            self.both(imaging.enhance, frames[:2], w, h, parallel=False)   # no background
            self.both(imaging.enhance, frames, w, h, curves, parallel=False)

    def test_denoise_and_still_background(self):
        for _, _, frames in self.clips():
            self.both(imaging.still_background, frames)
            self.both(imaging.still_background, frames[:4])   # even count
            for radius, thr in ((3, 14), (1, 1), (5, 0), (2, 256)):
                self.both(imaging.denoise, frames, radius, thr, parallel=False)
            self.both(imaging._denoise_span, frames, 2, 3, 3, 14)

    def test_display_pipeline(self):
        from unittest import mock
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        r1 = {"board": "r1", "cams": [0, 1], "w": W, "h": H, "fps": 500.0, "idxs": list(range(12)),
              "impact": 6, "frames": {0: shot_frames(contact=6, n=12, speed=20),
                                      1: shot_frames(contact=6, n=12, speed=25)}}
        with mock.patch.object(shots, "SHOTS_DIR", d):
            out = shots.save_shot([r1], "info")

        def render(rs):
            imaging._RENDER_CACHE.clear()   # or the second path would get the first's denoise
            return imaging.display_segments(out, rs)

        def snapshot(rs):
            with open(imaging.write_impact_snapshot(out, rs), "rb") as fh:
                return fh.read()

        for rs in (imaging.DEFAULT_RENDER, imaging.RenderSettings(denoise=True, crop="full"),
                   imaging.RenderSettings(denoise=True, sharpen_amount=3.0, motion_lo=1, motion_hi=40)):
            self.both(render, rs)
            self.both(snapshot, rs)

    # ball tracking and contact detection (#12): same results to the last bit

    def shots(self):
        """Clips as the tracker meets them: rolling, glowing, fast, gone, ballless."""
        fast = lambda launch, speed: [frame(t, (round(REST[0] + max(0.0, t - launch) * speed), REST[1]))
                                      for t in range(24)]
        rng = random.Random(12)
        yield "putt", shot_frames(contact=12, n=24, speed=3)
        yield "glow", shot_frames(contact=14, n=24, glow=True)
        yield "full swing", fast(9.8, 100)
        yield "driver", fast(8.2, 400)            # out of the view at once
        yield "no ball", [frame(t, (-500, -500)) for t in range(12)]
        yield "noise", [bytes(rng.randrange(256) for _ in range(W * H)) for _ in range(3)]

    def test_block_means(self):
        rng = random.Random(4)
        for w, h in ((W, H), (13, 9), (4, 4), (3, 7)):   # partial blocks at the edges
            f = bytes(rng.randrange(256) for _ in range(w * h))
            self.both(imaging.block_means, f, w, h)
        self.both(imaging.block_means, bytes(range(200)), 40, 8)   # shorter than w*h: the slow path

    def test_ball_blob_find_ball_and_centroid(self):
        for _, frames in self.shots():
            for f in frames[::3]:
                self.both(imaging.ball_blob, f, W, H, with_size=True)
                B = imaging.block_means(f, W, H)
                self.both(imaging.find_ball, B)
                for near, reach in (((40, 35), (12, 3)), ((14, 1), (0, 0)), ((319, 47), (12, 3)),
                                    ((2, 2), (0, 0))):   # the last: an empty search window
                    self.both(imaging.find_ball, B, near, reach)
                for cx, cy in ((REST[0], REST[1]), (0, 0), (W - 1, H - 1), (700, 20)):
                    self.both(imaging.ball_centroid, f, W, H, cx, cy)

    def test_ties_resolve_the_same_way(self):
        # a block exactly BLOB_CONTRAST above its row's median isn't bright; one more is
        for level in (10 + imaging.BLOB_CONTRAST, 11 + imaging.BLOB_CONTRAST):
            f = bytearray([10]) * (W * H)
            for y in range(80, 96):
                f[y * W + 400:y * W + 416] = bytes([level]) * 16
            self.both(imaging.ball_blob, bytes(f), W, H, with_size=True)
        # two equally bright spots: the first, row by row, wins
        B = [[10] * 320 for _ in range(48)]
        for bx, by in ((50, 20), (200, 20), (50, 30)):
            for y in (by - 1, by, by + 1):
                B[y][bx - 1:bx + 2] = [100] * 3
        self.both(imaging.find_ball, B)
        self.assertEqual(imaging.find_ball(B)[0], (50, 20))

    def test_rest_ball_path_and_contact(self):
        for _, frames in self.shots():
            self.both(imaging.rest_position, frames, W, H)
            self.both(imaging.resting_ball, frames, W, H, "r1")
            self.both(imaging.ball_path, frames, W, H, "r1", imaging.resting_ball(frames, W, H, "r1"))
            self.both(imaging.find_impact_ordered, frames, W, H)
            self.both(imaging.find_impact_ordered, frames, W, H, earliest=5)


class PureFallback(unittest.TestCase):
    def test_runs_without_numpy(self):
        """SQUARE_IMPACT_NO_NUMPY=1 forces the pure-Python path, which is also
        what runs where numpy isn't installed."""
        root = os.path.join(os.path.dirname(__file__), "..")
        env = dict(os.environ, SQUARE_IMPACT_NO_NUMPY="1")
        code = ("from square_impact import imaging; print(imaging.np, imaging.accelerator()); "
                "print(len(imaging.sharpen(bytes(range(64)), 8, 8)))")
        r = subprocess.run([sys.executable, "-c", code], cwd=root, env=env, capture_output=True, text=True,
                           timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.split(), ["None", "pure", "Python", "(numpy", "not", "available)", "64"])


if __name__ == "__main__":
    unittest.main()
