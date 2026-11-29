"""FastAPI application factory."""

import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from gnosis.accounts import bootstrap_admin
from gnosis.config import Settings
from gnosis.context.db import make_engine
from gnosis.ingestion.llm import Assistant, make_assistant
from gnosis.roles import RoleRegistry
from gnosis.storage import ObjectStore, SecretStore
from gnosis_api import dev, problems
from gnosis_api.auth import HS256DevVerifier, TokenVerifier
from gnosis_api.routers import (
    admin,
    audit,
    auth,
    change_sets,
    chat,
    dashboard,
    discovery,
    distribution,
    documents,
    drafts,
    entities,
    guides,
    packages,
    topology,
    transact,
)

log = logging.getLogger("gnosis_api")
STATIC = Path(__file__).resolve().parent / "static"
CSP = (
    "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
    "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)


def _bootstrap(settings: Settings, engine: Engine) -> None:
    if not settings.bootstrap_admin_username or settings.bootstrap_admin_password is None:
        return
    try:
        with engine.begin() as conn:
            created = bootstrap_admin(
                conn, settings.bootstrap_admin_username, settings.bootstrap_admin_password.get_secret_value()
            )
        if created:
            log.warning("Created initial administrator %r", settings.bootstrap_admin_username)
    except (SQLAlchemyError, ValueError) as exc:
        log.error("Could not create the initial administrator: %s", exc)


def create_app(
    settings: Settings | None = None,
    engine: Engine | None = None,
    verifier: TokenVerifier | None = None,
    roles: RoleRegistry | None = None,
    assistant: Assistant | None = None,
) -> FastAPI:
    settings = settings or Settings()
    if settings.dev_mode:
        dev.check_dev_mode(settings)
    minter: HS256DevVerifier | None = None
    if settings.jwt_hs256_secret is not None:
        minter = HS256DevVerifier(
            settings.jwt_hs256_secret.get_secret_value(), settings.jwt_audience, settings.jwt_issuer
        )
    eng = engine or make_engine(settings.database_url)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        _bootstrap(settings, eng)
        yield

    app = FastAPI(
        title="GnosisLync Intelligence API",
        version="0.2.0",
        lifespan=lifespan,
        description="Governed banking knowledge: capture (widgets, documents, chat, discovery), human "
        "review, packages. Authenticate with `POST /v1/auth/login` (or an API token from an "
        "administrator) and send `Authorization: Bearer <token>`, `X-Gnosis-Purpose` and, for one "
        "organisation, `X-Gnosis-Tenant`.",
    )
    app.state.settings = settings
    app.state.engine = eng
    app.state.verifier = verifier or minter
    app.state.minter = minter
    app.state.roles = roles or RoleRegistry.load(settings.roles_dir)
    app.state.objects = ObjectStore(settings.data_dir)
    secret_key = settings.secret_key.get_secret_value() if settings.secret_key else None
    app.state.secrets = SecretStore(settings.data_dir, secret_key)
    app.state.assistant = assistant or make_assistant(settings.llm_provider, settings.llm_model)
    problems.install(app)

    @app.middleware("http")
    async def security_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        if not request.url.path.startswith(("/docs", "/redoc", "/openapi.json", "/studio")):
            response.headers.setdefault("Content-Security-Policy", CSP)
            response.headers.setdefault("X-Frame-Options", "DENY")
        return response

    @app.get("/healthz", tags=["ops"])
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/", include_in_schema=False)
    def root() -> RedirectResponse:
        return RedirectResponse("/app/")

    @app.get("/app/", include_in_schema=False)
    def studio_app() -> FileResponse:
        return FileResponse(STATIC / "app" / "index.html", media_type="text/html")

    app.mount("/app/static", StaticFiles(directory=STATIC / "app"), name="app-static")

    for r in (
        auth,
        admin,
        entities,
        change_sets,
        distribution,
        packages,
        topology,
        drafts,
        documents,
        chat,
        discovery,
        transact,
        audit,
        dashboard,
    ):
        app.include_router(r.router)
    app.include_router(guides.router)
    if settings.dev_mode:
        app.include_router(dev.router(settings))
    return app
