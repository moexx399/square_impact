"""From a shot logged on the Omni to a saved clip, through the real commands (see fake_omni.py)."""

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from unittest import mock

from helpers import W, shot_frames, wait_for

from square_impact import capture, cli, device, settings, shots

if sys.platform == "linux":
    from fake_omni import FakeOmni, uptime


class Output(io.StringIO):
    """Captured stdout that another thread can read while it's being written."""

    def isatty(self):
        return False


class Recorded(threading.Thread):
    """Threads the capture module starts, to look at afterwards."""
    made = []

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.made.append(self)


@unittest.skipUnless(sys.platform == "linux" and shutil.which("dd"), "the fake Omni needs Linux")
class ShotToClip(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.shots = os.path.join(tmp.name, "shots")
        self.omni = FakeOmni(tmp.name)
        self.addCleanup(self.omni.close)
        for target, name, value in ((shots, "SHOTS_DIR", self.shots), (device, "ADB", None),
                                    (settings, "CONFIG_PATH", os.path.join(tmp.name, "c.json")),
                                    (cli, "find_adb", lambda: self.omni.adb), (device, "SERIAL", None),
                                    (cli, "start_settings_server", lambda: None),
                                    (cli, "stop_children_at_exit", lambda: None),
                                    (device, "_board_of_serial", {})):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        for t in threading.enumerate():   # still writing contact sheets into the folder about to go
            if t.name.endswith("(extras)"):
                t.join(20)

    def run_command(self, *argv, when=None, then=None):
        """Run a square_impact command; once `when` shows in its output, call then()."""
        out = Output()

        def react():
            if wait_for(lambda: when in out.getvalue(), timeout=20):
                then()
        if then:
            threading.Thread(target=react, daemon=True).start()
        with mock.patch.object(sys, "argv", ["square_impact", *argv]), contextlib.redirect_stdout(out):
            cli.main()
        return out.getvalue()

    def meta(self, folder):
        with open(os.path.join(self.shots, folder, "meta.json")) as fh:
            return json.load(fh)

    def launch_shot(self, board, F=20, contact=35):
        """The launch board logs a shot at buffer F; its window wraps around the ring."""
        self.frames = shot_frames(contact=contact)
        board.put_frames(1, F - 40, self.frames)
        board.log(f"time : sqp_bfind_fire[{F}, {F}] fire(1) bgn(1), end(2)")
        board.log("sqp_bfind_shot_data return : 1")
        board.log("sim_carry input bs(17.70) ba(38.70) bd(0.60) srate((4620.00) x")

    def spin_shot(self, board):
        """The spin board logs a shot; 8 strobe-lit frames sit where its frame counter says."""
        now = uptime()
        board.log("123.4 1000 104 ( x", at=now - 2)
        board.log("sqp_grab_stop()", at=now)
        newest = (1000 + 2 * 250) % 128
        dark, lit = bytes([11]) * (W * 384), bytes([200]) * (W * 384)
        board.put_frames(1, newest - 80, [dark] * 28 + [lit] * 8 + [dark] * 28)
        board.log("sqp_sfind_main return : 1")
        return (newest - 52) % 128

    def test_launch_board_shot_is_saved_bit_for_bit(self):
        r1 = self.omni.plug_in("r1")
        with mock.patch.object(capture.threading, "Thread", Recorded):
            Recorded.made.clear()
            out = self.run_command("shot", "--no-view", when="r1 launch: armed",
                                   then=lambda: self.launch_shot(r1))
        self.assertIn("contact at buffer 15", out)            # window from buffer 236, contact 35 frames in
        (folder,) = os.listdir(self.shots)
        meta = self.meta(folder)
        self.assertIn("ball speed 17.70 m/s", meta["sqocam"])
        (seg,) = shots.load_shot(os.path.join(self.shots, folder))
        self.assertEqual((seg["impact"], len(seg["idxs"])), (15, 61))
        self.assertTrue(seg["frames"][1] == self.frames[5:66])   # contact +-30, exactly as on the device
        # the still and the sheets are written after the clip: the program must not exit before that
        (extras,) = [t for t in Recorded.made if t.name.endswith("(extras)")]
        self.assertFalse(extras.daemon)
        extras.join(20)
        self.assertLessEqual({"impact.png", "sheet_r1_cam1.png"},
                             set(os.listdir(os.path.join(self.shots, folder))))

    def test_both_boards_become_one_clip(self):
        r1, r2 = self.omni.plug_in("r1"), self.omni.plug_in("r2")
        first_lit = []

        def shot():
            self.launch_shot(r1)
            first_lit.append(self.spin_shot(r2))
        self.run_command("shot", "--no-view", when="r1 launch: armed   r2 spin: armed", then=shot)
        (folder,) = os.listdir(self.shots)
        meta = self.meta(folder)
        self.assertEqual(meta["boards"], ["r1", "r2"])
        spin = meta["segments"][1]
        self.assertEqual((spin["lit"], spin["impact"], len(spin["idxs"])), (8, first_lit[0], 12))

    def test_an_event_without_a_ball_is_ignored(self):
        r1 = self.omni.plug_in("r1")
        out = Output()

        def event_then_shot():
            r1.put_frames(1, 60, [bytes([20]) * (W * 192)] * 71)
            r1.log("time : sqp_bfind_fire[100, 100] fire(1) bgn(1), end(2)")
            r1.log("sqp_bfind_shot_data return : 1")
            wait_for(lambda: "no ball in view" in out.getvalue(), timeout=20)
            self.launch_shot(r1)
        with mock.patch.object(sys.modules[__name__], "Output", lambda: out):
            self.run_command("shot", "--no-view", when="r1 launch: armed", then=event_then_shot)
        self.assertIn("no ball in view", out.getvalue())
        self.assertEqual(len(os.listdir(self.shots)), 1)

    def test_status_and_sample(self):
        r1 = self.omni.plug_in("r1")
        r1.log("sqp_bfind_shot_data return : 1")
        r1.put_frames(0, 0, [bytes([7]) * (W * 192)])
        out = self.run_command("status")
        self.assertIn("r1 (launch, LM): 1280x192 @ 500 fps, 256 buffers/camera", out)
        self.assertIn("shot_data return : 1", out)
        self.run_command("sample", "128", "--no-view", "--cam", "top")
        (folder,) = os.listdir(self.shots)
        with open(os.path.join(self.shots, folder, "cam0_000.pgm"), "rb") as fh:
            self.assertTrue(fh.read()[-W * 192:] == bytes([7]) * (W * 192))

    def test_grab_of_a_whole_ring_finds_the_impact(self):
        r1 = self.omni.plug_in("r1")
        # the scene slowly brightens over the ring, so it jumps where the newest frame meets the oldest
        frames = [f.translate(bytes(min(255, v + t // 8) for v in range(256)))
                  for t, f in enumerate(shot_frames(contact=100, n=256))]
        r1.put_frames(1, 40, frames)   # oldest frame in buffer 40
        self.run_command("grab", "--cam", "bottom", "--no-view")
        (folder,) = os.listdir(self.shots)
        self.assertEqual(self.meta(folder)["nbuf"], 256)
        out = self.run_command("impact", os.path.join(self.shots, folder), "--no-view")
        self.assertIn("impact at buffer 140", out)

    def test_every_command_the_board_ran_only_reads(self):
        r1 = self.omni.plug_in("r1")
        self.run_command("shot", "--no-view", when="r1 launch: armed", then=lambda: self.launch_shot(r1))
        from test_device import DeviceCommandsAreReadOnly as Guard
        self.assertGreaterEqual(len(r1.commands()), 6)   # hostname, cfg, follower, 4 reads
        for cmd in r1.commands():
            for pattern in Guard.WRITE_PATTERNS:
                self.assertNotRegex(cmd.replace("stty -opost; ", "", 1), pattern)


if __name__ == "__main__":
    unittest.main()
