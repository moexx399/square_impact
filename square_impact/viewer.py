"""The Tk desktop viewer (view, live)."""

import glob
import os
import queue
import threading
import time

from . import shots
from .capture import shot_manager
from .device import BOARD_NAMES
from .imaging import display_segments, logo_png, warm_up_pool
from .pureplay import pureplay_card
from .settings import CONFIG_EVENT, render_settings, setting, settings_url
from .shots import latest_capture, shot_meta


def set_app_id():
    """Without its own app ID, Windows groups our windows under python.exe and
    shows Python's icon in the taskbar. Must run before the first window is
    created. The ID only lives in this process; nothing is registered."""
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("square_impact")
        except (AttributeError, OSError):
            pass


def set_window_icon(root):
    """Title bar, Alt+Tab and taskbar icon for a Tk window."""
    import tkinter as tk
    root._icons = [tk.PhotoImage(data=logo_png(s), format="PNG") for s in (64, 48, 32, 16)]
    root.iconphoto(True, *root._icons)


# ---------------------------------------------------------------- viewer

class Viewer:
    """Tk window playing one shot (its board segments in sequence); load()
    swaps in another (used by live)."""

    def __init__(self, title="Omni frames"):
        import tkinter as tk
        self.tk = tk
        set_app_id()
        self.root = tk.Tk()
        self.root.title(title)
        set_window_icon(self.root)
        self.root.configure(bg="#111")
        self.segs, self.play, self.imgs = [], [], {}
        self.dir: str | None = None
        self.state = {"i": 0, "play": False}
        self.timer = None   # the pending tick() while playing
        self.label = tk.Label(self.root, bg="#111")
        self.label.grid(row=0, column=0, padx=6, pady=6)
        self.info = tk.Label(self.root, fg="#ddd", bg="#111", font=("Consolas", 10), anchor="w",
                             justify="left")
        self.pp_text = ""   # the Pureplay shot this is, when it was matched to one
        self.info.grid(row=1, column=0, sticky="we", padx=6)
        self.scale = tk.Scale(self.root, from_=0, to=1, orient="horizontal", length=1000,
                              showvalue=False, command=lambda v: self.show(int(v)), bg="#111",
                              fg="#ddd", highlightthickness=0)
        self.scale.grid(row=2, column=0, padx=6, sticky="we")
        bar = self.bar = tk.Frame(self.root, bg="#111")
        bar.grid(row=3, column=0, pady=4)
        for text, fn in [("<<", lambda: self.step(-10)), ("<", lambda: self.step(-1)),
                         ("Play/Pause", self.toggle), (">", lambda: self.step(1)),
                         (">>", lambda: self.step(10)), ("Impact", self.goto_impact),
                         ("Save PNG", self.save_png)]:
            tk.Button(bar, text=text, command=fn, width=10).pack(side="left", padx=2)
        self.speed = tk.Scale(bar, from_=1, to=60, orient="horizontal", label="playback fps",
                              length=140, bg="#111", fg="#ddd", highlightthickness=0)
        self.speed.set(15)
        self.speed.pack(side="left", padx=8)
        self.status = tk.Label(self.root, fg="#8cf", bg="#111", font=("Consolas", 10), anchor="w",
                               justify="left")
        self.status.grid(row=4, column=0, sticky="we", padx=6, pady=(0, 4))
        self.root.bind("<Left>", lambda e: self.step(-1))
        self.root.bind("<Right>", lambda e: self.step(1))
        self.root.bind("<space>", lambda e: self.toggle())
        import webbrowser
        tk.Button(bar, text="Settings", width=10,
                  command=lambda: webbrowser.open(settings_url())).pack(side="left", padx=2)
        self.root.after(300, self.watch_settings)

    def watch_settings(self):
        """Saved on the settings page: show the shot on screen with the new settings."""
        if CONFIG_EVENT.is_set():
            CONFIG_EVENT.clear()
            if self.dir:
                self.try_load(self.dir)
        self.root.after(300, self.watch_settings)

    def try_load(self, shot_dir):
        """load(), or a line in the status bar if the shot can't be read (e.g. already pruned)."""
        try:
            self.load(shot_dir)
            return True
        except (OSError, ValueError, KeyError) as e:
            self.set_status(f"couldn't load {shot_dir}: {e}")
            return False

    def set_status(self, text):
        self.status.configure(text=text)

    def load(self, shot_dir):
        self.segs = display_segments(shot_dir, render_settings())
        self.play = [(si, fi) for si, s in enumerate(self.segs) for fi in range(len(s["frames"]))]
        self.dir, self.imgs = shot_dir, {}
        self.scale.configure(to=max(0, len(self.play) - 1))
        self.root.title(f"Omni frames - {os.path.basename(shot_dir)}")
        self.set_pureplay(shot_meta(shot_dir).get("pureplay"), redraw=False)
        self.goto_impact()

    def set_pureplay(self, rec, redraw=True):
        card = pureplay_card(rec)
        self.pp_text = " · ".join(x for x in (card["title"], card["result"]) if x) if card else ""
        if redraw and self.play:
            self.show(self.state["i"])

    def image(self, si, fi):
        if (si, fi) not in self.imgs:
            s = self.segs[si]
            pgm = b"P5\n%d %d\n255\n" % (s["w"], s["h"]) + s["frames"][fi]
            self.imgs[(si, fi)] = self.tk.PhotoImage(data=pgm, format="PPM")
        return self.imgs[(si, fi)]

    def show(self, i):
        if not self.play:
            return
        self.state["i"] = i % len(self.play)
        si, fi = self.play[self.state["i"]]
        s = self.segs[si]
        self.label.configure(image=self.image(si, fi))
        ref = "contact" if s["board"] == "r1" else "first lit frame"
        when = (f"t = {s['offset_ms'][fi]:+6.1f} ms from {ref}"
                + ("  <<< IMPACT" if fi == s["impact"] and s["board"] == "r1" else "")
                if s["offset_ms"] else f"buffer {s['idxs'][fi]}")
        self.info.configure(text=f"{s['board']} ({BOARD_NAMES.get(s['board'], '')})  "
                                 f"frame {fi + 1}/{len(s['frames'])}   {when}"
                                 + (f"\nPureplay: {self.pp_text}" if self.pp_text else ""))
        if self.scale.get() != self.state["i"]:
            self.scale.set(self.state["i"])

    def goto_impact(self):
        for i, (si, fi) in enumerate(self.play):
            if fi == self.segs[si]["impact"]:
                return self.show(i)
        self.show(0)

    def stop(self):
        self.state["play"] = False
        if self.timer is not None:   # or playing again within a tick would run two, at double speed
            self.root.after_cancel(self.timer)
            self.timer = None

    def step(self, d):
        self.stop()
        self.show(self.state["i"] + d)

    def tick(self):
        if self.state["play"]:
            self.show(self.state["i"] + 1)
            self.timer = self.root.after(int(1000 / self.speed.get()), self.tick)

    def toggle(self):
        if self.state["play"]:
            self.stop()
        else:
            self.state["play"] = True
            self.tick()

    def save_png(self):
        if not self.play or not self.dir:
            return
        si, fi = self.play[self.state["i"]]
        s = self.segs[si]
        out = os.path.join(self.dir, f"{s['board']}_frame_{fi + 1:03d}.png")
        self.image(si, fi).write(out, format="png")
        self.set_status(f"saved {out}")


