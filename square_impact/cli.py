"""Command line: argument parsing, the startup banner, update check, self-update."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time

from . import capture, device, pureplay, settings
from . import VERSION
from . import __doc__ as USAGE
from .capture import CAM_LISTS, impact, shot_once
from .common import (
    EXE_NAME, FROZEN, HOMEBREW, MACOS, SCOOP, USER_DIR, WINDOWS, colour_available, data_dir, paint,
)
from .device import (
    BOARD_MODE, DeviceError, connected_boards, device_layout, find_adb, status, stop_children_at_exit,
)
from .imaging import CROPS, accelerator, logo_rgba
from .pureplay import pureplay_monitor, start_pureplay
from .settings import load_settings
from .viewer import live, view
from .web import obs, settings_command, start_settings_server


def version_info():
    print(f"square_impact {VERSION}")
    release = latest_release(use_cache=False)  # always a fresh check here
    if release is None:
        print("    couldn't check for updates (offline, or no releases published yet)")
    else:
        print("    " + (update_notice(release) or f"up to date (latest release {release['tag']})"))
    adb = find_adb()
    out = subprocess.run([adb, "version"], capture_output=True, text=True)
    print(f"adb: {adb}")
    print("    " + "\n    ".join(out.stdout.strip().splitlines()[:2]))
    print(f"image processing: {accelerator()}")
    print(f"shots and settings: {USER_DIR}")
    if out.returncode:
        sys.exit("adb failed to run")


UPDATE_CHECK = True     # set from settings: update_check


MODE_TEXT = {
    "obs": "OBS overlay", "live": "live viewer", "shot": "single shot", "view": "viewer",
    "status": "status", "sample": "sample", "grab": "full grab", "impact": "impact finder",
    "settings": "settings", "pureplay": "Pureplay link check",
}


def logo_lines(size=14):
    """The logo as terminal text: each '▀' cell is two pixels, the top one in the
    foreground colour and the bottom one in the background colour, so it comes
    out square (cells are about twice as tall as wide). 24-bit colour."""
    px = logo_rgba(size)
    pixel = lambda x, y: px[(y * size + x) * 4:(y * size + x) * 4 + 4]
    rgb = lambda c: ";".join(map(str, c))
    lines = []
    for y in range(0, size, 2):
        line = ""
        for x in range(size):
            (*top, ta), (*bot, ba) = pixel(x, y), pixel(x, y + 1)
            if ta < 128 and ba < 128:   # rounded corners: leave the terminal's own background
                line += "\033[0m "
            elif ta < 128:
                line += f"\033[0;38;2;{rgb(bot)}m▄"
            elif ba < 128:
                line += f"\033[0;38;2;{rgb(top)}m▀"
            else:
                line += f"\033[38;2;{rgb(top)};48;2;{rgb(bot)}m▀"
        lines.append(line + "\033[0m")
    return lines


def fancy_terminal():
    """The logo is drawn in colour, so it's only shown when colour is available
    and the console can print the block characters."""
    if not colour_available():
        return False
    try:
        "▀▄╭".encode(sys.stdout.encoding or "ascii")
    except (UnicodeEncodeError, LookupError):
        return False
    return True


def banner(cmd):
    """Startup header: the logo (colour terminals only) with the title box beside it."""
    try:
        sys.stdout.reconfigure(errors="replace")  # never crash on a non-UTF-8 console
    except (AttributeError, ValueError):
        pass
    title = f"square_impact  v{VERSION}"
    tagline = "instant high-speed replays from the Square Omni"
    width = max(len(title), len(tagline)) + 4
    edge = paint("2", "│")
    text = [paint("2", "╭" + "─" * width + "╮"),
            f"{edge}  {paint('1;92', title)}{' ' * (width - len(title) - 2)}{edge}",
            f"{edge}  {tagline}{' ' * (width - len(tagline) - 2)}{edge}",
            paint("2", "╰" + "─" * width + "╯"),
            paint("2", f"  mode: {MODE_TEXT.get(cmd, cmd)}  ·  read-only  ·  Ctrl+C to stop")]
    if fancy_terminal():
        logo = logo_lines()
        top = (len(logo) - len(text)) // 2   # centre the text beside the logo
        text = [""] * top + text + [""] * (len(logo) - len(text) - top)
        text = [f"  {art}  {line}" for art, line in zip(logo, text)]
    print("\n".join(text))
    print(flush=True)


# ---------------------------------------------------------------- update check

REPO = "moexx399/square_impact"
LATEST_RELEASE_API = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_PAGE = f"https://github.com/{REPO}/releases/latest"
UPDATE_CHECK_EVERY = 24 * 3600  # seconds between checks (GitHub allows 60 requests/hour)
UPDATE_CACHE = os.path.join(data_dir(),
                            "update_check.json")


def parse_version(s):
    """'v1.2.3' / '1.2.3' / '1.2.3-rc1' -> (1, 2, 3); None if it isn't a version."""
    m = re.match(r"\s*v?(\d+)\.(\d+)\.(\d+)", s or "")
    return tuple(int(x) for x in m.groups()) if m else None


