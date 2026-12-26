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
   7 days (tags) or 1 day; for a test build of a branch, run `build-exe` by hand
   from the Actions tab.

On a version tag (`v1.2.3`), the build also checks the tag matches `VERSION`, and
a final `publish` job waits for approval of the `release` environment. It then
writes `checksums.txt` from the SHA-256 each build job reported, checks the zips
against it, attests all five files and publishes them as one GitHub Release. The
zip names are what `square_impact update` looks for (`release_platform()`).

The four zips are about 120 MB together. If GitHub says the artifact storage
quota has been hit, nothing is published: delete old artifacts, wait for GitHub to
update the usage (it can take hours), then re-run the failed jobs.

To check that a download was built by this repository's release workflow
(releases after v0.19.1):

```bash
gh attestation verify square_impact-windows.zip -R moexx399/square_impact
```

## Homebrew and Scoop

[homebrew-tap](https://github.com/moexx399/homebrew-tap) and
[scoop-bucket](https://github.com/moexx399/scoop-bucket) check for new releases
every few hours, test them and update themselves, so this repository needs no
token for them. To update them right away, run their update workflow from the
Actions tab. They expect the current zip names, `checksums.txt`, and attestations
made by `build-exe.yml`, so renaming any of these means changing them too. The
formula and the manifest are edited in those repositories.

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
