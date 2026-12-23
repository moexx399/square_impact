"""Versions, installers, platforms and the package's structure."""

import dataclasses
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest


import square_impact as si
from square_impact import capture, cli, common, device, imaging, pureplay, settings, shots, web


class Release(unittest.TestCase):
    def test_version_matches_pyproject_and_changie_can_stamp_it(self):
        """`changie batch` writes the version into both files by pattern; a line
        it can't match is silently skipped (0.14.0 shipped tagged with VERSION
        still 0.12.1 that way), and the release build refuses a mismatch."""
        root = os.path.join(os.path.dirname(__file__), "..")
        with open(os.path.join(root, "pyproject.toml"), encoding="utf-8") as fh:
            project = re.search(r'^version = "(.*)"$', fh.read(), re.M)
        with open(os.path.join(root, "square_impact", "__init__.py"), encoding="utf-8") as fh:
            code = re.search(r'^VERSION = "(.*)"$', fh.read(), re.M)
        self.assertTrue(code, 'square_impact/__init__.py needs a line exactly like VERSION = "1.2.3"')
        self.assertTrue(project, 'pyproject.toml needs a line exactly like version = "1.2.3"')
        self.assertEqual(code[1], si.VERSION)
        self.assertEqual(project[1], si.VERSION)


class Homebrew(unittest.TestCase):
    def formula_module(self):
        import importlib.util
        path = os.path.join(os.path.dirname(__file__), "..", "packaging", "homebrew", "formula.py")
        spec = importlib.util.spec_from_file_location("formula", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_formula_points_at_this_releases_zips(self):
        f = self.formula_module()
        shas = {"macos_arm": "a" * 64, "macos_intel": "b" * 64, "linux_intel": "c" * 64}
        rb = f.formula("v1.2.3", "v1.2.3", shas)
        self.assertIn('version "1.2.3"', rb)
        base = "https://github.com/moexx399/square_impact/releases/download/v1.2.3/"
        for key, zip_name in f.ZIPS.items():
            self.assertIn(f'url "{base}{zip_name}"\n      sha256 "{shas[key]}"', rb)
        self.assertIn('bin.install "square_impact"', rb)
        body = re.sub(r"<<~EOS\n.*?\n\s*EOS\n", "\n", rb, flags=re.S)   # Ruby outside the heredocs
        code = [ln.strip() for ln in body.splitlines()]
        opens = sum(ln.startswith(("class ", "def ", "if ")) or ln.endswith(" do") for ln in code)
        self.assertEqual(opens, sum(ln == "end" for ln in code))   # every block is closed
        with self.assertRaises(ValueError):
            f.formula("1.2.3", "1.2.3", {"macos_arm": "a" * 64})

    def test_formula_zips_are_the_ones_the_pipeline_builds(self):
        f = self.formula_module()
        self.assertEqual(set(f.ZIPS.values()),
                         {"square_impact-macos-arm64.zip", "square_impact-macos-x64.zip",
                          "square_impact-linux-x64.zip"})
        self.assertEqual(f.REPO, cli.REPO)

    def test_homebrew_install_keeps_data_in_the_user_folder_and_lets_brew_update(self):
        import contextlib
        import io
        from unittest import mock
        with mock.patch.object(cli, "FROZEN", True), mock.patch.object(cli, "HOMEBREW", True):
            notice = cli.update_notice({"tag": "99.0.0", "url": "u"})
            self.assertIn("brew upgrade square_impact", notice)
            with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as e:
                cli.self_update()
            self.assertIn("brew upgrade", str(e.exception))


class Scoop(unittest.TestCase):
    def test_recognises_the_folders_scoop_installs_into(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)

        def app(*parts, scoop_files=("scoop-install.json", "scoop-manifest.json")):
            folder = os.path.join(root, *parts)
            os.makedirs(folder)
            for name in scoop_files:
                with open(os.path.join(folder, name), "w") as fh:
                    fh.write("{}")
            return os.path.join(folder, "square_impact.exe")

        # what current Scoop writes (seen on a real install), and older Scoop's names
        self.assertTrue(common.scoop_install(app("scoop", "apps", "square_impact", "current")))
        self.assertTrue(common.scoop_install(app("scoop", "apps", "square_impact", "0.19.0",
                                                 scoop_files=("install.json", "manifest.json"))))
        self.assertFalse(common.scoop_install(app("Downloads", "square_impact")))          # unzipped by hand
        self.assertFalse(common.scoop_install(app("x", "apps", "square_impact", "1", scoop_files=())))
        self.assertFalse(common.scoop_install(app("scoop", "apps", "other_app", "current")))

    def test_scoop_install_lets_scoop_update(self):
        import contextlib
        import io
        from unittest import mock
        with mock.patch.object(cli, "FROZEN", True), mock.patch.object(cli, "SCOOP", True), \
                mock.patch.object(cli, "HOMEBREW", False):
            self.assertIn("scoop update square_impact", cli.update_notice({"tag": "99.0.0", "url": "u"}))
            with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as e:
                cli.self_update()
            self.assertIn("installed with Scoop: update with `scoop update square_impact`", str(e.exception))
        with mock.patch.object(cli, "SCOOP", False), mock.patch.object(cli, "HOMEBREW", False):
            self.assertIn("square_impact", cli.update_notice({"tag": "99.0.0", "url": "u"}))
            self.assertIsNone(cli.package_update())


class Platforms(unittest.TestCase):
    def test_update_asset_names_match_what_the_pipeline_builds(self):
        """`update` downloads square_impact-<release_platform()>.zip; build-exe.yml
        must build exactly those platforms."""
        from unittest import mock
        wf = os.path.join(os.path.dirname(__file__), "..", ".github", "workflows", "build-exe.yml")
        with open(wf, encoding="utf-8") as fh:
            built = set(re.findall(r"platform: ([\w-]+)", fh.read()))
        names = set()
        for windows, macos, machine in ((True, False, "AMD64"), (False, True, "arm64"),
                                        (False, True, "x86_64"), (False, False, "x86_64")):
            with mock.patch.object(cli, "WINDOWS", windows), mock.patch.object(cli, "MACOS", macos), \
                    mock.patch("platform.machine", return_value=machine):
                names.add(cli.release_platform())
        self.assertEqual(names, {"windows", "macos-arm64", "macos-x64", "linux-x64"})
        self.assertEqual(built, names)

    def test_data_dir_per_platform(self):
        from unittest import mock
        with mock.patch.object(common, "WINDOWS", False), mock.patch.object(common, "MACOS", True):
            self.assertTrue(common.data_dir().endswith(os.path.join("Application Support", "square_impact")))
        with mock.patch.object(common, "WINDOWS", False), mock.patch.object(common, "MACOS", False), \
                mock.patch.dict(os.environ, {"XDG_DATA_HOME": "/xdg"}):
            self.assertEqual(common.data_dir(), os.path.join("/xdg", "square_impact"))


class PackageLayout(unittest.TestCase):
    """square_impact is a package (issue #6); these guard what the split relies on."""

    def test_every_module_imports_on_its_own(self):
        """No import cycles: each module loads first in a fresh interpreter."""
        root = os.path.join(os.path.dirname(__file__), "..")
        pkg = os.path.join(root, "square_impact")
        mods = sorted(f[:-3] for f in os.listdir(pkg) if f.endswith(".py") and f != "__main__.py")
        self.assertIn("cli", mods)
        for mod in mods:
            name = "square_impact" if mod == "__init__" else f"square_impact.{mod}"
            r = subprocess.run([sys.executable, "-c", f"import {name}"], cwd=root,
                               capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, f"import {name}:\n{r.stderr}")

    def test_each_setting_lives_in_exactly_one_module(self):
        """apply_settings() sets each setting's global in the module that uses it."""
        from square_impact import viewer  # noqa: F401 - every module that could define one
        mods = [settings, capture, imaging, shots, pureplay, cli, common, device, web, viewer]
        for s in settings.SETTINGS:
            if s["attr"]:
                owners = [m.__name__ for m in mods if s["attr"] in vars(m)]
                self.assertEqual(owners, [settings.setting_owner(s["attr"]).__name__], s["attr"])

    def test_preview_settings_are_the_render_settings(self):
        """Every setting the preview renders is a RenderSettings field with the
        same default, and none has a module global (#7): renders get them passed in."""
        fields = {f.name: f.default for f in dataclasses.fields(imaging.RenderSettings)}
        preview = {s["key"]: s for s in settings.SETTINGS if s["group"] in settings.PREVIEW_GROUPS}
        self.assertEqual(set(fields), set(preview))
        for key, s in preview.items():
            self.assertEqual(fields[key], s["default"], key)
            self.assertIsNone(s["attr"], key)

    def test_html_pages_are_shipped_with_the_package(self):
        self.assertIn("__CONFIG__", web.OVERLAY_PAGE)
        self.assertIn("square_impact settings", web.SETTINGS_PAGE)

    def test_user_files_stay_next_to_square_impact_py_from_source(self):
        """Running from a checkout, shots/ and square_impact.json are where they
        were before the split: beside square_impact.py, not inside the package."""
        root = os.path.realpath(os.path.join(os.path.dirname(__file__), ".."))
        self.assertTrue(os.path.exists(os.path.join(common.HERE, "square_impact.py")))
        self.assertEqual(os.path.realpath(common.HERE), root)

    def test_runs_as_script_and_as_module(self):
        root = os.path.join(os.path.dirname(__file__), "..")
        for cmd in (["square_impact.py", "--help"], ["-m", "square_impact", "--help"]):
            r = subprocess.run([sys.executable, *cmd], cwd=root, capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("obs", r.stdout)


if __name__ == "__main__":
    unittest.main()
