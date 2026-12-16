"""Prilavok web application entry point."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app import __version__
from app.db import resolve_db_path
from app.formatting import (
    format_money,
    format_plural,
    format_ru_number,
    format_signed_money,
    format_weight,
)
from app.seed_demo import ensure_game_seed
from app.services import management
from app.services.automation_settings import (
    AutomationSettingsAction,
    AutomationSettingsError,
    AutomationSettingsStateError,
    load_automation_settings,
    save_automation_settings,
)
from app.services.bulk_history import (
    BulkHistoryError,
    BulkHistoryInputError,
    BulkHistoryResult,
    BulkHistoryStateError,
    generate_bulk_history,
    load_bulk_history,
)
from app.services.catalog_import import (
    CatalogImportError,
    CatalogImportResult,
    CatalogImportStateError,
    import_catalog_csv,
    load_catalog,
)
from app.services.daily_events import (
    DailyEventAction,
    DailyEventError,
    resolve_daily_event,
)
from app.services.dashboard import DashboardStateError, load_dashboard
from app.services.day import DayBalanceError, DayStateError, close_day
from app.services.day_cycle import DayCycleError, start_next_day
from app.services.goal import restart_game
from app.services.journal import load_journal
from app.services.live_day import LiveDayError, arrive_buyer, load_live_day
from app.services.management import (
    ActionResult,
    ManagementInputError,
    ManagementStateError,
    load_management,
)
from app.services.model import (
    ModelError,
    ModelInputError,
    ModelResetAction,
    ModelStateError,
    load_model,
    reset_weights,
)
from app.services.owner import OwnerAction, OwnerError, withdraw
from app.services.progression import (
    ProgressionError,
    ProgressionInputError,
    ProgressionResult,
    buy_progression,
)
from app.services.report import ReportError, ReportStateError, load_report
from app.services.state_transfer import (
    ImportResult,
    StateTransferError,
    export_state,
    import_state,
)
from app.services.tutorial import TutorialInputError, advance_tutorial

BASE_DIR = Path(__file__).resolve().parent
SQLITE_INT_MAX = 2**63 - 1


def _optional_int(raw: str | None) -> int | None:
    """Parse a query-string number, treating blank or invalid input as absent."""
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        value = int(text)
    except ValueError:
        return None
    if not -SQLITE_INT_MAX - 1 <= value <= SQLITE_INT_MAX:
        return None
    return value


def _required_form_int(raw: str | None) -> int:
    """Parse a required form number, using zero as the services' invalid value."""
    parsed = _optional_int(raw)
    return 0 if parsed is None else parsed


def _optional_form_int(raw: str | None) -> int | None:
    """Parse an optional form number while keeping invalid input distinct from blank."""
    if raw is None or not raw.strip():
        return None
    parsed = _optional_int(raw)
    return 0 if parsed is None else parsed


def _form_flag(raw: str | None) -> bool:
    """Treat a present, non-false checkbox value as enabled."""
    if raw is None:
        return False
    return raw.strip().lower() not in {"", "0", "false", "off", "no"}


