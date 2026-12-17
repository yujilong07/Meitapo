"""Reading web pages the way a browser user would: the forms on a page (with values a
user could type into them) and the links. Pure functions on HTML text, no framework.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

_FORM = re.compile(r"<form\b([^>]*)>(.*?)</form\s*>", re.I | re.S)
_FIELD = re.compile(r"<(input|textarea|select)\b([^>]*)>", re.I)
_LINK = re.compile(r"<a\b([^>]*)>", re.I)
_NUMBER_NAME = re.compile(
    r"(^|_)(id|age|count|number|qty|quantity|amount|price|cost|rating|score|year|stars|total|size)$", re.I
)
DELETING = re.compile(r"delete|remove|destroy|drop|clear", re.I)


@dataclass(frozen=True)
class Form:
    method: str  # as written, upper-cased; browsers send only GET and POST
    target: str  # a path on this site
    data: dict[str, str] = field(default_factory=dict)

    @property
    def deletes(self) -> bool:
        return bool(DELETING.search(self.target))


def forms(page: str, path: str) -> list[Form]:
    """The forms on a page at `path`, filled in with plausible values."""
    out = []
    for match in _FORM.finditer(page):
        attrs, inner = match.group(1), match.group(2)
        target = local_path(path, _attr(attrs, "action") or path)
        if target is not None:
            out.append(Form((_attr(attrs, "method") or "get").upper(), target, _fields(inner)))
    return out


def links(page: str, path: str) -> list[str]:
    """Paths on this site that the page links to, each once."""
    seen: dict[str, None] = {}
    for match in _LINK.finditer(page):
        target = local_path(path, _attr(match.group(1), "href"))
        if target is not None:
            seen.setdefault(target)
    return list(seen)


def local_path(page: str, url: str | None) -> str | None:
    """The path of a URL on this site, or None for other sites, scripts, and template
    code that was never rendered."""
    if url is None or "{{" in url or "{%" in url or "${" in url:
        return None
    parts = urlsplit(urljoin("http://site.invalid" + page, url.strip()))
    if parts.scheme not in ("http", "https") or parts.netloc != "site.invalid":
        return None
    return parts.path or "/"


def sample_value(name: str, kind: str) -> str:
    """What a user might type into a field: valid for its type and its name."""
    if kind in ("number", "range") or _NUMBER_NAME.search(name):
        return "1"
    lowered = name.lower()
    if kind == "text" and re.search(r"url|link|website|href", lowered):
        kind = "url"  # shown back as a link: a relative "test" would look like a broken one
    elif kind == "text" and "email" in lowered:
        kind = "email"
    samples = {
        "email": "test@example.com", "date": "2024-01-01", "datetime-local": "2024-01-01T12:00",
        "time": "12:00", "month": "2024-01", "week": "2024-W01", "url": "https://example.com",
        "tel": "+380000000000", "password": "test-password", "color": "#336699",
    }  # fmt: skip
    return samples.get(kind, "test")


def _fields(inner: str) -> dict[str, str]:
    data: dict[str, str] = {}
    for match in _FIELD.finditer(inner):
        tag, attrs = match.group(1).lower(), match.group(2)
        name = _attr(attrs, "name")
        if not name:
            continue
        kind = (_attr(attrs, "type") or "text").lower()
        if kind in ("submit", "button", "reset", "image", "file"):
            continue
        value = _attr(attrs, "value")
        if tag == "select":
            option = re.search(r"<option\b([^>]*)>([^<]*)", inner[match.end() :], re.I)
            value = (_attr(option.group(1), "value") or option.group(2).strip()) if option else ""
        if kind in ("checkbox", "radio"):
            value = value or "on"
        data.setdefault(name, value or sample_value(name, kind))
    return data


def _attr(attrs: str, name: str) -> str | None:
    match = re.search(rf"(?:^|\s){name}\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>]+))", attrs, re.I)
    if not match:
        return None
    return html.unescape(next(g for g in match.groups() if g is not None))
