"""Shot folders: saving, loading, pruning."""

import json
import os
import shutil
import struct
import tempfile
import unittest
import zlib


from square_impact import imaging, settings, shots, web


class Files(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._shots = shots.SHOTS_DIR
        shots.SHOTS_DIR = self.tmp

    def tearDown(self):
        shots.SHOTS_DIR = self._shots
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_prune_keeps_newest(self):
        names = [f"20261011_1400{i:02d}_r1_shot_cam0" for i in range(8)]
        for n in names:
            os.makedirs(os.path.join(self.tmp, n))
        shots.prune_captures(keep=5)
        self.assertEqual(sorted(os.listdir(self.tmp)), names[-5:])

    def test_refuses_to_save_outside_the_shots_folder(self):
        inner = os.path.join(self.tmp, "shots")
        os.makedirs(inner)
        shots.SHOTS_DIR = inner
        seg = {"cams": [0], "w": 2, "h": 1, "idxs": [0], "frames": {0: [b"\0\0"]}}
        for board in ("..", "../x", "a/b", "a\\b", "..\\..\\x", "C:\\x", "C:x", "r1:x",
                      "r1\n", "r1\0", "r1.", "r1 "):
            with self.subTest(board=board):
                with self.assertRaises(ValueError):
                    shots.save_shot([{**seg, "board": board}])
                self.assertEqual((os.listdir(self.tmp), os.listdir(inner)), (["shots"], []))
        with self.assertRaises(ValueError):   # a file name counts too, and leaves no half-saved folder
            shots.save_shot([{**seg, "board": "r1", "cams": ["../x"], "frames": {"../x": [b"\0\0"]}}])
        self.assertEqual((os.listdir(self.tmp), os.listdir(inner)), (["shots"], []))

    def test_path_inside_takes_one_plain_name(self):
        for good in ("20261225_120000_shot_r1+r2_H7S2_Joe", "20261225_120000_shot_r1_H7S2_Joe-Bob_2",
                     "20261225_120000_shot_r2", "r1_cam0_005.pgm", "console", "COM10"):
            self.assertEqual(shots.path_inside(self.tmp, good), os.path.join(self.tmp, good))
        for bad in ("", ".", "..", "/", "/x", "../x", "a/b", "a\\b", "\\\\host\\x", "C:", "C:x", "x:y",
                    "x.", "x ", "x\n", "NUL", "nul", "con.txt", "Aux.pgm", "PRN", "COM1",
                    "lpt9.a.b", "COM\u00b9", "CONIN$"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                shots.path_inside(self.tmp, bad)

    def test_save_load_display_payload(self):
        """A two-board shot saves, reloads, and plays as r1 (trimmed, cropped,
        both cams stacked) then r2 (whole frame)."""
        from unittest import mock
        w, h = 4, 2
        r1 = {"board": "r1", "cams": [0, 1], "w": w, "h": h, "fps": 500.0,
              "idxs": [254, 255, 0, 1], "impact": 0,
              "offset_ms": [-4.0, -2.0, 0.0, 2.0],
              "frames": {0: [bytes([b]) * (w * h) for b in (254, 255, 0, 1)],
                         1: [bytes([200]) * (w * h)] * 4}}
        r2 = {"board": "r2", "cams": [0], "w": w, "h": h, "fps": 250.0,
              "idxs": [10, 11, 12], "impact": 11, "offset_ms": [-4.0, 0.0, 4.0],
              "frames": {0: [bytes(range(8)), bytes(range(8, 16)), bytes(range(16, 24))]}}
        with mock.patch.dict(settings.CONFIG["cli"], {"denoise": False, "enhance": False, "crop": "left",
                                                       "trim_front": 0.25, "trim_back": 0.25}):
            d = shots.save_shot([r1, r2], "info")
            self.assertTrue(os.path.basename(d).endswith("_shot_r1+r2"))
            loaded = shots.load_shot(d)
            self.assertEqual([s["board"] for s in loaded], ["r1", "r2"])
            self.assertEqual(loaded[0]["frames"][0][0], r1["frames"][0][0])
            header, data = web.overlay_payload(d, "info")
        g1, g2 = header["segments"]
        # r1: a quarter trimmed off each end -> buffers 255, 0; left half; cams stacked
        self.assertEqual((g1["w"], g1["h"], g1["n"], g1["impact"]), (2, 4, 2, 1))
        # r2: untouched
        self.assertEqual((g2["w"], g2["h"], g2["n"]), (4, 2, 3))
        r1_bytes = 2 * (2 * 4)
        self.assertEqual(len(data), r1_bytes + 3 * w * h)
        self.assertEqual(data[0], 255)                 # first r1 frame = buffer 255, cam0
        self.assertEqual(data[2 * h], 200)             # then cam1 below it
        self.assertEqual(data[r1_bytes:r1_bytes + 8], bytes(range(8)))

    def test_impact_snapshot_stacks_both_boards(self):
        """impact.png: r1's contact frame over r2's first lit frame, full size."""
        r1 = {"board": "r1", "cams": [0], "w": 6, "h": 2, "fps": 500.0, "idxs": [1, 2, 3],
              "impact": 2, "frames": {0: [bytes([10]) * 12, bytes([77]) * 12, bytes([10]) * 12]}}
        r2 = {"board": "r2", "cams": [0], "w": 4, "h": 3, "fps": 250.0, "idxs": [8, 9],
              "impact": 9, "frames": {0: [bytes(12), bytes([200]) * 12]}}
        d = shots.save_shot([r1, r2])
        path = imaging.write_impact_snapshot(d, imaging.RenderSettings(denoise=False, enhance=False))
        with open(path, "rb") as fh:
            png = fh.read()
        w, h = struct.unpack(">II", png[16:24])
        self.assertEqual((w, h), (6, 2 + 6 + 3))                  # r1 rows, 6-px gap, r2 rows
        rows = zlib.decompress(png[png.index(b"IDAT") + 4:png.index(b"IEND") - 8])
        self.assertEqual(rows[1], 77)                             # r1's contact frame
        self.assertEqual(rows[(2 + 6) * 7 + 1], 200)              # r2's lit frame, padded to 6 wide
        self.assertEqual(rows[(2 + 6) * 7 + 1 + 4], 0)

    def test_loads_older_single_board_folders(self):
        d = os.path.join(self.tmp, "20261011_140000_r1_shot_cam0")
        os.makedirs(d)
        w, h = 4, 2
        for b in (5, 6):
            shots.write_pgm(os.path.join(d, f"cam0_{b:03d}.pgm"), w, h, bytes([b]) * (w * h))
        with open(os.path.join(d, "meta.json"), "w") as fh:
            json.dump({"board": "r1", "w": w, "h": h, "idxs": [5, 6], "cams": [0], "impact": 6,
                       "offset_ms": [-2.0, 0.0], "fps": 500.0}, fh)
        (seg,) = shots.load_shot(d)
        self.assertEqual((seg["board"], seg["impact"], seg["frames"][0][1][0]), ("r1", 6, 6))

    def test_png_writer(self):
        path = os.path.join(self.tmp, "t.png")
        imaging.write_png(path, 3, 2, bytes(range(6)))
        with open(path, "rb") as fh:
            png = fh.read()
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        idat = png[png.index(b"IDAT") + 4:png.index(b"IEND") - 8]
        self.assertEqual(zlib.decompress(idat), b"\x00\x00\x01\x02\x00\x03\x04\x05")


if __name__ == "__main__":
    unittest.main()
