"""The capture loops: self-healing, and pairing the two boards."""

import queue
import threading
import time
import unittest


from square_impact import capture


class BoardLoopSelfHealing(unittest.TestCase):
    """A board's capture loop must never wait forever: it restarts a watcher
    whose adb session ended or went silent, and gives up on a board that's been
    unplugged (the manager restarts it)."""

    def run_loop(self, board, watchers, connected, clock=None):
        from unittest import mock
        made = []
        stop = threading.Event()
        q = queue.Queue()

        class FakeWatcher:
            def __init__(self, serial):
                self.kind = watchers[len(made)]
                made.append(self)
                self.events = queue.Queue()
                if self.kind == "stop":
                    stop.set()

            def alive(self):
                return self.kind != "dead"

            def stalled(self):
                return self.kind == "silent"

            def close(self):
                pass

        patches = [mock.patch.object(capture, "LogWatcher", FakeWatcher),
                   mock.patch.object(capture, "omni_connected", side_effect=connected),
                   mock.patch.object(time, "sleep")]
        if clock:
            patches.append(mock.patch.object(time, "time", side_effect=clock))
        for p in patches:
            p.start()
        try:
            capture.board_loop({"board": board, "serial": "x"}, [0], 30, q, stop)
        finally:
            for p in patches:
                p.stop()
        msgs = []
        while not q.empty():
            msgs.append(q.get())
        return made, msgs

    def test_restarts_a_dead_or_silent_watcher(self):
        for board in ("r1", "r2"):
            made, msgs = self.run_loop(board, ["dead", "silent", "stop"], connected=lambda *_: True)
            self.assertEqual(len(made), 3)                  # replaced twice, no hang
            self.assertEqual(msgs, [("armed", board)] * 3)

    def test_gives_up_on_an_unplugged_board(self):
        ticks = iter(range(0, 1000, 4))                     # each call is 4 s later
        made, msgs = self.run_loop("r2", [], connected=lambda *_: False, clock=lambda: next(ticks))
        self.assertEqual(made, [])
        self.assertEqual(msgs, [("gone", "r2")])


class ShotManager(unittest.TestCase):
    """Captures from both boards of the same shot become one clip (r1 then r2);
    with one board connected, its captures are saved on their own."""

    def run_manager(self, boards):
        from unittest import mock
        saved, emitted = [], []
        stop = threading.Event()

        def fake_loop(lay, cams, pad, q, stop_ev):
            b = lay["board"]
            q.put(("armed", b))
            time.sleep(0.3 if b == "r1" else 0.6)        # r2 reports a little later
            q.put(("segment", b, {"board": b}, f"{b} ok", [], 100.0))
            stop_ev.wait()

        def fake_save(segs, info, pureplay=None):
            saved.append([s["board"] for s in segs])
            return "dir"

        with mock.patch.object(capture, "connected_boards", return_value={b: b for b in boards}), \
                mock.patch.object(capture, "device_layout",
                                  side_effect=lambda s: {"board": s, "serial": s}), \
                mock.patch.object(capture, "board_loop", fake_loop), \
                mock.patch.object(capture, "save_shot", fake_save), \
                mock.patch.object(capture, "write_impact_snapshot"), \
                mock.patch.object(capture, "write_sheets"):
            out = capture.shot_manager([0], 30, lambda *m: emitted.append(m), stop, once=True)
        stop.set()
        return out, saved, emitted

    def test_pairs_both_boards(self):
        out, saved, emitted = self.run_manager(["r2", "r1"])
        self.assertEqual(out, "dir")
        self.assertEqual(saved, [["r1", "r2"]])
        shot = [m for m in emitted if m[0] == "shot"][0]
        self.assertIn("r1 ok", shot[2])
        self.assertIn("r2 ok", shot[2])

    def test_single_board_saves_immediately(self):
        t = time.time()
        out, saved, _ = self.run_manager(["r2"])
        self.assertEqual(saved, [["r2"]])
        self.assertLess(time.time() - t, capture.PAIR_WINDOW)   # didn't wait for a partner


if __name__ == "__main__":
    unittest.main()
