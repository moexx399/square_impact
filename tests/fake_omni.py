"""A stand-in for the Omni: an `adb` that runs square_impact's real device commands.

Each fake board is a folder with a memory image, sqocam.cfg and a log. `adb shell CMD`
runs CMD with a real `sh`, only with those three paths swapped in, so the `dd` offsets, the
log follower and the parallel reads are the ones used on the device. Needs Linux (GNU dd and
tail, /proc/uptime)."""

import os
import sys
import time

from square_impact.device import FRAME_BASE

ADB = '''#!{python}
import os, sys
root, args = {root!r}, sys.argv[1:]
serial = args[1] if args[:1] == ["-s"] else None
args = args[2:] if serial else args
if args == ["devices"]:
    print("List of devices attached")
    for s in sorted(os.listdir(root)):
        if os.path.isdir(os.path.join(root, s)):
            print(s + "\\tdevice")
elif args == ["get-state"]:
    print("device" if os.path.isdir(os.path.join(root, serial)) else "unknown")
elif args[:1] == ["shell"]:
    board = os.path.join(root, serial)
    with open(os.path.join(board, "commands"), "a") as fh:
        fh.write(args[1] + "\\n")
    cmd = args[1]
    for path, name in (("/dev/mem", "mem"), ("/tmp/sqocam.cfg", "cfg"), ("/var/log/messages", "log")):
        cmd = cmd.replace(path, os.path.join(board, name))
    os.execvp("sh", ["sh", "-c", "hostname() {{ cat " + board + "/name; }}; stty() {{ :; }}; " + cmd])
'''


def uptime():
    with open("/proc/uptime") as fh:
        return float(fh.read().split()[0])


class FakeBoard:
    def __init__(self, folder, name, mode, w, h, fps, nbuf):
        self.folder, self.w, self.h, self.nbuf = folder, w, h, nbuf
        self.stride = 1 << (w * h - 1).bit_length()
        os.makedirs(folder)
        for file, text in (("name", name + "\n"), ("log", ""), ("commands", ""),
                           ("cfg", "".join(f"{mode}_CAM_{k} = {v}\n" for k, v in
                                           (("W", w), ("H", h), ("RFPS", fps), ("NBUF", nbuf))))):
            with open(os.path.join(folder, file), "w") as fh:
                fh.write(text)
        with open(os.path.join(folder, "mem"), "wb") as fh:   # sparse: takes no real space
            fh.truncate(FRAME_BASE + 2 * nbuf * self.stride)

    def put_frames(self, cam, start, frames):
        """Store frames in the ring from buffer `start` on, wrapping."""
        with open(os.path.join(self.folder, "mem"), "r+b") as fh:
            for i, f in enumerate(frames):
                fh.seek(FRAME_BASE + (cam * self.nbuf + (start + i) % self.nbuf) * self.stride)
                fh.write(f)

    def log(self, text, at=None):
        with open(os.path.join(self.folder, "log"), "a") as fh:
            fh.write(f"Jan  1 00:00:00 tina sqocam: ##T {uptime() if at is None else at:.3f} {text}\n")

    def commands(self):
        with open(os.path.join(self.folder, "commands")) as fh:
            return fh.read().splitlines()


class FakeOmni:
    def __init__(self, folder):
        self.root = os.path.join(folder, "omni")
        os.makedirs(self.root)
        self.adb = os.path.join(folder, "adb")
        with open(self.adb, "w") as fh:
            fh.write(ADB.format(python=sys.executable, root=self.root))
        os.chmod(self.adb, 0o755)
        self.boards = []

    def plug_in(self, name):
        """Connect the launch (r1) or spin (r2) board, laid out like the real one."""
        size = {"r1": ("LM", 1280, 192, 500, 256), "r2": ("SP", 1280, 384, 250, 128)}[name]
        board = FakeBoard(os.path.join(self.root, f"serial-{name}"), name, *size)
        self.boards.append(board)
        return board

    def close(self):
        """Let the log followers notice nobody is reading: they end on the next line."""
        for b in self.boards:
            b.log("bye")
        time.sleep(0.2)
