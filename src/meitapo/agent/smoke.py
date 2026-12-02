"""Meitapo's smoke test for a project it generated.

Run by the project's own Python, from the project folder:

    python smoke.py MODULE [MODULE ...]

It works on a temporary copy of the folder, so nothing in the project changes; SQLite
databases are redirected into the copy too, even ones the code opens by an absolute
path. It imports the modules. If they make a Flask app (driven by its test client) or a
FastAPI / Starlette app (called directly as ASGI, with its startup events), it creates
the database tables, opens every page, fills in and sends every form it finds (deleting
ones last), opens the pages again, and checks that every form and link points at a
route that accepts it.

Prints "ok: ..." and a "serve: KIND MODULE:APP main|-" line per app, telling Meitapo how
to start it for real (exit 0), or what is wrong in traceback form, with the project's
own paths, so the files involved are named (exit 1). An import-only check could not see
these bugs: they appear only when a request runs (seen: models and routes each
creating their own SQLAlchemy(), a form POSTing to a GET-only route).

This file runs in someone else's environment: standard library only (Flask is used
when the project has it), and syntax old Pythons accept.
"""

import asyncio
import collections
import html
import importlib
import inspect
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import traceback
from urllib.parse import unquote, urlencode, urljoin, urlsplit

SKIP_DIRS = {
    ".venv", "venv", "env", ".git", ".hg", "node_modules", "__pycache__", ".mypy_cache",
    ".pytest_cache", ".ruff_cache", ".tox", "dist", "build",
}  # fmt: skip
MAX_FILES = 2000  # a bigger folder is not a generated project: import only, no copy
MAX_BYTES = 200 * 1024 * 1024
INIT_FUNCTIONS = ("init_db", "init_database", "create_db", "create_tables", "setup_database", "setup_db")
NUMBER_FIELD = re.compile(
    r"(^|_)(id|age|count|number|qty|quantity|amount|price|cost|rating|score|year|stars|total|size)$", re.I
)
FORM = re.compile(r"<form\b([^>]*)>(.*?)</form\s*>", re.I | re.S)
FIELD = re.compile(r"<(input|textarea|select)\b([^>]*)>", re.I)
LINK = re.compile(r"<a\b([^>]*)>", re.I)
DELETING = re.compile(r"delete|remove|destroy|drop|clear", re.I)


class Failed(Exception):
    """A problem found by looking, not by an exception in the project's code."""


def main(argv):
    origin = os.getcwd()
    sys.path[0] = origin  # the script's own folder (Meitapo's code) must not shadow the project
    if not _small(origin):
        _import(argv)
        print("ok: modules import (the folder is too large to test in a copy)")
        return 0
    temp = tempfile.mkdtemp(prefix="meitapo-smoke-")
    project = os.path.join(temp, "project")
    try:
        shutil.copytree(origin, project, symlinks=True, ignore=_ignore)
        os.chdir(project)
        sys.path[0] = project
        _redirect_sqlite(origin, project, temp)
        try:
            report = _run(argv)
        except Failed as exc:
            print(str(exc).replace(project, origin), file=sys.stderr)
            return 1
        except Exception:
            print(_short_traceback(project).replace(project, origin), file=sys.stderr)
            return 1
        print(report)
        return 0
    finally:
        os.chdir(origin)
        shutil.rmtree(temp, ignore_errors=True)


def _short_traceback(project):
    """The current exception with only the project's own frames: the frames of this
    script, importlib and libraries are noise to a small model and eat its context."""
    kind, error, trace = sys.exc_info()
    frames = traceback.extract_tb(trace)
    own = [f for f in frames if os.path.abspath(f.filename).startswith(project + os.sep)]
    if own and frames[-1] not in own and not frames[-1].filename.startswith("<"):
        own.append(frames[-1])  # where it finally broke, even inside a library
    lines = ["Traceback (most recent call last):\n"] + traceback.format_list(own or frames)
    return "".join(lines + traceback.format_exception_only(kind, error)).rstrip()


def _small(folder):
    files = size = 0
    for root, dirs, names in os.walk(folder):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in names:
            files += 1
            try:
                size += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
            if files > MAX_FILES or size > MAX_BYTES:
                return False
    return True


