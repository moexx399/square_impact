"""The Omni's camera boards over adb: finding adb, device commands, reading frame buffers, following the log.

STRICTLY READ-ONLY: device commands only read (/dev/mem, /tmp/sqocam.cfg,
logread). Nothing is written, pushed, or staged on the device."""

import collections
import glob
import io
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import cast

from .common import ADB_NAME, FROZEN, MACOS, WINDOWS, data_dir


# Layout found on both boards: ION/CMA base 0x68000000, the first 512 KB is an
# unrelated allocation, then 2 x NBUF frame buffers (cam0 then cam1), each in a
# slot of the next power of two >= the frame size (1280x384 -> 512 KB,
# 1280x192 -> 256 KB).
FRAME_BASE = 0x68080000
DD_BS = 0x4000  # divides every frame size and slot stride seen so far
MARKER = b"@@FRAMES@@"
SHOT_LINE = "shot_data return : 1"
BOARD_MODE = {"r1": "LM", "r2": "SP"}
SNAPSHOT_MIN = 40   # above this many frames per camera, snapshot the span in one dd


class DeviceError(RuntimeError):
    """The Omni (or adb) didn't do what was asked; the text says what went wrong."""


SHELL_TIMEOUT = 15   # seconds for a short device command (hostname, cat, grep)
STREAM_STALL = 20    # seconds a frame read may go without any data (reading a whole ring into dd takes a few)


# ---------------------------------------------------------------- adb helpers

def find_adb():
    if FROZEN:
        return bundled_adb()
    adb = shutil.which("adb")
    if adb:
        return adb
    patterns = ([os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WinGet\Packages"
                                    r"\Google.PlatformTools*\platform-tools\adb.exe")] if WINDOWS else
                [os.path.expanduser("~/Library/Android/sdk/platform-tools/adb"), "/opt/homebrew/bin/adb",
                 "/usr/local/bin/adb"] if MACOS else
                [os.path.expanduser("~/Android/Sdk/platform-tools/adb")])
    for pattern in patterns:
        hits = glob.glob(pattern)
        if hits:
            return hits[0]
    sys.exit("adb not found: install Android platform-tools (" +
             ("winget install Google.PlatformTools" if WINDOWS else
              "brew install android-platform-tools" if MACOS else "e.g. apt install adb") + ")")


def bundled_adb():
    """The exe ships adb (on Windows adb.exe + its DLLs). adb starts a server
    that keeps running after we exit, so it must not run from PyInstaller's temp
    folder (deleted on exit): copy it once to the per-user data folder
    (data_dir()/adb) and run it there."""
    src = os.path.join(sys._MEIPASS, "adb")  # pyright: ignore[reportAttributeAccessIssue]
    dst = os.path.join(data_dir(), "adb")
    os.makedirs(dst, exist_ok=True)
    for name in os.listdir(src):
        s, d = os.path.join(src, name), os.path.join(dst, name)
        if not os.path.exists(d) or os.path.getsize(d) != os.path.getsize(s):
            try:
                shutil.copy2(s, d)
            except PermissionError:
                pass  # in use by a running adb server; the existing copy works
    adb = os.path.join(dst, ADB_NAME)
    if not WINDOWS:
        os.chmod(adb, 0o755)   # bundled data files lose the executable bit
    return adb


ADB = ""         # the adb to run: set from find_adb() when a command starts
_CHILDREN = []   # adb clients we started that may still run (each holds a shell session on the Omni)
_CHILDREN_LOCK = threading.Lock()


def spawn(args, **kw):
    """Popen that's stopped when square_impact exits (see stop_children_at_exit)."""
    p = subprocess.Popen(args, **kw)
    with _CHILDREN_LOCK:   # drop the finished ones: a shot starts several, a session runs for hours
        _CHILDREN[:] = [c for c in _CHILDREN if c.poll() is None] + [p]
    return p


