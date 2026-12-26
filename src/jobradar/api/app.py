"""Search API and page. Local only: 127.0.0.1, GET requests, read-only database sessions."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from typing import Annotated, Any
from urllib.parse import urlencode

import asyncpg
import pycountry
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi import Path as PathParam
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .. import db
from ..config import settings
from . import search as S

log = logging.getLogger("jobradar.api")
HERE = Path(__file__).parent
STATS_TTL_S = 60.0

HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                               "img-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
}


class LocalOnly:
    """Refuse other Host names and methods. The host check stops DNS rebinding: a web page whose own
    domain is pointed at 127.0.0.1 could otherwise read this service through the user's browser."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        if scope["type"] != "http":
            return  # no websockets here
        hosts = [v.decode("latin-1") for k, v in scope["headers"] if k == b"host"]
        response: Response | None = None
        if len(hosts) != 1 or not re.fullmatch(r"(127\.0\.0\.1|localhost)(:\d{1,5})?", hosts[0], re.I):
            response = PlainTextResponse("Host not allowed\n", 400)
        elif scope["method"] != "GET":
            response = PlainTextResponse("Only GET is allowed\n", 405, {"Allow": "GET"})

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                message["headers"] = [*message["headers"],
                                      *((k.lower().encode(), v.encode()) for k, v in HEADERS.items())]
            await send(message)

        await (response or self.app)(scope, receive, send_with_headers)


class Cached:
    """Whole-table counts take longer than a search. Serve the last value and refresh it in the
    background when it is old, so only the very first request waits."""

    def __init__(self, load: Callable[[], Awaitable[dict[str, Any]]], ttl: float = STATS_TTL_S) -> None:
        self.load, self.ttl = load, ttl
        self.value: dict[str, Any] | None = None
        self.at = 0.0
        self.task: asyncio.Task[None] | None = None

    async def _refresh(self) -> None:
        self.value = await self.load()
        self.at = monotonic()

    async def get(self) -> dict[str, Any]:
        if self.value is None or monotonic() - self.at > self.ttl:
            if self.task is None or self.task.done():
                self.task = asyncio.create_task(self._refresh())
                self.task.add_done_callback(_log_failure)
        if self.value is None and self.task:
            await asyncio.shield(self.task)
        assert self.value is not None
        return self.value


def _log_failure(task: asyncio.Task[None]) -> None:
    if not task.cancelled() and (error := task.exception()):
        log.error("refresh failed: %r", error)