def _ignore(folder, names):
    return [name for name in names if name in SKIP_DIRS or name.endswith(".pyc")]


def _redirect_sqlite(origin, project, temp):
    """Every SQLite file the code opens outside the copy is opened as a copy instead."""
    real = sqlite3.dbapi2.connect
    moved = {}

    def connect(database, *args, **kwargs):
        path = os.fsdecode(database) if isinstance(database, (str, bytes, os.PathLike)) else None
        if path and path != ":memory:" and not path.startswith("file:") and not kwargs.get("uri"):
            full = os.path.abspath(path)
            if not full.startswith(temp + os.sep):
                if full not in moved:
                    if full.startswith(origin + os.sep):
                        target = os.path.join(project, os.path.relpath(full, origin))
                    else:
                        target = os.path.join(temp, "db-%d-%s" % (len(moved), os.path.basename(full)))
                        if os.path.isfile(full):
                            shutil.copy2(full, target)
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    moved[full] = target
                database = moved[full]
        return real(database, *args, **kwargs)

    sqlite3.connect = connect  # sqlite3 re-exports dbapi2.connect; SQLAlchemy calls the dbapi2 one
    sqlite3.dbapi2.connect = connect


def _import(names):
    return [importlib.import_module(name) for name in names]


def _run(names):
    try:
        import flask
    except ImportError:
        flask = None
    if flask is not None:
        flask.Flask.run = lambda self, *args, **kwargs: None  # an unguarded app.run() must not serve
    try:
        import uvicorn

        uvicorn.run = lambda *args, **kwargs: None  # nor an unguarded uvicorn.run(app)
    except ImportError:
        pass
    _import(names)
    modules = _project_modules()
    sites = []
    if flask is not None:
        _one_database(modules)
        sites += [FlaskSite(app, flask, where) for app, where in _flask_apps(modules, flask)]
    sites += [AsgiSite(app, where) for app, where in _asgi_apps(modules)]
    if not sites:
        return "ok: %d modules import" % len(names)
    pages = forms = 0
    lines = []
    for site in sites:
        site.start(modules)
        try:
            counted = _exercise(site)
        finally:
            site.stop()
        pages += counted[0]
        forms += counted[1]
        lines.append(site.serve_line())
    return "\n".join(["ok: %d pages open and %d forms work" % (pages, forms)] + lines)


def _project_modules():
    root = os.getcwd() + os.sep
    found = []
    for module in list(sys.modules.values()):
        path = getattr(module, "__file__", None)
        if path and os.path.abspath(path).startswith(root):
            found.append(module)
    return found


def _one_database(modules):
    """Two SQLAlchemy() objects: models register on one, the app is set up with the other,
    and every query fails with an error that does not say why."""
    holders = {}
    for module in modules:
        for value in list(vars(module).values()):
            kind = type(value)
            if kind.__name__ == "SQLAlchemy" and kind.__module__.split(".")[0] == "flask_sqlalchemy":
                holders.setdefault(id(value), []).append(module)
    if len(holders) < 2:
        return
    lines = []
    for owners in holders.values():
        maker = next((m for m in owners if "SQLAlchemy(" in _source(m.__file__)), owners[0])
        lines.append(_where(maker.__file__, "SQLAlchemy(", "<module>"))
    lines.append(
        "Smoke test: the project creates %d separate SQLAlchemy() objects, so the models and the app "
        "use different databases. Create db = SQLAlchemy() in one module and import it everywhere else."
        % len(holders)
    )
    raise Failed("\n".join(lines))


def _flask_apps(modules, flask):
    """(app, (module, attribute)) for each Flask app the project makes."""
    apps = {}
    for module in modules:
        for name, value in list(vars(module).items()):
            if isinstance(value, flask.Flask):
                apps.setdefault(id(value), (value, (module.__name__, name)))
    if not apps:
        for module in modules:
            factory = getattr(module, "create_app", None)
            if inspect.isfunction(factory) and _no_required_args(factory):
                app = factory()
                if isinstance(app, flask.Flask):
                    return [(app, (module.__name__, "create_app()"))]
    return list(apps.values())