def latest_release(use_cache=True, timeout=3):
    """{'tag', 'url'} of the newest published GitHub release, or None if it can't
    be found out (offline, rate-limited, no releases yet). Cached for a day."""
    if use_cache:
        try:
            with open(UPDATE_CACHE) as fh:
                cached = json.load(fh)
            if time.time() - cached["checked"] < UPDATE_CHECK_EVERY:
                return cached if cached.get("tag") else None
        except (OSError, ValueError, KeyError, TypeError):
            pass
    import urllib.request
    req = urllib.request.Request(LATEST_RELEASE_API, headers={
        "Accept": "application/vnd.github+json", "User-Agent": f"square_impact/{VERSION}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.load(resp)
        result = {"checked": time.time(), "tag": data.get("tag_name", ""),
                  "url": data.get("html_url") or RELEASES_PAGE}
    except OSError as e:  # URLError/HTTPError/timeouts are all OSErrors
        if getattr(e, "code", None) != 404:
            return None   # offline etc.: try again next run
        result = {"checked": time.time(), "tag": "", "url": RELEASES_PAGE}  # no releases yet
    except ValueError:
        return None
    try:
        os.makedirs(os.path.dirname(UPDATE_CACHE), exist_ok=True)
        with open(UPDATE_CACHE, "w") as fh:
            json.dump(result, fh)
    except OSError:
        pass
    return result if result["tag"] else None


def package_update():
    """The command that updates this install, if a package manager made it."""
    if HOMEBREW:
        return "brew upgrade square_impact"
    if SCOOP:
        return "scoop update square_impact"
    return None


def update_notice(release):
    """One-line notice if `release` is newer than this version, else None."""
    if not release:
        return None
    new, ours = parse_version(release["tag"]), parse_version(VERSION)
    if new and ours and new > ours:
        how = package_update() or f"{EXE_NAME} update"
        return (f"Update available: {VERSION} -> {release['tag'].lstrip('v')}   "
                f"run '{how}' or see {release['url']}")
    return None


def update_check_enabled(opt_out):
    """On for the packaged exe (source users update with git), unless opted out."""
    return (FROZEN and UPDATE_CHECK and not opt_out
            and not os.environ.get("SQUARE_IMPACT_NO_UPDATE_CHECK"))


def start_update_check():
    """Check in the background so startup is never delayed; print if newer."""
    def run():
        notice = update_notice(latest_release())
        if notice:
            print(paint("1;93", f"  ⬆ {notice}"), flush=True)
    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t


# ---------------------------------------------------------------- self-update

def release_platform():
    """This build's name in release asset names: windows, macos-arm64, macos-x64, linux-x64."""
    import platform
    if WINDOWS:
        return "windows"
    arch = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "x64", "amd64": "x64"}.get(
        platform.machine().lower(), platform.machine().lower())
    return f"{'macos' if MACOS else 'linux'}-{arch}"


RELEASE_ASSET = f"square_impact-{release_platform()}.zip"


def cleanup_old_exe():
    """Remove the exe left behind by the last `update` (it was still running then)."""
    if FROZEN:
        try:
            os.remove(sys.executable + ".old")
        except OSError:
            pass


def self_update(force=False):
    """Replace this executable with the latest GitHub release's (the asset for
    this platform: RELEASE_ASSET).

    Download and verify the new one, test-run it, then swap it in. Windows can't
    overwrite a running exe but can rename it: the running exe is renamed to
    .old, the new one put in its place (rolling back on any failure), and .old
    is removed the next time the program starts. macOS and Linux let a running
    program's file be replaced outright."""
    import hashlib
    import tempfile
    import urllib.request
    import zipfile

    if not FROZEN:
        sys.exit(f"running from source: update with `git pull` (self-update is for {EXE_NAME})")
    if package_update():
        manager = "Homebrew" if HOMEBREW else "Scoop"
        sys.exit(f"installed with {manager}: update with `{package_update()}`")
    headers = {"Accept": "application/vnd.github+json", "User-Agent": f"square_impact/{VERSION}"}
    try:
        with urllib.request.urlopen(urllib.request.Request(LATEST_RELEASE_API, headers=headers),
                                    timeout=15) as resp:
            release = json.load(resp)
    except (OSError, ValueError) as e:
        sys.exit(f"couldn't reach GitHub to check for updates: {e}")
    tag = release.get("tag_name", "")
    new, ours = parse_version(tag), parse_version(VERSION)
    if not new:
        sys.exit(f"latest release tag {tag!r} isn't a version; not updating")
    if new <= ours and not force:
        print(f"already up to date: {VERSION} (latest release {tag})")
        return
    asset = next((a for a in release.get("assets", []) if a.get("name") == RELEASE_ASSET), None)
    if not asset:
        sys.exit(f"release {tag} has no {RELEASE_ASSET}; download it manually: {RELEASES_PAGE}")
    url = asset["browser_download_url"]
    if not url.startswith(f"https://github.com/{REPO}/releases/download/"):
        sys.exit(f"unexpected download URL {url}; not updating")
    digest = asset.get("digest") or ""  # GitHub publishes "sha256:<hex>" for release assets
    if not digest.startswith("sha256:"):
        sys.exit(f"release {tag} has no SHA-256 to check the download against; not updating. "
                 f"Download it yourself: {RELEASES_PAGE}")

    print(f"updating {VERSION} -> {tag.lstrip('v')}")
    work = tempfile.mkdtemp(prefix="square_impact_update_")
    try:
        zpath = os.path.join(work, RELEASE_ASSET)
        size = asset.get("size") or 0
        dl = urllib.request.Request(url, headers={"User-Agent": headers["User-Agent"]})
        with urllib.request.urlopen(dl, timeout=60) as resp, open(zpath, "wb") as out:
            got = 0
            while chunk := resp.read(1 << 16):
                out.write(chunk)
                got += len(chunk)
                if size:
                    print(f"\r  downloading {got / 1e6:5.1f} / {size / 1e6:.1f} MB", end="", flush=True)
        print()
        with open(zpath, "rb") as fh:
            actual = hashlib.sha256(fh.read()).hexdigest()
        if actual != digest.split(":", 1)[1]:
            sys.exit("download failed its SHA-256 check; not updating")
        print("  SHA-256 verified")
        with zipfile.ZipFile(zpath) as z:
            name = next((n for n in z.namelist() if n.lower().endswith(EXE_NAME)), None)
            if not name:
                sys.exit(f"{RELEASE_ASSET} doesn't contain {EXE_NAME}; not updating")
            new_exe = os.path.join(work, EXE_NAME)
            with z.open(name) as src, open(new_exe, "wb") as dst:
                shutil.copyfileobj(src, dst)
        if not WINDOWS:
            os.chmod(new_exe, 0o755)   # zip extraction doesn't keep the executable bit
        check = subprocess.run([new_exe, "--help"], capture_output=True, timeout=60)
        if check.returncode != 0:
            sys.exit("the downloaded exe failed to start; not updating")

        current = sys.executable
        if WINDOWS:
            old = current + ".old"
            try:
                os.remove(old)
            except OSError:
                pass
            os.replace(current, old)          # allowed for a running exe
            try:
                shutil.copy2(new_exe, current)
            except OSError:
                os.replace(old, current)      # roll back
                raise
        else:   # copy beside it, then swap in one step; the running program keeps its old file
            staged = current + ".new"
            shutil.copy2(new_exe, staged)
            os.replace(staged, current)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print(f"updated to {tag.lstrip('v')}: {current}\n"
          f"  restart square_impact to use it. Release notes: {release.get('html_url', RELEASES_PAGE)}")


def buffer_range(text):
    """argparse type for --range: "A:B" -> (A, B), 0 <= A < B."""
    m = re.fullmatch(r"(\d+):(\d+)", text)
    if not m or int(m[1]) >= int(m[2]):
        raise argparse.ArgumentTypeError(f"{text!r} isn't A:B with A below B (e.g. 120:150)")
    return int(m[1]), int(m[2])


def main():
    import multiprocessing
    multiprocessing.freeze_support()   # denoise worker processes inside the packaged exe
    ap = argparse.ArgumentParser(description=USAGE, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["obs", "live", "shot", "status", "sample", "grab", "view",
                                    "impact", "settings", "version", "update", "pureplay"])
    ap.add_argument("arg", nargs="?", help="sample: step N; view/impact: capture dir")
    ap.add_argument("--shot", action="store_true", help="sample/grab: wait for the next shot")
    ap.add_argument("--range", metavar="A:B", type=buffer_range,
                    help="sample: only buffers A..B-1 (e.g. 120:150)")
    ap.add_argument("--cam", choices=["0", "1", "top", "bottom", "both"], default=None,
                    help="0/top (upper, tilted down) or 1/bottom (lower, level); "
                         "default bottom for obs/live/shot (see settings), both otherwise")
    ap.add_argument("--pad", type=int, help="frames kept before/after impact (30)")
    ap.add_argument("--port", type=int, help="obs/settings: web server port (8765)")
    ap.add_argument("--trim-front", type=float, metavar="FRACTION",
                    help="drop this fraction of each clip's start in the overlay and viewers, "
                         "where the club is still on its way in (default 0.2; 0 shows all; "
                         "saved clips keep every frame)")
    ap.add_argument("--trim-back", type=float, metavar="FRACTION",
                    help="drop this fraction of each clip's end in the overlay and viewers, "
                         "where the ball is rolling away (default 0.2; 0 shows all)")
    ap.add_argument("--crop", choices=list(CROPS),
                    help="what the OBS overlay and viewers show: ball = a 640x192 window centred "
                         "on the ball at the start of the clip, then held still (default); follow = "
                         "the same window panning with the ball; left/right/full = fixed parts "
                         "of the launch camera's frame. Saved clips keep the full frame")
    ap.add_argument("--denoise", action="store_true",
                    help="average the launch camera's sensor grain out of the still parts of each "
                         "frame (off by default)")
    ap.add_argument("--no-denoise", action="store_true",
                    help="show the launch camera's frames as captured, without the "
                         "frame-averaging denoise")
    ap.add_argument("--no-enhance", action="store_true",
                    help="show the launch camera's frames at their captured brightness, without "
                         "the shadow lift and edge sharpening")
    ap.add_argument("--board", choices=list(BOARD_MODE),
                    help="grab/sample: which board when both are connected (default r1)")
    ap.add_argument("--no-view", action="store_true", help="don't open the viewer afterwards")
    ap.add_argument("--pureplay", action="store_true",
                    help="obs/live/shot: Pureplay mode, tag replays with the Pureplay round's "
                         "player, hole, shot and club (see settings)")
    ap.add_argument("--pureplay-host", metavar="HOST",
                    help="address of the PC running Pureplay (default 127.0.0.1)")
    ap.add_argument("--no-update-check", action="store_true",
                    help="don't check GitHub for a newer release (exe only; also "
                         "SQUARE_IMPACT_NO_UPDATE_CHECK=1)")
    ap.add_argument("--force", action="store_true",
                    help="update: reinstall the latest release even if not newer")
    a = ap.parse_args()
    if a.cmd == "sample" and a.arg is not None and not re.fullmatch(r"0*[1-9]\d*", a.arg):
        ap.error(f"sample: the step must be a whole number above 0, not {a.arg!r}")
    cleanup_old_exe()
    if a.cmd == "version":
        return version_info()
    if a.cmd == "update":
        return self_update(a.force)
    try:
        warnings = load_settings(cli_overrides(a))
    except ValueError as e:
        ap.error(str(e))
    banner(a.cmd)
    for w in warnings:
        print(paint("1;93", f"  ! {w}"), flush=True)
    upd = start_update_check() if update_check_enabled(a.no_update_check) else None
    try:
        return run(a)
    except DeviceError as e:
        sys.exit(str(e))
    except KeyboardInterrupt:
        sys.exit(130)   # Ctrl+C while waiting for a shot: how it's meant to be cancelled
    finally:
        if upd:
            upd.join(timeout=2)  # let a short command (status, view) still show the notice


def cli_overrides(a):
    """The settings given on the command line (they win over the config file)."""
    cli = {"pad": a.pad, "port": a.port, "trim_front": a.trim_front, "trim_back": a.trim_back,
           "crop": a.crop, "pureplay_host": a.pureplay_host}
    if a.pureplay:
        cli["pureplay"] = True
    if a.cam and a.cmd in ("obs", "live", "shot"):   # grab/sample take --cam for themselves
        cli["cam"] = {"0": "top", "1": "bottom"}.get(a.cam, a.cam)
    if a.denoise or a.no_denoise:
        cli["denoise"] = a.denoise and not a.no_denoise
    if a.no_enhance:
        cli["enhance"] = False
    if a.no_update_check:
        cli["update_check"] = False
    return {k: v for k, v in cli.items() if v is not None}


def run(a):
    if a.cmd == "settings":
        return settings_command()
    if a.cmd == "pureplay":
        return pureplay_monitor()
    if a.cmd != "obs":   # obs's overlay server serves the settings page too
        start_settings_server()
    if a.cmd == "view":
        return view(a.arg)
    if a.cmd == "impact":
        d = impact(a.arg, capture.CAPTURE_PAD)
        return None if a.no_view else view(d)
    device.ADB = find_adb()
    stop_children_at_exit()
    if a.cmd in ("obs", "live", "shot"):   # camera and padding come from the settings, per shot
        pp = start_pureplay() if pureplay.PUREPLAY else None
        try:
            if a.cmd == "obs":
                return obs(None, None, settings.OVERLAY_PORT, pp)
            if a.cmd == "live":
                return live(None, None, pp)
            d = shot_once(None, None, pp)
        finally:
            if pp:
                pp.close()
        return None if a.no_view else view(d)
    if a.cmd == "status":
        return status()
    boards = connected_boards()   # grab/sample talk to a single board
    if a.board and a.board not in boards:
        sys.exit(f"{a.board} isn't connected (connected: {', '.join(boards) or 'none'})")
    device.SERIAL = boards.get(a.board) or boards.get("r1") or next(iter(boards.values()), None)
    cams = CAM_LISTS[a.cam or "both"]
    nbuf = device_layout()["nbuf"]
    lo, hi = a.range or (0, nbuf)
    if lo >= nbuf:
        sys.exit(f"--range starts past the last buffer ({nbuf - 1})")
    cam_tag = "" if len(cams) == 2 else f"_cam{cams[0]}"
    if a.cmd == "sample":
        step = int(a.arg or 10)
        tag = f"every{step}" + (f"_{lo}-{hi}" if a.range else "") + cam_tag
        d = capture.capture(list(range(lo, min(hi, nbuf), step)), cams, a.shot, tag)
    else:
        d = capture.capture(list(range(nbuf)), cams, a.shot, "all" + cam_tag)
    if a.shot and not a.range and (a.cmd == "grab" or step == 1):
        d = impact(d, capture.CAPTURE_PAD)  # full ring of a shot: cut out the frames around impact
    if not a.no_view:
        view(d)
