"""Shot folders in shots/: saving, loading, pruning, and their meta.json."""

import glob
import json
import os
import re
import shutil
import sys
import time

from .common import USER_DIR


SHOTS_DIR = os.path.join(USER_DIR, "shots")
KEEP_CAPTURES = 5   # set from settings: keep_captures
CAPTURE_NAME = re.compile(r"\d{8}_\d{6}_")   # how every capture folder's name starts
# A file or folder name with no separator, drive or end dot, and Windows' reserved names
PLAIN_NAME = re.compile(r"[A-Za-z0-9_+-](?:[A-Za-z0-9_+.-]*[A-Za-z0-9_+-])?")
WINDOWS_DEVICE = re.compile(r"(?:con|prn|aux|nul|com\d|lpt\d)(?:\..*)?", re.IGNORECASE)


def path_inside(folder, name):
    """folder/name, for a name that can only be something directly in folder,
    whichever system it's on. Raises ValueError for any other name."""
    if not PLAIN_NAME.fullmatch(name) or WINDOWS_DEVICE.fullmatch(name):
        raise ValueError(f"not a plain file name: {name!r}")
    return os.path.join(folder, name)


def small_number(v):
    """v if it's a hole or stroke number (a whole number, 1 to 999), else None."""
    return v if type(v) is int and 1 <= v <= 999 else None   # type(): True is an int too


def save_shot(segments, info="", pureplay=None):
    """Write one shot (one or more board segments, in play order) to shots/.
    `pureplay`: the matching Pureplay shot (see PureplayClient), kept in
    meta.json and named in the folder (e.g. ..._shot_r1+r2_H7S2_Joe)."""
    boards = [s["board"] for s in segments]
    out_dir = path_inside(SHOTS_DIR, time.strftime("%Y%m%d_%H%M%S") + "_shot_" + "+".join(boards)
                          + pureplay_tag(pureplay))
    base, k = out_dir, 1
    while os.path.exists(out_dir):
        k += 1
        out_dir = f"{base}_{k}"
    files = [(path_inside(out_dir, f"{s['board']}_cam{cam}_{b:03d}.pgm"), s["w"], s["h"], f)
             for s in segments for cam in s["cams"] for b, f in zip(s["idxs"], s["frames"][cam])]
    os.makedirs(out_dir)
    for file in files:
        write_pgm(*file)
    metas = [{k: v for k, v in s.items() if k != "frames"} for s in segments]
    meta = {"shot": True, "boards": boards, "segments": metas, "sqocam": info}
    if pureplay:
        meta["pureplay"] = pureplay
    with open(os.path.join(out_dir, "meta.json"), "w") as fh:
        json.dump(meta, fh)
    prune_captures()
    return out_dir


def load_shot(shot_dir):
    """Segments of a saved capture, frames included. Also reads the older
    single-board folders (meta with idxs/cams at the top, files camN_BBB.pgm)."""
    with open(os.path.join(shot_dir, "meta.json")) as fh:
        meta = json.load(fh)
    if "segments" in meta:
        metas, prefix = meta["segments"], "{board}_"
    else:
        metas = [{**meta, "board": meta.get("board", "r1"), "cams": meta.get("cams", [0, 1])}]
        prefix = ""
    segs = []
    for m in metas:
        w, h = m["w"], m["h"]
        frames = {}
        for cam in m["cams"]:
            frames[cam] = []
            for b in m["idxs"]:
                name = prefix.format(board=m["board"]) + f"cam{cam}_{b:03d}.pgm"
                with open(os.path.join(shot_dir, name), "rb") as fh:
                    frames[cam].append(fh.read()[-w * h:])
        segs.append({**m, "frames": frames})
    return segs


def prune_captures(keep=None):
    """Delete all but the newest `keep` (default KEEP_CAPTURES) capture folders
    in shots/ (folder names start with a YYYYMMDD_HHMMSS timestamp, so name
    order is time order). Folders named anything else are left alone: renaming
    a shot keeps it."""
    keep = keep or KEEP_CAPTURES
    dirs = sorted(d for d in glob.glob(os.path.join(SHOTS_DIR, "*"))
                  if CAPTURE_NAME.match(os.path.basename(d)) and os.path.isdir(d))
    for d in dirs[:-keep]:
        shutil.rmtree(d, ignore_errors=True)


def write_pgm(path, w, h, f):
    with open(path, "wb") as fh:
        fh.write(b"P5\n%d %d\n255\n" % (w, h) + f)


def latest_capture():
    dirs = sorted(glob.glob(os.path.join(SHOTS_DIR, "*", "meta.json")) +
                  glob.glob(os.path.join(SHOTS_DIR, "*", "impact_*", "meta.json")),
                  key=os.path.getmtime)
    if not dirs:
        sys.exit("no captures yet")
    return os.path.dirname(dirs[-1])


def pureplay_tag(pp):
    """Shot folder suffix from a Pureplay record, e.g. _H7S2_Joe."""
    if not pp:
        return ""
    hole, stroke, player = small_number(pp.get("hole")), small_number(pp.get("stroke")), pp.get("player")
    tag = f"_H{hole}S{stroke}" if hole and stroke else ""
    name = re.sub(r"[^A-Za-z0-9-]+", "", player)[:20] if isinstance(player, str) else ""
    return tag + (f"_{name}" if name else "")


def shot_meta(shot_dir):
    """A shot folder's meta.json, {} if it can't be read."""
    try:
        with open(os.path.join(shot_dir, "meta.json")) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def update_shot_meta(shot_dir, pureplay):
    """Store a shot's latest Pureplay record in its meta.json (it may have been pruned: fine)."""
    meta = shot_meta(shot_dir)
    if not meta:
        return False
    meta["pureplay"] = pureplay
    tmp = os.path.join(shot_dir, "meta.json.tmp")
    try:
        with open(tmp, "w") as fh:
            json.dump(meta, fh)
        os.replace(tmp, os.path.join(shot_dir, "meta.json"))
        return True
    except OSError:
        return False


def saved_shots():
    """Shot folders in shots/ that the preview can play, newest first."""
    out = []
    for d in sorted(glob.glob(os.path.join(SHOTS_DIR, "*")), reverse=True):
        meta = os.path.join(d, "meta.json")
        if os.path.isdir(d) and os.path.exists(meta) and "_shot_" in os.path.basename(d):
            out.append(os.path.basename(d))
    return out