def create_app(dsn: str | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        pool = await asyncpg.create_pool(
            dsn or settings.dsn, min_size=1, max_size=6, init=db._init, command_timeout=15,
            server_settings={
                "application_name": "jobradar-api",
                "default_transaction_read_only": "on",
                "statement_timeout": "10000",
                "jit": "off",  # compiling costs more than these short queries
                # The best plan depends on the values: "python" and "zookeeper" need different indexes.
                "plan_cache_mode": "force_custom_plan",
                # The data is in memory or on a fast disk, and checking text costs more than the default says.
                "random_page_cost": "1.1",
                "cpu_operator_cost": "0.02",
            })

        def cached(query: Callable[[asyncpg.Connection], Awaitable[dict[str, Any]]]) -> Cached:
            async def load() -> dict[str, Any]:
                async with pool.acquire() as conn:
                    return await query(conn)

            return Cached(load)

        app.state.pool, app.state.stats, app.state.facets = pool, cached(S.stats), cached(S.facets)
        yield
        for cache in (app.state.stats, app.state.facets):
            if cache.task:
                cache.task.cancel()
        await pool.close()

    # The built-in /docs page loads scripts from a CDN, so it is off; /openapi.json stays.
    app = FastAPI(title="Job Radar", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.add_middleware(LocalOnly)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    _add_errors(app)
    _add_api(app)
    _add_pages(app)
    return app


# ---- errors ------------------------------------------------------------------------------------------

def _error(request: Request, status: int, message: str, detail: Any = None) -> Response:
    if request.url.path.startswith("/api/"):
        return JSONResponse({"error": message, "detail": detail}, status)
    return templates.TemplateResponse(request, "error.html", {"status": status, "message": message}, status)


def _add_errors(app: FastAPI) -> None:
    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError) -> Response:
        detail = [{"field": ".".join(str(x) for x in e["loc"][1:]), "problem": e["msg"]}
                  for e in exc.errors()]
        return _error(request, 422, "A filter has a value that is not allowed.", detail)

    @app.exception_handler(S.BadCursor)
    async def bad_cursor(request: Request, exc: S.BadCursor) -> Response:
        return _error(request, 422, "This page link does not belong to this search.")

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> Response:
        return _error(request, exc.status_code, str(exc.detail))

    async def database_error(request: Request, exc: Exception) -> Response:
        log.error("database error: %r", exc)
        return _error(request, 503, "The database did not answer in time. Try again in a moment.")

    for kind in (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, TimeoutError):
        app.add_exception_handler(kind, database_error)


# ---- JSON --------------------------------------------------------------------------------------------

JobId = Annotated[int, PathParam(ge=1, le=2**63 - 1)]


async def run_search(request: Request, p: S.SearchParams) -> dict[str, Any]:
    async with request.app.state.pool.acquire() as conn:
        return await S.search(conn, p)


async def load_job(request: Request, job_id: int) -> dict[str, Any]:
    async with request.app.state.pool.acquire() as conn:
        job = await S.job_detail(conn, job_id)
    if job is None:
        raise HTTPException(404, "There is no job with this number.")
    return job


def _add_api(app: FastAPI) -> None:
    @app.get("/healthz")
    async def healthz(request: Request) -> dict[str, str]:
        await request.app.state.pool.fetchval("SELECT 1")
        return {"status": "ok"}

    @app.get("/api/jobs")
    async def jobs(request: Request, p: Annotated[S.SearchParams, Query()]) -> dict[str, Any]:
        return await run_search(request, p)

    @app.get("/api/jobs/{job_id}")
    async def job(request: Request, job_id: JobId) -> dict[str, Any]:
        return await load_job(request, job_id)

    @app.get("/api/stats")
    async def stats(request: Request) -> dict[str, Any]:
        return await request.app.state.stats.get()

    @app.get("/api/facets")
    async def facets(request: Request) -> dict[str, Any]:
        return await request.app.state.facets.get()


# ---- pages -------------------------------------------------------------------------------------------

LEVELS = {"intern": "Intern", "junior": "Junior", "mid": "Mid", "senior": "Senior", "lead": "Lead",
          "manager": "Manager", "director": "Director", "executive": "Executive", "unknown": "Not stated"}
WORKPLACES = {"remote": "Remote", "hybrid": "Hybrid", "onsite": "On site", "unknown": "Not stated"}
AGES = {1: "Last 24 hours", 3: "Last 3 days", 7: "Last 7 days", 14: "Last 14 days", 30: "Last 30 days",
        90: "Last 90 days"}
SKILL_NAMES = {"sql": "SQL", "postgresql": "PostgreSQL", "mysql": "MySQL", "mongodb": "MongoDB", "etl": "ETL",
               "aws": "AWS", "gcp": "GCP", "javascript": "JavaScript", "typescript": "TypeScript",
               "node.js": "Node.js", ".net": ".NET", "php": "PHP", "pytorch": "PyTorch", "dbt": "dbt",
               "tensorflow": "TensorFlow", "llm": "LLM", "fastapi": "FastAPI", "graphql": "GraphQL",
               "power bi": "Power BI", "sap": "SAP", "bigquery": "BigQuery", "pandas": "pandas"}


def country_name(code: str) -> str:
    found = pycountry.countries.get(alpha_2=code)
    return str(getattr(found, "common_name", found.name)).split(",")[0] if found else code


def skill_name(value: str) -> str:
    return SKILL_NAMES.get(value, value[:1].upper() + value[1:])


def day(value: datetime) -> str:
    return f"{value.day} {value:%b %Y}"


def ago(value: datetime) -> str:
    days = (datetime.now(UTC).date() - value.astimezone(UTC).date()).days
    if days <= 0:
        return "today"
    return "yesterday" if days == 1 else f"{days} days ago" if days <= 30 else day(value)


def money(job: dict[str, Any]) -> str | None:
    values = [f"{v:,.0f}" for v in dict.fromkeys((job["salary_min"], job["salary_max"])) if v]
    parts = ["–".join(values), job["salary_currency"], job["salary_period"]]
    return " ".join(p for p in parts if p) if values else None


templates = Jinja2Templates(directory=HERE / "templates")
templates.env.filters.update(country=country_name, skill=skill_name, ago=ago, day=day, money=money)
templates.env.globals.update(LEVELS=LEVELS, WORKPLACES=WORKPLACES, AGES=AGES)
templates.env.trim_blocks = templates.env.lstrip_blocks = True


def _pairs(p: S.SearchParams) -> list[tuple[str, str]]:
    """The search as query parameters, without defaults and without the page position."""
    out: list[tuple[str, str]] = []
    for key, value in p.model_dump(exclude_defaults=True, exclude={"cursor"}).items():
        for v in value if isinstance(value, list) else [value]:
            if v is not None:
                out.append((key, str(v).lower() if isinstance(v, bool) else str(v)))
    return out


def _chips(p: S.SearchParams) -> list[dict[str, str]]:
    """The filters in use, each with a link to the same search without it."""
    pairs = _pairs(p)
    names: dict[str, Callable[[str], str]] = {
        "q": lambda v: f"“{v}”", "company": lambda v: f"Company: {v}",
        "country": lambda v: country_name(v.upper()),
        "workplace": lambda v: "Workplace not stated" if v == "unknown" else WORKPLACES[v],
        "level": lambda v: "Level not stated" if v == "unknown" else LEVELS[v], "skills": skill_name,
        "remote": lambda v: "Remote" if v == "true" else "Not remote",
        "alerted": lambda v: "Matches my profile",
        "posted_within_days": lambda v: AGES.get(int(v), f"Last {v} days"),
        "include_closed": lambda v: "Closed jobs too", "include_duplicates": lambda v: "Duplicates shown"}
    return [{"label": names[k](v), "href": "/?" + urlencode([x for x in pairs if x != (k, v)])}
            for k, v in pairs if k in names]


def _options(rows: list[dict[str, Any]], chosen: list[str],
             name: Callable[[str], str]) -> list[dict[str, Any]]:
    """Chosen values first, also when the collection has none of them right now."""
    counts = {r["value"]: r["count"] for r in rows}
    order = [v for v in chosen if v] + [v for v in counts if v not in chosen]
    return [{"value": v, "label": name(v), "count": counts.get(v, 0), "on": v in chosen} for v in order]


def _add_pages(app: FastAPI) -> None:
    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    async def index(request: Request, p: Annotated[S.SearchParams, Query()]) -> Response:
        state = request.app.state
        result, facets, stats = await asyncio.gather(
            run_search(request, p), state.facets.get(), state.stats.get())
        next_url = None
        if result["next_cursor"]:
            next_url = "/?" + urlencode([*_pairs(p), ("cursor", result["next_cursor"])])
        return templates.TemplateResponse(request, "index.html", {
            "p": p, "result": result, "stats": stats, "chips": _chips(p), "next_url": next_url,
            "first_url": "/?" + urlencode(_pairs(p)),
            "countries": _options(facets["countries"], [c.upper() for c in p.country], country_name),
            "skills": _options(facets["skills"], [s.lower() for s in p.skills], skill_name),
            "level_counts": {r["value"]: r["count"] for r in facets["levels"]},
            "workplace_counts": {r["value"]: r["count"] for r in facets["workplaces"]},
        })

    @app.get("/jobs/{job_id}", response_class=HTMLResponse, include_in_schema=False)
    async def job_page(request: Request, job_id: JobId, pane: bool = False) -> Response:
        """pane=true gives only the article, for the side panel on wide screens."""
        job = await load_job(request, job_id)
        return templates.TemplateResponse(request, "_job.html" if pane else "job.html", {"job": job})


app = create_app()
