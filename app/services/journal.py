"""Operations journal with search, filters, and cash reconciliation."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlencode

from app.db import connection, fetch_all, fetch_one, resolve_db_path
from app.services.dashboard import LEVEL_LABELS, PHASE_LABELS, LayoutState

PAGE_SIZE = 25
MAX_QUERY_LENGTH = 80

EVENT_KIND_LABELS = {
    "purchase": "Закупка",
    "price": "Цена",
    "promo": "Промо",
    "owner": "Владелец",
    "day": "Итог дня",
    "weight": "Модель",
    "progress": "Развитие",
    "automation": "Автоматизация",
    "event": "Событие",
    "goal": "Итог партии",
    "catalog": "Каталог",
    "sale": "Продажа",
    "system": "Система",
}
EVENT_KIND_ORDER = tuple(EVENT_KIND_LABELS)


@dataclass(frozen=True)
class JournalOption:
    """One select option for a journal filter."""

    value: str
    label: str


@dataclass(frozen=True)
class JournalFilters:
    """Active filter values, already normalized."""

    query: str
    kind: str | None
    store_id: int | None
    product_id: int | None
    day_from: int | None
    day_to: int | None

    @property
    def is_active(self) -> bool:
        """True when anything narrows the operations table."""
        return bool(
            self.query
            or self.kind
            or self.store_id
            or self.product_id
            or self.day_from
            or self.day_to
        )


@dataclass(frozen=True)
class JournalEntry:
    """One operation from the events journal with resolved names."""

    id: int
    day: int
    kind: str
    kind_label: str
    title: str
    detail: str
    amount: int | None
    store_name: str | None
    product_name: str | None
    sku: str | None


@dataclass(frozen=True)
class JournalDay:
    """One closed day checked against its purchases and sales rows."""

    day: int
    start_cash: int
    purchases: int
    investments: int
    withdrawn: int
    revenue: int
    rent: int
    end_cash: int
    net_profit: int
    difference: int
    matches: bool
    issues: tuple[str, ...]
    event_fees: int = 0


@dataclass(frozen=True)
class JournalTotals:
    """Period totals and the number of checked days."""

    days: int
    start_cash: int
    purchases: int
    investments: int
    withdrawn: int
    revenue: int
    rent: int
    end_cash: int
    net_profit: int
    mismatch_days: int
    difference: int
    matches: bool
    event_fees: int = 0


@dataclass(frozen=True)
class JournalView:
    """Everything the journal template renders."""

    shell: LayoutState
    filters: JournalFilters
    entries: tuple[JournalEntry, ...]
    total: int
    page: int
    pages: int
    page_size: int
    prev_url: str | None
    next_url: str | None
    kinds: tuple[JournalOption, ...]
    stores: tuple[JournalOption, ...]
    products: tuple[JournalOption, ...]
    days: tuple[JournalDay, ...]
    totals: JournalTotals
    period_label: str


def load_journal(
    db_path: str | Path | None = None,
    *,
    query: str = "",
    kind: str | None = None,
    store_id: int | None = None,
    product_id: int | None = None,
    day_from: int | None = None,
    day_to: int | None = None,
    page: int = 1,
) -> JournalView:
    """Read filtered operations and reconcile closed days with their rows."""
    path = resolve_db_path(db_path)
    filters = _normalize_filters(
        query=query,
        kind=kind,
        store_id=store_id,
        product_id=product_id,
        day_from=day_from,
        day_to=day_to,
    )

    with connection(path) as conn:
        shell = _load_shell(conn)
        stores = tuple(
            JournalOption(value=str(row["id"]), label=str(row["name"]))
            for row in fetch_all(conn, "SELECT id, name FROM stores ORDER BY id")
        )
        products = tuple(
            JournalOption(
                value=str(row["id"]),
                label=f"{row['name']} · {row['sku']}",
            )
            for row in fetch_all(
                conn,
                "SELECT id, name, sku FROM products ORDER BY name",
            )
        )
        entries = _load_entries(conn, filters)
        days = _load_days(conn, filters)

    entries = _search(entries, filters.query)
    total = len(entries)
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(max(1, page), pages)
    start = (page - 1) * PAGE_SIZE
    entries = tuple(entries[start : start + PAGE_SIZE])

    return JournalView(
        shell=shell,
        filters=filters,
        entries=entries,
        total=total,
        page=page,
        pages=pages,
        page_size=PAGE_SIZE,
        prev_url=_page_url(filters, page - 1) if page > 1 else None,
        next_url=_page_url(filters, page + 1) if page < pages else None,
        kinds=tuple(
            JournalOption(value=value, label=EVENT_KIND_LABELS[value])
            for value in EVENT_KIND_ORDER
        ),
        stores=stores,
        products=products,
        days=days,
        totals=_sum_days(days),
        period_label=_period_label(filters),
    )


def _normalize_filters(
    *,
    query: str,
    kind: str | None,
    store_id: int | None,
    product_id: int | None,
    day_from: int | None,
    day_to: int | None,
) -> JournalFilters:
    text = query.strip()[:MAX_QUERY_LENGTH]
    known_kind = kind if kind in EVENT_KIND_LABELS else None
    store = store_id if store_id is not None and store_id >= 1 else None
    product = product_id if product_id is not None and product_id >= 1 else None
    start = day_from if day_from is not None and day_from >= 1 else None
    end = day_to if day_to is not None and day_to >= 1 else None
    if start is not None and end is not None and start > end:
        start, end = end, start
    return JournalFilters(
        query=text,
        kind=known_kind,
        store_id=store,
        product_id=product,
        day_from=start,
        day_to=end,
    )


def _load_shell(conn: sqlite3.Connection) -> LayoutState:
    game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
    if game is None:
        raise RuntimeError("game row is missing")

    day = int(game["day"])
    day_row = fetch_one(conn, "SELECT * FROM days WHERE day = ?", (day,))
    if day_row is None:
        raise RuntimeError(f"day {day} is missing")

    stores = fetch_all(conn, "SELECT name FROM stores ORDER BY id")
    phase = str(game["phase"])
    return LayoutState(
        day=day,
        phase=phase,
        phase_label=PHASE_LABELS.get(phase, phase),
        cash=int(game["cash"]),
        level=int(game["level"]),
        level_label=LEVEL_LABELS[int(game["level"])],
        store_names=tuple(str(row["name"]) for row in stores),
        season_label=str(day_row["season_label"]),
        outcome=str(game["outcome"]),
        outcome_day=game["outcome_day"],
        goal_day=int(game["goal_day"]),
        goal_cash=int(game["goal_cash"]),
    )


def _load_entries(
    conn: sqlite3.Connection,
    filters: JournalFilters,
) -> list[JournalEntry]:
    clauses: list[str] = []
    params: list[object] = []
    if filters.kind is not None:
        clauses.append("e.kind = ?")
        params.append(filters.kind)
    if filters.store_id is not None:
        clauses.append("e.store_id = ?")
        params.append(filters.store_id)
    if filters.product_id is not None:
        clauses.append("e.product_id = ?")
        params.append(filters.product_id)
    if filters.day_from is not None:
        clauses.append("e.day >= ?")
        params.append(filters.day_from)
    if filters.day_to is not None:
        clauses.append("e.day <= ?")
        params.append(filters.day_to)

    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = fetch_all(
        conn,
        f"""
        SELECT e.id, e.day, e.kind, e.title, e.detail, e.amount,
               s.name AS store_name, p.name AS product_name, p.sku
        FROM events e
        LEFT JOIN stores s ON s.id = e.store_id
        LEFT JOIN products p ON p.id = e.product_id
        {where}
        ORDER BY e.day DESC, e.id DESC
        """,
        params,
    )
    return [
        JournalEntry(
            id=int(row["id"]),
            day=int(row["day"]),
            kind=str(row["kind"]),
            kind_label=_entry_kind_label(str(row["kind"]), str(row["title"])),
            title=str(row["title"]),
            detail=str(row["detail"]),
            amount=int(row["amount"]) if row["amount"] is not None else None,
            store_name=str(row["store_name"]) if row["store_name"] else None,
            product_name=str(row["product_name"]) if row["product_name"] else None,
            sku=str(row["sku"]) if row["sku"] else None,
        )
        for row in rows
    ]


def _entry_kind_label(kind: str, title: str) -> str:
    """Use the precise business label for the budget-limit system event."""
    if title.startswith("Автозаказ ограничен"):
        return "Автозаказ"
    return EVENT_KIND_LABELS.get(kind, kind)


def _search(entries: list[JournalEntry], query: str) -> list[JournalEntry]:
    needle = query.casefold()
    if not needle:
        return entries
    return [
        entry
        for entry in entries
        if needle
        in " ".join(
            part
            for part in (
                entry.title,
                entry.detail,
                entry.product_name or "",
                entry.sku or "",
                entry.store_name or "",
                entry.kind_label,
            )
        ).casefold()
    ]


def _load_days(
    conn: sqlite3.Connection,
    filters: JournalFilters,
) -> tuple[JournalDay, ...]:
    clauses = ["d.status = 'closed'"]
    params: list[object] = []
    if filters.day_from is not None:
        clauses.append("d.day >= ?")
        params.append(filters.day_from)
    if filters.day_to is not None:
        clauses.append("d.day <= ?")
        params.append(filters.day_to)

    rows = fetch_all(
        conn,
        f"""
        SELECT d.day, d.start_cash, d.purchases_cost, d.revenue, d.cogs,
               d.gross_profit, d.rent, d.net_profit, d.end_cash,
               COALESCE(p.purchases, 0) AS ledger_purchases,
               COALESCE(s.revenue, 0) AS ledger_revenue,
               COALESCE(s.cogs, 0) AS ledger_cogs,
               COALESCE(s.gross, 0) AS ledger_gross,
               COALESCE(i.investments, 0) AS investments,
               COALESCE(ef.event_fees, 0) AS event_fees,
               COALESCE(w.withdrawn, 0) AS withdrawn
        FROM days d
        LEFT JOIN (
            SELECT day, SUM(total_cost) AS purchases
            FROM purchases GROUP BY day
        ) p ON p.day = d.day
        LEFT JOIN (
            SELECT day, SUM(revenue) AS revenue, SUM(cogs) AS cogs,
                   SUM(gross_profit) AS gross
            FROM sales GROUP BY day
        ) s ON s.day = d.day
        LEFT JOIN (
            SELECT day, SUM(amount) AS investments
            FROM store_investments GROUP BY day
        ) i ON i.day = d.day
        LEFT JOIN (
            SELECT day, SUM(amount) AS event_fees
            FROM event_fees GROUP BY day
        ) ef ON ef.day = d.day
        LEFT JOIN (
            SELECT day, SUM(amount) AS withdrawn
            FROM owner_withdrawals GROUP BY day
        ) w ON w.day = d.day
        WHERE {' AND '.join(clauses)}
        ORDER BY d.day
        """,
        params,
    )

    days: list[JournalDay] = []
    for row in rows:
        start_cash = int(row["start_cash"])
        purchases = int(row["ledger_purchases"])
        investments = int(row["investments"])
        event_fees = int(row["event_fees"])
        withdrawn = int(row["withdrawn"])
        revenue = int(row["ledger_revenue"])
        rent = int(row["rent"])
        end_cash = int(row["end_cash"])
        net_profit = int(row["net_profit"])
        difference = (
            start_cash
            - purchases
            - investments
            - event_fees
            - withdrawn
            + revenue
            - rent
            - end_cash
        )

        issues: list[str] = []
        if difference != 0:
            issues.append(f"касса расходится на {difference:+} ₽")
        if int(row["purchases_cost"]) != purchases:
            issues.append(
                f"закупки в отчёте {int(row['purchases_cost'])} ₽, "
                f"по строкам {purchases} ₽"
            )
        if int(row["revenue"]) != revenue:
            issues.append(
                f"выручка в отчёте {int(row['revenue'])} ₽, по продажам {revenue} ₽"
            )
        if int(row["cogs"]) != int(row["ledger_cogs"]):
            issues.append(
                f"себестоимость в отчёте {int(row['cogs'])} ₽, "
                f"по продажам {int(row['ledger_cogs'])} ₽"
            )
        if int(row["gross_profit"]) != int(row["ledger_gross"]):
            issues.append(
                f"валовая прибыль в отчёте {int(row['gross_profit'])} ₽, "
                f"по продажам {int(row['ledger_gross'])} ₽"
            )
        if revenue - int(row["ledger_cogs"]) != int(row["ledger_gross"]):
            issues.append(
                f"выручка {revenue} ₽ минус себестоимость "
                f"{int(row['ledger_cogs'])} ₽ не равна валовой прибыли "
                f"{int(row['ledger_gross'])} ₽"
            )
        if net_profit != int(row["ledger_gross"]) - rent:
            issues.append(
                f"чистая прибыль {net_profit} ₽ не равна "
                f"валовой {int(row['ledger_gross'])} ₽ минус аренда {rent} ₽"
            )

        days.append(
            JournalDay(
                day=int(row["day"]),
                start_cash=start_cash,
                purchases=purchases,
                investments=investments,
                withdrawn=withdrawn,
                revenue=revenue,
                rent=rent,
                end_cash=end_cash,
                net_profit=net_profit,
                difference=difference,
                matches=not issues,
                issues=tuple(issues),
                event_fees=event_fees,
            )
        )
    return tuple(days)


def _sum_days(days: tuple[JournalDay, ...]) -> JournalTotals:
    if not days:
        return JournalTotals(
            days=0,
            start_cash=0,
            purchases=0,
            investments=0,
            withdrawn=0,
            revenue=0,
            rent=0,
            end_cash=0,
            net_profit=0,
            mismatch_days=0,
            difference=0,
            matches=True,
        )
    start_cash = days[0].start_cash
    purchases = sum(day.purchases for day in days)
    investments = sum(day.investments for day in days)
    event_fees = sum(day.event_fees for day in days)
    withdrawn = sum(day.withdrawn for day in days)
    revenue = sum(day.revenue for day in days)
    rent = sum(day.rent for day in days)
    end_cash = days[-1].end_cash
    difference = (
        start_cash
        - purchases
        - investments
        - event_fees
        - withdrawn
        + revenue
        - rent
        - end_cash
    )
    return JournalTotals(
        days=len(days),
        start_cash=start_cash,
        purchases=purchases,
        investments=investments,
        withdrawn=withdrawn,
        revenue=revenue,
        rent=rent,
        end_cash=end_cash,
        net_profit=sum(day.net_profit for day in days),
        mismatch_days=sum(1 for day in days if not day.matches),
        difference=difference,
        matches=difference == 0 and all(day.matches for day in days),
        event_fees=event_fees,
    )


def _period_label(filters: JournalFilters) -> str:
    if filters.day_from is not None and filters.day_to is not None:
        if filters.day_from == filters.day_to:
            return f"день {filters.day_from}"
        return f"дни {filters.day_from}–{filters.day_to}"
    if filters.day_from is not None:
        return f"с дня {filters.day_from}"
    if filters.day_to is not None:
        return f"по день {filters.day_to}"
    return "все дни"


def _page_url(filters: JournalFilters, page: int) -> str:
    params: list[tuple[str, str]] = []
    if filters.query:
        params.append(("q", filters.query))
    if filters.kind:
        params.append(("kind", filters.kind))
    if filters.store_id:
        params.append(("store", str(filters.store_id)))
    if filters.product_id:
        params.append(("product", str(filters.product_id)))
    if filters.day_from:
        params.append(("day_from", str(filters.day_from)))
    if filters.day_to:
        params.append(("day_to", str(filters.day_to)))
    params.append(("page", str(page)))
    return f"/journal?{urlencode(params)}"
