# 2026-12-16 — T41: согласованный тег в KPI каталога

## Цель

Убрать HTML-ошибку в каталоге: `<strong class="kpi-value">` для числа
категорий закрывался `</span>`.

## Решения

- `app/templates/catalog.html:70`: закрывающий тег заменён на `</strong>`.
- `tests/test_catalog_import.py`: регулярка проверяет отрендеренную карточку
  «Категорий» с `<strong class="kpi-value">N</strong>`; на старом разметке
  она не совпадает.

## Проверка

```text
ruff: OK
review guard: OK (40 reviews, 40 active tasks)
pytest: 406 passed
GATE PASSED
```

Ревьюер дополнительно прогнал весь HTML каталога через HTMLParser —
дисбаланса тегов больше нет.

## Ревью

Сессия `ses_d80bfc22cffetTgmr5dW1nWgd1`, коммит `7c54d1c`, вердикт
**APPROVE**; merge `61b9e9a`, после merge gate зелёный.

## Non-blocking follow-ups

- тест защищает только карточку «Категорий»; общий тест на баланс тегов
  всей страницы поймал бы любую похожую регрессию.
