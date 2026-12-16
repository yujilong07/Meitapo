"""What a previewed server answers wrongly (decision 105): noticed by the app, so the user does not have to
copy it, and told to the model when the user asks.

Two places are looked at. The start page is asked for once, as the window does (`probe`), which also works for
a server that logs nothing. The pages the user opens after that are read from the server's own output, in the
access-log forms most servers print (`from_output`).

What the model is told of the output (`tidy`) keeps the project's paths relative and hides where this computer
keeps everything else: the paths of libraries are not files of the task.
"""

from __future__ import annotations

import re
from pathlib import Path

import httpx
from pydantic import BaseModel, ConfigDict

from meitapo.agent import pages

MAX_FAULTS = 5
ANSWER_LENGTH = 300  # characters of what the server answered
LOG_LINES, LOG_LENGTH = 30, 3000
_BODY = 20_000  # bytes of a wrong answer that are read
_TIMEOUT = 15.0
_REDIRECTS = 5

_METHOD = r"(GET|HEAD|POST|PUT|PATCH|DELETE|OPTIONS)"
# `"GET /x HTTP/1.1" 500` (uvicorn, gunicorn, werkzeug, http.server, nginx) and `GET /x 500 12 ms` (node, the static site).
_ACCESS = re.compile(rf'"{_METHOD} (\S+) HTTP/[\d.]+"[ \t]+(\d{{3}})|^{_METHOD} (/\S*) (\d{{3}})\b', re.M)
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_UNASKED = re.compile(r"^/(favicon[^/]*|robots\.txt|apple-touch-icon[^/]*|\.well-known/.*)$|\.map$")  # the browser's own


class Fault(BaseModel):
    """A request the server answered with an error."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    method: str
    path: str
    status: int
    answer: str = ""  # what it said, when the app asked itself


def wrong(path: str, status: int) -> bool:
    """An answer that shows something is broken. Not: a page that wants a login, a missing icon, or a
    service with nothing at its root."""
    if status >= 500:
        return True
    if status < 400 or status in (401, 403):
        return False
    return not (status == 404 and (path == "/" or _UNASKED.search(path)))


def from_output(text: str, probed: Fault | None = None) -> list[Fault]:
    """The requests of the server's access log that went wrong, the newest last; one that answered well
    afterwards is not one of them. `probed`: what the app saw itself, first in the list unless the log says
    that request answered well since."""
    last: dict[tuple[str, str], int] = {}
    for line in _ACCESS.finditer(_ANSI.sub("", text)):
        method, target, status = line.group(1, 2, 3) if line.group(1) else line.group(4, 5, 6)
        key = (method, target.split("?", 1)[0][:200])
        last.pop(key, None)  # the newest answer of a request, in its place
        last[key] = int(status)
    found = [Fault(method=method, path=path, status=status) for (method, path), status in last.items() if wrong(path, status)]
    if probed is not None:
        since = last.get((probed.method, probed.path))
        if since is None or wrong(probed.path, since):
            others = [f for f in found if (f.method, f.path) != (probed.method, probed.path)]
            return [probed, *others[-(MAX_FAULTS - 1) :]]
    return found[-MAX_FAULTS:]


def probe(url: str, path: str = "/") -> Fault | None:
    """Ask the preview for a page (GET only, on this computer, redirects within it followed): the fault it
    shows, or None."""
    base = url.rstrip("/")
    try:
        with httpx.Client(timeout=_TIMEOUT, trust_env=False, follow_redirects=False) as client:
            for _ in range(_REDIRECTS):
                with client.stream("GET", base + path) as response:
                    status = response.status_code
                    if 300 <= status < 400:
                        location = response.headers.get("location", "").removeprefix(base)
                        target = pages.local_path(path, location or None)
                        if target is None or target == path:
                            return None
                        path = target
                        continue
                    if not wrong(path.split("?", 1)[0], status):
                        return None
                    body = b""
                    for chunk in response.iter_bytes():
                        body += chunk
                        if len(body) >= _BODY:
                            break
                    return Fault(method="GET", path=path, status=status, answer=_words(body, response.headers.get("content-type", "")))
    except (httpx.HTTPError, ValueError):
        return None  # not there any more, or not a page: the output says what it can
    return None


def _words(body: bytes, kind: str) -> str:
    text = body[:_BODY].decode("utf-8", errors="replace")
    if "html" in kind:
        text = re.sub(r"(?is)<(script|style)\b.*?</\1>|<[^>]*>", " ", text)
    return " ".join(text.split())[:ANSWER_LENGTH]


def tidy(text: str, root: Path) -> str:
    """The end of the server's output as the model is told it: the project's files relative to its folder, other
    places of this computer left out of their paths."""
    text = _ANSI.sub("", text).replace(f"{root}/", "").replace(str(root), ".")
    elsewhere = rf"(?:{re.escape(str(Path.home()))}|/usr|/tmp|/var|/opt)(?:/[^\s\"'`:()<>/]+)*/"
    text = re.sub(elsewhere, ".../", text)
    return "\n".join(text.rstrip().splitlines()[-LOG_LINES:])[-LOG_LENGTH:]
