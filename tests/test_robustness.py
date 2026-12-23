"""Failures a long session runs into: cables pulled, silent adb sessions, broken files, bad input.

Offline, like the rest of the suite: device access is replaced where it's used."""

import contextlib
import http.client
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from square_impact import capture, cli, device, pureplay, settings, shots, viewer, web  # noqa: E402

LAYOUTS = {"a": {"board": "r1", "serial": "a"}, "b": {"board": "r2", "serial": "b"}}


class TempDirs(unittest.TestCase):
    """Points shots/ and square_impact.json at a temporary folder."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.config = os.path.join(self.tmp, "square_impact.json")
        for target, name, value in ((settings, "CONFIG_PATH", self.config),
                                    (shots, "SHOTS_DIR", os.path.join(self.tmp, "shots"))):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.reset_settings)

    def reset_settings(self):
        settings.CONFIG.update(file={}, cli={}, warnings=[])
        settings.apply_settings()
        settings.CONFIG_EVENT.clear()

    def write_config(self, text):
        with open(self.config, "w", encoding="utf-8") as fh:
            fh.write(text)


class SettingsInput(TempDirs):
    def test_infinity_in_the_file_is_reported_not_fatal(self):
        self.write_config('{"pad": Infinity, "fps": NaN, "loops": 4}')
        valid, _, warnings = settings.read_config_file()
        self.assertEqual(valid, {"loops": 4})
        self.assertEqual(len(warnings), 2)

    def test_command_line_values_get_the_same_checks_as_the_file(self):
        with self.assertRaisesRegex(ValueError, "trim_front"):
            settings.load_settings({"trim_front": 5.0})
        with self.assertRaisesRegex(ValueError, "pad"):
            settings.load_settings({"pad": -3})

    def test_saving_over_an_unreadable_file_keeps_a_copy_of_it(self):
        broken = '{"crop": "follow", "loops": 4,}'
        self.write_config(broken)
        self.assertEqual(settings.save_settings({"pad": 20}), {})
        with open(self.config + ".bak", encoding="utf-8") as fh:
            self.assertEqual(fh.read(), broken)
        with open(self.config, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), {"pad": 20})

    def test_simultaneous_saves_keep_every_change(self):
        changes = [{"pad": 20}, {"loops": 4}, {"fps": 24}, {"hold": 100}, {"gap": 50}, {"fade": 10}]
        read = settings.read_config_file

        def slow_read(*a):
            result = read(*a)
            time.sleep(0.02)
            return result
        with mock.patch.object(settings, "read_config_file", slow_read):
            threads = [threading.Thread(target=settings.save_settings, args=(c,)) for c in changes]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        with open(self.config, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), {k: v for c in changes for k, v in c.items()})


class Pruning(TempDirs):
    def test_only_capture_folders_are_deleted(self):
        names = [f"2026010{i}_120000_shot_r1" for i in range(1, 7)]
        for name in [*names, "0_favourites", "best drives"]:
            os.makedirs(os.path.join(shots.SHOTS_DIR, name))
        shots.prune_captures(2)
        self.assertEqual(set(os.listdir(shots.SHOTS_DIR)), {"0_favourites", "best drives", *names[-2:]})


class DeviceTrouble(unittest.TestCase):
    def test_incomplete_board_config_says_what_is_missing(self):
        with mock.patch.object(device, "shell", lambda c, s=None: "r1" if c == "hostname" else "X = 1"), \
                self.assertRaisesRegex(device.DeviceError, "LM_CAM_W"):
            device.device_layout("a")

    def test_unknown_board_is_an_error_not_an_exit(self):
        with mock.patch.object(device, "shell", return_value="toaster"), \
                self.assertRaisesRegex(device.DeviceError, "toaster"):
            device.device_layout("a")

    def test_a_silent_read_times_out_and_is_killed(self):
        sleeper = [sys.executable, "-c", "import time; time.sleep(60)"]
        with mock.patch.object(device, "adb_args", return_value=sleeper), \
                mock.patch.object(device, "STREAM_STALL", 0.3):
            stream = device.Stream("x", 10)
            t0 = time.time()
            with self.assertRaisesRegex(device.DeviceError, "no data"):
                stream.result()
        self.assertLess(time.time() - t0, 10)
        self.assertIsNotNone(stream.p.poll())

    def test_a_failed_read_stops_the_other_reads_of_that_shot(self):
        made = []

        class FakeStream:
            def __init__(self, *a):
                self.killed, self.first = False, not made
                made.append(self)

            def result(self):
                if self.first:
                    raise device.DeviceError("short read")
                return "", b""

            def kill(self):
                self.killed = True
        lay = {"nbuf": 8, "stride": 4, "w": 2, "h": 2, "serial": "a"}
        with mock.patch.object(capture, "Stream", FakeStream), self.assertRaises(device.DeviceError):
            capture.fetch_window(lay, [0], 0, 8, parts=4)
        self.assertEqual([s.killed for s in made], [True] * 4)

    def test_finished_adb_clients_are_let_go(self):
        with mock.patch.object(device, "_CHILDREN", []):
            for _ in range(5):
                device.spawn([sys.executable, "-c", ""]).wait()
            device.spawn([sys.executable, "-c", ""]).wait()
            self.assertEqual(len(device._CHILDREN), 1)

    def test_hung_adb_shell_counts_as_no_board(self):
        def run(args, **kw):
            if "devices" in args:
                return types.SimpleNamespace(stdout="List of devices\nser1\tdevice\n")
            raise subprocess.TimeoutExpired(args, kw.get("timeout"))
        with mock.patch.object(device.subprocess, "run", run), mock.patch.object(device, "ADB", "adb"), \
                mock.patch.object(device, "_board_of_serial", {}):
            self.assertEqual(device.connected_boards(), {})


class ManagerTrouble(TempDirs):
    def run_manager(self, board_loop, boards, layout=LAYOUTS.get, save=None, until=1, timeout=6):
        """shot_manager with fake boards until `until` shots are saved; returns (saved shots, seconds)."""
        saved, stop = [], threading.Event()

        def save_shot(segs, info, pp):
            if save:
                save()
            saved.append([s["board"] for s in segs])
            if len(saved) >= until:
                stop.set()
            return self.tmp
        t0 = time.time()
        with mock.patch.object(capture, "connected_boards", return_value=boards), \
                mock.patch.object(capture, "device_layout", side_effect=layout), \
                mock.patch.object(capture, "board_loop", board_loop), \
                mock.patch.object(capture, "SCAN_EVERY", 0.1), \
                mock.patch.object(capture, "save_shot", save_shot), \
                mock.patch.object(capture, "write_impact_snapshot"), \
                mock.patch.object(capture, "write_sheets"), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            timer = threading.Timer(timeout, stop.set)
            timer.start()
            try:
                capture.shot_manager(None, None, lambda *a: None, stop)
            finally:
                timer.cancel()
                stop.set()
        return saved, time.time() - t0

    def test_board_unplugged_while_reading_its_layout_is_retried(self):
        calls = []

        def layout(serial):
            calls.append(serial)
            if len(calls) == 1:
                raise subprocess.CalledProcessError(1, "adb")
            return LAYOUTS[serial]

        def loop(lay, cams, pad, q, stop):
            q.put(("segment", "r1", {"board": "r1"}, "s", [], time.time()))
            stop.wait()
        self.assertEqual(self.run_manager(loop, {"r1": "a"}, layout)[0], [["r1"]])

    def test_no_ball_on_one_board_does_not_hold_up_the_other(self):
        def loop(lay, cams, pad, q, stop):
            b = lay["board"]
            q.put(("segment", b, {"board": b}, "s", [], time.time()) if b == "r1"
                  else ("ignored", b, "no ball"))
            stop.wait()
        saved, took = self.run_manager(loop, {"r1": "a", "r2": "b"})
        self.assertEqual(saved, [["r1"]])
        self.assertLess(took, 3)

    def test_second_shot_from_a_board_is_not_merged_into_the_first(self):
        def loop(lay, cams, pad, q, stop):
            if lay["board"] == "r1":
                for _ in range(2):
                    q.put(("segment", "r1", {"board": "r1"}, "s", [], time.time()))
            stop.wait()
        with mock.patch.object(capture, "PAIR_WINDOW", 0.5):
            self.assertEqual(self.run_manager(loop, {"r1": "a", "r2": "b"}, until=2)[0], [["r1"], ["r1"]])

    def test_a_shot_that_cannot_be_saved_does_not_end_the_session(self):
        fails = [OSError("disk full")]

        def save():
            if fails:
                raise fails.pop()

        def loop(lay, cams, pad, q, stop):
            for _ in range(2):
                q.put(("segment", "r1", {"board": "r1"}, "s", [], time.time()))
            stop.wait()
        self.assertEqual(self.run_manager(loop, {"r1": "a"}, save=save)[0], [["r1"]])


class ViewerPlayback(unittest.TestCase):
    def test_pause_and_play_again_keeps_one_timer(self):
        pending = {}

        def after(ms, fn):
            pending[len(pending) + 1] = fn
            return len(pending)
        v = viewer.Viewer.__new__(viewer.Viewer)
        v.root = types.SimpleNamespace(after=after, after_cancel=lambda i: pending.pop(i))
        v.speed = types.SimpleNamespace(get=lambda: 15)
        v.show, v.state, v.timer = lambda i: None, {"i": 0, "play": False}, None
        for _ in range(3):
            v.toggle()
        self.assertEqual(len(pending), 1)


    def test_a_shot_that_cannot_be_loaded_does_not_stop_the_settings_watch(self):
        v = viewer.Viewer.__new__(viewer.Viewer)
        said, scheduled = [], []
        v.root = types.SimpleNamespace(after=lambda ms, fn: scheduled.append(fn))
        v.dir, v.set_status = "gone", said.append
        settings.CONFIG_EVENT.set()
        v.watch_settings()
        self.assertEqual(len(scheduled), 1)
        self.assertIn("gone", said[0])


class PureplayMessages(TempDirs):
    def test_malformed_messages_are_skipped(self):
        client = pureplay.PureplayClient(token_path=os.path.join(self.tmp, "t"), log=lambda *_: None)
        ws = types.SimpleNamespace(send=lambda text: None)
        for msg in ({"type": "event", "event": "state.snapshot", "data": [1]},
                    {"type": "event", "event": 7, "data": {}},
                    {"type": "event", "event": "state.snapshot", "data": {"shot": "x", "players": 3}},
                    {"type": "response", "ok": False, "error": "nope"}):
            with self.subTest(msg=msg):
                client.handle(ws, msg)

    @unittest.skipIf(os.name == "nt", "POSIX permissions")
    def test_token_file_is_private(self):
        path = os.path.join(self.tmp, "token.json")
        pureplay.PureplayClient(token_path=path).save_token("secret", "id")
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)


class WebRequests(TempDirs):
    def test_bad_lengths_are_refused_at_once(self):
        srv = web.serve_overlay(web.Overlay(), 0)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        port = srv.server_address[1]
        for length in ("-1", str(10 ** 9)):
            with self.subTest(length=length):
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                self.addCleanup(c.close)
                c.putrequest("POST", "/api/settings")
                c.putheader("Content-Type", "application/json")
                c.putheader("Content-Length", length)
                c.endheaders()
                self.assertEqual(c.getresponse().status, 413)


class SelfUpdate(unittest.TestCase):
    def test_refuses_a_download_it_cannot_verify(self):
        url = f"https://github.com/{cli.REPO}/releases/download/v99.0.0/{cli.RELEASE_ASSET}"
        asset = {"name": cli.RELEASE_ASSET, "browser_download_url": url}
        reply = io.BytesIO(json.dumps({"tag_name": "v99.0.0", "assets": [asset]}).encode())
        with mock.patch.object(cli, "FROZEN", True), \
                mock.patch.object(cli, "package_update", return_value=None), \
                mock.patch("urllib.request.urlopen", return_value=reply) as get, \
                self.assertRaisesRegex(SystemExit, "SHA-256"):
            cli.self_update()
        self.assertEqual(get.call_count, 1)   # nothing was downloaded


class CommandLineInput(TempDirs):
    def main(self, *argv):
        err = io.StringIO()
        with mock.patch.object(sys, "argv", ["square_impact", *argv]), contextlib.redirect_stderr(err), \
                contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as e:
            cli.main()
        self.assertEqual(e.exception.code, 2)   # argparse's usage error
        return err.getvalue()

    def test_bad_values_are_usage_errors(self):
        for argv, says in ((("sample", "0"), "step"), (("sample", "x"), "step"),
                           (("sample", "--range", "abc"), "--range"),
                           (("sample", "--range", "9:3"), "--range"),
                           (("view", "--trim-front", "5"), "trim_front"), (("obs", "--port", "80"), "port")):
            with self.subTest(argv=argv):
                self.assertIn(says, self.main(*argv))


if __name__ == "__main__":
    unittest.main()
