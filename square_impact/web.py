"""The local web server: the OBS overlay, the settings page and its preview."""

import json
import os
import re
import struct
import sys
import threading
import time

from importlib import resources

from . import settings, shots
from .capture import shot_manager
from .common import paint
from .imaging import display_segments, logo_png, warm_up_pool
from .pureplay import pureplay_card
from .settings import (
    PREVIEW_GROUPS, SETTING, coerce_setting, page_config, render_settings, save_settings, settings_state,
    settings_url,
)
from .shots import latest_capture, saved_shots, shot_meta


def _page(name):
    """An HTML page shipped in square_impact/pages/ (bundled into the exe too)."""
    return resources.files("square_impact").joinpath(f"pages/{name}").read_text(encoding="utf-8")


# ---------------------------------------------------------------- OBS overlay

OVERLAY_PAGE = _page("overlay.html")


MAX_POST = 65536   # bytes; the settings are a few kB at most
OVERLAY_PING = 5   # seconds between keep-alive pings on /events (the page reconnects after 15 s without)

SETTINGS_PAGE = _page("settings.html")


class Overlay:
    """Latest shot, served to the OBS browser source: frames as raw 8-bit gray,
    announced over server-sent events."""

    def __init__(self):
        self.cond = threading.Condition()
        self.seq = 0          # bumps on every publish; clients play when it changes
        self.shots = {}       # seq -> (header dict, frame bytes); last few kept
        self.current = None
        self.config_seq = 0   # bumps when settings are saved; open pages reload
        self.pp_seq = 0       # bumps when a shot's Pureplay card changes (its result arrived)
        self.pp_msg = None

    def pureplay_update(self, name, card):
        """Shot folder `name` has a new Pureplay card: tell open pages, and keep
        it with the stored shot so /replay shows it too."""
        with self.cond:
            for seq, (header, data) in list(self.shots.items()):
                if header.get("name") == name:
                    self.shots[seq] = ({**header, "pureplay": card}, data)
            self.pp_seq += 1
            self.pp_msg = {"name": name, "pureplay": card}
            self.cond.notify_all()

    def config_changed(self):
        with self.cond:
            self.config_seq += 1
            self.cond.notify_all()

    shot_dir = None   # folder of the latest shot, for /impact.png

    def publish(self, header, data, announce=True, shot_dir=None):
        with self.cond:
            if shot_dir:
                self.shot_dir = shot_dir
            if announce:
                self.seq += 1
            seq = self.seq
            header = {**header, "id": seq}
            self.shots[seq] = (header, data)
            for old in [k for k in self.shots if k < seq - 3]:
                del self.shots[old]
            self.current = seq
            self.cond.notify_all()

    def replay(self):
        with self.cond:
            if self.current is None:
                return False
            header, data = self.shots[self.current]
        self.publish(header, data)
        return True


def overlay_payload(out_dir, info=""):
    """(header, bytes) for a saved shot as displayed (see display_segments):
    each segment's frames in play order, segments one after another."""
    segs = display_segments(out_dir, render_settings())
    header = {"segments": [{"board": s["board"], "w": s["w"], "h": s["h"], "n": len(s["frames"]),
                            "impact": s["impact"]} for s in segs],
              "info": info, "name": os.path.basename(out_dir),
              "pureplay": pureplay_card(shot_meta(out_dir).get("pureplay"))}
    return header, b"".join(b"".join(s["frames"]) for s in segs)