def _asgi_apps(modules):
    """(app, (module, attribute)) for each FastAPI / Starlette app the project makes."""
    try:
        from starlette.applications import Starlette
    except ImportError:
        return []
    apps = {}
    for module in modules:
        for name, value in list(vars(module).items()):
            if isinstance(value, Starlette):
                apps.setdefault(id(value), (value, (module.__name__, name)))
    return list(apps.values())


Reply = collections.namedtuple("Reply", "status mimetype text")


class FlaskSite:
    """A Flask app, driven through its test client."""

    kind = "flask"

    def __init__(self, app, flask, where):
        self.app, self.flask, self.where = app, flask, where
        self.rendered = []

    def start(self, modules):
        self.app.config.update(TESTING=True, TRAP_BAD_REQUEST_ERRORS=True, WTF_CSRF_ENABLED=False)
        with self.app.app_context():
            _prepare_database(self.app, modules)
        self.client = self.app.test_client()
        self.adapter = self.app.url_map.bind("localhost")
        try:
            self.flask.template_rendered.connect(self._remember, self.app, weak=False)
        except Exception:  # old Flask without blinker: no template names in reports
            pass

    def stop(self):
        pass

    def _remember(self, sender, template, context, **extra):
        self.rendered.append(template.filename)

    def pages(self):
        rules = [r for r in self.app.url_map.iter_rules() if r.endpoint != "static" and "GET" in r.methods]
        return [(_sample(r.rule), bool(r.arguments)) for r in sorted(rules, key=lambda r: r.rule)]

    def request(self, method, path, data):
        del self.rendered[:]
        if method == "GET":
            response = self.client.open(path, method="GET", query_string=data or None)
        else:
            response = self.client.open(path, method=method, data=data or {})
        html = response.mimetype == "text/html"
        return Reply(response.status_code, response.mimetype, response.get_data(as_text=True) if html else "")

    def templates(self):
        return [t for t in dict.fromkeys(self.rendered) if t]  # None for inline templates

    def page_problem(self, path, reply):
        return None

    def route_problem(self, method, target):
        from werkzeug.exceptions import MethodNotAllowed, NotFound
        from werkzeug.routing import RequestRedirect

        try:
            self.adapter.match(target, method=method)
        except RequestRedirect:
            return None
        except MethodNotAllowed as exc:
            allowed = sorted(set(exc.valid_methods or []) - {"HEAD", "OPTIONS"})
            return "sends %s to %s, but that route accepts only %s" % (method, target, ", ".join(allowed)), target
        except NotFound:
            return "points at %s, but no route matches it" % target, None
        return None

    def view(self, target):
        for method in ("GET", "POST", "PUT", "PATCH", "DELETE"):
            try:
                return _location(self.app.view_functions.get(self.adapter.match(target, method=method)[0]))
            except Exception:
                continue
        return None

    def serve_line(self):
        return _serve_line("flask", self.where)


