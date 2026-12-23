"""The display pipeline: crop, trim, enhance, and the logo."""

import os
import re
import struct
import unittest
import zlib

from helpers import H, W, frame

from square_impact import cli, imaging, web


class Crop(unittest.TestCase):
    def test_left_half(self):
        w, h = 6, 2
        f = bytes(range(12))
        x0, x1 = imaging.crop_columns(w, "left")
        self.assertEqual((x0, x1), (0, 3))
        self.assertEqual(imaging.crop_frame(f, w, h, x0, x1), bytes([0, 1, 2, 6, 7, 8]))
        self.assertEqual(imaging.crop_frame(f, w, h, *imaging.crop_columns(w, "right")),
                         bytes([3, 4, 5, 9, 10, 11]))
        self.assertIs(imaging.crop_frame(f, w, h, *imaging.crop_columns(w, "full")), f)


class BallCrop(unittest.TestCase):
    def test_window_is_centred_and_padded_past_the_edges(self):
        f = bytes(range(12))                                     # 6x2 frame
        self.assertEqual(imaging.crop_window(f, 6, 2, 3, 1, 4, 2), bytes([1, 2, 3, 4, 7, 8, 9, 10]))
        self.assertEqual(imaging.crop_window(f, 6, 2, 0, 1, 4, 2), bytes([0, 0, 0, 1, 0, 0, 6, 7]))
        self.assertEqual(imaging.crop_window(f, 6, 2, 6, 1, 4, 2), bytes([4, 5, 0, 0, 10, 11, 0, 0]))
        self.assertEqual(imaging.crop_window(f, 6, 2, -50, 1, 4, 2), bytes(8))

    def scene(self, ball=None, stripe=False, shaft=False):
        """Bright floor (like the grey-carpet room) with optional ball, a long flat
        floor highlight, and a tall thin club shaft."""
        f = bytearray(frame(0, ball=None))
        if stripe:   # long, flat and bigger than the ball
            for y in range(70, 76):
                for x in range(600, 900):
                    f[y * W + x] = 250
        if shaft:    # tall and thin
            for y in range(10, 150):
                for x in range(300, 306):
                    f[y * W + x] = 250
        if ball:
            f = bytearray(frame(0, ball=ball, brightness=250))
            if stripe or shaft:
                g = self.scene(None, stripe, shaft)
                f = bytearray(max(a, b) for a, b in zip(f, g))
        return bytes(f)

    def test_finds_the_ball_not_the_floor_stripe_or_shaft(self):
        x, y = imaging.ball_blob(self.scene(ball=(195, 134), stripe=True, shaft=True), W, H)
        self.assertLess(abs(x - 195), 4)
        self.assertLess(abs(y - 134), 4)
        self.assertIsNone(imaging.ball_blob(self.scene(stripe=True, shaft=True), W, H))

    def test_low_camera_sees_a_flat_ball_and_it_still_counts(self):
        # the bottom camera sees the resting ball ~4.5x wider than tall (72x16 px);
        # it used to be rejected as "too flat", and the crop snapped to the left
        f = bytearray(frame(0, ball=None))
        for y in range(126, 142):
            for x in range(300, 372):
                if ((x - 336) / 36) ** 2 + ((y - 134) / 8) ** 2 <= 1:
                    f[y * W + x] = 230
        x, y = imaging.ball_blob(bytes(f), W, H)
        self.assertLess(abs(x - 336), 4)
        self.assertLess(abs(y - 134), 4)

    def test_crop_starts_on_the_resting_ball_when_it_isnt_tracked_at_first(self):
        # opening frames: no ball the tracker accepts; later, a blob far to the left
        frames = [frame(0, ball=None)] * 3 + [frame(1, ball=(60, 120))] * 3
        self.assertLess(imaging.ball_path(frames, W, H)[0][0], 100)              # the old snap
        self.assertEqual(imaging.ball_path(frames, W, H, rest=(336, 134))[0], (336, 134))

    def test_path_fills_frames_without_a_ball(self):
        frames = [frame(0, ball=None), frame(1, ball=(400, 120)), frame(2, ball=None),
                  frame(3, ball=(500, 120)), frame(0, ball=None)]
        xs = [round(p[0]) for p in imaging.ball_path(frames, W, H)]
        # held before the first sighting, interpolated between, held after the
        # last (not panned off into black); then lightly smoothed
        self.assertTrue(xs[0] <= xs[1] <= xs[2] <= xs[3] <= xs[4], xs)
        for got, want in zip((xs[0], xs[2], xs[4]), (400, 450, 500)):
            self.assertLessEqual(abs(got - want), 2, xs)        # block-level precision


    def crop_centres(self, mode):
        """Where display_segments centres the window in each frame, for a ball the
        tracker saw moving right."""
        from unittest import mock
        seg = {"board": "r2", "cams": [0], "w": W, "h": H, "fps": 250.0,
               "idxs": [0, 1, 2], "impact": 1, "frames": {0: [bytes(W * H)] * 3}}
        centres = []
        with mock.patch.object(imaging, "load_shot", return_value=[seg]), \
                mock.patch.object(imaging, "ball_path", return_value=[(400, 120), (450, 118), (520, 115)]), \
                mock.patch.object(imaging, "crop_window",
                                  side_effect=lambda f, w, h, x, y, cw, ch: centres.append((x, y)) or f):
            imaging.display_segments("shot", imaging.RenderSettings(crop=mode))
        return centres

    def test_default_crop_is_centred_on_the_start_and_holds_still(self):
        self.assertEqual(self.crop_centres("ball"), [(400, 120)] * 3)

    def test_follow_crop_pans_with_the_ball(self):
        self.assertEqual(self.crop_centres("follow"), [(400, 120), (450, 118), (520, 115)])


