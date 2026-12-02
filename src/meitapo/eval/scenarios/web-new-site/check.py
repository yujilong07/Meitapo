"""Checks the site in the current folder: index.html with the title and a link to
about.html, and an about.html with some text."""
import re
from pathlib import Path

index = Path("index.html").read_text(encoding="utf-8")
assert "Meitapo" in index, "index.html has no Meitapo heading"
assert re.search(r"""href=["']\.?/?about\.html["']""", index), "index.html does not link to about.html"
about = re.sub(r"<[^>]+>", " ", Path("about.html").read_text(encoding="utf-8"))
assert len(about.split()) >= 5, "about.html has almost no text"
print("PASS")
