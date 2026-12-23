# Troubleshooting

Start with `square_impact status`: it lists the boards it can see and their latest shots.

## It says "waiting for the Omni"

adb doesn't see a camera board.

- Check that the USB cable is in one of the Omni's **camera** ports, and that the Omni is on.
  On Windows it shows up as `Tina ADB` in Device Manager.
- **Linux:** adb needs permission to open the device. Add the
  [udev rule](Installation.md#first-run), then unplug and replug the Omni.
- Another program may be holding adb with a different version. Close other Android tools,
  then run `adb kill-server` and try again.

## Shots are ignored: "no ball in view"

The Omni reported an event but square_impact found no resting ball in the frames. The message
gives the contrast it measured and the threshold. A ball normally scores 70-92 and an empty
floor about 16. In a bright room, lower `min_ball_contrast` on the [settings page](Settings.md).

## Nothing shows in OBS

- Start square_impact **before** OBS, or refresh the Browser Source: OBS's own error page
  never retries.
- Open `http://localhost:8765/replay` in a browser. If the last shot plays there, the problem
  is in OBS's source settings (URL and size).
- The page is transparent when idle. That's normal between shots.

## "port 8765 is in use"

Another square_impact is running. Stop it, or choose another port with `--port` or the `port`
setting, and change the URL in OBS to match.

## The replay is slow to appear

- 3 to 4 seconds after the shot is normal: most of it is reading frames over USB.
- Run only one capture (`obs`, `live`, `shot`) at a time.
- With both boards connected, a clip can wait up to `pair_window` seconds (8 by default) for
  the other board.
- `square_impact version` should say `image processing: numpy`.

## "no data from the Omni" or "short read"

A read stalled or was cut short, and that shot is lost. Capture carries on with the next one.
If it keeps happening, try another USB port or cable, connect without a hub, or lower
`adb_sessions`.

## "missing from /tmp/sqocam.cfg" or "unsupported frame layout"

Right after the Omni starts this can appear briefly, and square_impact tries again. If it stays,
a firmware update may have changed something square_impact relies on. Please
[open an issue](https://github.com/moexx399/square_impact/issues/new/choose) with the output of
`square_impact status`.

## Pureplay: "not reachable" or "refused"

See [Pureplay mode](Pureplay-Mode.md). `square_impact pureplay` checks the link by itself.

## Known limits

- **macOS and Linux builds are new** and haven't been tried against an Omni
  yet. Windows is where square_impact was developed. They're built and
  smoke-tested on every push, but if you hit a problem on a Mac or Linux
  machine, please open an issue.

- Developed and tested with **soft putts and chips indoors**. Full-speed swings,
  where the ball leaves the frame within a few frames, haven't been tried.
- The spin board's burst position comes from a handful of shots (44–51 frames
  before the stop). If it moves outside the 64-frame window on some shots, the
  close-up will be cut short; `R2_LIT_BEFORE_NEWEST` / `R2_WINDOW` in
  `square_impact/capture.py` adjust it.
- Contact detection assumes the ball starts at rest and visible to the launch camera
  in use.
- Depends on sqocam's log messages and memory layout. A firmware update may
  break it. `status`, `sample` and `grab` are the tools for re-checking.

Found something else? [Open an issue](https://github.com/moexx399/square_impact/issues/new/choose).
