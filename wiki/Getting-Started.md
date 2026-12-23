# Getting started

First [install square_impact](Installation.md). The commands below are for running from
source; with the executable, type `square_impact` instead of `python square_impact.py`.

1. Connect one or both of the Omni's camera USB ports to the PC. Each shows up
   as `Tina ADB` in Device Manager:

   | Plugged in | You get |
   |---|---|
   | **Launch** port (board `r1`) | the swing: club coming in, contact, ball leaving (500 fps) |
   | **Spin** port (board `r2`) | a sharp, strobe-lit close-up of the ball leaving the club (250 fps, ~10 frames) |
   | **Both** | one clip: the launch camera's swing, then the spin camera's close-up |

   square_impact checks every few seconds, so you can plug and unplug cables
   while it's running. Check what it sees with:
   ```bash
   python square_impact.py status
   ```
2. Pick how you want to watch:

   **OBS overlay.** Each shot pops up, plays twice, then disappears:
   ```bash
   python square_impact.py obs
   ```
   In OBS add a **Browser Source** with URL `http://localhost:8765/` and size
   **640×192** (or any 10:3 size). Both cameras are shown through a 640×192
   window **centred on the ball** where it sits at the start of the clip, which
   then holds still while the club and ball move through it (see [Image quality](Image-Quality.md)).
   Open `http://localhost:8765/replay` in any browser to re-show the last shot
   while you position it.

   **Desktop viewer.** Stays open and loads every new shot:
   ```bash
   python square_impact.py live
   ```

3. Hit a ball. The clip shows up about 3–4 seconds later.

Run only one capture at a time (`obs`, `live`, `shot`, ...). Two compete for
the same USB bandwidth and can miss the window before the cameras restart.

`obs` and `live` are meant to stay running for a whole session. If the Omni
sleeps, reboots, or its USB cable is unplugged they show *waiting for the Omni*
and pick up again once it's back. If the Omni's log goes silent for 40 s, they
reconnect on their own.

Next: [OBS overlay](OBS-Overlay.md) · [Desktop viewer](Desktop-Viewer.md) · [Settings](Settings.md) · [Troubleshooting](Troubleshooting.md)
