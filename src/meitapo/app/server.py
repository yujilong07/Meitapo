"""The local API the window talks to: REST for commands, a WebSocket for events.

It listens on 127.0.0.1 only, and every request must carry the session
token the window received at launch. Web pages in a browser cannot read
that token, and the Host and Origin checks stop DNS-rebinding tricks, so
no website can drive Meitapo — which matters once the agent can edit files.
"""

from __future__ import annotations

import asyncio
import html
import secrets
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from meitapo import __version__
from meitapo.app.routes import chats, history, issues, market, previews, projects, reviews, running, sent, settings
from meitapo.app.routes.common import AppContext
from meitapo.errors import Refusal
from meitapo.settings import load_settings

__all__ = ["CSP", "TOKEN_HEADER", "AppContext", "create_app", "new_token"]

TOKEN_HEADER = "X-Meitapo-Token"
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
    "font-src 'self'; connect-src 'self' ws://127.0.0.1:* ws://localhost:*; object-src 'none'; "
    "base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
)


def new_token() -> str:
    return secrets.token_urlsafe(32)


def create_app(ctx: AppContext) -> FastAPI:
    allowed_hosts = {f"127.0.0.1:{ctx.port}", f"localhost:{ctx.port}"}
    allowed_origins = {f"http://{h}" for h in allowed_hosts}

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        ctx.bus.bind(asyncio.get_running_loop())
        yield

    app = FastAPI(title="Meitapo", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(StarletteHTTPException)
    async def refused(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
        """An error as FastAPI answers it, plus the code and values the interface needs to
        say it in the user's language, when the cause is a Refusal (meitapo/errors.py)."""
        body: dict = {"detail": exc.detail}
        cause = exc.__cause__
        while cause is not None and not (isinstance(cause, Refusal) and cause.code):
            cause = cause.__cause__  # a ChatError raised from a ChangeError: the change's code
        if isinstance(cause, Refusal):
            body |= {"code": cause.code, "params": cause.params}
        return JSONResponse(body, status_code=exc.status_code, headers=getattr(exc, "headers", None))

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.headers.get("host") not in allowed_hosts:
            return JSONResponse({"detail": "bad host"}, status_code=403)
        if request.url.path.startswith("/api/") and not secrets.compare_digest(
            request.headers.get(TOKEN_HEADER, ""), ctx.token
        ):
            return JSONResponse({"detail": "bad token"}, status_code=403)
        origin = request.headers.get("origin")
        if request.url.path.startswith("/api/") and origin is not None and origin not in allowed_origins:
            return JSONResponse({"detail": "bad origin"}, status_code=403)  # as the WebSocket checks it
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        # Not "no-referrer": by the Fetch standard a same-origin POST then carries
        # "Origin: null" (Chromium's WebView2 follows it), which the Origin check above
        # refuses. "same-origin" sends nothing to any other site, as before.
        response.headers["Referrer-Policy"] = "same-origin"
        return response

    # -- the routes (app/routes/) -------------------------------------------------
    # Every endpoint that touches chats, tasks, projects or reviews is `async def`: those
    # services are owned by the event loop (their asyncio tasks, futures, files). A plain
    # `def` runs in a worker thread, where create_task fails and cancel() / set_result()
    # are not safe ("Start" on a feature answered 500 and left the queue stuck).
    for area in (settings, market, chats, projects, history, issues, previews, running, sent, reviews):
        app.include_router(area.router(ctx))

    # -- events ---------------------------------------------------------------------

    @app.websocket("/api/events")
    async def events(ws: WebSocket) -> None:
        origin_ok = ws.headers.get("origin") in allowed_origins
        host_ok = ws.headers.get("host") in allowed_hosts
        token_ok = secrets.compare_digest(ws.query_params.get("token", ""), ctx.token)
        if not (origin_ok and host_ok and token_ok):
            await ws.close(code=4403)
            return
        await ws.accept()
        try:
            async for event in ctx.bus.subscribe():
                await ws.send_json(event)
        except (WebSocketDisconnect, RuntimeError):
            pass

    # -- the interface itself ------------------------------------------------------

    if (ctx.static_dir / "index.html").exists():

        @app.get("/")
        @app.get("/index.html")
        def page() -> HTMLResponse:
            """The page, carrying the saved appearance so it applies before the first paint
            (an inline script would break the content policy; a meta tag does not)."""
            look = html.escape(load_settings(ctx.settings_path).appearance.model_dump_json(), quote=True)
            text = (ctx.static_dir / "index.html").read_text()
            text = text.replace("<head>", f'<head>\n    <meta name="meitapo-appearance" content="{look}" />', 1)
            return HTMLResponse(text, headers={"Cache-Control": "no-store"})

        app.mount("/", StaticFiles(directory=ctx.static_dir, html=True), name="ui")
    else:

        @app.get("/")
        def no_ui() -> Response:
            return Response("The interface is not built. Run: npm --prefix frontend run build", media_type="text/plain")

    return app
