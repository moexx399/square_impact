"""square_impact: instant high-speed replays from the Square Omni's own cameras.

Grabs and shows the frames held in RAM by the Square Omni's camera boards.
See README.md.

The Omni has two camera boards (Allwinner R818, Tina Linux), each exposing ADB
on its own USB port and each running /tmp/sqocam with two OV9281 mono sensors:
    r1 - launch cameras  (LM_* config: 1280x192 @ ~500 fps, 256 buffers/camera)
    r2 - spin cameras    (SP_* config: 1280x384 @ ~250 fps, 128 buffers/camera)
Frames live only in ION/CMA ring buffers, never on disk, and the dmabuf
mappings can't be read via /proc/PID/mem, so we read physical RAM with
`dd if=/dev/mem`.

After a shot sqocam stops grabbing, logs "sqp_bfind_shot_data return : 1",
and restarts grabbing ~5 s later, overwriting the ring. Shot captures wait for
that log line *on the device* and snapshot immediately to fit inside the window.

Fast shot path (`live` / `shot`):
  * sqocam logs the ring buffer of each detected event ("sqp_bfind_fire[F, F]")
    just before "shot_data return : 1"; on that line, parallel sessions
    snapshot only the window around F (71 frames) into dd's memory;
  * the parallel adb sessions stream ~10 MB/s total vs ~2.3 for one;
  * `stty -opost` on each session's own pty skips the tty layer's per-byte
    newline processing, which was the bottleneck on dark frames (pixel values
    8-13 are tab/newline/CR). It only affects that transient session pty;
  * contact is found from the images (4-5 frames before F), and
    events with no ball in view are ignored (sqocam also fires on those);
  * sqocam's own measurements (ball speed, launch, spin) come from its log.
The VIN driver's frame counter is NOT used: it kept moving after the shot was
logged, so it doesn't identify the newest buffer.

STRICTLY READ-ONLY: device commands only read (/dev/mem, /tmp/sqocam.cfg,
logread). Nothing is written, pushed, or staged on the device.

Usage:
    python square_impact.py obs [--port 8765]     # OBS browser-source overlay: each shot pops up,
                                                  # plays twice, disappears (http://localhost:8765/)
    python square_impact.py live [--cam top|bottom|both] [--pad N]
                                                  # viewer that captures every shot, re-arming itself
    python square_impact.py shot                  # capture the next shot once, then view it
    python square_impact.py status                # board, layout, recent shots
    python square_impact.py sample [N] [--shot] [--range A:B]
                                                  # every Nth buffer (default 10) + contact sheet
    python square_impact.py grab [--shot]         # every buffer; with --shot, then finds impact
    python square_impact.py impact [DIR] [--pad N]  # find impact in a full-ring capture
    python square_impact.py view [DIR]            # view a capture (default: newest)
    python square_impact.py settings              # settings page (saves square_impact.json)
    python square_impact.py pureplay              # pair with Pureplay and print its events;
                                                  # obs/live/shot --pureplay tag replays with its shots
    python square_impact.py version               # version and the adb in use
    square_impact update [--force]                # replace the executable with the latest GitHub release

Only the newest KEEP_CAPTURES (5) capture folders in shots/ are kept.
"""

VERSION = "0.19.0"


def main():
    """Console entry point (pyproject [project.scripts])."""
    from .cli import main
    return main()
