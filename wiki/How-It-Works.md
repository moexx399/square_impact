# How it works

## The hardware

The Omni has two camera boards, each an Allwinner R818 running Tina Linux.
Each board has its own USB port exposing ADB with a root shell, and each runs
`/tmp/sqocam` driving two OV9281 global-shutter mono sensors:

| Board | Role | Frames | Rate | Ring buffer |
|-------|------|--------|------|-------------|
| `r1`  | launch | 1280×192 | ~500 fps | 256 frames per camera |
| `r2`  | spin   | 1280×384 | ~250 fps | 128 frames per camera |

On `r1`, camera 0 is the **top** camera (~33 cm up, tilted 26° down) and
camera 1 the **bottom** (~13 cm up, level). That comes from the factory
calibration in `/tmp/sqocam.cfg`.

## Getting frames out

- **Frames only exist in RAM.** They live in ION/CMA DMA buffers starting at
  physical address `0x68080000`, one slot per frame (slots are the next power
  of two above the frame size), camera 0 then camera 1. They're never written
  to disk, and the DMA mappings can't be read through `/proc/PID/mem`, so
  square_impact reads physical memory with `dd if=/dev/mem`.
- **The Omni does as little as possible.** The only thing square_impact
  keeps running on a board is one log follower: a `tail` of
  `/var/log/messages` plus a check every 2 s for the file being rotated. Every
  log line streams to the PC, which does all the parsing (shot lines, event
  buffers, r2's frame counter, the Omni's ball-speed numbers). When a shot is
  logged the PC works out which ring buffers it needs and reads exactly those
  with plain `dd` sessions. Nothing else runs on the Omni.
- **A shot has ~5 s before it's gone.** After a shot, sqocam stops the
  cameras, analyses the shot, then restarts them about 5 s later, overwriting
  the ring. The moment `sqp_bfind_shot_data return : 1` reaches the PC, it
  takes the event frame from the preceding `sqp_bfind_fire[F, F]` line and
  reads the 71 frames around it. That starts a few tenths of a second after
  the line is logged, well inside the window.
- **Transfer speed.** This adbd only supports a terminal-style shell (no
  `exec-out`). The device's terminal processes newline-like bytes one at a
  time, and dark pixels (values 8–13) are exactly those bytes, which capped a
  single stream at ~2.3 MB/s. square_impact runs `stty -opost` on its own temporary
  session, uses several sessions in parallel (~10 MB/s total), and strips the
  carriage returns that adb.exe inserts on Windows. That cleanup is lossless
  and has been verified byte-for-byte.
- **Finding contact.** The resting ball is located on the per-pixel minimum
  of the first frames, which keeps still objects and removes the moving club.
  It's then tracked by its sub-pixel brightness centre: at rest it wanders
  under 0.5 px, and once struck it moves 3+ px per frame. The ball's flight is
  then extrapolated back to its rest spot, and contact is the frame nearest that
  moment, typically 4–5 frames before the Omni's own
  event frame. Events with no ball in view are skipped, because sqocam
  reports those too.
- **The spin board (`r2`).** Its IR strobe only fires for a short burst
  right after impact, so it gives ~8 sharp, clean frames of the ball leaving
  the club rather than a video of the swing. square_impact waits for its
  `sqp_sfind_main return : 1` line (spin analysis done, which only happens for
  real shots), works out where the burst is in the ring from r2's frame-counter
  log lines and the stop time, fetches 64 frames there, and keeps the lit ones
  ±2. r2 keeps its ring for 6–20 s after a shot, so there's time to look first.
- **Both boards at once.** Each board is addressed by its own adb serial and
  runs its own capture loop. Captures of the same shot are saved together and
  played r1 then r2. If one board saw no ball, the other's clip shows right away;
  otherwise square_impact waits up to 8 s for it (`pair_window`).

## Read-only by design

Every command sent to the Omni only reads: `/dev/mem`, `/tmp/sqocam.cfg` and
`/var/log/messages`. Nothing is pushed, written, staged in `/tmp`, or
reconfigured. The only process it ever stops is the `tail` it started itself
(to follow the log across rotations, checking it with `kill -0`, which sends
nothing), and the only setting touched is `stty -opost` on square_impact's own
adb session terminal, which disappears when that session closes.

Nothing is left behind either: square_impact's adb clients run in a Windows job
object that ends them when it exits, however it exits (Ctrl+C, closing the
window, a crash), and its log follower on the Omni ends itself once nothing is
reading it.

## Performance

| | Before | Now |
|---|---|---|
| Shot to clip on screen | 35 s+ (often missed the shot) | ~3–4 s |
| Processes on the Omni while waiting | ~24 (r1, 4 armed sessions) | 3 (one log follower) |
| Data pulled per shot | 64 MB (whole ring) | ~19 MB (71 frames) |
| Transfer rate | ~2.3 MB/s | ~10 MB/s |
| Finding contact | 0.3–0.9 s | ~0.02 s with numpy |

More detail on the boards, memory layout and log lines:
[DEVICE_NOTES.md](https://github.com/moexx399/square_impact/blob/main/docs/DEVICE_NOTES.md).
