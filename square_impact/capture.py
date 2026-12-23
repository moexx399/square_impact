"""Shot capture: reading the frames around each shot off the boards and cutting out the clip."""

import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import traceback

from . import imaging, shots
from .device import (
    BOARD_NAMES, DeviceError, FRAME_BASE, LogWatcher, MARKER, SNAPSHOT_MIN, Stream, connected_boards,
    device_layout, omni_connected, read_frames, sqocam_text,
)
from .imaging import (
    contact_sheet, find_impact_ordered, motion, ring_seam, write_impact_snapshot, write_sheets,
)
from .pureplay import pureplay_card, sqocam_ball_speed
from .settings import render_settings
from .shots import latest_capture, prune_captures, save_shot, write_pgm


SESSIONS = 4        # parallel adb sessions per camera for shot captures
CAPTURE_CAM = "bottom"  # set from settings: cam
CAPTURE_PAD = 30        # set from settings: pad
CAM_LISTS = {"0": [0], "top": [0], "1": [1], "bottom": [1], "both": [0, 1]}


# ---------------------------------------------------------------- fast shot capture

# sqocam logs, per detection (uptime-stamped "##T <s>"):
#   time : sqp_bfind_fire[F, F] fire(1) bgn(..), end(..)   F = buffer of the event
#   sqp_bfind_fire_detect stop : ... idx(N) ...            cameras stopping
#   sqp_bfind_shot_data return : 1                         accepted as a shot
#   sim_carry input bs(..) ba(..) bd(..) srate((..) ...    its measurements
# Contact (the frame nearest the ball's launch) lands 4-5 frames before F, so the
# window fetched around F is skewed earlier.
FETCH_BEFORE = 40   # frames fetched before sqocam's event buffer F
FETCH_AFTER = 30    # frames fetched after F
CONTACT_BEFORE_F = 4  # fallback when the ball isn't seen moving
CONTACT_SEARCH = 15   # contact is 1-5 frames before F on real shots: not accepted earlier than this


def snapshot_cmd(lay, cam, start, n):
    """Device command: MARKER line, then buffers start..start+n-1 (wrapping
    around the ring) of one camera, both spans read in parallel. Just `dd`."""
    nb, st = lay["nbuf"], lay["stride"]
    base = FRAME_BASE + cam * nb * st

    def snap(b, k):
        return f"dd if=/dev/mem bs={k * st} count=1 iflag=skip_bytes skip={base + b * st} 2>/dev/null"
    start %= nb
    first = min(n, nb - start)
    body = snap(start, first) if first == n else f"{snap(0, n - first)} | ({snap(start, first)}; cat)"
    return f"stty -opost; echo {MARKER.decode()}; {body}"