class AsgiSite:
    """A FastAPI / Starlette app, called directly as ASGI (no httpx needed), with its
    startup and shutdown (lifespan) events."""

    kind = "asgi"

    def __init__(self, app, where):
        self.app, self.where = app, where
        self.loop = asyncio.new_event_loop()
        self.state = {}
        self.task = None
        self.routes = {}

    def start(self, modules):
        _init_functions(modules)
        self.loop.run_until_complete(self._startup())

    def stop(self):
        try:
            self.loop.run_until_complete(self._shutdown())
        finally:
            self.loop.close()

    async def _startup(self):
        self.inbox, self.outbox = asyncio.Queue(), asyncio.Queue()
        scope = {"type": "lifespan", "asgi": {"version": "3.0", "spec_version": "2.0"}, "state": self.state}
        self.task = asyncio.ensure_future(self.app(scope, self.inbox.get, self.outbox.put))
        await self.inbox.put({"type": "lifespan.startup"})
        reply = asyncio.ensure_future(self.outbox.get())
        await asyncio.wait([reply, self.task], return_when=asyncio.FIRST_COMPLETED)
        if not reply.done():
            reply.cancel()
            self.task.result()  # the app ended its lifespan early: re-raise what broke it
            self.task = None
            return
        message = reply.result()
        if message["type"] == "lifespan.startup.failed":
            raise Failed("Smoke test: the app failed to start:\n%s" % message.get("message", "").rstrip())

    async def _shutdown(self):
        if self.task is None or self.task.done():
            return
        await self.inbox.put({"type": "lifespan.shutdown"})
        try:
            await asyncio.wait_for(self.task, 5)
        except Exception:
            pass

    def pages(self):
        out = []
        for route in getattr(self.app, "routes", []):
            endpoint = getattr(route, "endpoint", None)
            if "GET" not in (getattr(route, "methods", None) or ()) or endpoint is None:
                continue
            if (getattr(endpoint, "__module__", "") or "").split(".")[0] in ("fastapi", "starlette"):
                continue  # /docs, /openapi.json
            path = _sample_braces(route.path)
            self.routes[path] = route
            out.append((path, "{" in route.path))
        return sorted(out)

    def request(self, method, path, data):
        return self.loop.run_until_complete(self._call(method, path, data))

    async def _call(self, method, path, data):
        query, body = b"", b""
        headers = [(b"host", b"localhost")]
        if method == "GET":
            query = urlencode(data or {}).encode()
        else:
            body = urlencode(data or {}).encode()
            headers += [(b"content-type", b"application/x-www-form-urlencoded"), (b"content-length", b"%d" % len(body))]
        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method,
            "scheme": "http", "path": unquote(path), "raw_path": path.encode(), "query_string": query,
            "root_path": "", "headers": headers, "client": ("127.0.0.1", 50000), "server": ("localhost", 80),
            "state": dict(self.state),
        }  # fmt: skip
        finished = asyncio.Event()
        reply = {"status": 500, "headers": [], "body": [], "asked": False}

        async def receive():
            if not reply["asked"]:
                reply["asked"] = True
                return {"type": "http.request", "body": body, "more_body": False}
            await finished.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            if message["type"] == "http.response.start":
                reply["status"], reply["headers"] = message["status"], message.get("headers", [])
            elif message["type"] == "http.response.body":
                reply["body"].append(message.get("body", b""))
                if not message.get("more_body"):
                    finished.set()

        try:
            await self.app(scope, receive, send)
        finally:
            finished.set()
        kind = next((v.decode("latin-1") for k, v in reply["headers"] if k.lower() == b"content-type"), "")
        mimetype = kind.split(";")[0].strip()
        text = b"".join(reply["body"]).decode("utf-8", "replace")
        return Reply(reply["status"], mimetype, text)

    def templates(self):
        return []

    def page_problem(self, path, reply):
        """FastAPI answers 422 when a page needs input it was not given; on an HTML page, or
        for a parameter called `request`, that is a bug (seen: `def index(request):`
        without `: Request`, which FastAPI reads as a required query parameter)."""
        if reply.status != 422:
            return None
        if '"request"' in reply.text:
            return ("answered 422 because `request` has no type: write `request: Request` "
                    "(from fastapi import Request): %s" % reply.text[:300])  # fmt: skip
        if _is_html(self.routes.get(path)):
            return "answered 422 Unprocessable Entity: %s" % reply.text[:300]
        return None

    def _match(self, method, target):
        from starlette.routing import Match

        scope = {"type": "http", "path": target, "root_path": "", "method": method, "headers": [], "query_string": b""}
        full, allowed = None, set()
        for route in getattr(self.app, "routes", []):
            try:
                match, _ = route.matches(scope)
            except Exception:
                continue
            if match == Match.FULL:
                return route, set()
            if match == Match.PARTIAL:
                full = full or route
                allowed |= set(getattr(route, "methods", None) or ())
        return full, allowed

    def route_problem(self, method, target):
        for candidate in (target, target.rstrip("/") if target.endswith("/") and target != "/" else target + "/"):
            route, allowed = self._match(method, candidate)
            if route is not None and not allowed:
                return None  # Starlette redirects /x <-> /x/ by itself
        route, allowed = self._match(method, target)
        if route is not None:
            names = ", ".join(sorted(allowed - {"HEAD"}))
            return "sends %s to %s, but that route accepts only %s" % (method, target, names), target
        return "points at %s, but no route matches it" % target, None

    def view(self, target):
        for method in ("GET", "POST", "PUT", "PATCH", "DELETE"):
            route, allowed = self._match(method, target)
            if route is not None:
                return _location(getattr(route, "endpoint", None))
        return None

    def serve_line(self):
        return _serve_line("asgi", self.where)