def stop_children_at_exit():
    """Make sure no adb client (and so no shell session on the Omni) outlives us.

    On Windows a program's child processes keep running after it exits, so a
    closed window used to leave adb clients holding sessions open on the Omni.
    The process joins a job object that kills its children when it ends, however
    it ends; atexit also stops them on a normal exit. The shared adb server is
    started first so it isn't one of them."""
    import atexit
    subprocess.run([ADB, "start-server"], capture_output=True)

    def stop_all():
        for c in _CHILDREN:
            if c.poll() is None:
                c.kill()
    atexit.register(stop_all)
    if os.name != "nt":
        return
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("Basic", Basic), ("IoInfo", ctypes.c_ulonglong * 6),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    job = k32.CreateJobObjectW(None, None)
    info = Extended()
    info.Basic.LimitFlags = 0x2000   # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    handle = wintypes.HANDLE(job)
    ok = (job and k32.SetInformationJobObject(handle, 9, ctypes.byref(info), ctypes.sizeof(info))
          and k32.AssignProcessToJobObject(handle, wintypes.HANDLE(k32.GetCurrentProcess())))
    if ok:
        globals()["_JOB"] = job   # the handle must stay open for our whole lifetime


SERIAL: str | None = None  # default device for single-board commands (set when several are connected)


def adb_args(serial, *args):
    """adb command line, addressed to one device when a serial is given."""
    serial = serial or SERIAL
    return [ADB] + (["-s", serial] if serial else []) + list(args)


def shell(cmd, serial=None):
    """A short device command's output. DeviceError if it fails or hangs."""
    try:
        out = subprocess.run(adb_args(serial, "shell", cmd), capture_output=True, check=True,
                             timeout=SHELL_TIMEOUT).stdout
    except subprocess.TimeoutExpired:
        raise DeviceError(f"the Omni didn't answer within {SHELL_TIMEOUT} s") from None
    except subprocess.CalledProcessError as e:
        why = (e.stderr or b"").decode("utf-8", "replace").strip()
        raise DeviceError(f"adb couldn't run a command on the Omni: {why or e}") from None
    return out.decode("latin-1").replace("\r", "")


BOARD_NAMES = {"r1": "launch", "r2": "spin"}
_board_of_serial = {}  # serial -> hostname, cached (a serial's board never changes)


