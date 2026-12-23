"""Settings: definitions, the square_impact.json config file, and applying them."""

import dataclasses
import json
import math
import os
import re
import shutil
import sys
import threading

from . import VERSION
from .common import USER_DIR
from .imaging import CROPS, RenderSettings


# Every setting can be overridden from square_impact.json next to the exe (or
# the script), and edited on the settings page (http://localhost:8765/settings).
# Precedence: built-in default < the file < a command-line flag.
CONFIG_PATH = os.path.join(USER_DIR, "square_impact.json")
OVERLAY_PORT = 8765     # set from settings: port


def _setting(key, group, kind, default, label, help, attr=None, applies="live", **limits):
    return {"key": key, "group": group, "kind": kind, "default": default, "label": label,
            "help": help, "attr": attr, "applies": applies, **limits}


SETTINGS = [
    _setting("cam", "Capture", "choice", "bottom", "Launch camera",
             "Which of the launch board's two cameras to capture and show: top (higher up, "
             "looking down at the ball), bottom (low and level), or both stacked.",
             "CAPTURE_CAM", "next shot", choices=["top", "bottom", "both"]),
    _setting("pad", "Capture", "int", 30, "Frames kept around contact",
             "Frames saved before and after contact in each clip (500 fps: 30 frames = 60 ms).",
             "CAPTURE_PAD", "next shot", min=5, max=34),
    _setting("keep_captures", "Capture", "int", 5, "Shots kept on disk",
             "Newest shot folders kept in shots/. Older ones are deleted after each new shot.",
             "KEEP_CAPTURES", "next shot", min=1, max=1000),
    _setting("min_ball_contrast", "Capture", "int", 40, "Ball detection threshold",
             "How much brighter than the floor a resting ball must be for a launch-camera event to "
             "count as a shot (a ball scores 70-92, an empty floor ~16). Lower it if real shots are "
             "ignored in a bright room; raise it if events with no ball get through.",
             "MIN_BALL_CONTRAST", "next shot", min=5, max=150),
    _setting("pair_window", "Capture", "float", 8.0, "Two-board pairing window (s)",
             "With both cameras' USB cables connected: how long to wait for the other board's "
             "capture of the same shot before showing what's there.",
             "PAIR_WINDOW", "next shot", min=1, max=30, step=0.5),
    _setting("adb_sessions", "Capture", "int", 4, "Parallel transfers per camera",
             "adb sessions used to read a shot off the Omni. 4 is about the fastest; fewer puts "
             "less load on the Omni.", "SESSIONS", "next shot", min=1, max=8),

    _setting("crop", "Display", "choice", "ball", "Crop",
             "ball: a 640x192 window centred on the ball where it starts, then held still. follow: "
             "the same window panning with the ball. left / right / full: fixed parts of the launch "
             "camera's frame. Saved clips always keep the full frame.",
             choices=list(CROPS)),
    _setting("trim_front", "Display", "float", 0.2, "Trim start",
             "Fraction of each clip dropped from the start, where the club is still on its way in. "
             "0 shows everything.", min=0, max=0.45, step=0.05),
    _setting("trim_back", "Display", "float", 0.2, "Trim end",
             "Fraction of each clip dropped from the end, where the ball is flying away.",
             min=0, max=0.45, step=0.05),
    _setting("denoise", "Display", "bool", False, "Denoise",
             "Average the launch camera's sensor grain out of the still parts of each frame."),
    _setting("enhance", "Display", "bool", True, "Enhance",
             "Lift the launch camera's dark scene and sharpen edges (see Image tuning)."),

    _setting("tone_median", "Image tuning", "int", 50, "Brightness of moving things",
             "Where the shadow lift puts a clip's median brightness, for whatever moves (the "
             "club, the struck ball). 0-255.", min=10, max=200),
    _setting("tone_median_still", "Image tuning", "int", 28, "Brightness of the still scene",
             "The same for the still turf and room. Keep it well below the moving value so the "
             "club stands out.", min=5, max=200),
    _setting("tone_gamma_min", "Image tuning", "float", 0.4, "Strongest lift",
             "Smallest gamma the lift may use: lower lifts dark clips harder (and shows more grain).",
             min=0.2, max=1.0, step=0.05),
    _setting("motion_lo", "Image tuning", "int", 4, "Motion: still below",
             "Grey levels a pixel may differ from the clip's still background and still count as "
             "still scene.", min=0, max=60),
    _setting("motion_hi", "Image tuning", "int", 14, "Motion: moving above",
             "Grey levels of difference from which a pixel gets the full moving lift (in between, "
             "it's blended).", min=1, max=100),
    _setting("sharpen_amount", "Image tuning", "float", 1.2, "Sharpening strength",
             "How hard edges are sharpened. 0 turns sharpening off.", min=0, max=4, step=0.1),
    _setting("sharpen_threshold", "Image tuning", "int", 3, "Sharpening grain threshold",
             "Grey levels: smaller differences are treated as grain and left alone.",
             min=0, max=40),

    _setting("port", "OBS overlay", "int", 8765, "Web server port",
             "Port of the overlay (http://localhost:PORT/) and this settings page.",
             "OVERLAY_PORT", "restart", min=1024, max=65535),
    _setting("fps", "OBS overlay", "float", 30, "Launch camera playback (fps)",
             "Playback speed of the launch camera's swing.", min=1, max=120),
    _setting("fps2", "OBS overlay", "float", 10, "Spin camera playback (fps)",
             "Playback speed of the spin camera's close-up.", min=1, max=120),
    _setting("hold", "OBS overlay", "int", 700, "Freeze on impact (ms)",
             "How long playback pauses on the impact frame. 0 for no pause.", min=0, max=5000),
    _setting("loops", "OBS overlay", "int", 2, "Plays per shot",
             "How many times each shot plays before the overlay hides.", min=1, max=10),
    _setting("gap", "OBS overlay", "int", 250, "Pause between plays (ms)", "", min=0, max=5000),
    _setting("fade", "OBS overlay", "int", 300, "Fade in/out (ms)", "", min=0, max=3000),
    _setting("gain", "OBS overlay", "float", 1.0, "Brightness multiplier",
             "Multiplies every pixel's brightness in the overlay.", min=0.2, max=4, step=0.1),
    _setting("info", "OBS overlay", "bool", False, "Show the Omni's numbers",
             "Overlay ball speed, launch, direction and spin from the Omni's own log."),
    _setting("pp_card", "OBS overlay", "bool", True, "Show the Pureplay shot card",
             "In Pureplay mode: show who hit the shot, the hole, shot number and club over the replay."),
    _setting("pp_result", "OBS overlay", "int", 6000, "Show Pureplay's result (ms)",
             "In Pureplay mode: how long the shot's result (where it finished, carry, total) shows "
             "once the ball is at rest, even if the replay has already hidden. 0 to never show it.",
             min=0, max=30000),

    _setting("pureplay", "Pureplay", "bool", False, "Pureplay mode",
             "Follow the round in Pureplay and tag each replay with its player, hole, shot number "
             "and club, then the result. In Pureplay, set Settings > Accessories > Allow apps from to "
             "This PC and approve square_impact when asked (once). Read-only: never changes the game.",
             "PUREPLAY", "restart"),
    _setting("pureplay_host", "Pureplay", "text", "127.0.0.1", "Pureplay address",
             "The PC running Pureplay: 127.0.0.1 for this PC, or that PC's IP address (Pureplay then "
             "needs Allow apps from: Your network).", "PUREPLAY_HOST", "restart"),
    _setting("pureplay_port", "Pureplay", "int", 9770, "Pureplay port",
             "Port shown in Pureplay's Settings > Accessories.", "PUREPLAY_PORT", "restart",
             min=1, max=65535),
    _setting("pureplay_match_window", "Pureplay", "float", 8.0, "Shot matching window (s)",
             "A replay is tagged with the Pureplay shot launched closest in time to the Omni logging "
             "it, if within this many seconds. Untagged replays still show.",
             "PUREPLAY_MATCH_WINDOW", "next shot", min=1, max=30, step=0.5),
    _setting("pureplay_units", "Pureplay", "choice", "yards", "Distances in",
             "Units of the distances on the shot card (feet on the green with yards).",
             "PUREPLAY_UNITS", "next shot", choices=["yards", "metres"]),

    _setting("update_check", "Updates", "bool", True, "Check for updates",
             "The exe checks GitHub for a newer release when it starts (once a day at most).",
             "UPDATE_CHECK", "restart"),
]
SETTING = {s["key"]: s for s in SETTINGS}
PAGE_SETTINGS = [s["key"] for s in SETTINGS if s["group"] == "OBS overlay" and s["key"] != "port"]
CONFIG = {"file": {}, "cli": {}, "warnings": []}   # what the file and the command line set
_SAVE_LOCK = threading.Lock()      # one save at a time: each reads the file, changes it, writes it back
CONFIG_EVENT = threading.Event()   # set when settings are saved, for viewers to re-render


