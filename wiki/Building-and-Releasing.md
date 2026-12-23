# Building and releasing

How the executables are built and reach users. For the release steps themselves see
[CONTRIBUTING.md](https://github.com/moexx399/square_impact/blob/main/CONTRIBUTING.md#releasing-maintainers).

## In CI

`.github/workflows/build-exe.yml` runs on every push and pull request, building
on four GitHub runners with Python 3.13:

| Runner | Builds |
|---|---|
| `windows-latest` | `square_impact-windows.zip` |
| `macos-latest` (Apple Silicon) | `square_impact-macos-arm64.zip` |
| `macos-15-intel` | `square_impact-macos-x64.zip` |
| `ubuntu-22.04` | `square_impact-linux-x64.zip` (the oldest supported Ubuntu, so it runs on newer distributions too) |

Each one:

1. downloads Google's latest Android SDK platform-tools for its platform and
   takes `adb` (on Windows `adb.exe` with `AdbWinApi.dll` and `AdbWinUsbApi.dll`)
   and `NOTICE.txt`;
2. builds a one-file executable with PyInstaller, bundling those files and
   numpy (on Windows with the icon, drawn by `logo_ico()` in
   `square_impact/imaging.py`);
3. smoke-tests it with `square_impact version`, which runs the bundled adb and
   needs no device, and fails the build unless it reports numpy in use;
4. packages its zip (executable, README, LICENSE, CHANGELOG, adb license notice).
   Version tags and manual runs also upload it as a workflow artifact, kept for
   1 day; for a test build of a branch, run `build-exe` by hand from the Actions tab.

On a version tag (`git tag v0.1.0 && git push --tags`), a final job checks the
tag matches `VERSION` and publishes all four zips as one GitHub Release. The zip
names are what `square_impact update` looks for (`release_platform()`).

## Homebrew tap

After publishing a release, the workflow's `homebrew` job writes the formula
for it with `packaging/homebrew/formula.py` (the macOS and Linux zips' URLs and
SHA-256 checksums) and pushes it to the tap repository as
`Formula/square_impact.rb`, so `brew upgrade` finds the new version. One-time
setup:

1. Create a public GitHub repository named **`homebrew-tap`** under the same
   account (`moexx399/homebrew-tap`; Homebrew drops the `homebrew-` prefix, so
   users type `moexx399/tap`). To use another name, set a repository variable
   `HOMEBREW_TAP` to `owner/repo`.
2. Create a fine-grained personal access token with **Contents: read and
   write** on that repository only.
3. In this repository, add it as an Actions secret named
   **`HOMEBREW_TAP_TOKEN`** (Settings → Secrets and variables → Actions).

Until the secret exists, the job still writes the formula and attaches it to
the run as the `homebrew-formula` artifact, with a warning, and the release
itself is unaffected. To write one by hand from a release's zips:

```bash
python packaging/homebrew/formula.py --version 1.2.3 --tag 1.2.3 --dist DIR
```

## Scoop bucket

[moexx399/scoop-bucket](https://github.com/moexx399/scoop-bucket) holds the
Scoop manifest for the Windows zip (`bucket/square_impact.json`). It updates
itself: its `square_impact update` workflow checks this repository's latest
release every 4 hours, and on a new one rewrites the manifest's version, URL
and SHA-256, commits it, and install-tests it with Scoop on Windows (checking
the version, numpy, and that shots and settings are in `%LOCALAPPDATA%`). Run
that workflow by hand from the bucket's Actions tab to pick up a release at
once. Nothing in this repository needs to change for a release.


## Building locally

Do the same as the workflow by hand:

```bash
pip install pyinstaller numpy
mkdir adb   # copy adb (Windows: adb.exe, AdbWinApi.dll, AdbWinUsbApi.dll) and NOTICE.txt from platform-tools into it
python -c "from square_impact.imaging import logo_ico; open('square_impact.ico', 'wb').write(logo_ico())"   # Windows only
pyinstaller --onefile --console --name square_impact --icon square_impact.ico --add-data "adb:adb" --add-data "square_impact/pages:square_impact/pages" square_impact.py
```

(Leave out `--icon square_impact.ico` on macOS and Linux.)

adb is part of the Android SDK platform-tools (Apache 2.0). Its license notice
ships in the release zip as `adb-NOTICE.txt`.
