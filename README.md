<img src="docs/logo.png" alt="square_impact logo" width="96" align="right">

# square_impact

[![ci](https://github.com/moexx399/square_impact/actions/workflows/ci.yml/badge.svg)](https://github.com/moexx399/square_impact/actions/workflows/ci.yml)
[![build-exe](https://github.com/moexx399/square_impact/actions/workflows/build-exe.yml/badge.svg)](https://github.com/moexx399/square_impact/actions/workflows/build-exe.yml)
[![release](https://img.shields.io/github/v/release/moexx399/square_impact?include_prereleases)](https://github.com/moexx399/square_impact/releases)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)
![platforms: windows | macos | linux](https://img.shields.io/badge/platforms-windows%20%7C%20macos%20%7C%20linux-lightgrey)

**Instant high-speed replays from the Square Omni launch monitor's own cameras.**

The Square Omni films every shot at ~500 fps with two internal cameras, but it
never shows you that footage. square_impact pulls the frames around impact
straight out of the camera board's memory over USB, a few seconds after each
shot, and shows them as a slow-motion clip. You can watch it in a desktop
viewer or as a pop-up overlay in OBS.

<p align="center">
  <img src="docs/demo.gif" alt="Slow-motion replay of a pitch shot from the Square Omni's launch camera: the club comes in, strikes the ball, and the ball flies off to the right" width="640">
  <br>
  <sub>A real pitch, exactly as the overlay shows it: 37 frames from the Omni's
  launch camera at 500 fps (74 ms of real time), slowed down about 17×, pausing
  on the moment of contact. The Omni measured it at 17.7 m/s ball speed, 38.7°
  launch and 4,620 rpm of spin.</sub>
</p>

> **Use at your own risk. This software comes with no warranty of any kind.**
> It's unofficial and not affiliated with or endorsed by Square. It reads the
> device through its debug interface and **never writes anything to it** (see
> [Read-only by design](wiki/How-It-Works.md#read-only-by-design)), but it still talks to the
> hardware in ways Square doesn't support, and a firmware update could change
> any of the internals it relies on. See [Disclaimer](#disclaimer) and
> [License](#license).

## Install

| | |
|---|---|
| **Windows** ([Scoop](https://scoop.sh)) | `scoop bucket add moexx399 https://github.com/moexx399/scoop-bucket`<br>`scoop install moexx399/square_impact` |
| **macOS, Linux** ([Homebrew](https://brew.sh)) | `brew install moexx399/tap/square_impact` |
| **Download** | [Latest release](https://github.com/moexx399/square_impact/releases/latest): one executable with everything it needs, `adb` included |
| **From source** | Python 3.10+ and `adb`; nothing to `pip install` (numpy is optional, for speed) |

On Linux, and for downloads on macOS, there's one more step before the first run: see
[Installation](wiki/Installation.md#first-run).

## Quick start

1. Connect the Omni's **launch** camera port, **spin** camera port, or both, to your PC by USB.
   `square_impact status` shows what it sees.
2. Start one of these and leave it running:
   - `square_impact obs`: an overlay for OBS. Add a **Browser Source** with URL
     `http://localhost:8765/`, size **640×192**.
   - `square_impact live`: a desktop viewer.
3. Hit a ball. The replay shows up about 3–4 seconds later.

Change anything at <http://localhost:8765/settings> while it's running, with a live preview on
your saved shots. From source, type `python square_impact.py` instead of `square_impact`.

## Documentation

| Using it | Under the hood |
|---|---|
| [Getting started](wiki/Getting-Started.md) | [How it works](wiki/How-It-Works.md) |
| [OBS overlay](wiki/OBS-Overlay.md) · [Desktop viewer](wiki/Desktop-Viewer.md) | [Device notes](docs/DEVICE_NOTES.md): the Omni's internals |
| [Settings](wiki/Settings.md) · [Commands](wiki/Commands.md) | [Building and releasing](wiki/Building-and-Releasing.md) |
| [Pureplay mode](wiki/Pureplay-Mode.md): tag replays with the round | [Contributing](CONTRIBUTING.md) |
| [Image quality](wiki/Image-Quality.md) · [Output files](wiki/Output-Files.md) | [Changelog](CHANGELOG.md) |
| [Troubleshooting](wiki/Troubleshooting.md) and known limits | [Security policy](SECURITY.md) |

## Status

Developed and tested on Windows with soft putts and chips indoors. The macOS and Linux builds
pass their tests but **haven't been tried with a real Omni yet**, and neither have full-speed
swings. Reports and shot captures from other setups are the most useful thing you can
[contribute](CONTRIBUTING.md).

## Disclaimer

This software is provided **"as is", without warranty of any kind**, express or
implied. **You use it entirely at your own risk.** The authors are not
responsible for any damage to your Square Omni or other equipment, loss of
data, voided warranties, missed or incorrect shot data, or any other problem
that comes from using it.

square_impact is an independent project. It is not made, supported, or endorsed
by Square or its manufacturer, and "Square" and "Omni" are used only to say which
device it works with. It accesses the device through a debug interface that
isn't intended for end users. Using it may go against the device's terms of use
or affect its warranty, so check before you use it.

## License

Released under the [MIT License](LICENSE). You're free to use, copy, modify, and
share it, including commercially, as long as the copyright and license notice
are kept. The license includes the full no-warranty terms.

The bundled `adb` in the exe is part of the Android SDK platform-tools, licensed
separately under the Apache License 2.0. Its notice ships as `adb-NOTICE.txt`.