def serve_overlay(ov, port):
    import http.server

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def send(self, code, ctype, body):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def local_host(self):
            """Only requests addressed to this machine by name: a web page can't
            reach the settings through a DNS name it points at 127.0.0.1."""
            port = self.connection.getsockname()[1]
            return self.headers.get("Host", "") in (f"localhost:{port}", f"127.0.0.1:{port}")

        def send_json(self, code, obj):
            return self.send(code, "application/json", json.dumps(obj).encode())

        def do_POST(self):
            path = self.path.split("?")[0]
            if path not in ("/api/settings", "/api/preview"):
                return self.send(404, "text/plain", b"not found\n")
            port = self.connection.getsockname()[1]
            origin = self.headers.get("Origin")
            # JSON only (a cross-site form can't send it without the browser asking
            # first, which we never answer), from our own page if an origin is given
            is_json = self.headers.get("Content-Type", "").startswith("application/json")
            if (not self.local_host() or not is_json
                    or origin not in (None, f"http://localhost:{port}", f"http://127.0.0.1:{port}")):
                return self.send_json(403, {"error": "forbidden"})
            try:
                n = int(self.headers.get("Content-Length") or 0)
                if not 0 <= n <= MAX_POST:
                    self.close_connection = True   # the body is left unread
                    return self.send_json(413, {"error": "request too large"})
                changes = json.loads(self.rfile.read(n) or b"{}")
                if not isinstance(changes, dict):
                    raise ValueError
            except ValueError:
                return self.send_json(400, {"error": "expected a JSON object of settings"})
            if path == "/api/preview":   # {"shot": name, "settings": {unsaved edits}}: render, don't save
                try:
                    header, data = preview_payload(str(changes.get("shot")),
                                                   dict(changes.get("settings") or {}))
                except (ValueError, TypeError, OSError, KeyError) as e:
                    return self.send_json(400, {"error": str(e)})
                head = json.dumps(header).encode()   # 4-byte length, header JSON, then the frames
                return self.send(200, "application/octet-stream", struct.pack(">I", len(head)) + head + data)
            try:
                errors = save_settings(changes)
            except OSError as e:
                return self.send_json(500, {"error": f"couldn't write {settings.CONFIG_PATH}: {e}"})
            if errors:
                return self.send_json(400, {"errors": errors})
            ov.config_changed()
            return self.send_json(200, settings_state())

        def do_GET(self):
            path = self.path.split("?")[0]
            if path in ("/", "/index.html"):
                page = OVERLAY_PAGE.replace("__CONFIG__", json.dumps(page_config()))
                return self.send(200, "text/html; charset=utf-8", page.encode())
            if path in ("/settings", "/api/settings"):
                if not self.local_host():
                    return self.send(403, "text/plain", b"open this page as http://localhost:PORT/settings\n")
                if path == "/settings":
                    return self.send(200, "text/html; charset=utf-8", SETTINGS_PAGE.encode())
                return self.send_json(200, settings_state())
            if path == "/api/shots":
                if not self.local_host():
                    return self.send(403, "text/plain", b"forbidden\n")
                return self.send_json(200, {"shots": saved_shots(), "preview_groups": PREVIEW_GROUPS})
            if path in ("/favicon.png", "/favicon.ico"):
                return self.send(200, "image/png", logo_png(32))
            if path == "/logo.png":
                return self.send(200, "image/png", logo_png(96))
            if path == "/impact.png":   # still of the latest shot's moment of impact
                snap = ov.shot_dir and os.path.join(ov.shot_dir, "impact.png")
                if not snap or not os.path.exists(snap):
                    return self.send(404, "text/plain", b"no snapshot yet\n")
                with open(snap, "rb") as fh:
                    return self.send(200, "image/png", fh.read())
            if path == "/replay":
                ok = ov.replay()
                return self.send(200 if ok else 404, "text/plain",
                                 b"replaying last shot\n" if ok else b"no shot yet\n")
            m = re.fullmatch(r"/shot/(\d+)\.bin", path)
            if m:
                with ov.cond:
                    shot = ov.shots.get(int(m[1]))
                if not shot:
                    return self.send(404, "text/plain", b"gone\n")
                return self.send(200, "application/octet-stream", shot[1])
            if path == "/events":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                with ov.cond:
                    seen = ov.seq  # don't replay the last shot when OBS (re)loads the page
                    cseen, pseen = ov.config_seq, ov.pp_seq
                try:
                    self.wfile.write(b"retry: 2000\n\n")   # browser's reconnect delay after a drop
                    self.wfile.flush()
                    while True:
                        with ov.cond:
                            ov.cond.wait_for(lambda s=seen, c=cseen, p=pseen: (
                                ov.seq != s or ov.config_seq != c or ov.pp_seq != p), timeout=OVERLAY_PING)
                            fresh, reconfigured = ov.seq != seen, ov.config_seq != cseen
                            pp = ov.pp_msg if ov.pp_seq != pseen else None
                            seen, cseen, pseen = ov.seq, ov.config_seq, ov.pp_seq
                            header = ov.shots[seen][0] if fresh else None
                        # named events, not SSE comments: the page's watchdog has to see them
                        msg = (f"data: {json.dumps(header)}\n\n" if fresh else
                               "event: config\ndata: \n\n" if reconfigured else
                               f"event: pureplay\ndata: {json.dumps(pp)}\n\n" if pp else
                               "event: ping\ndata: \n\n")
                        self.wfile.write(msg.encode())
                        self.wfile.flush()
                except OSError:
                    return  # client went away
            return self.send(404, "text/plain", b"not found\n")

    class Server(http.server.ThreadingHTTPServer):
        # http.server allows address reuse, which on Windows lets a second
        # square_impact bind the same port as a running one, and requests then
        # land on either. Exclusive there; elsewhere reuse only skips TIME_WAIT.
        allow_reuse_address = os.name != "nt"

        def server_bind(self):
            if os.name == "nt":
                import socket
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            super().server_bind()

    srv = Server(("127.0.0.1", port), Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def obs(cams, pad, port, pureplay=None):
    """Headless capture from the connected boards, feeding an OBS browser-source overlay."""
    ov = Overlay()
    if pureplay:   # a shot's result (or a mulligan) arrived: update its card on the overlay
        pureplay.listeners.append(
            lambda shot_dir, rec: ov.pureplay_update(os.path.basename(shot_dir), pureplay_card(rec)))
    try:
        serve_overlay(ov, port)
    except OSError:
        sys.exit(f"port {port} is in use: is square_impact already running (obs, live or settings)? "
                 f"Stop it, or pick another port with --port or the settings page.")
    if settings.setting("denoise") or settings.setting("enhance"):
        warm_up_pool()
    try:  # last saved shot, so /replay works for positioning before any new shot
        last = latest_capture()
        ov.publish(*overlay_payload(last), announce=False, shot_dir=last)
    except (SystemExit, OSError, ValueError, KeyError):
        pass
    url = f"http://localhost:{port}/"
    print(f"OBS overlay: add a Browser Source with URL {url}\n"
          f"  size 1280x384 or 640x192 (10:3; with --crop full on the launch camera, 20:3)\n"
          f"  options: {url}?fps=30&fps2=10&loops=2&gain=1.5&info=1\n"
          f"  re-show the last shot (for positioning): {url}replay\n"
          f"  still of the latest impact: {url}impact.png\n"
          f"Settings: {url}settings (saved to {settings.CONFIG_PATH})\n"
          f"Ctrl+C to stop.", flush=True)
    stop = threading.Event()

    def emit(kind, *a):
        if kind == "status":
            print(a[0], flush=True)
        elif kind == "snapshot":
            print(f"impact snapshot: {os.path.join(a[0], 'impact.png')}", flush=True)
        else:
            out_dir, summary, t_shot, info = a
            ov.publish(*overlay_payload(out_dir, info), shot_dir=out_dir)
            print(f"{summary}; on overlay {time.time() - t_shot:.1f}s after shot", flush=True)
            if info:
                print(info, flush=True)

    try:
        shot_manager(cams, pad, emit, stop, pureplay=pureplay)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()


def start_settings_server():
    """Serve the settings page for as long as this command runs (every mode has
    it; obs's overlay server serves it itself). If the port is taken, by
    another square_impact, that one's page edits the same file."""
    try:
        serve_overlay(Overlay(), settings.OVERLAY_PORT)
        print(paint("2", f"  settings: {settings_url()}"), flush=True)
    except OSError:
        print(paint("2", f"  settings: {settings_url()} (served by the square_impact already running)"),
              flush=True)


def settings_command():
    """Open the settings page. If square_impact obs is running, its server
    already serves it (and applies changes live); otherwise serve it here."""
    import socket
    import webbrowser
    url = settings_url()
    with socket.socket() as sock:
        sock.settimeout(0.5)
        running = sock.connect_ex(("127.0.0.1", settings.OVERLAY_PORT)) == 0
    if running:
        print(f"square_impact is already running: opening its settings page, {url}", flush=True)
        webbrowser.open(url)
        return
    srv = serve_overlay(Overlay(), settings.OVERLAY_PORT)
    print(f"Settings page: {url}\nSaved to: {settings.CONFIG_PATH}\nCtrl+C to stop.", flush=True)
    webbrowser.open(url)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        srv.shutdown()


def preview_payload(name, edits):
    """(header, frames) for saved shot `name` rendered with the settings page's
    unsaved values (`edits`: {key: value, or None = default}) for the display
    settings, like overlay_payload. ValueError for a bad shot or value."""
    if name not in saved_shots():
        raise ValueError(f"no saved shot {name!r}")
    overrides = {}
    for k, v in edits.items():
        if k in SETTING and SETTING[k]["group"] in PREVIEW_GROUPS:
            overrides[k] = SETTING[k]["default"] if v is None else coerce_setting(k, v)
    segs = display_segments(os.path.join(shots.SHOTS_DIR, name), render_settings(overrides))
    header = {"name": name,
              "segments": [{"board": s["board"], "w": s["w"], "h": s["h"], "n": len(s["frames"]),
                            "impact": s["impact"]} for s in segs]}
    return header, b"".join(b"".join(s["frames"]) for s in segs)
