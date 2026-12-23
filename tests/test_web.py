"""The local web server: what each address serves, and the commands that run it."""

import contextlib
import http.client
import io
import json
import os
import tempfile
import threading
import time
import unittest
from unittest import mock

from helpers import H, W, shot_frames

from square_impact import settings, shots, web


class WebTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for target, name, value in ((shots, "SHOTS_DIR", os.path.join(tmp.name, "shots")),
                                    (settings, "CONFIG_PATH", os.path.join(tmp.name, "c.json"))):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def save(self):
        seg = {"board": "r1", "cams": [0], "w": W, "h": H, "fps": 500.0, "idxs": list(range(10)), "impact": 5,
               "frames": {0: shot_frames(contact=5, n=10)}}
        return shots.save_shot([seg])

    def serve(self, ov=None):
        srv = web.serve_overlay(ov or web.Overlay(), 0)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv.server_address[1]

    def get(self, port, path, host=None):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            c.request("GET", path, headers={"Host": host or f"localhost:{port}"})
            r = c.getresponse()
            return r.status, r.read()
        finally:
            c.close()


class Addresses(WebTest):
    def test_before_any_shot(self):
        port = self.serve()
        for path, status in (("/", 200), ("/settings", 200), ("/logo.png", 200), ("/api/shots", 200),
                             ("/replay", 404), ("/impact.png", 404), ("/shot/1.bin", 404), ("/nope", 404)):
            with self.subTest(path=path):
                self.assertEqual(self.get(port, path)[0], status)

    def test_a_published_shot_can_be_fetched_and_replayed(self):
        ov, folder = web.Overlay(), self.save()
        header, data = web.overlay_payload(folder)
        ov.publish(header, data, shot_dir=folder)
        with open(os.path.join(folder, "impact.png"), "wb") as fh:
            fh.write(b"png")
        port = self.serve(ov)
        seg = header["segments"][0]
        self.assertEqual(len(data), seg["w"] * seg["h"] * seg["n"])
        self.assertTrue(self.get(port, "/shot/1.bin") == (200, data))
        self.assertEqual(self.get(port, "/impact.png"), (200, b"png"))
        self.assertEqual(self.get(port, "/replay")[0], 200)
        self.assertTrue(self.get(port, "/shot/2.bin") == (200, data))   # a replay is a new number
        self.assertEqual(json.loads(self.get(port, "/api/shots")[1])["shots"], [os.path.basename(folder)])

    def test_other_host_names_cannot_reach_the_settings(self):
        port = self.serve()
        for path in ("/settings", "/api/settings", "/api/shots"):
            with self.subTest(path=path):
                self.assertEqual(self.get(port, path, host="evil.example")[0], 403)

    def test_only_the_last_few_shots_are_kept(self):
        ov = web.Overlay()
        for _ in range(10):
            ov.publish({}, b"x")
        self.assertEqual(sorted(ov.shots), [7, 8, 9, 10])


class Commands(WebTest):
    def test_obs_publishes_each_shot(self):
        folder, out, overlays = self.save(), io.StringIO(), []
        real = web.Overlay

        def overlay():
            overlays.append(real())
            return overlays[0]

        def manager(cams, pad, emit, stop, pureplay=None):
            emit("status", "r1 launch: armed")
            emit("snapshot", folder)
            emit("shot", folder, "r1: contact", time.time(), "sqocam: 17.7 m/s")
            raise KeyboardInterrupt
        with mock.patch.object(web, "Overlay", overlay), mock.patch.object(web, "serve_overlay"), \
                mock.patch.object(web, "warm_up_pool"), mock.patch.object(web, "shot_manager", manager), \
                contextlib.redirect_stdout(out):
            web.obs(None, None, 8765)
        self.assertEqual(overlays[0].seq, 1)
        self.assertEqual(overlays[0].shots[1][0]["info"], "sqocam: 17.7 m/s")
        for text in ("http://localhost:8765/", "r1 launch: armed", "on overlay"):
            self.assertIn(text, out.getvalue())

    def test_obs_says_when_the_port_is_taken(self):
        with mock.patch.object(web, "serve_overlay", side_effect=OSError), \
                self.assertRaisesRegex(SystemExit, "port 8765 is in use"):
            web.obs(None, None, 8765)

    def test_settings_command_opens_the_page_of_a_running_square_impact(self):
        port = self.serve()
        with mock.patch.object(settings, "OVERLAY_PORT", port), mock.patch("webbrowser.open") as browser, \
                contextlib.redirect_stdout(io.StringIO()) as out:
            web.settings_command()
        browser.assert_called_once_with(f"http://localhost:{port}/settings")
        self.assertIn("already running", out.getvalue())

    def test_settings_command_serves_the_page_itself_otherwise(self):
        srv = mock.Mock()
        with mock.patch("socket.socket") as sock, mock.patch("webbrowser.open") as browser, \
                mock.patch.object(web, "serve_overlay", return_value=srv), \
                mock.patch.object(web.time, "sleep", side_effect=KeyboardInterrupt), \
                contextlib.redirect_stdout(io.StringIO()):
            sock.return_value.__enter__.return_value.connect_ex.return_value = 111   # refused
            web.settings_command()
        browser.assert_called_once()
        srv.shutdown.assert_called_once()

    def test_pages_hear_about_saved_settings(self):
        ov = web.Overlay()
        port = self.serve(ov)
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        self.addCleanup(c.close)
        c.request("GET", "/events")
        r = c.getresponse()
        self.addCleanup(r.close)
        self.assertEqual(r.readline(), b"retry: 2000\n")
        threading.Timer(0.1, ov.config_changed).start()
        lines = [r.readline() for _ in range(2)]
        self.assertIn(b"event: config\n", lines)


if __name__ == "__main__":
    unittest.main()