def _is_html(route):
    try:
        from starlette.responses import HTMLResponse
    except ImportError:
        return False
    kind = getattr(route, "response_class", None)
    kind = getattr(kind, "value", kind)  # FastAPI wraps the default in a placeholder
    return isinstance(kind, type) and issubclass(kind, HTMLResponse)


def _serve_line(kind, where):
    """How to start the app for real, for Meitapo to tell the user: "serve: KIND
    MODULE:ATTRIBUTE main|-", main when the module starts a server by itself."""
    module, attribute = where
    source = _source(getattr(sys.modules.get(module), "__file__", None))
    main = "__main__" in source and (".run(" in source or "uvicorn" in source)
    return "serve: %s %s:%s %s" % (kind, module, attribute, "main" if main else "-")


def _exercise(site):
    """Open every page, send every form, check every form and link; problems found by
    looking are reported together, an exception in the app stops at once."""
    pages = set()
    forms = {}  # (method, target, field names) -> (page, data)
    sent = set()
    problems = []

    def report(page, what, found, templates):
        message, target = found
        lines = [_where(t, _segment(target or ""), "template") for t in templates]
        view = site.view(target) if target else None
        if view:
            lines.insert(0, view)
        lines.append("Smoke test: on page %s, a %s %s." % (page, what, message))
        text = "\n".join(lines)
        if text not in problems:
            problems.append(text)

    def visit(with_arguments):
        for path, has_arguments in site.pages():
            if has_arguments and not with_arguments:
                continue
            reply = _request(site, "GET", path, None, "opening the page")
            pages.add(path)
            problem = site.page_problem(path, reply)
            if problem:
                report(path, "request", (problem, path), [])
            elif reply.status >= 500:
                report(path, "request", ("answered %d" % reply.status, path), [])
            if reply.mimetype != "text/html":
                continue
            templates = site.templates()
            for method, target, data in _forms(reply.text, path):
                if method not in ("GET", "POST"):
                    message = 'uses method="%s", which browsers do not support (they send GET; use POST)' % method
                    report(path, "form", (message, None), templates)
                    continue
                found = site.route_problem(method, target)
                if found:
                    report(path, "form", found, templates)
                else:
                    forms.setdefault((method, target, tuple(sorted(data))), (path, data))
            for target in _links(reply.text, path):
                found = site.route_problem("GET", target)
                if found:
                    report(path, "link", found, templates)

    def submit(deleting):
        for key, (page, data) in list(forms.items()):
            method, target = key[0], key[1]
            if key in sent or bool(DELETING.search(target)) != deleting:
                continue
            sent.add(key)
            reply = _request(site, method, target, data, "sending the form on page %s" % page)
            if reply.status >= 500:
                report(page, "form", ("got %d from %s" % (reply.status, target), target), [])

    visit(with_arguments=False)  # /edit/<id> waits until a form has created something
    submit(deleting=False)
    visit(with_arguments=True)  # pages now render items, and per-item forms appear
    submit(deleting=False)
    submit(deleting=True)
    visit(with_arguments=True)
    if problems:
        raise Failed("\n\n".join(problems))
    return len(pages), len(sent)


def _prepare_database(app, modules):
    """Do what a Flask app does when it starts: create the tables, run an init function."""
    extension = app.extensions.get("sqlalchemy")
    db = getattr(extension, "db", extension)  # Flask-SQLAlchemy 2 keeps a state object, 3 itself
    if db is not None and hasattr(db, "create_all"):
        db.create_all()
    _init_functions(modules)


