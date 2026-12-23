"""Settings: the file, the page and its API, the preview."""

import json
import os
import shutil
import tempfile
import threading
import unittest

from helpers import H, W, shot_frames

from square_impact import capture, imaging, settings, shots, web


class Settings(unittest.TestCase):
    """square_impact.json next to the app overrides the defaults; the command
    line overrides the file; the settings page saves to the file."""

    def setUp(self):
        from unittest import mock
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "square_impact.json")
        self.saved = {s["attr"]: getattr(settings.setting_owner(s["attr"]), s["attr"])
                      for s in settings.SETTINGS if s["attr"]}
        self.patches = [mock.patch.object(settings, "CONFIG_PATH", self.path),
                        mock.patch.dict(settings.CONFIG, {"file": {}, "cli": {}, "warnings": []})]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        for attr, v in self.saved.items():   # settings are module globals: put them back
            setattr(settings.setting_owner(attr), attr, v)
        shutil.rmtree(self.dir, ignore_errors=True)

    def write(self, obj):
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write(obj if isinstance(obj, str) else json.dumps(obj))

    def read(self):
        with open(self.path, encoding="utf-8") as fh:
            return json.load(fh)

    def test_schema_defaults_match_the_code(self):
        for s in settings.SETTINGS:
            if s["attr"]:
                self.assertEqual(s["default"], self.saved[s["attr"]], s["key"])
            settings.coerce_setting(s["key"], s["default"])   # every default passes its own limits

    def test_file_overrides_defaults_and_command_line_overrides_file(self):
        self.write({"crop": "full", "pad": 20, "sharpen_amount": 0.5})
        self.assertEqual(settings.load_settings({"pad": 25}), [])
        rs = settings.render_settings()
        self.assertEqual((rs.crop, capture.CAPTURE_PAD, rs.sharpen_amount), ("full", 25, 0.5))
        self.assertEqual(settings.setting("trim_front"), 0.2)   # untouched: the default

    def test_bad_entries_are_reported_and_ignored(self):
        self.write({"pad": "lots", "crop": "sideways", "tone_median": 999, "colour": "red", "denoise": True})
        warnings = settings.load_settings()
        self.assertEqual(len(warnings), 4)
        self.assertEqual(capture.CAPTURE_PAD, 30)
        self.assertTrue(settings.render_settings().denoise)    # the valid one still applies
        self.write("{ not json")
        self.assertEqual(len(settings.load_settings()), 1)
        self.assertEqual(settings.render_settings().denoise, settings.SETTING["denoise"]["default"])

    def test_save_validates_then_writes_and_applies(self):
        self.write({"comment": "kept", "pad": 20})
        self.assertIn("pad", settings.save_settings({"pad": 500, "crop": "full"}))   # nothing written
        self.assertEqual(self.read(), {"comment": "kept", "pad": 20})
        self.assertEqual(settings.save_settings({"pad": None, "crop": "full", "gain": "1.5"}), {})
        self.assertEqual(self.read(), {"comment": "kept", "crop": "full", "gain": 1.5})
        self.assertEqual(settings.render_settings().crop, "full")
        self.assertEqual(settings.page_config()["gain"], 1.5)
        self.assertFalse(os.path.exists(self.path + ".tmp"))

    def test_settings_page_and_api(self):
        import urllib.error
        import urllib.request
        ov = web.Overlay()
        srv = web.serve_overlay(ov, 0)
        port = srv.server_address[1]
        base = f"http://127.0.0.1:{port}"   # (localhost tries IPv6 first: slow on Windows)

        def post(body, ctype="application/json", origin=None, host=None):
            req = urllib.request.Request(base + "/api/settings", data=json.dumps(body).encode(),
                                         headers={"Content-Type": ctype}, method="POST")
            if origin:
                req.add_header("Origin", origin)
            if host:
                req.add_header("Host", host)
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    return r.status, json.loads(r.read())
            except urllib.error.HTTPError as e:
                with e:
                    return e.code, json.loads(e.read())
        try:
            with urllib.request.urlopen(base + "/settings", timeout=5) as r:
                self.assertIn(b"square_impact settings", r.read())
            with urllib.request.urlopen(base + "/api/settings", timeout=5) as r:
                state = json.loads(r.read())
            self.assertEqual({s["key"] for s in state["settings"]}, set(settings.SETTING))
            # a form or page from another site can't change settings
            self.assertEqual(post({"crop": "full"}, ctype="text/plain")[0], 403)
            self.assertEqual(post({"crop": "full"}, origin="http://evil.example")[0], 403)
            self.assertEqual(post({"crop": "full"}, host=f"evil.example:{port}")[0], 403)
            self.assertFalse(os.path.exists(self.path))
            self.assertEqual(post({"pad": -1})[0], 400)
            code, state = post({"crop": "full", "fps": 12}, origin=base)
            self.assertEqual(code, 200)
            self.assertEqual(self.read(), {"crop": "full", "fps": 12})
            self.assertEqual(settings.render_settings().crop, "full")
            self.assertEqual(ov.config_seq, 1)               # open overlay pages reload
            with urllib.request.urlopen(base + "/", timeout=5) as r:
                self.assertIn(b'"fps": 12', r.read())        # the page's defaults
        finally:
            srv.shutdown()
            srv.server_close()