def coerce_setting(key, value):
    """A valid value for setting `key`, or ValueError saying what's wrong."""
    s = SETTING[key]
    kind = s["kind"]
    if kind == "bool":
        if isinstance(value, bool):
            return value
        raise ValueError("must be true or false")
    if kind == "choice":
        if value in s["choices"]:
            return value
        raise ValueError("must be one of " + ", ".join(s["choices"]))
    if kind == "text":
        if isinstance(value, str) and value.strip() and len(value.strip()) <= 253 \
                and not re.search(r"\s", value.strip()):
            return value.strip()
        raise ValueError("must be a host name or IP address")
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError("must be a number")
    try:
        v = float(value)
    except (ValueError, OverflowError):
        raise ValueError("must be a number") from None
    if not math.isfinite(v):   # JSON as Python reads it allows NaN and Infinity
        raise ValueError("must be a number")
    if kind == "int":
        if v != int(v):
            raise ValueError("must be a whole number")
        v = int(v)
    if not s.get("min", -math.inf) <= v <= s.get("max", math.inf):
        raise ValueError(f"must be between {s['min']} and {s['max']}")
    return int(v) if v == int(v) else v   # 12, not 12.0, in the file


def setting(key):
    """Effective value: command line, else the config file, else the default."""
    for src in (CONFIG["cli"], CONFIG["file"]):
        if key in src:
            return src[key]
    return SETTING[key]["default"]


