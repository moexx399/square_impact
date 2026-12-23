"""The commands sent to the Omni (read-only) and following its log."""

import collections
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unittest


from square_impact import capture, device


class DeviceCommandsAreReadOnly(unittest.TestCase):
    """Guard for the project's core rule: nothing is ever written to the Omni."""

    WRITE_PATTERNS = [
        r"(?<!2)>(?!\s*/dev/null)",  # output redirection other than 2>/dev/null
        r"\b(rm|mv|cp|dd\s+of=|touch|mkdir|tee|mount|umount|setprop|insmod|rmmod|reboot|"
        r"pkill|killall|chmod|chown|ln|truncate|fw_setenv|uci|sysupgrade)\b",
        r"\bof=",
        # the log follower may only stop its own tail ($tp = the PID of the
        # `tail` it started with &) or check it's alive (kill -0 sends nothing),
        # never touch any other process
        r"\bkill\b(?!\s+(-0\s+)?\$tp\b)",
    ]

    def commands(self):
        lay = {"nbuf": 256, "stride": 0x40000, "w": 1280, "h": 192}
        yield device.watcher_cmd()                         # the only standing command on the Omni
        yield capture.snapshot_cmd(lay, 0, 230, 71)         # r1 window, wrapping
        yield device.shot_trigger("echo x")                # legacy grab/sample --shot
        r2 = {"nbuf": 128, "stride": 0x80000, "w": 1280, "h": 384}
        yield capture.snapshot_cmd(r2, 0, 10, 16)
        yield capture.snapshot_cmd(r2, 1, 120, 20)          # wraps past the end of the ring
        yield device.log_trigger(device.SFIND_LINE, "echo x")

    def test_no_writes(self):
        for cmd in self.commands():
            # the only tty setting changed is our own session's output processing
            body = cmd.replace("stty -opost; ", "", 1)
            self.assertNotIn("stty", body, cmd)
            for pat in self.WRITE_PATTERNS:
                self.assertIsNone(re.search(pat, body), f"{pat!r} matched in: {cmd}")

    def test_reads_only_dev_mem(self):
        for cmd in self.commands():
            for src in re.findall(r"\bif=(\S+)", cmd):
                self.assertEqual(src, "/dev/mem")

    def test_watcher_parses_the_log_on_the_host(self):
        """Backlog lines (before the watcher started) are context only; after
        that, r1's fire + shot lines and r2's spin line become events."""
        import io
        lines = [
            "9000",                                                            # uptime at start
            "Jan 1 x sqocam: ##T 8990.0 time : sqp_bfind_fire[99, 99] fire(1) bgn(1), end(2)",
            "Jan 1 x sqocam: ##T 8990.4 sqp_bfind_shot_data return : 1 ",       # backlog: ignored
            "Jan 1 x ledmgr[1]: led_hb_set: [0] 1 -> 0",                        # not sqocam
            "Jan 1 x sqocam: ##T 9010.1 time : sqp_bfind_fire[34, 34] fire(1) bgn(32), end(49)",
            "Jan 1 x sqocam: ##T 9010.5 sqp_bfind_shot_data return : 1 ",
            "Jan 1 x sqocam: ##T 9011.0 sim_carry input bs(1.85) ba(2.50) bd(0.60) srate((97.80) x",
            "Jan 1 x sqocam: ##T 9020.0 sqp_sfind_main return : 1 ",
        ]
        w = device.LogWatcher.__new__(device.LogWatcher)
        w.p = type("P", (), {"stdout": io.BytesIO("".join(x + "\r\n" for x in lines).encode())})()
        w.events, w.lines = queue.Queue(), collections.deque(maxlen=100)
        w.started, w.last_line, w.fire = None, 0, None
        w._run()
        events = []
        while not w.events.empty():
            events.append(w.events.get())
        self.assertEqual([(e["kind"], e.get("F"), e["t"]) for e in events],
                         [("shot", 34, 9010.5), ("spin", None, 9020.0)])
        self.assertEqual(len(w.history()), 6)                      # sqocam lines, backlog included
        self.assertIn("ball speed 1.85 m/s", device.sqocam_text(w.history(), 9010.5))
        self.assertEqual(device.sqocam_text(w.history(), 9015.0), "")  # nothing logged after that

    @unittest.skipUnless(os.name == "posix" and all(shutil.which(t) for t in ("sh", "tail", "ls")),
                         "needs a POSIX sh/tail/ls (MSYS on Windows can't clean up the tail)")
    def test_log_follower_survives_rotation(self):
        """The Omni rotates /var/log/messages every ~25 min. A plain `tail -f`
        stays on the renamed file and never sees another shot (the 'hang')."""
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        log = os.path.join(tmp, "messages").replace("\\", "/")
        with open(log, "w") as fh:
            fh.write("old line before arming\n")
        follow = device.FOLLOW_LOG.replace("/var/log/messages", log)
        p = subprocess.Popen(["sh", "-c", follow], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             text=True, start_new_session=True)

        def kill_tree():  # sh, its subshell and its tail
            import signal
            os.killpg(p.pid, signal.SIGKILL)
            p.wait()
        self.addCleanup(kill_tree)
        lines = []
        threading.Thread(target=lambda: [lines.append(x.strip()) for x in p.stdout],
                         daemon=True).start()

        def wait_for(text, secs=8):
            end = time.time() + secs
            while time.time() < end and text not in lines:
                time.sleep(0.1)
            return text in lines

        time.sleep(1.5)
        with open(log, "a") as fh:
            fh.write("before rotation\n")
        self.assertTrue(wait_for("before rotation"))
        os.replace(log, log + ".0")                 # rotate like logrotate does
        with open(log, "w") as fh:
            fh.write("written right after rotation\n")
        self.assertTrue(wait_for("written right after rotation"), lines)
        with open(log, "a") as fh:
            fh.write("later line\n")
        self.assertTrue(wait_for("later line"), lines)
        self.assertNotIn("old line before arming", lines)


if __name__ == "__main__":
    unittest.main()
