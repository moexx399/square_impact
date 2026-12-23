"""Copy wiki/ into a checkout of the GitHub wiki (used by .github/workflows/wiki.yml).

    python docs/publish_wiki.py PATH_TO_WIKI_CHECKOUT

In the repository the pages link to each other as Page.md, so the links work there too; the wiki
wants them without the .md. Pages that are no longer in wiki/ are removed from the checkout.
"""

import os
import re
import sys

WIKI = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "wiki")


def wiki_links(text):
    """[Settings](Settings.md#all-settings) -> [Settings](Settings#all-settings); web links are left alone."""
    return re.sub(r"\]\(([\w-]+)\.md(#[\w-]+)?\)", lambda m: f"]({m[1]}{m[2] or ''})", text)


def publish(out, wiki=WIKI):
    pages = sorted(n for n in os.listdir(wiki) if n.endswith(".md"))
    for name in os.listdir(out):
        if name.endswith(".md") and name not in pages:
            os.remove(os.path.join(out, name))
    for name in pages:
        with open(os.path.join(wiki, name), encoding="utf-8") as fh:
            text = wiki_links(fh.read())
        with open(os.path.join(out, name), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
    return pages


if __name__ == "__main__":
    print(f"wrote {len(publish(sys.argv[1]))} pages")
