# Installation

## macOS and Linux: Homebrew

```bash
brew install moexx399/tap/square_impact
```

Homebrew installs the right build for your computer, and `brew upgrade` keeps it
up to date (`square_impact update` points you there). Shots and settings are kept
in your user data folder (`~/Library/Application Support/square_impact` on
macOS, `~/.local/share/square_impact` on Linux) rather than next to the program.
Homebrew downloads aren't blocked by macOS's Gatekeeper; on Linux, add the
[udev rule](#first-run) below.

## Windows: Scoop

```powershell
scoop bucket add moexx399 https://github.com/moexx399/scoop-bucket
scoop install moexx399/square_impact
```

Scoop puts `square_impact` on your PATH, and `scoop update square_impact` keeps
it up to date (`square_impact update` points you there; the bucket picks up each
new release within a few hours). Shots and settings are kept in
`%LOCALAPPDATA%\square_impact` rather than next to the program, so they carry
over from one version to the next.

## Download

Get the zip for your computer from the
[latest release](https://github.com/moexx399/square_impact/releases/latest). Each contains a single executable
with `adb` built in, so no Python or Android tools are needed:

| Computer | Download | Run it as |
|---|---|---|
| Windows | `square_impact-windows.zip` | `square_impact.exe` |
| Mac with Apple Silicon (M1 and later) | `square_impact-macos-arm64.zip` | `./square_impact` |
| Mac with an Intel processor | `square_impact-macos-x64.zip` | `./square_impact` |
| Linux (x86-64) | `square_impact-linux-x64.zip` | `./square_impact` |

Use it like the [commands](Commands.md), replacing `python square_impact.py` with
the executable. Shots are saved in a `shots` folder next to it. The bundled adb
is unpacked once to a per-user folder: `%LOCALAPPDATA%\square_impact\adb` on
Windows, `~/Library/Application Support/square_impact/adb` on macOS,
`~/.local/share/square_impact/adb` on Linux.

## First run

Homebrew users on macOS and Scoop users can skip this.

- **macOS:** the executable isn't signed by Apple, so macOS blocks it
  ("cannot be opened because the developer cannot be verified"). Allow it once
  in **System Settings → Privacy & Security → Open Anyway**, or clear the
  download flag in Terminal: `xattr -d com.apple.quarantine square_impact`.
- **Linux:** adb needs permission to open the Omni's USB device
  without root. Add a udev rule for the camera boards (USB ID `18d1:d002`),
  then unplug and replug the Omni:
  ```bash
  echo 'SUBSYSTEM=="usb", ATTR{idVendor}=="18d1", ATTR{idProduct}=="d002", MODE="0660", TAG+="uaccess"' | sudo tee /etc/udev/rules.d/51-square-omni.rules
  sudo udevadm control --reload-rules
  ```

## From source

Python 3.10+ (standard library only, nothing to `pip install`;
on Linux the viewers need Tk, e.g. `apt install python3-tk`) and `adb`.
Optionally `pip install numpy` (the executables include it): replays and
settings previews then render about 5-10x faster, with identical pictures
(`square_impact version` shows which is in use). `adb`:
`winget install Google.PlatformTools` on Windows, `brew install
android-platform-tools` on macOS, `apt install adb` (or your distribution's
package) on Linux.


## Updates

When it starts, **the downloaded executable** checks GitHub for a newer release in the background
and, if there is one, prints a line under the banner:

```text
  ⬆ Update available: 0.2.0 -> 0.3.0   run 'square_impact.exe update' or see https://github.com/...
```

The check never delays startup. It asks GitHub at most once a day (cached in
`update_check.json` in the per-user data folder) and stays silent if you're
offline. The request goes to `api.github.com` and contains only the app name and
version. To turn it off, use `--no-update-check` or set
`SQUARE_IMPACT_NO_UPDATE_CHECK=1`. Running from source doesn't check (use
`git pull`), but `version` always does a fresh check.

To install an update, close square_impact and run:

```bash
square_impact update
```

(`square_impact.exe update` on Windows. Homebrew and Scoop installs update with
`brew upgrade square_impact` and `scoop update square_impact` instead.) It downloads the zip for your platform
(`square_impact-windows.zip`, `-macos-arm64`, `-macos-x64` or `-linux-x64`) from
the latest GitHub release, verifies its SHA-256 against the digest GitHub
publishes (refusing a release without one), test-runs the new executable, then swaps it in. On Windows the old exe
is kept as `square_impact.exe.old` until the next start, and the swap rolls back
if anything fails; macOS and Linux replace the file in one step. `--force`
reinstalls the latest release even if you already have it.