def render_settings(overrides=None):
    """The display settings for one render (imaging.RenderSettings): the
    effective values, with `overrides` ({key: value}: a settings-page preview's
    unsaved values) on top. Display and Image tuning settings have no module
    global; every render takes one of these when it starts."""
    values = {f.name: setting(f.name) for f in dataclasses.fields(RenderSettings)}
    values.update(overrides or {})
    return RenderSettings(**values)


def setting_owner(attr):
    """The module that holds a setting's global (e.g. DISPLAY_CROP lives in imaging)."""
    from . import capture, cli, imaging, pureplay, shots   # here: they import this module
    for mod in (sys.modules[__name__], capture, imaging, shots, pureplay, cli):
        if attr in vars(mod):
            return mod
    raise LookupError(f"no module defines setting global {attr}")


def apply_settings():
    for s in SETTINGS:
        if s["attr"]:
            setattr(setting_owner(s["attr"]), s["attr"], setting(s["key"]))


def read_config_file(path=None):
    """(valid settings, everything in the file, warnings). A missing file is
    fine; a broken one is reported and ignored rather than stopping capture."""
    path = path or CONFIG_PATH
    try:
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
    except FileNotFoundError:
        return {}, {}, []
    except (OSError, ValueError) as e:
        return {}, {}, [f"{os.path.basename(path)}: couldn't read it ({e}); using defaults"]
    if not isinstance(raw, dict):
        return {}, {}, [f"{os.path.basename(path)}: expected a JSON object; using defaults"]
    valid, warnings = {}, []
    for k, v in raw.items():
        if k not in SETTING:
            warnings.append(f"{os.path.basename(path)}: unknown setting {k!r} ignored")
            continue
        try:
            valid[k] = coerce_setting(k, v)
        except ValueError as e:
            warnings.append(f"{os.path.basename(path)}: {k} {e}; using {setting(k)!r}")
    return valid, raw, warnings


def load_settings(cli=None):
    """Read the config file, take the command line's overrides, apply both.
    ValueError for a bad command-line value (nothing is applied then)."""
    overrides = {}
    for k, v in (cli or {}).items():
        try:
            overrides[k] = coerce_setting(k, v)
        except ValueError as e:
            raise ValueError(f"{k} {e}") from None
    valid, _, warnings = read_config_file()
    CONFIG.update(file=valid, cli=overrides, warnings=warnings)
    apply_settings()
    return warnings


def save_settings(changes):
    """Validate and save {key: value} to the config file (None removes a key,
    i.e. back to the default), keeping anything else in it, then apply. A file
    that can't be read (a typo) is copied to square_impact.json.bak first.
    Returns {key: error} (nothing saved) or {} on success."""
    errors, clean = {}, {}
    for k, v in changes.items():
        if k not in SETTING:
            errors[k] = "unknown setting"
            continue
        if v is None:
            clean[k] = None
            continue
        try:
            clean[k] = coerce_setting(k, v)
        except ValueError as e:
            errors[k] = str(e)
    if errors:
        return errors
    with _SAVE_LOCK:
        _, raw, warnings = read_config_file()
        if warnings and not raw:   # there's a file, but nothing in it could be read
            shutil.copy2(CONFIG_PATH, CONFIG_PATH + ".bak")
        for k, v in clean.items():
            if v is None:
                raw.pop(k, None)
            else:
                raw[k] = v
        tmp = CONFIG_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:   # write then swap: never a half-written file
            json.dump(raw, fh, indent=2)
            fh.write("\n")
        os.replace(tmp, CONFIG_PATH)
        CONFIG["file"], _, CONFIG["warnings"] = read_config_file()
        apply_settings()
    CONFIG_EVENT.set()
    return {}


def settings_state():
    """Everything the settings page shows."""
    out = []
    for s in SETTINGS:
        src = "command line" if s["key"] in CONFIG["cli"] else \
              "config file" if s["key"] in CONFIG["file"] else "default"
        out.append({k: v for k, v in s.items() if k != "attr"} |
                   {"value": setting(s["key"]), "source": src, "saved": CONFIG["file"].get(s["key"])})
    return {"settings": out, "path": CONFIG_PATH, "warnings": CONFIG["warnings"], "version": VERSION}


def settings_url():
    return f"http://localhost:{OVERLAY_PORT}/settings"


PREVIEW_GROUPS = ("Display", "Image tuning")   # rendered by square_impact; the rest play in the page


def page_config():
    """The overlay page's options, as defaults its URL parameters can still override."""
    return {k: setting(k) for k in PAGE_SETTINGS}