def fetch_window(lay, cams, start, n, parts=None):
    """Read ring buffers start..start+n-1 (wrapping) of each camera with
    parallel adb sessions (SESSIONS per camera by default). Returns
    ({cam: [frames in order]}, [buffers])."""
    parts = parts or SESSIONS
    nb, st, fb = lay["nbuf"], lay["stride"], lay["w"] * lay["h"]
    bounds = [n * k // parts for k in range(parts + 1)]
    frames = {cam: [b""] * n for cam in cams}
    jobs = []
    try:
        for cam in cams:
            for o0, o1 in zip(bounds, bounds[1:]):
                cmd = snapshot_cmd(lay, cam, start + o0, o1 - o0)
                jobs.append((cam, o0, o1 - o0, Stream(cmd, (o1 - o0) * st, lay.get("serial"))))
        for cam, o0, k, s in jobs:
            _, data = s.result()
            for j in range(k):
                frames[cam][o0 + j] = data[j * st:j * st + fb]
    except BaseException:   # one failed: the shot is lost, so don't leave the others reading
        for *_, s in jobs:
            s.kill()
        raise
    return frames, [(start + p) % nb for p in range(n)]


def capture_r1(lay, cams, event):
    """r1: the FETCH_BEFORE/FETCH_AFTER window around sqocam's event buffer F."""
    F = event["F"]
    frames, buffers = fetch_window(lay, cams, F - FETCH_BEFORE, FETCH_BEFORE + 1 + FETCH_AFTER)
    return {"frames": frames, "event": F, "buffers": buffers,
            "t_shot": event["at"], "t_fetched": time.time()}


# ---------------------------------------------------------------- r2 (spin board)

# r2's IR strobe only fires for a short burst after impact (~8 frames at 250 fps),
# so its "clip" is a sharp, clean close-up of the ball leaving the club. Per shot
# it logs (see docs/DEVICE_NOTES.md):
#   <t> <t_us> <frame#> <buffer> ( ...        frame counter, every 2500 frames + at start
#   sqp_grab_stop()                           cameras stop
#   sqp_sfind_main return : 1                 spin analysis done = a real shot
# and keeps the ring for 6-20 s. buffer = frame# % nbuf, so the counter line plus
# the stop time give the newest buffer; the lit burst sits ~44-51 frames before it.
R2_LIT_BEFORE_NEWEST = 48   # centre of the lit burst, in frames before the newest buffer
R2_WINDOW = 64              # frames fetched around it (the whole ring if unknown)
R2_LIT_LEVEL = 150          # a pixel this bright is strobe-lit (the unlit scene sits ~11)
R2_LIT_MIN = 4              # lit pixels (in a 1-in-53 sample) for a frame to count as lit
R2_PAD = 2                  # unlit frames kept either side of the burst


def r2_newest_buffer(log_lines, t_shot, fps, nbuf):
    """Newest ring buffer when r2 stopped for the shot logged at `t_shot`, from
    its frame-counter lines (buffer = frame# % nbuf) and the stop time. None if
    the log doesn't have what's needed."""
    stop = counter = None
    for line in log_lines:
        m = re.search(r"##T ([\d.]+) sqp_grab_stop", line)
        if m and float(m[1]) <= t_shot:
            stop = float(m[1])
    if stop is None:
        return None
    for line in log_lines:
        m = re.search(r"##T ([\d.]+) [\d.]+ (\d+) (\d+) \( ", line)
        if m and float(m[1]) <= stop:
            counter = (float(m[1]), int(m[2]))
    if counter is None:
        return None
    t0, frame0 = counter
    return (frame0 + round((stop - t0) * fps)) % nbuf


def lit_frames(frames):
    """Positions of the strobe-lit frames."""
    return [i for i, f in enumerate(frames)
            if sum(1 for v in f[::53] if v > R2_LIT_LEVEL) >= R2_LIT_MIN]


def capture_r2(lay, cams, event, log_lines):
    """r2: locate the lit burst from the log (host-side), then read that window."""
    nb = lay["nbuf"]
    newest = r2_newest_buffer(log_lines, event["t"], lay["fps"], nb)
    if newest is None:   # fall back to the whole ring, in buffer order
        start, n, ordered = 0, nb, False
    else:
        start, n, ordered = newest - R2_LIT_BEFORE_NEWEST - R2_WINDOW // 2, R2_WINDOW, True
    frames, buffers = fetch_window(lay, cams, start, n)
    return {"frames": frames, "buffers": buffers, "ordered": ordered, "newest": newest,
            "t_shot": event["at"], "t_fetched": time.time()}


def r2_segment(lay, cap):
    """The strobe-lit burst (+-R2_PAD frames) of an r2 capture, as a segment."""
    cams = list(cap["frames"])
    frames, buffers = cap["frames"][cams[0]], cap["buffers"]
    lit = lit_frames(frames)
    if not lit:
        raise NoBall("r2: no strobe-lit frames (no ball in flight)")
    n = len(frames)
    if cap["ordered"]:
        order = list(range(n))
    else:   # whole ring in buffer order: start right after the biggest gap between lit frames
        gaps = [((lit[(i + 1) % len(lit)] - lit[i]) % n, i) for i in range(len(lit))]
        _, i = max(gaps)
        first = lit[(i + 1) % len(lit)]
        order = [(first - R2_PAD + p) % n for p in range(n)]
        lit = [order.index(x) for x in lit]
    lo, hi = max(0, min(lit) - R2_PAD), min(n, max(lit) + R2_PAD + 1)
    pos = order[lo:hi]
    first_lit = min(lit) - lo
    seg = {"board": lay["board"], "cams": cams, "w": lay["w"], "h": lay["h"], "fps": lay["fps"],
           "idxs": [buffers[p] for p in pos], "impact": buffers[pos[first_lit]],
           "offset_ms": [round((k - first_lit) * 1000 / lay["fps"], 1) for k in range(len(pos))],
           "frames": {cam: [cap["frames"][cam][p] for p in pos] for cam in cams},
           "lit": len(lit)}
    summary = (f"r2: {len(lit)} lit frames (buffers {seg['idxs'][0]}..{seg['idxs'][-1]}); "
               f"fetched {n} frames/cam in {cap['t_fetched'] - cap['t_shot']:.1f}s")
    return seg, summary


class NoBall(Exception):
    """sqocam reported a shot, but there's no ball in view around it."""


def r1_segment(lay, cap, pad):
    """Find contact in an r1 capture, reject events with no ball in view, and
    return the contact +-pad frames as a segment."""
    w, h, n = lay["w"], lay["h"], len(cap["buffers"])
    cams = list(cap["frames"])
    t_imp, rest, contrast = find_impact_ordered(cap["frames"][cams[0]], w, h,
                                                earliest=FETCH_BEFORE - CONTACT_SEARCH)
    if contrast < imaging.MIN_BALL_CONTRAST:
        raise NoBall(f"r1: ignored sqocam event at buffer {cap['event']}: no ball in view "
                     f"(contrast {contrast:.0f} < {imaging.MIN_BALL_CONTRAST})")
    notes = []
    if t_imp is None:
        t_imp = FETCH_BEFORE - CONTACT_BEFORE_F  # ball never tracked moving
        notes.append("ball never seen moving; contact estimated from sqocam's event frame")
    lo, hi = max(0, t_imp - pad), min(n, t_imp + pad + 1)
    if hi - lo < 2 * pad + 1:
        notes.append(f"impact {t_imp - FETCH_BEFORE:+d} frames from sqocam's event; "
                     f"clip cut to {hi - lo} frames")
    seg = {"board": lay["board"], "cams": cams, "w": w, "h": h, "fps": lay["fps"],
           "idxs": cap["buffers"][lo:hi], "impact": cap["buffers"][t_imp], "pad": pad,
           "offset_ms": [round((p - t_imp) * 1000 / lay["fps"], 1) for p in range(lo, hi)],
           "frames": {cam: cap["frames"][cam][lo:hi] for cam in cams},
           "sqocam_event": cap["event"], "ball_rest": rest, "ball_contrast": round(contrast)}
    summary = (f"r1: contact at buffer {seg['impact']} (sqocam event {cap['event']}); "
               f"fetched {n} frames/cam in {cap['t_fetched'] - cap['t_shot']:.1f}s")
    return seg, summary, notes


def capture(idxs, cams, wait_shot, tag):
    lay = device_layout()
    w, h = lay["w"], lay["h"]
    print(f"{lay['board']} ({lay['mode']}): {w}x{h} @ {lay['fps']:.0f} fps, "
          f"{len(idxs)} of {lay['nbuf']} buffers, cam {'+'.join(map(str, cams))}")
    if wait_shot:
        print("waiting for a shot (Ctrl+C to cancel)...")
    columns = read_frames(lay, idxs, cams, wait_shot)

    out_dir = os.path.join(shots.SHOTS_DIR, time.strftime("%Y%m%d_%H%M%S") + f"_{lay['board']}_{tag}")
    base, n = out_dir, 1
    while os.path.exists(out_dir):  # e.g. two captures of the same shot
        n += 1
        out_dir = f"{base}_{n}"
    os.makedirs(out_dir)
    for cam, frames in zip(cams, columns):
        for i, f in zip(idxs, frames):
            write_pgm(os.path.join(out_dir, f"cam{cam}_{i:03d}.pgm"), w, h, f)
    if len(idxs) <= SNAPSHOT_MIN:
        contact_sheet(os.path.join(out_dir, "sheet.png"), columns, w, h)
    meta = {**lay, "idxs": idxs, "cams": list(cams), "shot": wait_shot,
            "motion": [motion(frames, w) for frames in columns]}
    with open(os.path.join(out_dir, "meta.json"), "w") as fh:
        json.dump(meta, fh)
    print(f"saved {out_dir}")
    prune_captures()
    return out_dir


def impact(shot_dir=None, pad=30):
    """Find the impact in a full-ring capture (from grab/sample 1) and save the
    `pad` frames before and after it, in time order, as its own capture."""
    shot_dir = shot_dir or latest_capture()
    with open(os.path.join(shot_dir, "meta.json")) as fh:
        meta = json.load(fh)
    w, h, nbuf = meta["w"], meta["h"], meta["nbuf"]
    cams = meta.get("cams", [0, 1])
    if sorted(meta["idxs"]) != list(range(nbuf)):
        sys.exit("impact needs a full-ring capture (grab, or sample 1 without --range)")

    def load(cam, i):
        with open(os.path.join(shot_dir, f"cam{cam}_{i:03d}.pgm"), "rb") as fh:
            return fh.read()[-w * h:]

    t0 = time.time()
    ring = [load(cams[0], i) for i in range(nbuf)]
    oldest = ring_seam(ring, w)
    order = [(oldest + t) % nbuf for t in range(nbuf)]
    t_hit, rest, _ = find_impact_ordered([ring[i] for i in order], w, h)
    if t_hit is None:
        sys.exit(f"no impact found: ball at rest {rest} never moves "
                 f"(oldest buffer {oldest}); was this a shot capture?")
    window = order[max(0, t_hit - pad):t_hit + pad + 1]
    print(f"oldest buffer {oldest}, ball at rest {rest}, "
          f"impact at buffer {order[t_hit]} ({time.time() - t0:.1f}s)")

    out_dir = os.path.join(shot_dir, f"impact_{order[t_hit]:03d}")
    os.makedirs(out_dir, exist_ok=True)
    columns = []
    for cam in cams:
        frames = [load(cam, i) for i in window]
        columns.append(frames)
        for i, f in zip(window, frames):
            write_pgm(os.path.join(out_dir, f"cam{cam}_{i:03d}.pgm"), w, h, f)
    sub = {k: meta[k] for k in ("board", "mode", "w", "h", "stride", "fps", "nbuf")}
    sub.update(idxs=window, cams=cams, shot=True, impact=order[t_hit], pad=pad,
               offset_ms=[round((order.index(i) - t_hit) * 1000 / meta["fps"], 1) for i in window],
               motion=[motion(frames, w) for frames in columns])
    with open(os.path.join(out_dir, "meta.json"), "w") as fh:
        json.dump(sub, fh)
    write_sheets(out_dir)
    print(f"saved {len(window)} frames (buffers {window[0]}..{window[-1]}"
          f"{', wrapping' if window[-1] < window[0] else ''}) -> {out_dir}")
    return out_dir


# ---------------------------------------------------------------- capture loops

SCAN_EVERY = 5.0    # seconds between checks for boards plugged in or unplugged
PAIR_WINDOW = 8.0   # seconds to wait for the other board's capture of the same shot
SQOCAM_RESULT_WAIT = 1.5  # r1 logs its measurements ~0.5 s after the shot line


def board_loop(lay, cams, pad, out_q, stop):
    """Capture loop for one board (r1 launch or r2 spin), driven by a LogWatcher.
    Reports to out_q: ("armed"|"fetching", board),
    ("segment", board, seg, summary, notes, t_shot), ("ignored"|"error", board, text),
    ("gone", board). cams/pad None: use the current settings at each shot, so
    changes made on the settings page apply from the next shot.

    Self-healing: the watcher is restarted if its adb session ends or goes
    silent for LOG_STALL seconds (sqocam logs every 15 s, so silence = stalled),
    and the loop exits if the board is gone for 10 s (the manager starts a new
    one when it comes back)."""
    board, serial = lay["board"], lay["serial"]
    gone_since, watcher = None, None
    try:
        while not stop.is_set():
            if watcher is None or not watcher.alive() or watcher.stalled():
                if watcher:
                    watcher.close()
                    watcher = None
                if not omni_connected(serial):
                    gone_since = gone_since or time.time()
                    if time.time() - gone_since > 10:
                        out_q.put(("gone", board))
                        return
                    time.sleep(2)
                    continue
                gone_since = None
                watcher = LogWatcher(serial)
                out_q.put(("armed", board))
            try:
                event = watcher.events.get(timeout=1)
            except queue.Empty:
                continue
            out_q.put(("fetching", board))
            shot_cams = cams or CAM_LISTS[CAPTURE_CAM]   # None: the current settings, per shot
            shot_pad = CAPTURE_PAD if pad is None else pad
            try:
                if board == "r2":
                    seg, summary = r2_segment(lay, capture_r2(lay, shot_cams, event, watcher.history()))
                    notes = []
                else:
                    cap = capture_r1(lay, shot_cams, event)
                    seg, summary, notes = r1_segment(lay, cap, shot_pad)
                    end = time.time() + SQOCAM_RESULT_WAIT
                    while not sqocam_text(watcher.history(), event["t"]) and time.time() < end:
                        time.sleep(0.1)
                    seg["sqocam"] = sqocam_text(watcher.history(), event["t"])
                out_q.put(("segment", board, seg, summary, notes, event["at"]))
            except NoBall as e:
                out_q.put(("ignored", board, str(e)))
            except Exception as e:  # noqa: BLE001 - keep the loop alive, report the error
                if stop.is_set():
                    break
                if omni_connected(serial):
                    if not isinstance(e, DeviceError):   # those explain themselves
                        traceback.print_exc()
                    out_q.put(("error", board, str(e)))
            out_q.put(("armed", board))
    finally:
        if watcher:
            watcher.close()


def shot_manager(cams, pad, emit, stop, once=False, pureplay=None):
    """Capture from whichever camera boards are plugged in. Runs a board_loop
    per connected board (r1 launch, r2 spin), re-checking every few seconds as
    cables come and go, and pairs their captures of the same shot into one
    clip: r1's swing, then r2's close-up of the ball leaving the club.

    Reports through emit(kind, ...): ("status", text) and
    ("shot", out_dir, summary, t_shot, sqocam_text). With once=True, returns
    the folder of the first shot. With a PureplayClient, each shot is matched
    to the Pureplay shot launched at the same time and saved with it.

    One shot or board going wrong (unplugged mid-read, disk full) is reported
    and the session carries on."""
    q = queue.Queue()
    workers, state = {}, {}
    pending, first_at, last_scan = [], 0.0, 0.0
    declined = set()   # boards that had nothing to add to the shot in hand (no ball, failed read)

    shown = [""]

    def report():   # only when it changes, so the console isn't flooded
        text = ("   ".join(f"{b} {BOARD_NAMES[b]}: {state.get(b, '')}" for b in sorted(workers))
                or "waiting for the Omni: connect the launch (r1) and/or spin (r2) USB port...")
        if text != shown[0]:
            shown[0] = text
            emit("status", text)

    def finish():
        segs = [p[1] for p in sorted(pending, key=lambda p: p[0])]   # r1 before r2
        info = next((s.get("sqocam") for s in segs if s.get("sqocam")), "")
        t_shot = min(p[4] for p in pending)
        pp = None
        if pureplay:
            try:
                pp = pureplay.match(t_shot, sqocam_ball_speed(info))
            except Exception:  # noqa: BLE001 - a replay without its card beats no replay
                traceback.print_exc()
        out_dir = save_shot(segs, info, pp)
        if pp and pureplay:
            pureplay.bind(pp["shotId"], out_dir, pp)
        summary = "  |  ".join(p[2] + "".join("; " + n for n in p[3]) for p in pending)
        if pureplay:
            card = pureplay_card(pp)
            summary += f"  |  Pureplay: {card['title']}" if card else "  |  Pureplay: no matching shot"
        emit("shot", out_dir, summary, t_shot, info)

        def extras():   # not on the critical path: the clip is already showing
            try:
                write_impact_snapshot(out_dir, render_settings())
                emit("snapshot", out_dir)
                write_sheets(out_dir)
            except OSError as e:   # disk full, or the shot was deleted meanwhile
                print(f"couldn't write the still or the contact sheets: {e}", flush=True)
        # a lone `shot` exits next: not a daemon then, or it would be cut off mid-file
        threading.Thread(target=extras, daemon=not once).start()
        return out_dir

    def flush():
        """Save and show the shot in hand. Its folder, or None if that failed."""
        try:
            return finish()
        except Exception as e:  # noqa: BLE001 - e.g. disk full: say so, and be ready for the next shot
            traceback.print_exc()
            emit("status", f"couldn't save or show that shot: {e}")
            shown[0] = ""
            return None
        finally:
            pending.clear()
            declined.clear()

    while not stop.is_set():
        if time.time() - last_scan > SCAN_EVERY:
            last_scan = time.time()
            for b, serial in connected_boards().items():
                if b not in workers or not workers[b].is_alive():
                    try:
                        lay = device_layout(serial)
                    except (OSError, DeviceError, subprocess.SubprocessError) as e:
                        print(f"{b}: {e}; trying again", flush=True)   # unplugged, or still booting
                        continue
                    workers[b] = threading.Thread(target=board_loop, args=(lay, cams, pad, q, stop),
                                                  daemon=True)
                    workers[b].start()
                    state[b] = "starting"
            for b in [b for b, t in workers.items() if not t.is_alive()]:
                del workers[b]
                state.pop(b, None)
            report()
        if pending and ({p[0] for p in pending} | declined >= set(workers)
                        or time.time() - first_at > PAIR_WINDOW):
            out_dir = flush()
            if once and out_dir:
                return out_dir
        try:
            msg = q.get(timeout=0.2)
        except queue.Empty:
            continue
        kind, b = msg[0], msg[1]
        if kind == "armed":
            state[b] = "armed"
        elif kind == "fetching":
            state[b] = "shot! fetching"
            declined.discard(b)
        elif kind == "segment":
            if any(p[0] == b for p in pending):   # the next shot already: the other board isn't coming
                out_dir = flush()
                if once and out_dir:
                    return out_dir
            if not pending:
                first_at = time.time()
            pending.append((b, msg[2], msg[3], msg[4], msg[5]))
            state[b] = "captured"
        elif kind == "ignored":
            state[b] = "ignored (no ball in view)"
            declined.add(b)
            print(msg[2], flush=True)
        elif kind == "error":
            state[b] = f"error: {msg[2]}"
            declined.add(b)
        elif kind == "gone":
            workers.pop(b, None)
            state.pop(b, None)
        report()
    return None


def shot_once(cams, pad, pureplay=None):
    stop = threading.Event()

    def emit(kind, *a):
        if kind == "status":
            print(a[0], flush=True)
        elif kind == "snapshot":
            print(f"impact snapshot: {os.path.join(a[0], 'impact.png')}", flush=True)
        else:
            print(f"{a[1]}\nsaved {a[0]}", flush=True)
    try:
        return shot_manager(cams, pad, emit, stop, once=True, pureplay=pureplay)
    finally:
        stop.set()