def connected_boards():
    """{'r1': serial, 'r2': serial} for the Omni camera boards adb sees right now.
    Each board has its own USB port, so either or both can be connected."""
    try:
        out = subprocess.run([ADB, "devices"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return {}
    boards = {}
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 2 or parts[1] != "device":
            continue
        serial = parts[0]
        if serial not in _board_of_serial:
            try:
                _board_of_serial[serial] = shell("hostname", serial).strip()
            except (OSError, DeviceError, subprocess.SubprocessError):
                continue
        if _board_of_serial[serial] in BOARD_MODE:
            boards[_board_of_serial[serial]] = serial
    return boards


# Follow the device log by *name*, surviving rotation. On the Omni, `logread`
# is only a wrapper script around `tail -f /var/log/messages`, and that file is
# rotated every ~25 min (ledmgr floods it). BusyBox tail -f keeps reading the
# renamed old file, so after the first rotation no shot was ever seen again.
# This restarts tail whenever the file's inode changes, reading the new file
# from its start so lines written during the switch aren't lost. When nobody is
# reading any more, tail dies on its next write (the log is written every
# second) and the follower exits too (`kill -0` only tests that tail is alive).
# The only process it ever stops is its own tail.
FOLLOW_LOG = (
    "( f=/var/log/messages; n=0; while :; do ino=$(ls -i $f 2>/dev/null); "
    "tail -n $n -f $f 2>/dev/null & tp=$!; n=+1; "
    'while [ "$(ls -i $f 2>/dev/null)" = "$ino" ] && kill -0 $tp 2>/dev/null; '
    "do sleep 2; done; "
    "kill -0 $tp 2>/dev/null || exit; sleep 1; kill $tp; done )"
)


def shot_trigger(dump):
    """Wrap `dump` so it runs the moment r1 logs the next shot. sqocam stamps
    its lines with uptime ("##T 2609.890"), so lines from before arming are ignored."""
    return log_trigger(SHOT_LINE, dump)


class Stream:
    """One device command whose stdout is: anything, then MARKER + header + EOL,
    then a binary payload. Runs in a background thread.

    Raw bytes come back over the adb pty with CRs inserted before every LF (by
    the pty unless `stty -opost`, and by adb.exe on Windows). The marker line
    ends the same way, so it tells us the exact insertion; since every LF
    carries it, stripping it is lossless.

    result() gives up when no data has arrived for STREAM_STALL seconds, so a
    stuck adb session can't stop capture. With `waits` (the command waits for
    the next shot) that only counts from the marker on."""

    def __init__(self, cmd, need, serial=None, waits=False):
        self.need = need            # payload bytes
        self.header, self.payload = "", b""
        self.error: Exception | None = None
        self.t_marker = 0.0
        self.heard = None if waits else time.time()   # last sign of life; None: may stay silent
        self.p = spawn(adb_args(serial, "shell", cmd), stdout=subprocess.PIPE)
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        buf = bytearray()
        start, eol, need = None, b"\n", self.need
        lfs = scanned = 0
        out = cast(io.BufferedReader, self.p.stdout)
        try:
            while True:
                chunk = out.read1(1 << 20)
                if not chunk:
                    break
                buf += chunk
                if self.heard is not None:
                    self.heard = time.time()
                if start is None:
                    m = buf.find(MARKER)
                    nl = buf.find(b"\n", m) if m >= 0 else -1
                    if nl < 0:
                        continue
                    line = bytes(buf[m + len(MARKER):nl + 1])
                    body = line.rstrip(b"\r\n")
                    eol = line[len(body):]
                    self.header = body.decode("latin-1").strip()
                    self.t_marker = self.heard = time.time()
                    start = scanned = nl + 1
                lfs += buf.count(b"\n", scanned)
                scanned = len(buf)
                if len(buf) - start - lfs * (len(eol) - 1) >= need:
                    break  # all in; with a shot trigger the device side lingers otherwise
        except Exception as e:  # noqa: BLE001 - reported by the caller
            self.error = e
        finally:
            self.kill()
            out.close()
        if start is None:
            self.error = self.error or DeviceError("no data received from device")
            return
        data = bytes(buf[start:]).replace(eol, b"\n")
        if len(data) < need:
            self.error = DeviceError(f"short read: {len(data)} of {need} bytes")
        self.payload = data[:need]

    def kill(self):
        if self.p.poll() is None:
            self.p.kill()
        self.p.wait()

    def result(self):
        """(header, payload). DeviceError if the read failed, came up short or stalled."""
        while self.thread.is_alive():
            self.thread.join(timeout=0.2)
            if self.thread.is_alive() and self.heard is not None and time.time() - self.heard > STREAM_STALL:
                self.kill()
                raise DeviceError(f"no data from the Omni for {STREAM_STALL:.0f} s")
        if self.error:
            raise self.error
        return self.header, self.payload


def device_layout(serial=None):
    """Frame geometry for a board (default: the SERIAL device), from its
    sqocam.cfg. DeviceError if it isn't an Omni board or the file isn't as expected
    (still booting, or changed by a firmware update)."""
    board = shell("hostname", serial).strip()
    mode = BOARD_MODE.get(board)
    if not mode:
        raise DeviceError(f"unknown board '{board}' (expected r1 or r2)")
    cfg = dict(re.findall(r"^(\w+)\s*=\s*(\S+)", shell("cat /tmp/sqocam.cfg", serial), re.M))
    try:
        w, h, nbuf = (int(cfg[f"{mode}_CAM_{k}"]) for k in ("W", "H", "NBUF"))
        fps = float(cfg[f"{mode}_CAM_RFPS"])
    except KeyError as e:
        raise DeviceError(f"{board}: {e.args[0]} is missing from /tmp/sqocam.cfg") from None
    except ValueError as e:
        raise DeviceError(f"{board}: unexpected value in /tmp/sqocam.cfg ({e})") from None
    if min(w, h, nbuf, fps) <= 0 or (w * h) % DD_BS:
        raise DeviceError(f"{board}: unsupported frame layout {w}x{h}, {nbuf} buffers, {fps:g} fps")
    stride = 1 << (w * h - 1).bit_length()   # the next power of two, so a multiple of DD_BS too
    return {"board": board, "mode": mode, "w": w, "h": h, "stride": stride, "fps": fps, "nbuf": nbuf,
            "serial": serial or SERIAL}


def read_frames(lay, idxs, cams=(0, 1), wait_shot=False):
    """Read buffers `idxs` of each camera in `cams`. Returns one frame list per camera."""
    frame, stride, nbuf = lay["w"] * lay["h"], lay["stride"], lay["nbuf"]
    lo, hi = min(idxs), max(idxs)
    span = (hi - lo) * stride + frame
    snapshot = len(idxs) > SNAPSHOT_MIN
    if snapshot:
        # One dd per camera with a block size covering every requested slot: the
        # whole span is read into dd's own memory (/dev/mem runs ~20 MB/s) and
        # only then trickles out over adb. Two cameras are read in parallel: the
        # second dd buffers its span while the first writes, `cat` forwards it.
        def snap(cam):
            addr = FRAME_BASE + (cam * nbuf + lo) * stride
            return f"dd if=/dev/mem bs={span} count=1 iflag=skip_bytes skip={addr} 2>/dev/null"
        body = snap(cams[0])
        for cam in cams[1:]:
            body = f"{snap(cam)} | ({body}; cat)"
        dump = f"echo {MARKER.decode()}; {body}"
        need = len(cams) * span
    else:
        skips = [(FRAME_BASE + (cam * nbuf + i) * stride) // DD_BS for cam in cams for i in idxs]
        dump = (f"echo {MARKER.decode()}; for s in {' '.join(map(str, skips))}; do "
                f"dd if=/dev/mem bs={DD_BS} skip=$s count={frame // DD_BS} 2>/dev/null; done")
        need = len(skips) * frame
    cmd = "stty -opost; " + (shot_trigger(dump) if wait_shot else dump)

    s = Stream(cmd, need, waits=wait_shot)
    _, data = s.result()
    print(f"  {len(idxs) * len(cams)} frames in {time.time() - s.t_marker:.1f}s"
          + (" (snapshot)" if snapshot else ""))
    if snapshot:
        return [[data[k * span + (i - lo) * stride:][:frame] for i in idxs]
                for k in range(len(cams))]
    n = len(idxs)
    return [[data[(k * n + j) * frame:][:frame] for j in range(n)] for k in range(len(cams))]


# ---------------------------------------------------------------- host-side log watching

# The Omni does as little as possible: per board, one adb session follows its log
# (FOLLOW_LOG: a tail plus a rotation check every 2 s) and streams every line to
# the host, which does all the parsing. When a shot is logged the host works out
# which ring buffers it needs and reads exactly those with plain `dd` sessions.
LOG_BACKLOG = 300    # earlier lines sent when a watcher starts (context: r2's frame counter)
LOG_STALL = 40       # seconds without any log line = stalled follower (sqocam logs every 15 s)
SFIND_LINE = "sqp_sfind_main return : 1"


def log_uptime(line):
    """sqocam's uptime stamp ("##T 7617.477 ...") as a float, or None."""
    m = re.search(r"##T (\d+\.\d+)", line)
    return float(m[1]) if m else None


def watcher_cmd():
    """The only standing command on the Omni: print the uptime, then follow the
    log (with LOG_BACKLOG earlier lines as context)."""
    return ("stty -opost; cut -d. -f1 /proc/uptime; "
            + FOLLOW_LOG.replace("n=0;", f"n={LOG_BACKLOG};"))


class LogWatcher:
    """One board's log, followed on the host. Events (dicts) go to .events:
       r1: {"kind": "shot", "F": event buffer, "t": uptime} on 'shot_data return : 1'
       r2: {"kind": "spin", "t": uptime} on 'sqp_sfind_main return : 1'
    Lines logged before the watcher started (the backlog) are kept as context
    but never fire events."""

    def __init__(self, serial):
        self.p = spawn(adb_args(serial, "shell", watcher_cmd()), stdout=subprocess.PIPE)
        self.events = queue.Queue()
        self.lines = collections.deque(maxlen=4000)   # (uptime, line), sqocam lines only
        self.started = None
        self.last_line = time.time()
        self.fire = None
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        with cast(io.BufferedReader, self.p.stdout) as out:
            self._follow(out)

    def _follow(self, out):
        for raw in out:
            line = raw.decode("latin-1").strip()
            self.last_line = time.time()
            if self.started is None:
                if line.isdigit():
                    self.started = int(line)
                continue
            if "sqocam" not in line:
                continue
            t = log_uptime(line)
            self.lines.append((t, line))
            if t is None or t < self.started:
                continue          # backlog: context only
            if "fire[" in line:
                m = re.search(r"fire\[(\d+),", line)
                if m:
                    self.fire = int(m[1])
            elif SHOT_LINE in line and self.fire is not None:
                self.events.put({"kind": "shot", "F": self.fire, "t": t, "at": time.time()})
                self.fire = None
            elif SFIND_LINE in line:
                self.events.put({"kind": "spin", "t": t, "at": time.time()})

    def alive(self):
        return self.thread.is_alive() and self.p.poll() is None

    def stalled(self):
        return time.time() - self.last_line > LOG_STALL

    def history(self):
        return [line for _, line in list(self.lines)]

    def close(self):
        if self.p.poll() is None:
            self.p.kill()
        self.p.wait()


def sqocam_text(lines, since=0.0):
    """The Omni's own measurements (r1's 'sim_carry input' line) logged at or
    after uptime `since`, as text; '' if there aren't any."""
    for line in reversed(lines):
        if "sim_carry input" in line and (log_uptime(line) or 0) >= since:
            vals = dict(re.findall(r"(\w+)\(\(?(-?[\d.]+)\)", line))
            return (f"sqocam: ball speed {vals.get('bs', '?')} m/s, launch {vals.get('ba', '?')} deg, "
                    f"direction {vals.get('bd', '?')} deg, spin {vals.get('srate', '?')} rpm")
    return ""


def log_trigger(pattern, dump):
    """Device-side trigger, used only by the legacy `grab/sample --shot`: run
    `dump` the moment a log line containing `pattern` is written after arming.
    $T is that line's uptime stamp ("7617.477")."""
    return ("U=$(cut -d. -f1 /proc/uptime); "
            f"{FOLLOW_LOG} | while read l; do "
            f'case "$l" in *"{pattern}"*) ;; *) continue;; esac; '
            'T=${l##*##T }; T=${T%% *}; t=${T%%.*}; '
            f'if [ "$t" -ge "$U" ] 2>/dev/null; then {dump}; exit; fi; done')


def status():
    boards = connected_boards()
    if not boards:
        print("no Omni camera board connected (plug in the launch and/or spin USB port)")
        return
    for b, serial in sorted(boards.items()):
        lay = device_layout(serial)
        print(f"{b} ({BOARD_NAMES[b]}, {lay['mode']}): {lay['w']}x{lay['h']} @ {lay['fps']:.0f} fps, "
              f"{lay['nbuf']} buffers/camera, slot stride {lay['stride']:#x}, adb {serial}")
        print(shell(f"grep sqocam /var/log/messages | grep -E 'grab_st|{SHOT_LINE}|{SFIND_LINE}' | "
                    "sed 's/^.*##T /  /' | tail -4", serial))


def omni_connected(serial=None):
    """True if adb sees that board right now (asks the host's adb server only)."""
    try:
        out = subprocess.run(adb_args(serial, "get-state"), capture_output=True, text=True, timeout=5)
        return out.stdout.strip() == "device"
    except (OSError, subprocess.TimeoutExpired):
        return False