def view(shot_dir=None):
    v = Viewer()
    v.load(shot_dir or latest_capture())
    v.root.mainloop()


def live(cams, pad, pureplay=None):
    """Viewer that re-arms after every shot and shows each one as it lands."""
    v = Viewer("Omni live")
    q = queue.Queue()
    stop = threading.Event()
    shown = {"last": [], "state": "", "pp": ""}

    def emit(*msg):
        print(*msg[1:3], flush=True)
        q.put(msg)

    if pureplay:   # a shot's result (or a mulligan) arrived: refresh it if it's on screen
        pureplay.listeners.append(lambda shot_dir, rec: q.put(("pureplay", shot_dir, rec)))

    def pump():
        changed = False
        try:
            while True:
                msg = q.get_nowait()
                changed = True
                if msg[0] == "status":
                    shown["state"] = msg[1]
                elif msg[0] == "snapshot":
                    pass
                elif msg[0] == "pureplay":
                    if msg[1] == v.dir:
                        v.set_pureplay(msg[2])
                else:
                    _, out_dir, summary, t_shot, info = msg
                    if v.try_load(out_dir):
                        shown["last"] = [f"last shot: {summary}; on screen "
                                         f"{time.time() - t_shot:.1f}s after shot"] + ([info] if info else [])
                    else:
                        shown["last"] = [f"couldn't show {out_dir}"]
        except queue.Empty:
            pass
        if pureplay and pureplay.status != shown["pp"]:
            shown["pp"], changed = pureplay.status, True
        if changed:
            v.set_status("\n".join(shown["last"] + [shown["state"]] + ([shown["pp"]] if shown["pp"] else [])))
        v.root.after(50, pump)

    def close():
        stop.set()
        v.root.destroy()

    v.root.protocol("WM_DELETE_WINDOW", close)
    if setting("denoise") or setting("enhance"):
        warm_up_pool()
    threading.Thread(target=shot_manager, args=(cams, pad, emit, stop),
                     kwargs={"pureplay": pureplay}, daemon=True).start()
    if os.path.isdir(shots.SHOTS_DIR) and glob.glob(os.path.join(shots.SHOTS_DIR, "*", "meta.json")):
        v.try_load(latest_capture())
    pump()
    v.root.mainloop()
