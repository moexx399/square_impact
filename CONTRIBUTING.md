# Contributing to square_impact

Thanks for helping! Bug reports, shot captures from setups we haven't seen,
fixes, and features are all welcome. By taking part you agree to follow the
[Code of Conduct](CODE_OF_CONDUCT.md).

## Ground rules

These rules aren't negotiable. Pull requests that break them can't be merged.

1. **Never write to the Omni.** square_impact only *reads* from the device:
   `/dev/mem`, `/tmp/sqocam.cfg` and `/var/log/messages`. No `adb push`, no files
   in `/tmp`, no redirects (`>`), no `rm`/`mv`/`mount`/`setprop`, no killing or
   restarting sqocam, no config changes. The only exceptions are `stty -opost` on
   our own temporary adb session terminal, and the log follower stopping or
   checking the `tail` it started itself (`kill $tp`, `kill -0 $tp`).
   `tests/test_device.py` has a guard test for the generated device commands.
   If you add a new device command, add it to that test.
2. **Standard library, plus numpy for speed.** The one allowed runtime
   dependency is numpy, and only to speed up image processing: the executables
   bundle it, and every numpy path keeps a pure-Python twin that gives the same
   bytes (tests compare them), so running from source with a bare Python still
   works. Anything else stays standard library. Dev tools (ruff, PyInstaller)
   are fine.
3. **Keep work off the Omni.** Parse logs and process images on the PC. The
   Omni should only run the one log follower and plain `dd` reads of the
   buffers a shot needs.

## Getting set up

```bash
git clone https://github.com/moexx399/square_impact
cd square_impact
python -m unittest discover -s tests          # offline tests, no device needed
pip install -r requirements-dev.txt numpy     # the tools CI uses
ruff check .                                  # lint
pyright                                       # types
coverage run -m unittest discover -s tests && coverage report   # CI wants 85% on Linux
```

