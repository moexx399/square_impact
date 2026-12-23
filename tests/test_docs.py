"""The documentation matches the code, and its links lead somewhere."""

import contextlib
import glob
import importlib.util
import io
import os
import re
import sys
import tempfile
import unittest
from unittest import mock

import helpers  # noqa: F401  (puts this checkout on the path)

from square_impact import cli

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def read(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as fh:
        return fh.read()


def tool(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, "docs", name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def anchors(text):
    """The #anchors GitHub gives a page's headings."""
    text = re.sub(r"^```.*?^```", "", text, flags=re.S | re.M)
    return {re.sub(r"[^\w\- ]", "", re.sub(r"[`*]|\]\(.*?\)", "", h).strip().lower()).replace(" ", "-")
            for h in re.findall(r"^#+ (.+)$", text, re.M)}


class Docs(unittest.TestCase):
    def test_links_between_pages_lead_somewhere(self):
        pages = ["README.md", "CONTRIBUTING.md", "SECURITY.md", "docs/DEVICE_NOTES.md",
                 *(os.path.relpath(p, ROOT) for p in glob.glob(os.path.join(ROOT, "wiki", "*.md")))]
        for page in pages:
            for link in re.findall(r"\]\(([^)\s]+)\)", read(page)):
                if re.match(r"[a-z]+:", link):
                    continue
                with self.subTest(page=page, link=link):
                    path, _, anchor = link.partition("#")
                    target = os.path.normpath(os.path.join(os.path.dirname(page), path)) if path else page
                    self.assertTrue(os.path.exists(os.path.join(ROOT, target)), "no such file")
                    if anchor:
                        self.assertIn(anchor, anchors(read(target)))

    def test_settings_table_is_up_to_date(self):
        page = read("wiki/Settings.md")
        self.assertIn("`keep_captures`", page)
        self.assertEqual(tool("make_settings_table").updated(page), page,
                         "run: python docs/make_settings_table.py")

    def test_every_command_and_option_is_documented(self):
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["square_impact", "--help"]), contextlib.redirect_stdout(out), \
                self.assertRaises(SystemExit):
            cli.main()
        usage = out.getvalue()
        page = read("wiki/Commands.md")
        commands = re.search(r"\{(obs,[^}]+)\}", usage)[1].split(",")
        options = set(re.findall(r"^  (--[a-z-]+)", usage, re.M))
        self.assertGreater(len(options), 10)
        for word in [*commands, *options]:
            with self.subTest(word=word):
                self.assertRegex(page, rf"(?<![\w-]){word}(?![\w-])")

    def test_every_wiki_page_is_in_the_sidebar(self):
        pages = {os.path.basename(p) for p in glob.glob(os.path.join(ROOT, "wiki", "[!_]*.md"))}
        self.assertEqual(set(re.findall(r"\]\(([\w-]+\.md)\)", read("wiki/_Sidebar.md"))), pages)

    def test_publishing_rewrites_page_links_and_drops_old_pages(self):
        with tempfile.TemporaryDirectory() as out:
            with open(os.path.join(out, "Old.md"), "w") as fh:
                fh.write("gone")
            pages = tool("publish_wiki").publish(out)
            self.assertEqual(sorted(os.listdir(out)), pages)
            with open(os.path.join(out, "Commands.md"), encoding="utf-8") as fh:
                text = fh.read()
        self.assertIn("](Installation#updates)", text)
        self.assertNotRegex(text, r"\]\([\w-]+\.md")


if __name__ == "__main__":
    unittest.main()
