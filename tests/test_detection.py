"""Finding the ball and the moment of contact, on synthesised frames."""

import unittest

from helpers import H, REST, W, frame, shot_frames

from square_impact import capture, imaging


class ContactDetection(unittest.TestCase):
    def test_contact_is_last_frame_before_ball_moves(self):
        t, rest, contrast = imaging.find_impact_ordered(shot_frames(contact=35), W, H)
        self.assertEqual(t, 35)
        self.assertLessEqual(abs(rest[0] - REST[0]), 4)
        self.assertLessEqual(abs(rest[1] - REST[1]), 4)
        self.assertGreater(contrast, imaging.MIN_BALL_CONTRAST)

    def test_club_light_on_resting_ball_does_not_trigger(self):
        t, _, _ = imaging.find_impact_ordered(shot_frames(contact=35, glow=True), W, H)
        self.assertEqual(t, 35)

    def test_slow_putt_is_detected(self):
        t, _, _ = imaging.find_impact_ordered(shot_frames(contact=40, speed=3), W, H)
        self.assertEqual(t, 40)

    def fast_shot(self, launch, speed=100, n=50):
        """Full swing: the ball leaves its rest spot at time `launch` (in frames,
        between two frames) and flies right `speed` px per frame."""
        return [frame(t, (round(REST[0] + max(0.0, t - launch) * speed), REST[1])) for t in range(n)]

    def test_fast_ball_contact_is_the_frame_nearest_launch(self):
        # launched late in the 2 ms between frames 35 and 36: by frame 36 the club
        # has met the ball, so 36 is nearer contact than 35 (ball still waiting)
        t, _, _ = imaging.find_impact_ordered(self.fast_shot(35.8), W, H)
        self.assertEqual(t, 36)
        # launched early in that gap: frame 35 is nearer
        t, _, _ = imaging.find_impact_ordered(self.fast_shot(35.2), W, H)
        self.assertEqual(t, 35)

    def test_rest_position_off_centre_does_not_look_like_the_ball_moving(self):
        # on a teed ball the best-scoring block is ~15 px below the ball's centre.
        # Tracking from there crept up to the centre over the first frames, which
        # looked like the ball moving: contact fired ~37 frames early on real drivers
        from unittest import mock
        real = imaging.find_ball

        def low(B, near=None, reach=(12, 3)):
            pos, score = real(B, near, reach)
            return (pos if near else (pos[0], pos[1] + 2)), score
        with mock.patch.object(imaging, "find_ball", low):
            t, rest, _ = imaging.find_impact_ordered(shot_frames(contact=35), W, H)
        self.assertEqual(t, 35)
        self.assertLessEqual(abs(rest[1] - REST[1]), 2)

    def test_contact_is_not_accepted_before_earliest(self):
        # a ball that seems to move early (a false trigger) is ignored with a limit
        frames = [frame(t, (REST[0] + (t * 3 if 2 <= t <= 5 else 0), REST[1])) for t in range(30)]
        frames += [frame(t, (REST[0] + (t - 35) * 20 if t > 35 else REST[0], REST[1])) for t in range(30, 50)]
        self.assertLess(imaging.find_impact_ordered(frames, W, H)[0], 10)
        self.assertEqual(imaging.find_impact_ordered(frames, W, H, earliest=25)[0], 35)

    def test_driver_ball_that_leaves_the_view_at_once_is_not_seen_late(self):
        # off a tee at driver speed the ball climbs out of the 192-px-tall view
        # within 2 frames, too soon to be "seen moving away for 3"; contact used
        # to be found 13-15 frames late, so the replay showed the ball on the tee
        def driver(launch, speed=300, climb=90):
            out = []
            for t in range(61):
                dt = max(0.0, t - launch)
                x, y = round(REST[0] + dt * speed), round(REST[1] - dt * climb)
                out.append(frame(t, (x, y) if y > -10 and x < W + 20 else None))
            return out
        for launch, want in ((30.2, 30), (30.7, 31)):
            t, _, _ = imaging.find_impact_ordered(driver(launch), W, H)
            self.assertEqual(t, want, launch)

    def test_ball_faster_than_the_tracking_window_is_not_seen_late(self):
        # 30 px/frame jumps out of the centroid window; this used to be detected
        # two frames late
        for launch, want in ((35.0, 35), (35.5, 35), (35.7, 36)):
            t, _, _ = imaging.find_impact_ordered(self.fast_shot(launch, speed=30), W, H)
            self.assertEqual(t, want, launch)

    def test_ball_that_never_moves(self):
        frames = [frame(t) for t in range(40)]
        t, _, contrast = imaging.find_impact_ordered(frames, W, H)
        self.assertIsNone(t)
        self.assertGreater(contrast, imaging.MIN_BALL_CONTRAST)

    def test_no_ball_has_low_contrast(self):
        frames = [frame(t, ball=None) for t in range(40)]
        _, _, contrast = imaging.find_impact_ordered(frames, W, H)
        self.assertLess(contrast, imaging.MIN_BALL_CONTRAST)