def _init_functions(modules):
    called = set()
    for module in modules:
        for name in INIT_FUNCTIONS:
            function = getattr(module, name, None)
            if (
                inspect.isfunction(function)
                and id(function) not in called
                and function.__module__ == module.__name__
                and _no_required_args(function)
            ):
                called.add(id(function))
                function()


def _request(site, method, path, data, what):
    try:
        return site.request(method, path, data)
    except Failed:
        raise
    except Exception:
        sent = " with %s" % ", ".join("%s=%s" % item for item in sorted(data.items())) if data else ""
        raise Failed(
            "Smoke test: %s %s failed (%s)%s:\n%s" % (method, path, what, sent, _short_traceback(os.getcwd()))
        ) from None


def _forms(page, path):
    for match in FORM.finditer(page):
        attrs, inner = match.group(1), match.group(2)
        method = (_attr(attrs, "method") or "get").upper()
        target = _local(path, _attr(attrs, "action") or path)
        if target is not None:
            yield method, target, _fields(inner)


def _links(page, path):
    seen = set()
    for match in LINK.finditer(page):
        target = _local(path, _attr(match.group(1), "href"))
        if target is not None and target not in seen:
            seen.add(target)
            yield target


def _fields(inner):
    data = {}
    for match in FIELD.finditer(inner):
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
        if not value:
            value = _sample_value(name, kind)
        data.setdefault(name, value)
    return data


def _sample_value(name, kind):
    if kind in ("number", "range") or NUMBER_FIELD.search(name):
        return "1"
    lowered = name.lower()
    if kind == "text" and re.search(r"url|link|website|href", lowered):
        kind = "url"  # shown back as a link: a relative "test" would look like a broken route
    elif kind == "text" and "email" in lowered:
        kind = "email"
    samples = {
        "email": "test@example.com", "date": "2024-01-01", "datetime-local": "2024-01-01T12:00",
        "time": "12:00", "month": "2024-01", "week": "2024-W01", "url": "https://example.com",
        "tel": "+380000000000", "password": "test-password", "color": "#336699",
    }  # fmt: skip
    return samples.get(kind, "test")


def _attr(attrs, name):
    match = re.search(r"(?:^|\s)%s\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>]+))" % name, attrs, re.I)
    if not match:
        return None
    return html.unescape(next(g for g in match.groups() if g is not None))


def _local(page, url):
    """The path of a URL on this app, or None for other sites, scripts and leftovers."""
    if url is None or "{{" in url or "{%" in url:
        return None
    parts = urlsplit(urljoin("http://localhost" + page, url.strip()))
    if parts.scheme not in ("http", "https") or parts.netloc != "localhost":
        return None
    return parts.path or "/"


def _sample(rule):
    """A URL for a route: every <argument> becomes 1."""

    def value(match):
        converter = match.group(1) or "default"
        return {"float": "1.0", "uuid": "00000000-0000-0000-0000-000000000001"}.get(converter, "1")

    return re.sub(r"<(?:(\w+)(?:\([^)]*\))?:)?\w+>", value, rule)


def _sample_braces(path):
    """A URL for a Starlette/FastAPI route: every {argument} becomes 1."""
    samples = {"float": "1.0", "uuid": "00000000-0000-0000-0000-000000000001"}
    return re.sub(r"\{(\w+)(?::(\w+))?\}", lambda m: samples.get(m.group(2) or "", "1"), path)


def _segment(target):
    return target.strip("/").split("/")[0]


def _location(function):
    """Where a view function is defined, traceback-style."""
    try:
        function = inspect.unwrap(function)
        code = function.__code__
    except Exception:
        return None
    return '  File "%s", line %d, in %s' % (code.co_filename, code.co_firstlineno, function.__name__)


def _where(path, needle, name):
    line = 1
    for number, text in enumerate(_source(path).splitlines(), 1):
        if needle and needle in text:
            line = number
            break
    return '  File "%s", line %d, in %s' % (path, line, name)


def _source(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except (OSError, TypeError):
        return ""


def _no_required_args(function):
    try:
        parameters = inspect.signature(function).parameters.values()
    except (TypeError, ValueError):
        return False
    return all(
        p.default is not p.empty or p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD) for p in parameters
    )


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
