"""Write the settings table in wiki/Settings.md from square_impact/settings.py.

Run it after adding or changing a setting (a test fails if the page is out of date):
    python docs/make_settings_table.py
"""

import os
import re
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
from square_impact.settings import SETTINGS  # noqa: E402

PAGE = os.path.join(ROOT, "wiki", "Settings.md")
EFFECT = {"live": "right away", "next shot": "next shot", "restart": "after a restart"}
BLOCK = re.compile(r"(<!-- settings-table:.*?-->\n).*?(<!-- /settings-table -->)", re.S)


def allowed(s):
    if s["kind"] == "bool":
        return "true / false"
    if s["kind"] == "choice":
        return " / ".join(s["choices"])
    if s["kind"] == "text":
        return "host name or IP"
    return f"{s['min']:g}–{s['max']:g}"


def shown(value):
    return {True: "on", False: "off"}[value] if isinstance(value, bool) else str(value)


def table():
    rows, group = [], None
    for s in SETTINGS:
        if s["group"] != group:
            group = s["group"]
            rows += ["", f"### {group}", "", "| Setting | Default | Allowed | Takes effect | Meaning |",
                     "|---|---|---|---|---|"]
        meaning = (s["help"] or s["label"] + ".").replace("|", "\\|")
        cells = (f"`{s['key']}`", shown(s["default"]), allowed(s), EFFECT[s["applies"]], meaning)
        rows.append(f"| {' | '.join(cells)} |")
    return "\n".join(rows[1:]) + "\n\n"


def updated(text):
    return BLOCK.sub(lambda m: m[1] + "\n" + table() + m[2], text)


if __name__ == "__main__":
    with open(PAGE, encoding="utf-8") as fh:
        old = fh.read()
    with open(PAGE, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(updated(old))
    print("updated" if updated(old) != old else "already up to date")