class RingSeam(unittest.TestCase):
    def test_oldest_frame_follows_biggest_jump(self):
        n, oldest = 32, 13
        # brightness ramps with age, so the only big jump is newest -> oldest
        ring = [frame(i, ball=None, level=((i - oldest) % n) * 2) for i in range(n)]
        self.assertEqual(imaging.ring_seam(ring, W), oldest)


class SpinBoard(unittest.TestCase):
    LOG = [
        "Jan 1 x sqocam: ##T 7604.290 7604.289762 1 1 ( 1 2 7604.289135 ) ( 1 2 7604.289597 ) 0.000462",
        "Jan 1 x sqocam: ##T 7614.289 7614.289178 2501 69 ( 69 2502 7614.288517 ) ( 69 2502 x ) 0.0004",
        "Jan 1 x sqocam: ##T 7616.882 sqp_grab_stop() ",
        "Jan 1 x sqocam: ##T 7624.807 sqp_grab_stop() ",            # a later stop: ignored
    ]

    def test_newest_buffer_from_the_log(self):
        # the real test shot: frame 2501 at 7614.289, stop 2.593 s later -> frame 3149 -> buffer 77
        self.assertEqual(capture.r2_newest_buffer(self.LOG, 7617.477, 250.0156, 128), 77)
        self.assertIsNone(capture.r2_newest_buffer(self.LOG[2:3], 7617.477, 250.0156, 128))  # no counter
        self.assertIsNone(capture.r2_newest_buffer(self.LOG[:2], 7617.477, 250.0156, 128))   # no stop

    def burst_frames(self, n, lit):
        dark = bytes([11]) * 2000
        bright = bytes([11]) * 1000 + bytes([230]) * 1000
        return [bright if i in lit else dark for i in range(n)]

    def lay(self):
        return {"board": "r2", "w": 50, "h": 40, "fps": 250.0}

    def test_lit_burst_from_the_predicted_window(self):
        bufs = [(100 + p) % 128 for p in range(64)]
        cap = {"frames": {0: self.burst_frames(64, range(30, 38))}, "buffers": bufs,
               "ordered": True, "t_shot": 0, "t_fetched": 1}
        seg, _ = capture.r2_segment(self.lay(), cap)
        self.assertEqual(seg["idxs"], [bufs[p] for p in range(28, 40)])  # burst +-2
        self.assertEqual(seg["impact"], bufs[30])
        self.assertEqual(seg["offset_ms"][2], 0.0)

    def test_lit_burst_wrapping_the_whole_ring(self):
        lit = {126, 127, 0, 1, 2}
        cap = {"frames": {0: self.burst_frames(128, lit)}, "buffers": list(range(128)),
               "ordered": False, "t_shot": 0, "t_fetched": 1}
        seg, _ = capture.r2_segment(self.lay(), cap)
        self.assertEqual(seg["idxs"], [124, 125, 126, 127, 0, 1, 2, 3, 4])
        self.assertEqual(seg["impact"], 126)

    def test_no_strobe_is_ignored(self):
        cap = {"frames": {0: self.burst_frames(64, [])}, "buffers": list(range(64)),
               "ordered": True, "t_shot": 0, "t_fetched": 1}
        with self.assertRaises(capture.NoBall):
            capture.r2_segment(self.lay(), cap)


if __name__ == "__main__":
    unittest.main()
