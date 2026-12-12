"""Prilavok web application entry point."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app import __version__
from app.db import resolve_db_path
from app.formatting import format_money, format_signed_money
from app.seed_demo import ensure_demo_seed
from app.services.dashboard import load_dashboard

BASE_DIR = Path(__file__).resolve().parent


def create_app(db_path: str | Path | None = None) -> FastAPI:
    """Create and configure the FastAPI application."""
    resolved_db_path = resolve_db_path(db_path)

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        application.state.db_path = resolved_db_path
        ensure_demo_seed(resolved_db_path)
        yield

    application = FastAPI(
        title="Prilavok",
        description="От ларька до торговой сети",
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )
    application.state.db_path = resolved_db_path
    application.mount(
        "/static",
        StaticFiles(directory=BASE_DIR / "static"),
        name="static",
    )
    templates = Jinja2Templates(directory=BASE_DIR / "templates")
    templates.env.filters["money"] = format_money
    templates.env.filters["signed_money"] = format_signed_money

    @application.get("/health", tags=["system"])
    def health() -> dict[str, str]:
        """Liveness probe used by Render and local checks."""
        return {"status": "ok"}

    @application.get("/", response_class=HTMLResponse, tags=["pages"])
    def dashboard(request: Request) -> HTMLResponse:
        """Render the current morning dashboard."""
        view = load_dashboard(request.app.state.db_path)
        return templates.TemplateResponse(
            request=request,
            name="dashboard.html",
            context={
                "project_name": "Прилавок",
                "app_version": __version__,
                "active_page": "today",
                "shell": view.shell,
                "view": view,
            },
        )

    return application


app = create_app()