def create_app(db_path: str | Path | None = None) -> FastAPI:
    """Create and configure the FastAPI application."""
    resolved_db_path = resolve_db_path(db_path)

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        application.state.db_path = resolved_db_path
        ensure_game_seed(resolved_db_path)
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
    templates.env.filters["weight"] = format_weight
    templates.env.filters["ru_number"] = format_ru_number
    templates.env.filters["plural"] = format_plural

    @application.get("/health", tags=["system"])
    def health() -> dict[str, str]:
        """Liveness probe used by deployment and local checks."""
        return {"status": "ok"}

    def render_state_error(request: Request, _exc: Exception) -> HTMLResponse:
        """Show a Russian recovery page for inconsistent saved game state."""
        return templates.TemplateResponse(
            request=request,
            name="error.html",
            context={
                "project_name": "Прилавок",
                "app_version": __version__,
                "active_page": "error",
                "shell": None,
            },
            status_code=500,
        )

    for state_error in (
        DashboardStateError,
        ManagementStateError,
        AutomationSettingsStateError,
        BulkHistoryStateError,
        ModelStateError,
        ReportStateError,
        CatalogImportStateError,
    ):
        application.exception_handler(state_error)(render_state_error)

    def render_dashboard(
        request: Request,
        *,
        error: str | None = None,
        started_day: int | None = None,
        owner_action: OwnerAction | None = None,
        owner_error: str | None = None,
        progress_action: ProgressionResult | None = None,
        progress_error: str | None = None,
        event_action: DailyEventAction | None = None,
        event_error: str | None = None,
        status_code: int = 200,
    ) -> HTMLResponse:
        view = load_dashboard(request.app.state.db_path)
        if not view.open_day or started_day != view.shell.day:
            started_day = None
        return templates.TemplateResponse(
            request=request,
            name="dashboard.html",
            context={
                "project_name": "Прилавок",
                "app_version": __version__,
                "active_page": "today",
                "shell": view.shell,
                "view": view,
                "error": error,
                "started_day": started_day,
                "owner_action": owner_action,
                "owner_error": owner_error,
                "progress_action": progress_action,
                "progress_error": progress_error,
                "event_action": event_action,
                "event_error": event_error,
            },
            status_code=status_code,
        )

    @application.get("/", response_class=HTMLResponse, tags=["pages"])
    def dashboard(request: Request, started: int | None = None) -> HTMLResponse:
        """Render the current day dashboard."""
        return render_dashboard(request, started_day=started)

    def render_live_panel(
        request: Request,
        *,
        result=None,
        error: str | None = None,
        status_code: int = 200,
    ) -> HTMLResponse:
        dashboard_view = load_dashboard(request.app.state.db_path)
        return templates.TemplateResponse(
            request=request,
            name="_live_panel.html",
            context={
                "project_name": "Прилавок",
                "app_version": __version__,
                "active_page": "today",
                "shell": dashboard_view.shell,
                "view": {
                    "live": load_live_day(request.app.state.db_path),
                    "shell": dashboard_view.shell,
                    "pending_event": dashboard_view.pending_event,
                },
                "result": result,
                "live_error": error,
            },
            status_code=status_code,
        )

    @application.post("/live/buyer", response_class=HTMLResponse, tags=["actions"])
    def live_buyer(request: Request) -> HTMLResponse:
        """Serve one real live buyer, usually through the HTMX panel."""
        is_partial = request.headers.get("HX-Request", "").lower() == "true"
        try:
            result = arrive_buyer(request.app.state.db_path)
        except LiveDayError as exc:
            if is_partial:
                return render_live_panel(request, error=str(exc), status_code=400)
            return RedirectResponse(url="/", status_code=303)
        if is_partial:
            return render_live_panel(request, result=result)
        return RedirectResponse(url="/", status_code=303)

    def render_report(
        request: Request,
        *,
        day: int | None = None,
        error: str | None = None,
        status_code: int = 200,
    ) -> HTMLResponse:
        view = None
        if error is None:
            try:
                view = load_report(request.app.state.db_path, day=day)
            except (ReportError, ValueError):
                error = (
                    "Отчёт сейчас недоступен: состояние игры изменилось. "
                    "Вернитесь на дашборд и обновите страницу."
                )
                status_code = 400
        return templates.TemplateResponse(
            request=request,
            name="report.html",
            context={
                "project_name": "Прилавок",
                "app_version": __version__,
                "active_page": "report",
                "shell": view.shell if view is not None else None,
                "view": view,
                "error": error,
            },
            status_code=status_code,
        )

    @application.get("/report", response_class=HTMLResponse, tags=["pages"])
    def report_page(request: Request, day: int | None = None) -> HTMLResponse:
        """Render the current or latest closed day report."""
        return render_report(request, day=day)

    @application.post("/day/close", tags=["actions"], response_model=None)
    def close_day_action(request: Request) -> RedirectResponse | HTMLResponse:
        """Simulate the open day and show its evening report."""
        try:
            report = close_day(request.app.state.db_path)
        except DayStateError:
            return RedirectResponse(url="/report", status_code=303)
        except DayBalanceError:
            return render_dashboard(
                request,
                error=(
                    "День нельзя закрыть: выручки не хватит на аренду. "
                    "Проверьте остатки, цены и промо."
                ),
                status_code=400,
            )
        return RedirectResponse(url=f"/report?day={report.day}", status_code=303)

    @application.post("/day/next", tags=["actions"])
    def next_day_action(request: Request) -> RedirectResponse:
        """Open the next morning, then show its dashboard."""
        try:
            result = start_next_day(request.app.state.db_path)
        except DayCycleError:
            return RedirectResponse(url="/report", status_code=303)
        return RedirectResponse(url=f"/?started={result.day}", status_code=303)

    @application.post(
        "/owner/withdraw",
        response_class=HTMLResponse,
        tags=["actions"],
    )
    def owner_withdraw(request: Request, amount: str = Form("")) -> HTMLResponse:
        """Move free morning cash from the business to the owner."""
        try:
            action = withdraw(_required_form_int(amount), request.app.state.db_path)
        except OwnerError as exc:
            return render_dashboard(
                request,
                owner_error=str(exc),
                status_code=400,
            )
        return render_dashboard(request, owner_action=action)

    @application.post("/tutorial/step", tags=["actions"])
    def tutorial_step(
        request: Request,
        action: str = Form(""),
    ) -> RedirectResponse:
        """Move the first-run tutorial and return to its panel."""
        try:
            advance_tutorial(request.app.state.db_path, action=action)
        except TutorialInputError:
            pass
        return RedirectResponse(url="/#tutorial", status_code=303)

    @application.post("/tutorial/reset", tags=["actions"])
    def tutorial_reset(request: Request) -> RedirectResponse:
        """Restart the first-run tutorial from its first step."""
        advance_tutorial(request.app.state.db_path, action="restart")
        return RedirectResponse(url="/#tutorial", status_code=303)

    @application.post("/events/choose", response_class=HTMLResponse, tags=["actions"])
    def choose_daily_event(
        request: Request,
        choice: str = Form(""),
    ) -> HTMLResponse:
        """Resolve today's pending event and show its consequences."""
        try:
            action = resolve_daily_event(
                request.app.state.db_path,
                choice=choice.strip(),
            )
        except DailyEventError as exc:
            return render_dashboard(
                request,
                event_error=str(exc),
                status_code=400,
            )
        return render_dashboard(request, event_action=action)

    @application.post(
        "/progression/buy",
        response_class=HTMLResponse,
        tags=["actions"],
    )
    def buy_next_level(
        request: Request,
        level: str = Form(""),
    ) -> HTMLResponse:
        """Pay for the next store level from the dashboard."""
        try:
            action = buy_progression(
                request.app.state.db_path,
                level=_required_form_int(level),
            )
        except ProgressionInputError as exc:
            return render_dashboard(
                request,
                progress_error=str(exc),
                status_code=400,
            )
        except ProgressionError:
            return render_dashboard(
                request,
                progress_error=(
                    "Развитие сейчас недоступно. Обновите страницу и "
                    "проверьте день, кассу и итог партии."
                ),
                status_code=400,
            )
        return render_dashboard(request, progress_action=action)

    @application.post("/game/restart", tags=["actions"])
    def restart_current_game(request: Request) -> RedirectResponse:
        """Discard the current party and rebuild the demo game."""
        restart_game(request.app.state.db_path)
        return RedirectResponse(url="/", status_code=303)

    def render_management(
        request: Request,
        *,
        action: ActionResult | None = None,
        error: str | None = None,
        query: str = "",
        store_id: int | None = None,
        status: str | None = None,
        status_code: int = 200,
    ) -> HTMLResponse:
        view = load_management(
            request.app.state.db_path,
            query=query,
            store_id=store_id,
            status=status,
        )
        is_partial = request.headers.get("HX-Request", "").lower() == "true"
        return templates.TemplateResponse(
            request=request,
            name="_manage_shelves.html" if is_partial else "manage.html",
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
    def management_page(
        request: Request,
        q: str = "",
        store: str | None = None,
        status: str | None = None,
    ) -> HTMLResponse:
        """Render shelf controls in the morning and a read-only view after close."""
        return render_management(
            request,
            query=q,
            store_id=_optional_int(store),
            status=status,
        )

    @application.post("/manage/purchase", response_class=HTMLResponse, tags=["actions"])
    def purchase(
        request: Request,
        listing_id: str = Form(""),
        qty: str = Form(""),
    ) -> HTMLResponse:
        """Buy stock for one listing and show the updated screen."""
        try:
            action = management.purchase(
                request.app.state.db_path,
                _required_form_int(listing_id),
                _required_form_int(qty),
            )
        except ManagementInputError as exc:
            return render_management(request, error=str(exc), status_code=400)
        except ManagementStateError:
            return render_management(
                request,
                error=(
                    "Состояние дня изменилось, поэтому покупку выполнить нельзя. "
                    "Обновите страницу и попробуйте снова."
                ),
                status_code=400,
            )
        return render_management(request, action=action)

    @application.post("/manage/price", response_class=HTMLResponse, tags=["actions"])
    def price(
        request: Request,
        listing_id: str = Form(""),
        price: str = Form(""),
    ) -> HTMLResponse:
        """Change one listing price and show the updated screen."""
        try:
            action = management.set_price(
                request.app.state.db_path,
                _required_form_int(listing_id),
                _required_form_int(price),
            )
        except ManagementInputError as exc:
            return render_management(request, error=str(exc), status_code=400)
        except ManagementStateError:
            return render_management(
                request,
                error=(
                    "Состояние дня изменилось, поэтому цену изменить нельзя. "
                    "Обновите страницу и попробуйте снова."
                ),
                status_code=400,
            )
        return render_management(request, action=action)

    @application.post("/manage/promo", response_class=HTMLResponse, tags=["actions"])
    def promo(
        request: Request,
        listing_id: str = Form(""),
        discount: str = Form(""),
    ) -> HTMLResponse:
        """Apply or clear one manual promo and show the updated screen."""
        parsed_discount = _optional_int(discount)
        try:
            action = management.set_promo(
                request.app.state.db_path,
                _required_form_int(listing_id),
                -1 if parsed_discount is None else parsed_discount,
            )
        except ManagementInputError as exc:
            return render_management(request, error=str(exc), status_code=400)
        except ManagementStateError:
            return render_management(
                request,
                error=(
                    "Состояние дня изменилось, поэтому промо изменить нельзя. "
                    "Обновите страницу и попробуйте снова."
                ),
                status_code=400,
            )
        return render_management(request, action=action)

    def render_catalog(
        request: Request,
        *,
        result: CatalogImportResult | None = None,
        error: str | None = None,
        query: str = "",
        status_code: int = 200,
    ) -> HTMLResponse:
        view = load_catalog(request.app.state.db_path, query=query)
        return templates.TemplateResponse(
            request=request,
            name="catalog.html",
            context={
                "project_name": "Прилавок",
                "app_version": __version__,
                "active_page": "catalog",
                "shell": view.shell,
                "view": view,
                "result": result,
                "error": error,
            },
            status_code=status_code,
        )

    @application.get("/catalog", response_class=HTMLResponse, tags=["pages"])
    def catalog_page(
        request: Request,
        q: str = "",
    ) -> HTMLResponse:
        """Render the product catalog and CSV import form."""
        return render_catalog(request, query=q)

    @application.post("/catalog/import", response_class=HTMLResponse, tags=["actions"])
    async def catalog_import(
        request: Request,
        file: UploadFile | None = File(None),  # noqa: B008
    ) -> HTMLResponse:
        """Import a validated CSV catalog in one morning transaction."""
        if file is None:
            return render_catalog(
                request,
                error="Выберите CSV-файл каталога и попробуйте снова.",
                status_code=400,
            )
        raw = await file.read()
        try:
            result = import_catalog_csv(request.app.state.db_path, raw=raw)
        except CatalogImportError as exc:
            return render_catalog(request, error=str(exc), status_code=400)
        return render_catalog(request, result=result)

    def render_automation(
        request: Request,
        *,
        action: AutomationSettingsAction | None = None,
        error: str | None = None,
        status_code: int = 200,
    ) -> HTMLResponse:
        view = load_automation_settings(request.app.state.db_path)
        return templates.TemplateResponse(
            request=request,
            name="automation.html",
            context={
                "project_name": "Прилавок",
                "app_version": __version__,
                "active_page": "automation",
                "shell": view.shell,
                "view": view,
                "action": action,
                "error": error,
            },
            status_code=status_code,
        )

    @application.get("/automation", response_class=HTMLResponse, tags=["pages"])
    def automation_page(request: Request) -> HTMLResponse:
        """Render the auto-order and auto-promo settings."""
        return render_automation(request)

    @application.post("/automation", response_class=HTMLResponse, tags=["actions"])
    def automation_save(
        request: Request,
        order_enabled: str | None = Form(None),
        order_target_days: str = Form(""),
        promo_enabled: str | None = Form(None),
        promo_discount: str = Form(""),
        promo_trigger_days: str = Form(""),
        cash_reserve: str = Form("0"),
        order_store_id: str = Form(""),
        order_product_id: str = Form(""),
        promo_store_id: str = Form(""),
        promo_product_id: str = Form(""),
    ) -> HTMLResponse:
        """Save morning automation rules and show the updated screen."""
        try:
            action = save_automation_settings(
                request.app.state.db_path,
                order_enabled=_form_flag(order_enabled),
                order_target_days=order_target_days,
                promo_enabled=_form_flag(promo_enabled),
                promo_discount=promo_discount,
                promo_trigger_days=promo_trigger_days,
                cash_reserve=cash_reserve,
                order_store_id=order_store_id,
                order_product_id=order_product_id,
                promo_store_id=promo_store_id,
                promo_product_id=promo_product_id,
            )
        except AutomationSettingsError as exc:
            return render_automation(request, error=str(exc), status_code=400)
        return render_automation(request, action=action)

    def render_bulk_history(
        request: Request,
        *,
        result: BulkHistoryResult | None = None,
        error: str | None = None,
        error_unchanged: bool = True,
        form_days: str | int = 5,
        status_code: int = 200,
    ) -> HTMLResponse:
        view = load_bulk_history(request.app.state.db_path)
        return templates.TemplateResponse(
            request=request,
            name="bulk_history.html",
            context={
                "project_name": "Прилавок",
                "app_version": __version__,
                "active_page": "demo",
                "shell": view.shell,
                "view": view,
                "result": result,
                "error": error,
                "error_unchanged": error_unchanged,
                "form_days": form_days,
            },
            status_code=status_code,
        )

    @application.get("/demo/history", response_class=HTMLResponse, tags=["pages"])
    def bulk_history_page(request: Request) -> HTMLResponse:
        """Render the bulk day generator for the demo flow."""
        return render_bulk_history(request)

    @application.post("/demo/history", response_class=HTMLResponse, tags=["actions"])
    def bulk_history_generate(
        request: Request,
        days: str = Form(""),
    ) -> HTMLResponse:
        """Generate several closed days with purchases, sales, and events."""
        try:
            result = generate_bulk_history(
                request.app.state.db_path,
                days=days,
            )
        except (BulkHistoryInputError, BulkHistoryStateError) as exc:
            return render_bulk_history(
                request,
                error=str(exc),
                form_days=days,
                status_code=400,
            )
        except BulkHistoryError as exc:
            return render_bulk_history(
                request,
                error=str(exc),
                error_unchanged=False,
                form_days=days,
                status_code=400,
            )
        return render_bulk_history(request, result=result, form_days=result.days)

    def render_state_transfer(
        request: Request,
        *,
        result: ImportResult | None = None,
        error: str | None = None,
        status_code: int = 200,
    ) -> HTMLResponse:
        view = load_dashboard(request.app.state.db_path)
        return templates.TemplateResponse(
            request=request,
            name="state.html",
            context={
                "project_name": "Прилавок",
                "app_version": __version__,
                "active_page": "state",
                "shell": view.shell,
                "view": view,
                "result": result,
                "error": error,
            },
            status_code=status_code,
        )

    @application.get("/state", response_class=HTMLResponse, tags=["pages"])
    def state_page(request: Request) -> HTMLResponse:
        """Show JSON export/import controls for the whole game state."""
        return render_state_transfer(request)

    @application.get("/state/export.json", tags=["actions"])
    def state_export(request: Request) -> JSONResponse:
        """Download the full game state as one JSON document."""
        return JSONResponse(
            content=export_state(request.app.state.db_path),
            headers={
                "Content-Disposition": (
                    'attachment; filename="prilavok-state.json"'
                )
            },
        )

    @application.post(
        "/state/import", response_class=HTMLResponse, tags=["actions"]
    )
    async def state_import(
        request: Request,
        file: UploadFile | None = File(None),  # noqa: B008
    ) -> HTMLResponse:
        """Replace the game state from an uploaded JSON export."""
        if file is None:
            return render_state_transfer(
                request,
                error="Выберите JSON-файл состояния и попробуйте снова.",
                status_code=400,
            )
        raw = await file.read()
        try:
            result = import_state(request.app.state.db_path, raw=raw)
        except StateTransferError as exc:
            return render_state_transfer(
                request, error=str(exc), status_code=400
            )
        return render_state_transfer(request, result=result)

    def render_model(
        request: Request,
        *,
        action: ModelResetAction | None = None,
        error: str | None = None,
        error_hint: str | None = None,
        status_code: int = 200,
    ) -> HTMLResponse:
        view = load_model(request.app.state.db_path)
        return templates.TemplateResponse(
            request=request,
            name="model.html",
            context={
                "project_name": "Прилавок",
                "app_version": __version__,
                "active_page": "model",
                "shell": view.shell,
                "view": view,
                "action": action,
                "error": error,
                "error_hint": error_hint,
            },
            status_code=status_code,
        )

    @application.get("/model", response_class=HTMLResponse, tags=["pages"])
    def model_page(request: Request) -> HTMLResponse:
        """Render the demand weights, their history, and the reset controls."""
        return render_model(request)

    @application.post("/model/reset", response_class=HTMLResponse, tags=["actions"])
    def model_reset(
        request: Request,
        product_id: str = Form(""),
    ) -> HTMLResponse:
        """Return one product or the whole model to neutral weights."""
        try:
            action = reset_weights(
                request.app.state.db_path,
                product_id=_optional_form_int(product_id),
            )
        except ModelInputError as exc:
            return render_model(
                request,
                error=str(exc),
                error_hint=(
                    "Веса на экране не изменились. Проверьте выбранный товар "
                    "и попробуйте снова."
                ),
                status_code=400,
            )
        except ModelStateError as exc:
            return render_model(
                request,
                error=str(exc),
                error_hint=(
                    "Веса на экране не изменились. Сброс доступен только "
                    "утром, до расчёта нового дня."
                ),
                status_code=400,
            )
        except ModelError as exc:
            return render_model(request, error=str(exc), status_code=400)
        return render_model(request, action=action)

    @application.get("/journal", response_class=HTMLResponse, tags=["pages"])
    def journal_page(
        request: Request,
        q: str = "",
        kind: str | None = None,
        store: str | None = None,
        product: str | None = None,
        day_from: str | None = None,
        day_to: str | None = None,
        page: str | None = None,
    ) -> HTMLResponse:
        """Render the filtered operations journal and its reconciliation."""
        view = load_journal(
            request.app.state.db_path,
            query=q,
            kind=kind,
            store_id=_optional_int(store),
            product_id=_optional_int(product),
            day_from=_optional_int(day_from),
            day_to=_optional_int(day_to),
            page=_optional_int(page) or 1,
        )
        return templates.TemplateResponse(
            request=request,
            name="journal.html",
            context={
                "project_name": "Прилавок",
                "app_version": __version__,
                "active_page": "journal",
                "shell": view.shell,
                "view": view,
            },
        )

    return application


app = create_app()
