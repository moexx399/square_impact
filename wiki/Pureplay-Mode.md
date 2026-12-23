# Pureplay mode

If you play in [Pureplay](https://github.com/PureplayGolf/Pureplay-Accessory),
square_impact can follow the round through Pureplay's Accessory API and tag each
replay with **who hit it, the hole, the shot number and the club**, then the
**result** once the ball is at rest (where it finished, carry, total, distance
to the pin).

1. In Pureplay, open **Settings > Accessories** and set **Allow apps from** to
   **This PC** (or **Your network** if Pureplay runs on another PC; then set
   `pureplay_host` to that PC's address).
2. Turn on **Pureplay mode** on the [settings page](Settings.md), or add
   `--pureplay` to `obs`, `live` or `shot`.
3. The first time, Pureplay asks you to approve **square_impact**. Approve it
   once; the pairing token is saved (`pureplay.json` in the per-user data folder,
   e.g. `%LOCALAPPDATA%\square_impact` on Windows) and later runs connect without
   asking.

Check the link before a session with `square_impact pureplay`: it pairs and
prints Pureplay's events as they happen.

- **Matching.** Pureplay doesn't know about the Omni's cameras, so each capture is
  matched to the Pureplay shot launched closest in time to the Omni logging it
  (within `pureplay_match_window`, 8 s by default), with ball speed as a
  tie-breaker. Captures with no match still show, just without the card.
- **On the overlay** (`pp_card`, on by default) the replay shows
  *Joe · Hole 7 · Shot 2 · 7 Iron* in the top-left corner. When Pureplay
  reports the result, a card such as *Green · carry 151 yd · total 159 yd ·
  7 ft to the pin* shows for `pp_result` ms (6 s), even if the replay has already
  hidden. Mulligans are marked on the card.
- **Saved shots** are named after the Pureplay shot
  (`…_shot_r1+r2_H7S2_Joe`) and their `meta.json` has a `pureplay` block with
  the player, hole, stroke, club, Pureplay's launch numbers and the result. The
  desktop viewers show the same line under the frame.
- **Read-only.** square_impact never sends Pureplay a command: it can't change
  aim or club, whatever access it's granted. If you remove it in Pureplay's
  Settings > Accessories, it asks to pair again; if you deny it, it stops asking
  until you restart it.
- Run it on the PC that's **hosting** the round. On a PC that joined someone
  else's round, Pureplay doesn't publish shots, so nothing gets tagged.
