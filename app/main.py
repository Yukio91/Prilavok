"""Prilavok web application entry point."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app import __version__
from app.db import init_db, resolve_db_path
from app.seed_demo import ensure_demo_seed

BASE_DIR = Path(__file__).resolve().parent


def create_app(db_path: str | Path | None = None) -> FastAPI:
    """Create and configure the FastAPI application."""
    resolved_db_path = resolve_db_path(db_path)

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        application.state.db_path = init_db(resolved_db_path)
        ensure_demo_seed(resolved_db_path)
        yield

    application = FastAPI(
        title="Prilavok",
        description="От ларька до торговой сети",
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )
    application.mount(
        "/static",
        StaticFiles(directory=BASE_DIR / "static"),
        name="static",
    )
    templates = Jinja2Templates(directory=BASE_DIR / "templates")

    @application.get("/health", tags=["system"])
    def health() -> dict[str, str]:
        """Liveness probe used by Render and local checks."""
        return {"status": "ok"}

    @application.get("/", response_class=HTMLResponse, tags=["pages"])
    def index(request: Request) -> HTMLResponse:
        """Render the bootstrap landing page."""
        return templates.TemplateResponse(
            request=request,
            name="index.html",
            context={
                "project_name": "Прилавок",
                "app_version": __version__,
            },
        )

    return application


app = create_app()
