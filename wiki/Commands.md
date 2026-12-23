# Commands

```text
python square_impact.py obs   [--port 8765]        OBS overlay server (headless)
python square_impact.py live                       desktop viewer, re-arms after every shot
python square_impact.py shot                       capture the next shot once, then view it
python square_impact.py view  [DIR]                view a saved clip (default: newest)
python square_impact.py status                     board, frame layout, recent detections

python square_impact.py grab  [--shot]             every buffer in the ring (slow; for digging)
python square_impact.py sample [N] [--shot] [--range A:B]   every Nth buffer + contact sheet
python square_impact.py impact [DIR]               find impact in a full-ring capture
python square_impact.py settings                   open the settings page (saves square_impact.json)
python square_impact.py pureplay                   pair with Pureplay and print its events (link check)
python square_impact.py version                    version, update check, and the adb in use
square_impact update [--force]                     replace the executable with the latest release

common options:
  --cam top|bottom|both   which camera (default: bottom for obs/live/shot)
  --crop ball|follow|left|right|full
                          what the overlay and viewers show (default ball: a 640x192
                          window centred on the ball at the start of the clip, then
                          held still; follow: the same window panning with the
                          ball; saved clips always keep the full frame)
  --denoise, --no-denoise average the launch camera's sensor grain out, or don't
                          (off by default)
  --no-enhance            show the launch camera's frames at their captured
                          brightness (by default shadows are lifted and edges
                          sharpened)
  --board r1|r2           grab/sample: which board when both are connected
  --trim-front FRACTION   drop the start of each clip, where the club is still on
                          its way in (default 0.2 = first 12 of 61 frames; 0 shows all)
  --trim-back FRACTION    drop the end of each clip, where the ball is rolling away
                          (default 0.2 = last 12 frames). With both defaults a clip
                          is 37 frames: contact ±18 frames (±36 ms)
  --pad N                 frames kept before and after contact (default 30)
  --pureplay              obs/live/shot: Pureplay mode (see the Pureplay mode page)
  --pureplay-host HOST    the PC running Pureplay (default 127.0.0.1)
  --no-update-check       skip the check for a newer release (exe only)
  --no-view               shot/grab/sample/impact: don't open the viewer afterwards
```

See also: [Desktop viewer](Desktop-Viewer.md) for its keys, [Settings](Settings.md) for
everything that can be saved, [Installation](Installation.md#updates) for updating.