class SettingsInEveryMode(unittest.TestCase):
    def test_settings_server_starts_and_tolerates_a_taken_port(self):
        import contextlib
        import io
        import socket
        import urllib.request
        from unittest import mock
        with socket.socket() as s:   # a free port
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        out = io.StringIO()
        with mock.patch.object(settings, "OVERLAY_PORT", port), contextlib.redirect_stdout(out):
            web.start_settings_server()
            web.start_settings_server()   # port now taken (as by a running obs): no crash
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/settings", timeout=5) as r:
                self.assertEqual(r.status, 200)
        self.assertIn(f"localhost:{port}/settings", out.getvalue())
        self.assertIn("already running", out.getvalue())


class SettingsPreview(unittest.TestCase):
    """The settings page previews a saved shot with unsaved values, without
    changing the running settings."""

    def setUp(self):
        from unittest import mock
        self.dir = tempfile.mkdtemp()
        r1 = {"board": "r1", "cams": [0], "w": W, "h": H, "fps": 500.0,
              "idxs": list(range(12)), "impact": 6,
              "frames": {0: shot_frames(contact=6, n=12, speed=20)}}
        self.patches = [mock.patch.object(shots, "SHOTS_DIR", self.dir),
                        mock.patch.object(shots, "KEEP_CAPTURES", 50)]
        for p in self.patches:
            p.start()
        self.name = os.path.basename(shots.save_shot([r1], "info"))

    def tearDown(self):
        for p in self.patches:
            p.stop()
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_preview_renders_with_unsaved_values_and_leaves_settings_alone(self):
        self.assertEqual(shots.saved_shots(), [self.name])
        header, data = web.preview_payload(self.name, {"crop": "full", "enhance": False, "fps": 99})
        seg = header["segments"][0]
        self.assertEqual((seg["w"], seg["h"]), (W, H))                  # full frame, not the ball crop
        self.assertEqual(len(data), seg["n"] * W * H)
        rs = settings.render_settings()
        self.assertEqual((rs.crop, rs.enhance), ("ball", True))   # nothing changed
        header, _ = web.preview_payload(self.name, {"crop": None})       # None: the default
        self.assertEqual(header["segments"][0]["w"], imaging.BALL_CROP[0])

    def test_preview_neither_leaks_into_nor_blocks_a_live_render(self):
        """#7: a settings-page preview used to swap imaging's globals under a
        lock while it rendered, so impact.png written meanwhile picked up the
        unsaved values and a live shot's render waited for the preview."""
        from unittest import mock
        d = os.path.join(self.dir, self.name)
        saved = settings.render_settings()
        want_segs = imaging.display_segments(d, saved)
        with open(imaging.write_impact_snapshot(d, saved), "rb") as fh:
            want_png = fh.read()
        entered, release, preview = threading.Event(), threading.Event(), []
        real_trim = imaging.trim_clip

        def paused_trim(meta, front=0.0, back=0.0):   # holds the preview mid-render
            if threading.current_thread() in preview:
                entered.set()
                release.wait(10)
            return real_trim(meta, front, back)

        edits = {"enhance": False, "crop": "full", "sharpen_amount": 3.0, "tone_median": 120}
        live = []
        with mock.patch.object(imaging, "trim_clip", paused_trim):
            preview.append(threading.Thread(target=web.preview_payload, args=(self.name, edits)))
            preview[0].start()
            try:
                self.assertTrue(entered.wait(10))
                t = threading.Thread(target=lambda: live.append(
                    imaging.display_segments(d, settings.render_settings())))
                t.start()
                t.join(10)
                blocked = t.is_alive()
                with open(imaging.write_impact_snapshot(d, settings.render_settings()), "rb") as fh:
                    png = fh.read()
            finally:
                release.set()
                preview[0].join(10)
                t.join(10)
        self.assertFalse(blocked, "the live render waited for the preview")
        # assertTrue, not assertEqual: a diff of megabytes of frames takes minutes
        self.assertTrue(live == [want_segs], "the live render used the preview's values")
        self.assertTrue(png == want_png, "impact.png used the preview's values")
        self.assertEqual(settings.render_settings(), saved)

    def test_preview_rejects_unknown_shots_and_bad_values(self):
        for name, edits in (("../../etc", {}), ("nope", {}), (self.name, {"crop": "sideways"})):
            with self.assertRaises(ValueError):
                web.preview_payload(name, edits)


if __name__ == "__main__":
    unittest.main()
