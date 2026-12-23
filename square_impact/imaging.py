"""Image processing: finding the ball and contact, the display pipeline (denoise, enhance,
crop), PNG output and the logo."""

import collections
import dataclasses
import functools
import math
import os
import struct
import threading
import zlib
from typing import Any, Literal, overload

from .shots import load_shot

# Optional numpy: vectorised versions of the per-pixel loops in the display
# pipeline (sharpen, enhance, denoise, the still background). They give exactly
# the same bytes as the pure-Python code (the tests compare them), many times
# faster. The executables bundle numpy; running from source without it, or with
# SQUARE_IMPACT_NO_NUMPY=1 set (for debugging), the pure-Python code runs.
try:
    if os.environ.get("SQUARE_IMPACT_NO_NUMPY"):
        raise ImportError("SQUARE_IMPACT_NO_NUMPY is set")
    import numpy as np
except ImportError:
    np = None
np: Any   # for type checkers: the code below checks for None before using it


def accelerator():
    """What the image processing runs on, for `square_impact version`."""
    return f"numpy {np.__version__}" if np is not None else "pure Python (numpy not available)"


MIN_BALL_CONTRAST = 40  # resting ball scores 70-92 vs floor; empty floor ~16


def write_impact_snapshot(out_dir, rs):
    """impact.png: a still of the moment of impact, full frame, one per board
    stacked (launch camera's contact frame, denoised, over the spin camera's
    first strobe-lit frame), processed as `rs` (RenderSettings) says. Returns
    its path, or None if no board has one."""
    rows, width = [], 0
    for s in load_shot(out_dir):
        if s.get("impact") not in s["idxs"]:
            continue
        cam = s["cams"][0]
        frames, i = s["frames"][cam], s["idxs"].index(s["impact"])
        if s["board"] == "r1" and rs.denoise:   # average with the frames around contact
            lo = max(0, i - 3)
            f = denoise(frames[lo:i + 4], parallel=False)[i - lo]
        else:
            f = frames[i]
        if s["board"] == "r1" and rs.enhance:   # as in the overlay and viewers,
            # with the whole clip telling what's still and what's moving
            f = enhance([f], s["w"], s["h"], tone_curves(frames, rs), still_background(frames),
                        parallel=False, rs=rs)[0]
        rows.append((s["w"], s["h"], f))
        width = max(width, s["w"])
    if not rows:
        return None
    gap = 6
    px = bytearray()
    for k, (w, h, f) in enumerate(rows):
        if k:
            px += b"\xff" * (width * gap)
        for y in range(h):
            px += f[y * w:(y + 1) * w] + bytes(width - w)
    path = os.path.join(out_dir, "impact.png")
    write_png(path, width, len(px) // width, bytes(px))
    return path


def write_sheets(out_dir):
    """Contact sheet per board segment and camera, full resolution halved."""
    for s in load_shot(out_dir):
        for cam in s["cams"]:
            name = f"sheet_{s['board']}_cam{cam}.png"
            grid_sheet(os.path.join(out_dir, name), s["frames"][cam], s["w"], s["h"])


# ---------------------------------------------------------------- image output

# Crop for display (OBS overlay, viewers); saved clips stay full-frame.
# "ball" (default): a BALL_CROP window centred on where the ball is at the start
# of the clip, then held still, so the club and ball move through it;
# "follow": the same window panning to keep the ball in the middle of every frame;
# the others are fixed horizontal slices of the launch camera's frame.
CROPS = {"ball": (0.0, 1.0), "follow": (0.0, 1.0), "full": (0.0, 1.0),
         "left": (0.0, 0.5), "right": (0.5, 1.0)}
BALL_CROP = (640, 192)  # 10:3 on both boards, so the OBS source never changes size


def trim_clip(meta, front=0.0, back=0.0):
    """Copy of a clip's meta without its first `front` and last `back`
    fractions of frames (both of the full clip length), never cutting away the
    contact frame. Trims the per-frame lists that go with them."""
    idxs = meta["idxs"]
    n = len(idxs)
    lo = round(n * max(0.0, min(front, 1.0)))
    hi = n - round(n * max(0.0, min(back, 1.0)))
    if meta.get("impact") in idxs:
        imp = idxs.index(meta["impact"])
        lo, hi = min(lo, imp), max(hi, imp + 1)
    if (lo, hi) == (0, n):
        return meta
    out = dict(meta, idxs=idxs[lo:hi])
    if "offset_ms" in meta:
        out["offset_ms"] = meta["offset_ms"][lo:hi]
    if "motion" in meta:
        out["motion"] = [[0] + m[lo + 1:hi] for m in meta["motion"]]
    return out


def crop_columns(w, crop):
    a, b = CROPS[crop]
    return int(w * a), int(w * b)


def crop_window(f, w, h, cx, cy, cw, ch):
    """A cw x ch window of a w x h frame centred on (cx, cy). Horizontally the
    centre is exact: past the frame's left/right edge the window is filled with
    black, so the ball stays in the middle even near an edge of the camera's view.
    Vertically it's kept inside the frame (no black bars above/below)."""
    ch = min(ch, h)
    x0 = round(cx - cw / 2)
    y0 = max(0, min(h - ch, round(cy - ch / 2)))
    a, b = max(0, x0), min(w, x0 + cw)            # part of the window inside the frame
    left, right = bytes(max(0, a - x0)), bytes(max(0, x0 + cw - max(a, b)))
    if a >= b:
        return bytes(cw * ch)
    return b"".join(left + f[(y0 + y) * w + a:(y0 + y) * w + b] + right for y in range(ch))


BLOB_CONTRAST = 60   # a block this much brighter than its row's median is "bright"
BLOB_MIN_BLOCKS = 4  # smallest blob (in 4x4 blocks) that can be the ball
# Widest the ball can look, as width / height in blocks: the low, level bottom
# camera sees the resting ball 4.2-4.5x wider than tall (the top camera ~4);
# floor markers and reflections are far longer and flatter.
BLOB_MAX_ASPECT = 6


@overload
def ball_blob(f, w, h, with_size: Literal[False] = False) -> tuple[float, float] | None: ...
@overload
def ball_blob(f, w, h, with_size: Literal[True]) -> tuple[float, float, int] | None: ...
def ball_blob(f, w, h, with_size: bool = False) -> Any:
    """Centre (x, y) of the ball in one frame, or None if it isn't visible
    (with_size: (x, y, blocks)).

    Blocks much brighter than the typical brightness of their row are grouped
    into connected blobs; the ball is the largest one that's about as wide as it
    is tall or wider (club highlights are thin lines or small marks). Works on
    both the strobe-lit dark scene and the grey floor of brighter rooms."""
    if np is not None and len(f) >= w * h and w >= BLOCK and h >= BLOCK:
        a = _block_means_np(f, w, h)
        hot_a = a > (np.sort(a, axis=1)[:, a.shape[1] // 2] + BLOB_CONTRAST)[:, None]
        starts = np.argwhere(hot_a).tolist()   # row by row, like the loops below
        B, hot = a.tolist(), hot_a.tolist()
        bh, bw = a.shape
    else:
        B = block_means(f, w, h)
        bh, bw = len(B), len(B[0])
        hot = []
        for row in B:
            thr = sorted(row)[bw // 2] + BLOB_CONTRAST
            hot.append([v > thr for v in row])
        starts = ((y, x) for y in range(bh) for x in range(bw))
    seen = [[False] * bw for _ in range(bh)]
    best, best_score = None, 0
    for y0, x0 in starts:
        if not hot[y0][x0] or seen[y0][x0]:
            continue
        stack, cells = [(y0, x0)], []
        seen[y0][x0] = True
        while stack:
            y, x = stack.pop()
            cells.append((y, x))
            for ny, nx in ((y + 1, x), (y - 1, x), (y, x + 1), (y, x - 1)):
                if 0 <= ny < bh and 0 <= nx < bw and hot[ny][nx] and not seen[ny][nx]:
                    seen[ny][nx] = True
                    stack.append((ny, nx))
        if len(cells) < BLOB_MIN_BLOCKS:
            continue
        ys, xs = [c[0] for c in cells], [c[1] for c in cells]
        width, height = max(xs) - min(xs) + 1, max(ys) - min(ys) + 1
        # the ball reads as an ellipse ~1-4.5x wider than tall; club shafts are
        # tall and thin, floor markers and reflections long and flat: not the ball
        if not 0.8 * height <= width <= BLOB_MAX_ASPECT * height:
            continue
        score = len(cells)
        if score > best_score:
            wsum = sum(B[y][x] for y, x in cells)
            best_score = score
            best = (sum((x * BLOCK + 2) * B[y][x] for y, x in cells) / wsum,
                    sum((y * BLOCK + 2) * B[y][x] for y, x in cells) / wsum, len(cells))
    return best if best is None or with_size else best[:2]


def rest_position(frames, w, h):
    """The ball at rest in the first frames of a clip -> ([x, y] px, contrast vs
    the floor: ~70-92 for a ball, ~16 for none). Works on the per-block minimum
    of the first 8 frames, which keeps still things (the ball) and drops moving
    ones (club highlights), and on brightness against the floor beside it, so
    the ball's shape doesn't matter."""
    if np is not None and all(len(f) >= w * h for f in frames[:8]):
        floor_min = np.min([_block_means_np(f, w, h) for f in frames[:8]], axis=0).tolist()
    else:
        first = [block_means(f, w, h) for f in frames[:8]]
        floor_min = [[min(b[y][x] for b in first) for x in range(len(first[0][0]))]
                     for y in range(len(first[0]))]
    pos, contrast = find_ball(floor_min)
    if pos is None:   # a frame too small to hold a ball and the floor beside it
        return [w // 2, h // 2], 0.0
    bx, by = pos
    x, y = bx * BLOCK + 2, by * BLOCK + 2
    if contrast >= MIN_BALL_CONTRAST and len(frames) >= 2:
        # That's the best-scoring block, which can be well off centre: 15 px low on
        # a ball on a tee. Settle on its centre, on the frames' per-pixel minimum.
        if np is not None and len({len(f) for f in frames[:8]}) == 1:
            still = np.min([np.frombuffer(f, np.uint8) for f in frames[:8]], axis=0).tobytes()
        else:
            still = bytes(map(min, *frames[:8]))
        for _ in range(8):
            nx, ny = ball_centroid(still, w, h, int(x), int(y))
            settled = abs(nx - x) < 1 and abs(ny - y) < 1
            x, y = nx, ny
            if settled:
                break
    return [round(x), round(y)], contrast


def ball_path(frames, w, h, board=None, rest=None):
    """Where the ball is in each frame, for the crop to follow, smoothed.
    Frames where it isn't visible (r2's unlit frames, or after it leaves the
    view) are filled in: interpolated between known positions, and held at the
    first/last position before/after them (rather than panning off into black).
    `rest`: where the ball sits before it's struck (rest_position()), used for
    the frames before it's first tracked, rather than wherever it's first seen."""
    if not frames:
        return []
    found = [ball_blob(f, w, h, with_size=True) for f in frames]
    sizes = sorted(b[2] for b in found if b)
    if not sizes:
        return [tuple(rest) if rest else (w / 2, h / 2)] * len(frames)
    # the ball is about the same size all clip; a much smaller blob (once the ball
    # has left the view: the club's marker or a glint) isn't it
    typical = sizes[len(sizes) // 2]
    pos: list[Any] = [(b[0], b[1]) if b and b[2] >= 0.4 * typical else None for b in found]   # (x, y) or None
    if rest and not pos[0]:   # not tracked at the start: it's resting there until it is
        first = next((i for i, p in enumerate(pos) if p), len(pos))
        pos[:first] = [tuple(rest)] * first
    known = [i for i, p in enumerate(pos) if p]
    if not known:
        return [tuple(rest) if rest else (w / 2, h / 2)] * len(frames)
    filled = []
    for i in range(len(pos)):
        if pos[i]:
            filled.append(pos[i])
        elif i < known[0]:
            filled.append(pos[known[0]])
        elif i > known[-1]:
            filled.append(pos[known[-1]])   # it has left the view: stay where it was last seen
        else:
            a = max(k for k in known if k < i)
            b = min(k for k in known if k > i)
            r = (i - a) / (b - a)
            (xa, ya), (xb, yb) = pos[a], pos[b]
            filled.append((xa + (xb - xa) * r, ya + (yb - ya) * r))
    n = len(filled)   # light, centred smoothing: steadies the pan without lagging the ball
    return [tuple(sum(p[k] for p in filled[max(0, i - 1):i + 2]) / len(filled[max(0, i - 1):i + 2])
                  for k in (0, 1)) for i in range(n)]


def resting_ball(frames, w, h, board):
    """Where the launch camera's ball rests at the start of a clip, if there's
    clearly a ball (r2's opening frames are unlit, so it has none)."""
    if board != "r1" or len(frames) < 2:
        return None
    pos, contrast = rest_position(frames, w, h)
    return pos if contrast >= MIN_BALL_CONTRAST else None


def crop_frame(f, w, h, x0, x1):
    """Keep columns x0..x1 of an 8-bit w*h frame."""
    if (x0, x1) == (0, w):
        return f
    return b"".join(f[y * w + x0:y * w + x1] for y in range(h))


def png_bytes(w, h, px, channels=1):
    """Minimal 8-bit PNG encoder (stdlib only): grayscale, RGB or RGBA."""
    row = w * channels
    raw = b"".join(b"\x00" + px[y * row:(y + 1) * row] for y in range(h))
    chunk = lambda t, b: struct.pack(">I", len(b)) + t + b + struct.pack(">I", zlib.crc32(t + b))
    ctype = {1: 0, 3: 2, 4: 6}[channels]
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, ctype, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def write_png(path, w, h, px):
    with open(path, "wb") as fh:
        fh.write(png_bytes(w, h, px))


def half(f, w, h):
    """2x2 box downscale."""
    out = bytearray()
    for y in range(0, h - 1, 2):
        a, b = f[y * w:(y + 1) * w], f[(y + 1) * w:(y + 2) * w]
        out += bytes((a[x] + a[x + 1] + b[x] + b[x + 1]) >> 2 for x in range(0, w - 1, 2))
    return bytes(out)


def contact_sheet(path, columns, w, h, gap=6):
    """One row per buffer, one column per camera, half resolution."""
    hw, hh = w // 2, h // 2
    sw = hw * len(columns) + gap * (len(columns) - 1)
    white = b"\xff"
    sheet = bytearray()
    for row in zip(*columns):
        small = [half(f, w, h) for f in row]
        for y in range(hh):
            sheet += (white * gap).join(s[y * hw:(y + 1) * hw] for s in small)
        sheet += white * (sw * gap)
    write_png(path, sw, len(columns[0]) * (hh + gap), bytes(sheet))


def grid_sheet(path, frames, w, h, cols=3, gap=4):
    """Frames at half size, left to right then top to bottom."""
    hw, hh = w // 2, h // 2
    small = [half(f, w, h) for f in frames]
    small += [bytes(hw * hh)] * (-len(small) % cols)
    sw = cols * hw + (cols - 1) * gap
    white = b"\xff"
    px = bytearray()
    for r in range(len(small) // cols):
        for y in range(hh):
            px += (white * gap).join(s[y * hw:(y + 1) * hw] for s in small[r * cols:(r + 1) * cols])
        px += white * (sw * gap)
    write_png(path, sw, len(small) // cols * (hh + gap), bytes(px))


def motion(frames, w):
    """Mean abs difference from the previous frame, on a sparse pixel sample."""
    sig = [f[::w // 4 + 3] for f in frames]
    return [0] + [sum(abs(x - y) for x, y in zip(sig[i - 1], sig[i])) // len(sig[i])
                  for i in range(1, len(sig))]


# ---------------------------------------------------------------- impact finder

BLOCK = 4  # ball search works on 4x4 block means


def block_means(f, w, h):
    """BLOCKxBLOCK means of a frame (rounded down), as rows of lists. Partial
    blocks at the right and bottom edges are left out."""
    if np is not None and len(f) >= w * h:
        return _block_means_np(f, w, h).tolist()
    out = []
    for by in range(h // BLOCK):
        colsum = [0] * w
        for k in range(BLOCK):
            colsum = [a + b for a, b in zip(colsum, f[(by * BLOCK + k) * w:(by * BLOCK + k + 1) * w])]
        out.append([sum(colsum[bx * BLOCK:(bx + 1) * BLOCK]) // (BLOCK * BLOCK)
                    for bx in range(w // BLOCK)])
    return out


def _block_means_np(f, w, h):
    bh, bw = h // BLOCK, w // BLOCK
    a = np.frombuffer(f, np.uint8, count=w * h).reshape(h, w)[:bh * BLOCK, :bw * BLOCK].astype(np.uint16)
    rows: Any = sum(a[k::BLOCK] for k in range(BLOCK))    # strided adds: ~10x faster than
    cells: Any = sum(rows[:, k::BLOCK] for k in range(BLOCK))  # .reshape().sum(axis=...) here
    return (cells // (BLOCK * BLOCK)).astype(np.int32)    # uint16: 16 * 255 fits


def find_ball(B, near=None, reach=(12, 3)):
    """Ball = the 3x3-block blob brightest relative to the floor beside it.
    Plain brightness doesn't work: the strobe-lit floor and club highlights
    saturate too. `near` (block coords) limits the search to around the last
    known position, so the club passing through the frame can't steal it."""
    bw, bh = len(B[0]), len(B)
    xs, ys = range(14, bw - 14), range(1, bh - 1)
    if near:
        xs = range(max(14, near[0] - reach[0]), min(bw - 14, near[0] + reach[0] + 1))
        ys = range(max(1, near[1] - reach[1]), min(bh - 1, near[1] + reach[1] + 1))
    if np is not None and len(xs) and len(ys):
        return _find_ball_np(B, xs, ys)
    best, pos = -1e9, None
    for by in ys:
        pre = [0]
        for v in B[by]:
            pre.append(pre[-1] + v)
        for bx in xs:
            blob = sum(B[y][x] for y in (by - 1, by, by + 1) for x in (bx - 1, bx, bx + 1)) / 9
            floor = (pre[bx - 4] - pre[bx - 14] + pre[bx + 14] - pre[bx + 4]) / 20
            if blob - floor > best:
                best, pos = blob - floor, (bx, by)
    return pos, best


def _find_ball_np(B, xs, ys):
    a = np.asarray(B, dtype=np.int64)
    X, Y = np.arange(xs.start, xs.stop)[None, :], np.arange(ys.start, ys.stop)[:, None]
    blob = sum(a[Y + dy, X + dx] for dy in (-1, 0, 1) for dx in (-1, 0, 1)) / 9
    pre = np.concatenate([np.zeros((a.shape[0], 1), np.int64), a.cumsum(axis=1)], axis=1)[Y[:, 0]]
    floor = (pre[:, X[0] - 4] - pre[:, X[0] - 14] + pre[:, X[0] + 14] - pre[:, X[0] + 4]) / 20
    score = blob - floor
    i, j = divmod(int(np.argmax(score)), score.shape[1])   # the first best, row by row, like the loop
    if not score[i, j] > -1e9:
        return None, -1e9
    return (xs.start + j, ys.start + i), float(score[i, j])


def find_impact_ordered(frames, w, h, earliest=1):
    """Frames in time order -> (contact frame or None, ball rest position in px,
    rest ball contrast vs the floor: ~70-92 for a ball, ~16 for none). Contact
    isn't looked for before frame `earliest`.

    The ball at rest is found on the per-block minimum of the first 8 frames,
    which keeps static objects (the ball) and drops moving ones (club
    highlights). It is then tracked by its sub-pixel brightness centroid: at
    rest that wanders < 0.5 px, once struck it moves 3+ px per frame (100+ on a
    full swing, when it's picked up again from a whole-frame search). The ball
    has left its spot at the first frame it's >= 2 px from rest and moving
    steadily away for 3 frames, or, sooner, when its spot is empty for 2 frames
    running: a driver off a tee leaves the camera's 192-px-tall view within a
    frame or two, too soon to be seen moving away for 3. contact_frame() then
    times the launch from the ball's flight and returns the frame nearest it.
    (Block-level tracking was not enough: light from the approaching club
    shifted the ball's block by one 38 ms before contact.)"""
    rest_px, contrast = rest_position(frames, w, h)
    sx, sy = (rest_px[0] - 2) // BLOCK, (rest_px[1] - 2) // BLOCK
    top = (sy - 1) * BLOCK   # just the 3 block rows around the spot: all find_ball looks at there

    def spot_contrast(f):
        """How much the rest spot stands out from the floor beside it: the
        ball's contrast while it's there, about none once it's gone."""
        band = block_means(f[top * w:(top + 3 * BLOCK) * w], w, 3 * BLOCK)
        return find_ball(band, near=(sx, 1), reach=(0, 0))[1]

    gone = [contrast >= MIN_BALL_CONTRAST and 1 <= sy < h // BLOCK - 1 and 14 <= sx < w // BLOCK - 14 and
            spot_contrast(f) < SPOT_EMPTY * contrast for f in frames]
    c = ball_centroid(frames[0], w, h, *rest_px)
    origin = c
    away = lambda p: ((p[0] - origin[0]) ** 2 + (p[1] - origin[1]) ** 2) ** 0.5
    rest_blob = ball_blob(frames[0], w, h, with_size=True)
    dist = []
    for f, empty in zip(frames, gone):
        c = ball_centroid(f, w, h, int(c[0]), int(c[1]))
        # a struck ball can jump further in one frame than the centroid window
        # reaches; then pick it up again from a search of the whole frame (only
        # once it may have left its spot: while it rests, that search is wasted)
        b = rest_blob and (empty or away(c) >= 2) and ball_blob(f, w, h, with_size=True)
        if b and rest_blob and b[2] >= 0.5 * rest_blob[2] and away(b) > away(c) + 6:
            c = ball_centroid(f, w, h, int(b[0]), int(b[1]))
        dist.append(away(c))
    for t in range(max(1, earliest), len(frames) - 2):
        if (dist[t] >= 2 and dist[t] < dist[t + 1] < dist[t + 2]) or (gone[t] and gone[t + 1]):
            return contact_frame(frames, w, h, origin, t), rest_px, contrast
    return None, rest_px, contrast


SPOT_EMPTY = 0.4     # rest spot standing out less than this fraction of the ball's contrast: ball gone
CONTACT_LEAD = 0.1  # frames: club-ball contact starts ~0.2 ms before the launch extrapolated from flight


def contact_frame(frames, w, h, origin, moved):
    """The frame nearest the moment of contact, given `moved`, the first frame
    the ball is seen off its rest spot.

    Contact falls somewhere in the 2 ms between moved-1 (ball still at rest)
    and `moved`, and a full swing sends the ball 100+ px per frame, so neither
    frame is reliably the closer one. The ball's flight (tracked over the whole
    frame) is extrapolated back to its rest spot to time the launch to a
    fraction of a frame, and the nearest frame is picked. Falls back to moved-1
    when the flight can't be tracked."""
    rest = ball_blob(frames[moved - 1], w, h, with_size=True)
    pts = []
    for t in range(moved, min(len(frames), moved + 6)):
        b = ball_blob(frames[t], w, h, with_size=True)
        if not b or not rest or b[2] < 0.5 * rest[2]:   # gone, or a club glint
            continue
        c = ball_centroid(frames[t], w, h, int(b[0]), int(b[1]))
        d = ((c[0] - origin[0]) ** 2 + (c[1] - origin[1]) ** 2) ** 0.5
        if pts and d <= pts[-1][1]:
            continue   # the ball only moves away; anything else is a mistracked frame
        pts.append((t, d))
    if len(pts) < 2:
        return moved - 1
    mt = sum(p[0] for p in pts) / len(pts)
    md = sum(p[1] for p in pts) / len(pts)
    slope = sum((t - mt) * (d - md) for t, d in pts) / sum((t - mt) ** 2 for t, _ in pts)
    if slope < 1:
        return moved - 1
    launch = mt - md / slope - CONTACT_LEAD
    return max(moved - 2, min(moved, round(launch)))


def ball_centroid(f, w, h, cx, cy, rw=28, rh=14):
    """Brightness-weighted centroid of the pixels well above the local floor
    in a window around (cx, cy): the ball's position to a fraction of a pixel."""
    x0, x1, y0, y1 = max(0, cx - rw), min(w, cx + rw), max(0, cy - rh), min(h, cy + rh)
    if np is not None and x1 > x0 and y1 > y0 and len(f) >= w * h:
        return _ball_centroid_np(f, w, h, cx, cy, x0, x1, y0, y1)
    vals = sorted(v for y in range(y0, y1) for v in f[y * w + x0:y * w + x1])
    floor, top = vals[len(vals) // 2], vals[-max(1, len(vals) // 50)]
    thr = floor + (top - floor) / 2
    sx = sy = sw = 0
    for y in range(y0, y1):
        row = f[y * w + x0:y * w + x1]
        for i, v in enumerate(row):
            if v > thr:
                sx += (v - thr) * (x0 + i)
                sy += (v - thr) * y
                sw += v - thr
    return (sx / sw, sy / sw) if sw else (cx, cy)


def _ball_centroid_np(f, w, h, cx, cy, x0, x1, y0, y1):
    win = np.frombuffer(f, np.uint8, count=w * h).reshape(h, w)[y0:y1, x0:x1]
    vals = np.sort(win, axis=None)
    floor, top = int(vals[len(vals) // 2]), int(vals[-max(1, len(vals) // 50)])
    thr = floor + (top - floor) / 2
    ys, xs = np.nonzero(win > thr)   # row by row, like the loop
    if not len(ys):
        return cx, cy
    d = win[ys, xs] - thr
    # thr is a whole or half grey level, so every term is a multiple of 0.5 and
    # the sums stay far below 2**53: exact in any order, so they match the loop's
    sw = float(d.sum())
    return float((d * (x0 + xs)).sum()) / sw, float((d * (y0 + ys)).sum()) / sw


def ring_seam(frames, w):
    """Index of the oldest frame in a ring = right after the biggest jump."""
    sig = [f[::w // 4 + 3] for f in frames]
    jump = [sum(abs(a - b) for a, b in zip(sig[i - 1], sig[i])) for i in range(len(frames))]
    return max(range(len(frames)), key=jump.__getitem__)


# ---------------------------------------------------------------- display pipeline

@dataclasses.dataclass(frozen=True)
class RenderSettings:
    """The display settings one render uses. Built once when a render starts
    (settings.render_settings(): saved settings, or a preview's unsaved ones)
    and passed down the pipeline, never read from module globals, so a
    settings-page preview and a live shot can render at the same time with
    different values. Pickled to the worker processes too. Field names are the
    setting keys; the defaults are their defaults (a test checks)."""
    # Crop (see CROPS); saved clips stay full-frame.
    crop: str = "ball"
    # The start of a clip is mostly the club still on its way in, and the end the
    # ball rolling away; drop these fractions of the frames before showing it
    # (saved clips keep every frame).
    trim_front: float = 0.2
    trim_back: float = 0.2
    denoise: bool = False      # see denoise()
    enhance: bool = True       # see the tone curves below
    tone_median: int = 50        # the curve for moving things puts a clip's median brightness here,
    tone_median_still: int = 28  # the one for the still scene (turf, room) here...
    tone_gamma_min: float = 0.4  # ...but neither lifts harder than this
    motion_lo: int = 4           # grey levels off the still background: still below,
    motion_hi: int = 14          # moving above
    sharpen_amount: float = 1.2  # unsharp mask strength
    sharpen_threshold: int = 3   # grey levels: smaller differences are grain, left alone


DEFAULT_RENDER = RenderSettings()


_POOL = None


def process_pool():
    """Worker processes for denoising (pure-Python pixel loops; ~1.5 s for a
    clip on one core). Started once, in the background, by obs/live."""
    global _POOL
    if _POOL is None:
        import concurrent.futures
        _POOL = concurrent.futures.ProcessPoolExecutor(max_workers=min(8, os.cpu_count() or 1))
    return _POOL


def warm_up_pool():
    """Start the worker processes now so the first shot doesn't pay for it.
    With numpy there's no pool to start: see denoise()."""
    if np is not None:
        return
    threading.Thread(target=lambda: list(process_pool().map(abs, range(8))), daemon=True).start()


def denoise(frames, radius=3, thr=14, parallel=True):
    """Motion-aware temporal denoise for r1's grainy frames: each pixel is
    averaged with the same pixel in up to `radius` frames either side, but only
    those within `thr` grey levels of it. The still floor gets averaged (noise
    5.8 -> 2.6 grey levels on real shots) while the moving club and ball, whose
    pixels change by far more, are left sharp. Split across worker processes,
    unless numpy does it (faster in one process than starting the workers)."""
    n = len(frames)
    if parallel and n >= 8 and np is None:
        try:
            pool = process_pool()
            k = min(8, n)
            bounds = [n * i // k for i in range(k + 1)]
            jobs = [pool.submit(_denoise_span, frames[max(0, lo - radius):min(n, hi + radius)],
                                lo - max(0, lo - radius), hi - lo, radius, thr)
                    for lo, hi in zip(bounds, bounds[1:])]
            return [f for j in jobs for f in j.result()]
        except (OSError, RuntimeError):   # no worker processes available: do it here
            pass
    return _denoise_span(frames, 0, n, radius, thr)


def _denoise_span(frames, first, count, radius, thr):
    """Denoise frames[first:first+count] using the neighbours present in `frames`."""
    if np is not None:
        return _denoise_span_np(frames, first, count, radius, thr)
    out = []
    for t in range(first, first + count):
        cur = frames[t]
        nbrs = [frames[k] for k in range(max(0, t - radius), min(len(frames), t + radius + 1)) if k != t]
        o = bytearray(len(cur))
        for i, v in enumerate(cur):
            s, n = v, 1
            for f in nbrs:
                u = f[i]
                if -thr < u - v < thr:
                    s += u
                    n += 1
            o[i] = (s + n // 2) // n
        out.append(bytes(o))
    return out


def _denoise_span_np(frames, first, count, radius, thr):
    stack = np.stack([np.frombuffer(f, np.uint8) for f in frames]).astype(np.int32)
    out = []
    for t in range(first, first + count):
        cur = stack[t]
        s, n = cur.copy(), np.ones_like(cur)
        for k in range(max(0, t - radius), min(len(frames), t + radius + 1)):
            if k != t:
                near = np.abs(stack[k] - cur) < thr   # -thr < u - v < thr
                s += np.where(near, stack[k], 0)
                n += near
        out.append(((s + n // 2) // n).astype(np.uint8).tobytes())
    return out


# The launch camera's scene is very dark (median ~14/255 on real shots; only the
# ball and the club's edges are bright), so the club's shaft and the room barely
# show. The overlay and viewers lift the shadows and sharpen edges. The club
# itself only shows as its bright edges (its dark body is as dark as the floor),
# so lifting everything alike would bring the turf up to the club: what moves
# gets the full lift, the still scene a gentler one (RenderSettings' tone_* and
# motion_* settings).


def tone_curve(frames, median=None, gamma_min=None):
    """Lookup table that lifts a dark clip's shadows: from the black point (the
    1st percentile) a gamma curve that puts the clip's median at `median`. White
    stays white, so the ball keeps its shading rather than clipping. It never
    darkens: a clip that's bright already (gamma would be > 1) only gets its
    black point set. Defaults: DEFAULT_RENDER's tone_median and tone_gamma_min."""
    sample = sorted(v for f in frames for v in f[::97])
    black, mid = sample[len(sample) // 100], sample[len(sample) // 2]
    median = median or DEFAULT_RENDER.tone_median
    gamma_min = DEFAULT_RENDER.tone_gamma_min if gamma_min is None else gamma_min
    if black >= 250:
        return bytes(range(256))
    span = 255 - black
    if mid - black < 1:
        gamma = gamma_min
    else:
        gamma = min(1.0, max(gamma_min, math.log(median / 255) / math.log((mid - black) / span)))
    return bytes(round(255 * max(0.0, (v - black) / span) ** gamma) for v in range(256))


def tone_curves(frames, rs=DEFAULT_RENDER):
    """(still, moving) lookup tables for a clip: see RenderSettings.tone_median_still."""
    return (tone_curve(frames, rs.tone_median_still, rs.tone_gamma_min),
            tone_curve(frames, rs.tone_median, rs.tone_gamma_min))


def still_background(frames):
    """Per-pixel median over a clip: the scene with the club and the flying
    ball gone (each is at any one spot for only a few frames)."""
    n = len(frames)
    if np is not None:
        stack = np.stack([np.frombuffer(f, np.uint8) for f in frames])
        return np.partition(stack, n // 2, axis=0)[n // 2].tobytes()
    return bytes(sorted(px)[n // 2] for px in zip(*frames))


def enhance(frames, w, h, curves=None, background=None, parallel=True, rs=DEFAULT_RENDER):
    """Sharpen edges, then apply the tone curves: each pixel gets the still
    curve where it matches the clip's still background and the moving one where
    it differs by rs.motion_hi or more, blended between. (Sharpening first, so its
    grain threshold is in the sensor's grey levels.) `background` defaults to
    the clip's own; without one (fewer than 3 frames) everything counts as moving."""
    still, moving = curves or tone_curves(frames, rs)
    n = len(frames)
    if background is None and n >= 3:
        background = still_background(frames)
    if parallel and n >= 8 and np is None:
        try:
            pool = process_pool()
            k = min(8, n)
            bounds = [n * i // k for i in range(k + 1)]
            jobs = [pool.submit(_enhance_span, frames[lo:hi], w, h, background, still, moving, rs)
                    for lo, hi in zip(bounds, bounds[1:])]
            return [f for j in jobs for f in j.result()]
        except (OSError, RuntimeError):   # no worker processes available: do it here
            pass
    return _enhance_span(frames, w, h, background, still, moving, rs)


def _enhance_span(frames, w, h, background, still, moving, rs):
    """Worker side of enhance(): `rs` (RenderSettings) is pickled to it."""
    amount, thr, lo, hi = rs.sharpen_amount, rs.sharpen_threshold, rs.motion_lo, rs.motion_hi
    if np is not None:
        return _enhance_span_np(frames, w, h, background, still, moving, amount, thr, lo, hi)
    out = []
    for f in frames:
        s = sharpen(f, w, h, amount, thr)
        if background is None:
            out.append(s.translate(moving))
            continue
        o = bytearray(len(s))
        span = max(1, hi - lo)
        for i, (v, raw, b) in enumerate(zip(s, f, background)):
            # Motion judged on the unsharpened pixel, and only brighter than the
            # background: the ball rests in one spot for half a clip, so there the
            # "background" is the ball, and the bare turf it leaves behind would
            # get the full lift and show as a ghost of the ball.
            d = raw - b
            if d <= lo:
                o[i] = still[v]
            elif d >= hi:
                o[i] = moving[v]
            else:
                o[i] = still[v] + (moving[v] - still[v]) * (d - lo) // span
        out.append(bytes(o))
    return out


def _enhance_span_np(frames, w, h, background, still, moving, amount, thr, lo, hi):
    still_lut, moving_lut = np.frombuffer(still, np.uint8), np.frombuffer(moving, np.uint8)
    bg = None if background is None else np.frombuffer(background, np.uint8).astype(np.int32)
    span = max(1, hi - lo)
    out = []
    for f in frames:
        s = np.frombuffer(sharpen(f, w, h, amount, thr), np.uint8)
        if bg is None:
            out.append(moving_lut[s].tobytes())
            continue
        d = np.frombuffer(f, np.uint8).astype(np.int32) - bg   # see _enhance_span
        sv, mv = still_lut[s].astype(np.int32), moving_lut[s].astype(np.int32)
        blend = sv + (mv - sv) * (d - lo) // span   # floor division, as in Python
        o = np.select([d <= lo, d >= hi], [sv, mv], blend)
        out.append(o.astype(np.uint8).tobytes())
    return out


def sharpen(f, w, h, amount=None, thr=None):
    """Unsharp mask with a threshold: each pixel is pushed away from its 3x3
    neighbourhood mean, but only where it differs from it by more than `thr`,
    so the club's, shaft's and ball's edges get crisper while flat areas'
    grain isn't amplified. Defaults: DEFAULT_RENDER's sharpen_amount, sharpen_threshold."""
    amount = DEFAULT_RENDER.sharpen_amount if amount is None else amount
    thr = DEFAULT_RENDER.sharpen_threshold if thr is None else thr
    if w < 3 or h < 3:
        return f
    if np is not None:
        return _sharpen_np(f, w, h, amount, thr)
    sums = []   # horizontal 3-pixel sums per row, edges repeated
    for y in range(h):
        r = f[y * w:(y + 1) * w]
        s = [r[0] * 2 + r[1]]
        s += [r[x - 1] + r[x] + r[x + 1] for x in range(1, w - 1)]
        s.append(r[w - 2] + r[w - 1] * 2)
        sums.append(s)
    out = bytearray(f)
    for y in range(h):
        a, b, c = sums[max(0, y - 1)], sums[y], sums[min(h - 1, y + 1)]
        o = y * w
        for x in range(w):
            v = f[o + x]
            d = v - (a[x] + b[x] + c[x]) / 9
            if d > thr or d < -thr:
                out[o + x] = min(255, max(0, round(v + amount * d)))
    return bytes(out)


def _sharpen_np(f, w, h, amount, thr):
    a = np.frombuffer(f, np.uint8).reshape(h, w).astype(np.int32)
    p = np.pad(a, 1, mode="edge")   # edges repeated, as above
    total = sum(p[dy:dy + h, dx:dx + w] for dy in range(3) for dx in range(3))
    d = a - total / 9
    edge = (d > thr) | (d < -thr)
    pushed = np.clip(np.rint(a + amount * d), 0, 255)   # rint: round half to even, like round()
    return np.where(edge, pushed, a).astype(np.uint8).tobytes()


# Denoising and ball tracking don't depend on the tunable settings, and are the
# slow part of a render: kept for the last few (shot, camera, trim) combinations,
# so previewing settings on a saved shot updates quickly. Renders run
# concurrently (a preview and a live shot), so the cache has its own lock, held
# only to look up and store: two renders missing at once both compute.
_RENDER_CACHE = collections.OrderedDict()
_RENDER_CACHE_LOCK = threading.Lock()
RENDER_CACHE_SIZE = 8


def _cached(key, make):
    with _RENDER_CACHE_LOCK:
        if key in _RENDER_CACHE:
            _RENDER_CACHE.move_to_end(key)
            return _RENDER_CACHE[key]
    value = make()
    with _RENDER_CACHE_LOCK:
        _RENDER_CACHE[key] = value
        while len(_RENDER_CACHE) > RENDER_CACHE_SIZE:
            _RENDER_CACHE.popitem(last=False)
    return value


def display_segments(shot_dir, rs):
    """A saved shot as shown in the overlay and viewers: per board segment, the
    frames trimmed (r1), denoised and enhanced (r1), cropped (by default a still
    window centred on the ball's starting position) and with cameras stacked,
    all as `rs` (RenderSettings) says. Saved files are never changed."""
    out = []
    for s in load_shot(shot_dir):
        idxs = s["idxs"]
        lo, hi = 0, len(idxs)
        r1 = s["board"] == "r1"
        if r1 and s.get("impact") in idxs:
            t = trim_clip(s, rs.trim_front, rs.trim_back)
            lo = idxs.index(t["idxs"][0])
            hi = lo + len(t["idxs"])
        w, h = s["w"], s["h"]
        on_ball = rs.crop in ("ball", "follow") and "impact" in s   # raw grab/sample stay whole
        raws = [s["frames"][cam][lo:hi] for cam in s["cams"]]
        # before cropping: denoise needs aligned frames, and sharpening the crop's
        # black padding would draw a line along its edge
        shown = [_cached(("denoise", shot_dir, cam, lo, hi), lambda raw=raw: denoise(raw))
                 if r1 and rs.denoise else raw for cam, raw in zip(s["cams"], raws)]
        if r1 and rs.enhance:
            curves = tone_curves([f for frames in shown for f in frames], rs)   # one pair: cameras match
            shown = [enhance(frames, w, h, curves, rs=rs) for frames in shown]
        per_cam, cw, ch = [], w, h
        for cam, raw, frames in zip(s["cams"], raws, shown):
            if on_ball:
                cw, ch = BALL_CROP
                path = _cached(("ball", shot_dir, cam, lo, hi),
                               lambda raw=raw, w=w, h=h, b=s["board"]:
                                   ball_path(raw, w, h, b, resting_ball(raw, w, h, b)))
                if rs.crop == "ball":
                    path = [path[0]] * len(path)   # where the clip starts, then hold still
                frames = [crop_window(f, w, h, x, y, cw, ch) for f, (x, y) in zip(frames, path)]
            else:
                x0, x1 = crop_columns(w, rs.crop if r1 and not on_ball else "full")
                cw, ch = x1 - x0, h
                frames = [crop_frame(f, w, h, x0, x1) for f in frames]
            per_cam.append(frames)
        offs = s.get("offset_ms")
        out.append({"board": s["board"], "w": cw, "h": ch * len(s["cams"]),
                    "frames": [b"".join(fs) for fs in zip(*per_cam)],
                    "idxs": idxs[lo:hi], "offset_ms": offs[lo:hi] if offs else None,
                    "impact": idxs[lo:hi].index(s["impact"]) if s.get("impact") in idxs[lo:hi] else None,
                    "fps": s.get("fps")})
    return out


# ---------------------------------------------------------------- logo

def logo_rgba(size):
    """The app icon as RGBA pixels, drawn from code so there's no image file to
    ship: a golf ball and two fading strobe exposures inside orange camera
    viewfinder corners, on a dark rounded square. Edges are antialiased from
    signed distances, so every size is drawn natively rather than scaled."""
    def box(x, y, cx, cy, hw, hh, r=0.0):
        qx, qy = abs(x - cx) - hw + r, abs(y - cy) - hh + r
        return math.hypot(max(qx, 0), max(qy, 0)) + min(max(qx, qy), 0) - r

    def cover(d):  # distance (in icon widths) -> pixel coverage
        return min(1.0, max(0.0, 0.5 - d * size))

    def over(c, col, k):  # paint colour col over pixel c with coverage k
        for n in range(3):
            c[n] += (col[n] - c[n]) * k

    m, arm, t = 0.15, 0.17, 0.05      # viewfinder margin, arm length, thickness
    corners = []
    for ex, dx in ((m, 1), (1 - m, -1)):
        for ey, dy in ((m, 1), (1 - m, -1)):
            corners += [(ex + dx * arm / 2, ey + dy * t / 2, arm / 2, t / 2),
                        (ex + dx * t / 2, ey + dy * arm / 2, t / 2, arm / 2)]
    by, br, bx = 0.5, 0.19, 0.62      # ball centre y, radius, centre x
    ghosts = [(0.30, 0.22), (0.45, 0.45)]   # earlier exposures: x, opacity
    dimples = [(bx + 0.075 * i, by + 0.075 * j) for i, j in
               [(-1, -1), (0, -1.15), (1, -1), (-1.15, 0), (0, 0), (1.15, 0), (-1, 1), (0, 1.15), (1, 1)]]
    out = bytearray()
    for j in range(size):
        y = (j + 0.5) / size
        for i in range(size):
            x = (i + 0.5) / size
            alpha = cover(box(x, y, 0.5, 0.5, 0.5, 0.5, 0.22))
            if not alpha:
                out += b"\0\0\0\0"
                continue
            c = [0x16 + (0x0a - 0x16) * y, 0x2c + (0x14 - 0x2c) * y, 0x48 + (0x24 - 0x48) * y]
            over(c, (0xff, 0x8a, 0x1f), cover(min(box(x, y, *b) for b in corners)))
            for gx, opacity in ghosts:
                over(c, (0xbf, 0xd4, 0xea), cover(math.hypot(x - gx, y - by) - br) * opacity)
            k = cover(math.hypot(x - bx, y - by) - br)
            if k:
                shade = min(1.0, math.hypot(x - bx + 0.07, y - by + 0.07) / (br * 1.6))
                over(c, [255 + (v - 255) * shade for v in (0xb4, 0xc0, 0xcf)], k)
                if size >= 48:  # just noise at small sizes
                    for dx, dy in dimples:
                        over(c, (0x9a, 0xa8, 0xb8), cover(math.hypot(x - dx, y - dy) - 0.022) * 0.55)
            out += bytes(round(v) for v in c) + bytes([round(255 * alpha)])
    return bytes(out)


@functools.cache
def logo_png(size):
    return png_bytes(size, size, logo_rgba(size), 4)


ICON_SIZES = (16, 24, 32, 48, 64, 256)


def logo_ico(sizes=ICON_SIZES):
    """Windows .ico with a PNG image per size (the exe's icon, built in CI)."""
    pngs = [logo_png(s) for s in sizes]
    head = struct.pack("<HHH", 0, 1, len(pngs))
    offset = len(head) + 16 * len(pngs)
    entries = b""
    for s, png in zip(sizes, pngs):
        entries += struct.pack("<BBBBHHII", s % 256, s % 256, 0, 0, 1, 32, len(png), offset)
        offset += len(png)
    return head + entries + b"".join(pngs)
