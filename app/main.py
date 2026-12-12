"""Prilavok web application entry point."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app import __version__
from app.db import resolve_db_path
from app.formatting import format_money, format_signed_money
from app.seed_demo import ensure_demo_seed
from app.services import management
from app.services.dashboard import load_dashboard
from app.services.management import ActionResult, ManagementError, load_management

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
        """Render the current day dashboard."""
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

    def render_management(
        request: Request,
        *,
        action: ActionResult | None = None,
        error: str | None = None,
        status_code: int = 200,
    ) -> HTMLResponse:
        view = load_management(request.app.state.db_path)
        return templates.TemplateResponse(
            request=request,
            name="manage.html",
            context={
                "project_name": "Прилавок",
                "app_version": __version__,
                "active_page": "manage",
                "shell": view.shell,
                "view": view,
                "action": action,
                "error": error,
            },
            status_code=status_code,
        )

    @application.get("/manage", response_class=HTMLResponse, tags=["pages"])
    def management_page(request: Request) -> HTMLResponse:
        """Render the morning purchase, price, and promo screen."""
        return render_management(request)

    @application.post("/manage/purchase", response_class=HTMLResponse, tags=["actions"])
    def purchase(
        request: Request,
        listing_id: int = Form(...),
        qty: int = Form(...),
    ) -> HTMLResponse:
        """Buy stock for one listing and show the updated screen."""
        try:
            action = management.purchase(request.app.state.db_path, listing_id, qty)
        except ManagementError as exc:
            return render_management(request, error=str(exc), status_code=400)
        return render_management(request, action=action)

    @application.post("/manage/price", response_class=HTMLResponse, tags=["actions"])
    def price(
        request: Request,
        listing_id: int = Form(...),
        price: int = Form(...),
    ) -> HTMLResponse:
        """Change one listing price and show the updated screen."""
        try:
            action = management.set_price(request.app.state.db_path, listing_id, price)
        except ManagementError as exc:
            return render_management(request, error=str(exc), status_code=400)
        return render_management(request, action=action)

    @application.post("/manage/promo", response_class=HTMLResponse, tags=["actions"])
    def promo(
        request: Request,
        listing_id: int = Form(...),
        discount: int = Form(...),
    ) -> HTMLResponse:
        """Apply or clear one manual promo and show the updated screen."""
        try:
            action = management.set_promo(request.app.state.db_path, listing_id, discount)
        except ManagementError as exc:
            return render_management(request, error=str(exc), status_code=400)
        return render_management(request, action=action)

    return application


app = create_app()
