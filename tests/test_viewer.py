"""The desktop viewer's logic, with a stand-in for Tk (so it runs without a display)."""

import contextlib
import io
import itertools
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

from helpers import H, W, shot_frames

from square_impact import settings, shots, viewer


class Widget(mock.MagicMock):
    """Any Tk widget: remembers what configure() and set() were given."""

    def __init__(self, *a, **kw):
        super().__init__()
        self.options = {}
        self.value = 15

    def configure(self, **kw):
        self.options.update(kw)

    def set(self, v):
        self.value = v

    def get(self):
        return self.value

    def _get_child_mock(self, **kw):
        return mock.MagicMock(**kw)


class FakeTk(mock.MagicMock):
    """The tkinter module: windows run their after() callbacks when the test says so."""

    def __init__(self):
        super().__init__()
        self.windows, self.ids = [], itertools.count()
        for name in ("Label", "Scale", "Frame", "Button"):
            setattr(self, name, mock.Mock(side_effect=Widget))
        self.PhotoImage = mock.Mock(side_effect=lambda **kw: mock.Mock(data=kw["data"]))
        self.Tk = mock.Mock(side_effect=self.window)

    def _get_child_mock(self, **kw):
        return mock.MagicMock(**kw)

    def window(self):
        root = mock.MagicMock()
        root.timers = {}

        def after(ms, fn):
            timer = f"after{next(self.ids)}"
            root.timers[timer] = fn
            return timer
        root.after = after
        root.after_cancel = lambda i: root.timers.pop(i, None)
        self.windows.append(root)
        return root


class ViewerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tk = FakeTk()
        for p in (mock.patch.dict(sys.modules, tkinter=self.tk),
                  mock.patch.object(shots, "SHOTS_DIR", tmp.name),
                  mock.patch.object(viewer, "set_app_id")):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(settings.CONFIG_EVENT.clear)
        seg = {"board": "r1", "cams": [0], "w": W, "h": H, "fps": 500.0, "idxs": list(range(10)), "impact": 5,
               "offset_ms": [(i - 5) * 2.0 for i in range(10)], "frames": {0: shot_frames(contact=5, n=10)}}
        self.shot = shots.save_shot([seg], "info", {"shotId": "s1", "player": "Joe", "hole": 7, "stroke": 2})

    def test_opens_on_the_impact_frame(self):
        v = viewer.Viewer()
        v.load(self.shot)
        text = v.info.options["text"]
        self.assertIn("<<< IMPACT", text)
        self.assertIn("r1 (launch)", text)
        self.assertIn("Pureplay: Joe · Hole 7 · Shot 2", text)

    def test_stepping_wraps_and_stops_playback(self):
        v = viewer.Viewer()
        v.load(self.shot)
        n = len(v.play)
        v.toggle()
        self.assertTrue(v.state["play"])
        v.show(n - 1)
        v.step(1)
        self.assertEqual((v.state["i"], v.state["play"]), (0, False))
        v.step(-1)
        self.assertEqual(v.state["i"], n - 1)

    def test_save_png_goes_into_the_shot_folder(self):
        v = viewer.Viewer()
        v.save_png()             # nothing loaded: nothing happens
        v.load(self.shot)
        v.save_png()
        saved = v.imgs[v.play[v.state["i"]]].write.call_args[0][0]
        self.assertEqual(os.path.dirname(saved), self.shot)
        self.assertIn(saved, v.status.options["text"])

    def test_view_shows_the_newest_shot(self):
        with mock.patch.object(viewer.Viewer, "load", autospec=True) as load:
            viewer.view()
        self.assertEqual(load.call_args[0][1], self.shot)
        self.tk.windows[0].mainloop.assert_called_once()

    def live(self, *messages, pureplay=None):
        """Run live() with a capture thread that reports `messages`; returns its window's status text."""
        made = []
        real = viewer.Viewer

        def make(title):
            made.append(real(title))
            return made[0]

        def manager(cams, pad, emit, stop, pureplay=None):
            for m in messages:
                emit(*m)

        def mainloop():
            root = self.tk.windows[0]
            end = time.time() + 5
            while time.time() < end and "ready" not in made[0].status.options.get("text", ""):
                for fn in list(root.timers.values()):
                    root.timers.clear()
                    fn()
                time.sleep(0.01)
        with mock.patch.object(viewer, "Viewer", make), mock.patch.object(viewer, "shot_manager", manager), \
                mock.patch.object(viewer, "warm_up_pool"), contextlib.redirect_stdout(io.StringIO()):
            window = self.tk.window

            def looping():
                root = window()
                root.mainloop = mainloop
                return root
            self.tk.Tk.side_effect = looping
            viewer.live(None, None, pureplay)
        return made[0].status.options["text"]

    def test_live_shows_each_shot(self):
        text = self.live(("shot", self.shot, "r1: contact", time.time(), "sqocam: 17.7 m/s"),
                         ("status", "ready"))
        self.assertIn("last shot: r1: contact; on screen", text)
        self.assertIn("sqocam: 17.7 m/s", text)

    def test_live_carries_on_after_a_shot_it_cannot_load(self):
        text = self.live(("shot", self.shot + "-gone", "s", time.time(), ""), ("status", "ready"))
        self.assertIn("couldn't show", text)
        self.assertIn("ready", text)


if __name__ == "__main__":
    unittest.main()