class Enhance(unittest.TestCase):
    def test_dark_clip_shadows_are_lifted_white_stays_white(self):
        dark = [bytes([8] * 50 + [14] * 100 + [40] * 40 + [255] * 10) * 10]   # median 14, like r1
        curve = imaging.tone_curve(dark)
        self.assertEqual(curve[8], 0)            # black point
        self.assertAlmostEqual(curve[14], imaging.DEFAULT_RENDER.tone_median, delta=3)
        self.assertGreater(curve[40], 100)       # the club's dark side becomes visible
        self.assertEqual(curve[255], 255)
        self.assertEqual(list(curve), sorted(curve))   # monotonic: nothing swaps brightness

    def test_bright_clip_is_never_darkened(self):
        bright = [bytes([20] * 10 + [120] * 180 + [250] * 10) * 10]
        curve = imaging.tone_curve(bright)
        self.assertTrue(all(curve[v] >= v - 20 for v in range(20, 256)))   # only the black point moves
        self.assertGreaterEqual(curve[120], 120 - 20)

    def test_moving_club_is_lifted_more_than_the_still_turf(self):
        w, h, n = 400, 3, 9
        turf = bytes([8, 10, 12, 14, 14, 16, 18, 20] * (w * h // 8))   # dark, median 14 like r1's floor
        frames = [turf] * n
        club = bytearray(turf)
        club[w + 3] = 60                       # one bright club edge passing over a 14
        frames[4] = bytes(club)
        still, moving = imaging.tone_curves(frames)
        self.assertLess(still[14], moving[14])
        out = imaging.enhance(frames, w, h, parallel=False)[4]
        flat = imaging.sharpen(turf, w, h)
        self.assertEqual(out[w], still[flat[w]])     # turf: the gentle curve
        self.assertEqual(out[w + 3], moving[imaging.sharpen(frames[4], w, h)[w + 3]])   # club: the full lift
        self.assertGreater(out[w + 3] / max(1, out[w + 4]), moving[60] / moving[14])   # stands out more

    def test_turf_the_ball_leaves_behind_is_not_lifted_into_a_ghost(self):
        # the ball rests on a spot for most of the clip, so the median background
        # there is the ball; once it's gone, that turf must match the turf around it
        w, h = 400, 3
        turf = bytes([8, 10, 12, 14, 14, 16, 18, 20] * (w * h // 8))
        with_ball = bytearray(turf)
        for x in range(100, 140):
            with_ball[w + x] = 200
        frames = [bytes(with_ball)] * 6 + [turf] * 3
        still, _ = imaging.tone_curves(frames)
        out = imaging.enhance(frames, w, h, parallel=False)[8]
        self.assertEqual(out[w + 120], still[imaging.sharpen(turf, w, h)[w + 120]])

    def test_single_frame_without_background_counts_as_moving(self):
        f = bytes([8, 14, 40, 255] * 6)
        curves = imaging.tone_curves([f])
        self.assertEqual(imaging.enhance([f], 4, 6, curves, parallel=False)[0],
                         imaging.sharpen(f, 4, 6).translate(curves[1]))

    def test_worker_processes_get_the_render_settings(self):
        """enhance() across worker processes uses the RenderSettings it's given,
        not the workers' defaults (they don't see the main process's settings)."""
        w, h = 40, 6
        frames = [bytes((x * 7 + y * 3 + k * 5) % 90 for y in range(h) for x in range(w)) for k in range(9)]
        rs = imaging.RenderSettings(sharpen_amount=3.0, sharpen_threshold=0, motion_lo=0, motion_hi=30,
                                    tone_median=120, tone_median_still=60)
        here = imaging.enhance(frames, w, h, parallel=False, rs=rs)
        self.assertNotEqual(here, imaging.enhance(frames, w, h, parallel=False))   # the settings matter
        self.assertEqual(imaging.enhance(frames, w, h, rs=rs), here)               # pooled: same result

    def test_sharpen_crisps_edges_but_leaves_grain(self):
        w, h = 8, 5
        grain = bytes([20, 22, 20, 21, 19, 20, 22, 20] * h)   # +-2 levels: under the threshold
        self.assertEqual(imaging.sharpen(grain, w, h), grain)
        edge = bytes(([20] * 4 + [80] * 4) * h)               # dark | bright
        out = imaging.sharpen(edge, w, h)
        self.assertLess(out[2 * w + 3], 20)                   # dark side of the edge gets darker
        self.assertGreater(out[2 * w + 4], 80)                # bright side brighter
        self.assertEqual(out[2 * w + 0], 20)                  # flat areas untouched
        self.assertEqual(out[2 * w + 7], 80)


class TrimClip(unittest.TestCase):
    def clip_meta(self, n=61, contact=30):
        idxs = [(200 + i) % 256 for i in range(n)]   # wraps around the ring
        return {"idxs": idxs, "impact": idxs[contact],
                "offset_ms": [(i - contact) * 2.0 for i in range(n)],
                "motion": [[0] + [i % 7 for i in range(1, n)]]}

    def test_drops_first_20_percent(self):
        m = imaging.trim_clip(self.clip_meta(), front=0.2)
        self.assertEqual(len(m["idxs"]), 49)              # 12 of 61 frames dropped
        self.assertEqual(m["idxs"][0], 212)
        self.assertEqual(m["idxs"].index(m["impact"]), 18)
        self.assertEqual(m["offset_ms"][0], -36.0)
        self.assertEqual(len(m["motion"][0]), 49)
        self.assertEqual(m["motion"][0][0], 0)

    def test_drops_last_20_percent(self):
        m = imaging.trim_clip(self.clip_meta(), back=0.2)
        self.assertEqual(len(m["idxs"]), 49)
        self.assertEqual(m["idxs"][-1], (200 + 48) % 256)
        self.assertEqual(m["offset_ms"][-1], 36.0)
        self.assertEqual(len(m["motion"][0]), 49)

    def test_default_display_trim_both_ends(self):
        m = imaging.trim_clip(self.clip_meta(), 0.2, 0.2)
        self.assertEqual(len(m["idxs"]), 37)              # 18 before, contact, 18 after
        self.assertEqual(m["idxs"].index(m["impact"]), 18)
        self.assertEqual((m["offset_ms"][0], m["offset_ms"][-1]), (-36.0, 36.0))

    def test_never_trims_away_contact(self):
        m = imaging.trim_clip(self.clip_meta(), 0.9, 0.9)
        self.assertEqual(m["idxs"], [m["impact"]])

    def test_zero_keeps_everything(self):
        meta = self.clip_meta()
        self.assertIs(imaging.trim_clip(meta, 0, 0), meta)


class Logo(unittest.TestCase):
    def test_icon_is_a_rounded_square(self):
        px = imaging.logo_rgba(32)
        alpha = lambda x, y: px[(y * 32 + x) * 4 + 3]
        self.assertEqual(len(px), 32 * 32 * 4)
        self.assertEqual(alpha(0, 0), 0)        # rounded corner is transparent
        self.assertEqual(alpha(16, 16), 255)    # body is opaque
        self.assertEqual(alpha(16, 0), 255)

    def test_png_decodes(self):
        png = imaging.logo_png(16)
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(png[12:16], b"IHDR")
        self.assertEqual(png[16:26], bytes([0, 0, 0, 16, 0, 0, 0, 16, 8, 6]))  # 16x16 RGBA
        idat = png.index(b"IDAT")
        n = int.from_bytes(png[idat - 4:idat], "big")
        raw = zlib.decompress(png[idat + 4:idat + 4 + n])
        self.assertEqual(len(raw), 16 * (1 + 16 * 4))

    def test_ico_lists_every_size(self):
        ico = imaging.logo_ico()
        self.assertEqual(ico[:6], bytes([0, 0, 1, 0, len(imaging.ICON_SIZES), 0]))
        for k, size in enumerate(imaging.ICON_SIZES):
            w, _, _, _, _, bpp, n, off = struct.unpack_from("<BBBBHHII", ico, 6 + 16 * k)
            self.assertEqual(w, size % 256)     # 0 means 256
            self.assertEqual(bpp, 32)
            self.assertEqual(ico[off:off + n], imaging.logo_png(size))

    def test_console_logo_is_square(self):
        lines = cli.logo_lines(14)
        self.assertEqual(len(lines), 7)                   # two pixel rows per text line
        for line in lines:
            self.assertEqual(len(re.sub(r"\033\[[0-9;]*m", "", line)), 14)

    def test_banner_is_plain_when_redirected(self):
        import contextlib
        import io
        buf = io.StringIO()   # not a tty: no logo, no escape codes
        with contextlib.redirect_stdout(buf):
            cli.banner("live")
        self.assertIn("square_impact", buf.getvalue())
        self.assertNotIn("\033", buf.getvalue())
        self.assertNotIn("▀", buf.getvalue())

    def test_no_logo_on_a_terminal_without_colour(self):
        import contextlib
        import io
        from unittest import mock

        class Terminal(io.StringIO):
            encoding = "utf-8"

            def isatty(self):
                return True

        buf = Terminal()
        with contextlib.redirect_stdout(buf), mock.patch.dict(os.environ, {"NO_COLOR": "1"}):
            cli.banner("live")
        self.assertIn("square_impact", buf.getvalue())
        self.assertNotIn("\033", buf.getvalue())
        self.assertNotIn("▀", buf.getvalue())

    def test_overlay_events_send_pings_the_page_can_see(self):
        """The page's watchdog reconnects after 15 s of silence, so /events must
        send named ping events (SSE comments never reach the page's script)."""
        import urllib.request
        from unittest import mock
        with mock.patch.object(web, "OVERLAY_PING", 0.2):
            srv = web.serve_overlay(web.Overlay(), 0)
            try:
                url = f"http://127.0.0.1:{srv.server_address[1]}/events"
                with urllib.request.urlopen(url, timeout=5) as r:
                    lines = [r.readline() for _ in range(5)]
            finally:
                srv.shutdown()
                srv.server_close()
        self.assertEqual(lines[0], b"retry: 2000\n")
        self.assertIn(b"event: ping\n", lines)

    def test_overlay_serves_favicon(self):
        import urllib.request
        srv = web.serve_overlay(web.Overlay(), 0)   # port 0: any free port
        try:
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            with urllib.request.urlopen(base + "/") as r:
                self.assertIn(b'rel="icon"', r.read())
            with urllib.request.urlopen(base + "/favicon.png") as r:
                self.assertEqual(r.headers["Content-Type"], "image/png")
                self.assertEqual(r.read(), imaging.logo_png(32))
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
