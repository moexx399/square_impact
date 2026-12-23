# OBS overlay

Run `square_impact obs`, then add a **Browser Source** in OBS with URL
`http://localhost:8765/` and size **640×192** (or any 10:3 size).

## Options

Set these on the [settings page](Settings.md), or per Browser Source in its URL, e.g. `http://localhost:8765/?gain=1.5&info=1`:

| Option  | Default | Meaning |
|---------|---------|---------|
| `fps`   | 30      | Launch-camera playback speed. A 37-frame clip at 30 fps is ~1.2 s, about 1/17 real time |
| `fps2`  | 10      | Spin-camera close-up playback speed (it's only ~10 frames, so it plays slower) |
| `loops` | 2       | How many times the clip plays before hiding |
| `gap`   | 250     | Pause between plays (ms) |
| `fade`  | 300     | Fade in/out time (ms) |
| `gain`  | 1       | Brightness boost. The raw frames are dark; 1.5–2 usually looks better |
| `info`  | off     | `info=1` shows the Omni's own numbers (ball speed, launch, direction, spin) |
| `hold`  | 700     | Freeze on the impact frame this long (ms), on each camera; `0` for no freeze |
| `pp_card` | on    | [Pureplay mode](Pureplay-Mode.md): `pp_card=1` shows who hit the shot, hole, shot number and club |
| `pp_result` | 6000 | Pureplay mode: how long the shot's result shows (ms); `0` to never show it |

The page is transparent while idle. Reloading it in OBS doesn't replay old shots.
If a new shot arrives mid-playback, it replaces the current one.

## Good to know

**Start square_impact before OBS.** If OBS loads the Browser Source while
square_impact isn't running yet, OBS shows its own connection-error page, which
never retries: the replay stays blank until you refresh the source. If a script
starts both, start `square_impact obs` first and wait until something is
listening on port 8765. Once the page has loaded, it looks after itself: if
square_impact restarts or updates while OBS stays open, the page reconnects
within a few seconds and the next shot plays.

**Impact snapshot.** `http://localhost:8765/impact.png` always serves a still of
the latest shot's moment of impact (see [Output files](Output-Files.md)). Use it in a second
Browser Source if you want the still on screen next to the replay.
