"""`square_impact update`: replacing the executable, or leaving it alone when anything is off."""

import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import types
import unittest
import zipfile
from unittest import mock

import helpers  # noqa: F401  (puts this checkout on the path)

from square_impact import cli, common, device


class SelfUpdate(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.exe = os.path.join(tmp.name, cli.EXE_NAME)
        with open(self.exe, "w") as fh:
            fh.write("old")

    def update(self, tag="v99.0.0", name=None, url=None, digest=None, member=None, starts=True, force=False):
        z = io.BytesIO()
        with zipfile.ZipFile(z, "w") as f:
            f.writestr(member or cli.EXE_NAME, "new")
        asset = {"name": name or cli.RELEASE_ASSET, "size": len(z.getvalue()),
                 "browser_download_url": url or f"https://github.com/{cli.REPO}/releases/download/{tag}/x.zip",
                 "digest": digest or "sha256:" + hashlib.sha256(z.getvalue()).hexdigest()}
        release = {"tag_name": tag, "assets": [asset]}
        replies = [io.BytesIO(json.dumps(release).encode()), io.BytesIO(z.getvalue())]
        ran = types.SimpleNamespace(returncode=0 if starts else 1)
        with mock.patch.object(cli, "FROZEN", True), mock.patch.object(cli, "package_update", lambda: None), \
                mock.patch.object(sys, "executable", self.exe), \
                mock.patch("urllib.request.urlopen", side_effect=replies), \
                mock.patch.object(cli.subprocess, "run", return_value=ran), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            cli.self_update(force)
        return out.getvalue()

    def installed(self):
        with open(self.exe) as fh:
            return fh.read()

    def test_installs_a_verified_release(self):
        out = self.update()
        self.assertIn("SHA-256 verified", out)
        self.assertIn("updated to 99.0.0", out)
        self.assertEqual(self.installed(), "new")

    def test_current_version_is_left_alone_unless_forced(self):
        self.assertIn("already up to date", self.update(tag="v0.0.1"))
        self.assertEqual(self.installed(), "old")
        self.update(tag="v0.0.1", force=True)
        self.assertEqual(self.installed(), "new")

    def test_anything_wrong_leaves_the_old_one(self):
        for says, kw in (("SHA-256", {"digest": "sha256:" + "0" * 64}),
                         ("failed to start", {"starts": False}),
                         ("has no", {"name": "other.zip"}), ("isn't a version", {"tag": "nightly"}),
                         ("unexpected download URL", {"url": "https://evil.example/x.zip"}),
                         ("doesn't contain", {"member": "readme.txt"})):
            with self.subTest(says=says):
                with self.assertRaisesRegex(SystemExit, says):
                    self.update(**kw)
                self.assertEqual(self.installed(), "old")

    def test_source_checkout_points_to_git(self):
        with mock.patch.object(cli, "FROZEN", False), self.assertRaisesRegex(SystemExit, "git pull"):
            cli.self_update()


class FindingAdb(unittest.TestCase):
    def test_the_one_on_the_path_wins(self):
        with mock.patch.object(device, "FROZEN", False), \
                mock.patch.object(device.shutil, "which", return_value="/x/adb"):
            self.assertEqual(device.find_adb(), "/x/adb")

    def test_missing_says_how_to_install_it(self):
        with mock.patch.object(device, "FROZEN", False), \
                mock.patch.object(device.shutil, "which", return_value=None), \
                mock.patch.object(device.glob, "glob", return_value=[]), \
                self.assertRaisesRegex(SystemExit, "adb not found: install"):
            device.find_adb()

    def test_bundled_adb_is_unpacked_to_the_data_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "bundle", "adb"))
            with open(os.path.join(tmp, "bundle", "adb", common.ADB_NAME), "w") as fh:
                fh.write("adb")
            with mock.patch.object(device, "FROZEN", True), \
                    mock.patch.object(device.sys, "_MEIPASS", os.path.join(tmp, "bundle"), create=True), \
                    mock.patch.object(device, "data_dir", return_value=os.path.join(tmp, "data")):
                adb = device.find_adb()
            self.assertEqual(adb, os.path.join(tmp, "data", "adb", common.ADB_NAME))
            self.assertTrue(os.access(adb, os.X_OK))


class CarriageReturns(unittest.TestCase):
    def test_a_read_survives_the_line_endings_adb_adds(self):
        """adb on Windows and the device's terminal put a CR before every LF; pixels can be LFs too."""
        payload = bytes(range(256)) * 40
        for eol in ("\n", "\r\n", "\r\r\n"):
            code = ("import sys; out = sys.stdout.buffer; p = bytes(range(256)) * 40; "
                    f"out.write((b'noise\\n@@FRAMES@@\\n' + p).replace(b'\\n', {eol.encode()!r}))")
            with self.subTest(eol=eol), \
                    mock.patch.object(device, "adb_args", return_value=[sys.executable, "-c", code]):
                self.assertTrue(device.Stream("x", len(payload)).result()[1] == payload)

    def test_a_short_read_is_an_error(self):
        code = "print('@@FRAMES@@'); print('abc')"
        with mock.patch.object(device, "adb_args", return_value=[sys.executable, "-c", code]), \
                self.assertRaisesRegex(device.DeviceError, "short read"):
            device.Stream("x", 1000).result()


if __name__ == "__main__":
    unittest.main()