To run it against hardware you need Python 3.10+, `adb` (Windows:
`winget install Google.PlatformTools`; macOS: `brew install android-platform-tools`;
Linux: your distribution's `adb` package plus the
[udev rule](wiki/Installation.md#first-run)) and a
Square Omni connected by USB. Start with `python square_impact.py status`.
Windows is where it's been tested most; reports from macOS and Linux are
especially welcome.

You'll also want [changie](https://changie.dev) for changelog entries:
`winget install miniscruff.changie` (or `brew install changie`, or
`go install github.com/miniscruff/changie@latest`).

## Code layout

The code is the `square_impact` package; `square_impact.py` at the top only
starts it (so `python square_impact.py obs` works from a checkout, as does
`python -m square_impact obs`), and is the entry script the executable is
built from.

| Module | What's in it |
|---|---|
| `device.py` | adb, the read-only device commands, reading frame buffers, following the Omni's log |
| `capture.py` | shot capture: the frames around each shot, contact, pairing the two boards |
| `imaging.py` | ball and contact detection, the display pipeline (denoise, enhance, crop), PNG output, the logo |
| `shots.py` | shot folders: save, load, prune, `meta.json` |
| `viewer.py` | the Tk viewer (`view`, `live`) |
| `web.py` | the local web server: OBS overlay, settings page, preview |
| `pages/` | the overlay and settings pages (HTML/JS) |
| `pureplay.py` | Pureplay mode |
| `settings.py` | setting definitions and `square_impact.json` |
| `cli.py` | command line, banner, update check, self-update |
| `common.py` | platform, data folders, terminal colour |

Globals that change at run time (every capture/overlay setting's, the adb in use, `SHOTS_DIR`,
`CONFIG_PATH`) are read from other modules as `module.NAME`, never imported
with `from .module import NAME`, which would copy the value once at import.
In tests, patch a name in the module that *uses* it.

## Working without an Omni

Most of the code can be developed and tested offline:

- **Image logic** (contact detection, ball tracking, ring seam): the tests
  synthesise frames (`tests/helpers.py`). Add a case to `tests/test_detection.py`
  that reproduces the situation.
- **Anything that talks to the Omni:** `tests/fake_omni.py` (Linux) stands in for
  adb and the boards. It runs the real device commands against a fake memory
  image and log, so `tests/test_end_to_end.py` covers a shot from log line to
  saved clip. It behaves as DEVICE_NOTES says the Omni does; it can't tell you
  what a new firmware does.
- **Viewer and OBS overlay:** `python square_impact.py view <shot folder>` opens any
  saved capture. For the overlay, a captured shot folder is enough to drive it
  through `/replay`.
- **Real captures:** if you have an Omni, shot folders (`shots/...`) attached to
  issues are the most valuable thing you can contribute. Please zip the whole
  folder.

## Making a change

1. **Open an issue first** for anything bigger than a small fix, so we can agree
   on the approach.
2. Create a branch, make the change, and add tests for logic that can run offline.
3. **Add a changelog entry:**
   ```bash
   changie new
   ```
   Pick the kind (Added, Changed, Deprecated, Removed, Fixed, Security) and write
   one line from a *user's* point of view. This creates a small file in
   `.changes/unreleased/`. Commit it with your change. CI checks for it on pull
   requests. Docs- or CI-only PRs can use the `skip-changelog` label instead.
4. Run the tests and `ruff check .`.
5. Open a pull request and fill in the template. Say how you tested it,
   especially whether it was on a real Omni and which board.

### Tests

One file per topic in `tests/`. To run one:
`python -m unittest discover -s tests -p test_capture.py`. A bug fix comes with a
test that fails without it.

### Documentation

The README is the short version; everything else is in `wiki/`, which is
published to the GitHub wiki when it changes on `main` (don't edit the wiki
itself: it's overwritten). Link pages as `Page.md`. After changing a setting, run
`python docs/make_settings_table.py`. `tests/test_docs.py` checks the links, the
settings table, and that every command and option is documented.

### Code style

- Match the surrounding code: small functions, comments that explain *why*
  (device quirks, timing), not what.
- Line length 110. `ruff check .` and `pyright` must pass.
- Trouble with the device raises `device.DeviceError` with a message a user can act
  on. Capture reports it and carries on: one bad shot never ends a session.
- Anything a user might want to tune belongs in `SETTINGS` in `square_impact/settings.py`
  (key, group, type, default, limits, help text, when it takes effect). It then
  shows up on the settings page and can be set in `square_impact.json`
  automatically. Its global lives in the module that uses it (see Code layout).
  Read the setting where it's used, not as a default argument,
  and pass it explicitly to worker processes: they don't see the main process's
  settings.
- Display and Image tuning settings (the ones the settings page previews) have
  no global: they're fields of `imaging.RenderSettings`. Each render takes one
  with `settings.render_settings()` when it starts and passes it down, so a
  preview's unsaved values never reach another render. A new display setting
  needs a `SETTINGS` entry without an attr plus a `RenderSettings` field of the
  same name and default (a test checks).
- Device facts (memory addresses, log lines, timings) are documented in
  [docs/DEVICE_NOTES.md](docs/DEVICE_NOTES.md). Update it if you find out
  something new.

## Releasing (maintainers)

The version lives in `square_impact/__init__.py` (`VERSION`) and `pyproject.toml`.
changie updates both.

`main` only takes pull requests with green CI, so a release starts as one. From
an up-to-date `main`:

```bash
git switch main && git pull --ff-only
version=$(changie next auto)   # or: version=v1.2.3
git switch -c "release/$version"
changie batch "$version"   # collects .changes/unreleased into .changes/vX.Y.Z.md, bumps VERSION
changie merge              # regenerates CHANGELOG.md
git add .changes CHANGELOG.md square_impact/__init__.py pyproject.toml
git commit -m "Release $version"
git push -u origin "release/$version"
gh pr create --base main --fill
```

The `release/` branch name exempts the PR from the changelog check. Wait for CI,
then merge the PR, before any other PR: changes merged in between would be
released without being in the notes. Then find the merge commit on `main`:

```bash
version=v1.2.3   # the version you just merged
commit=$(gh pr view "release/$version" --json mergeCommit --jq .mergeCommit.oid)
git fetch origin main
gh run list --commit "$commit"
```

Once CI is green on that commit, tag it and push only the tag:

```bash
git tag -a "$version" -m "$version" "$commit"
git push origin "$version"
```

Never tag the commit on the release branch or an older commit.

Tags need the leading `v`. Pushing one runs `.github/workflows/build-exe.yml`, which
checks that the tagged commit is on `main` and that the tag matches `VERSION`. If either
check fails, release a new version, because tags can't be moved or deleted. Otherwise
it builds the Windows, macOS and Linux executables, then waits for approval of the
`release` environment (open the run in the Actions tab and choose **Review
deployments**). Once approved, it attests the files and publishes a GitHub Release
using `.changes/vX.Y.Z.md` as the notes.

Approve within 7 days: the built files are deleted after that, and the run needs
**Re-run all jobs**. If a job fails, re-run the failed jobs. That is safe at any point:
nothing is public until the last step, and a published release is left alone. Published
releases can't be changed, so fix a bad one with a new version.

While the project is `0.x`, breaking changes bump the minor version. See
`.changie.yaml`.
