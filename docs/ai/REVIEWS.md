# Журнал ревью

Каждая задача в статусе `review` или `done` обязана иметь строку в этой таблице.
`Session` — идентификатор субагента-ревьюера, который вернул вызов `subagent`.
Без реального `ses_...` задача не считается отправленной на ревью.

`pending` — ревью запущено, вердикта ещё нет. `changes` — вернули на доработку.
`approved` — ревьюер разрешил merge. `legacy` — задачи до введения проверки
(T01–T06), для них идентификатор сессии не сохранился.

| Task | Branch | Commit | Session | Status | Verdict | Date |
|---|---|---|---|---|---|---|
| T01 | main | — | — | legacy | legacy | 2026-12-12 |
| T02 | main | — | — | legacy | legacy | 2026-12-12 |
| T03 | main | — | — | legacy | legacy | 2026-12-12 |
| T04 | feat/T04-db-schema | — | — | legacy | legacy | 2026-12-12 |
| T05 | feat/T05-demo-seed | — | — | legacy | legacy | 2026-12-12 |
| T06 | feat/T06-demand | — | — | legacy | legacy | 2026-12-12 |
| T07 | feat/T07-adaptation | 3c50002 | ses_d95c7a301ffePqoD5dUOkvAgEH | approved | APPROVE | 2026-12-12 |
| T08 | feat/T08-simulation | 860426d | ses_d95813603ffetdYPa3PaSy4Hua | approved | APPROVE | 2026-12-12 |
| T09 | feat/T09-automation | 5e64413 | ses_d953e610fffeB2QnmkZ07KlZv0 | approved | APPROVE | 2026-12-12 |
| T10 | feat/T10-progression | 832ac1f | ses_d9522eb50ffekkq0WZGdo2hupc | approved | APPROVE | 2026-12-12 |
| T11 | feat/T11-dashboard | 0ef751a | ses_d94dedd17ffeCZjhJIwrgiiYj4 | approved | APPROVE | 2026-12-12 |
| T12 | feat/T12-management | 066f79b | ses_d94a69ac9ffeKdGfzU2qQfMBuL | approved | APPROVE | 2026-12-12 |
| T13 | feat/T13-day-cycle | 01a4194 | ses_d91ee1c63ffeiz7VMCXR9Bkaob | approved | APPROVE | 2026-12-13 |
| T20 | feat/T20-owner-money | 0836e3f | ses_d91d0866dffe3A5dWCQOthsHGd | approved | APPROVE | 2026-12-13 |
| T14 | feat/T14-model | afe7e38 | ses_d91b20f7dffetPl42yK356u6hE | approved | APPROVE | 2026-12-13 |
| T15 | feat/T15-journal | 04d5ab6 | ses_d917c081affercGDAxn7BWbLHO | approved | APPROVE | 2026-12-13 |
| T22 | feat/T22-automation-settings | 368b004 | ses_d914a2939ffeQ1Yn5efLs05KA5 | approved | APPROVE | 2026-12-13 |
| T21 | feat/T21-bulk-operations | 5960812 | ses_d911a608fffeYC7Y4avywfjDUp | approved | APPROVE | 2026-12-13 |
| T16 | feat/T16-world-polish | 09c3c80 | ses_d9089acb8ffeBdmYmpPY8ThpNy | approved | APPROVE | 2026-12-13 |
| T18 | feat/T18-final-release | c512d9c | ses_d90410510ffekpowsrnxAFBGq9 | approved | APPROVE | 2026-12-13 |
| T17 | feat/T17-csv-import | ef5d644 | ses_d901a06aeffeRDhxb5cLI2MWxQ | approved | APPROVE | 2026-12-13 |
| T23 | feat/T23-tutorial | 9b09102 | ses_d8ffbac7effeoCy2wH4rXqi3XW | approved | APPROVE | 2026-12-13 |
| T24 | feat/T24-fresh-start | 12a0f4d | ses_d8fd88e53ffe29GKpHkGE3KTXX | approved | APPROVE | 2026-12-13 |
| T25 | feat/T25-live-buyers | 6abe97f | ses_d8fbc4951ffebGIZkr44ntydUE | approved | APPROVE | 2026-12-13 |
| T26 | feat/T26-acceptance-toasts | 9d9786e | ses_d8fa98370ffeCL3HTu0twyA3Lr | approved | APPROVE | 2026-12-13 |
| T27 | feat/T27-progression-criteria | c6c0821 | ses_d8f9d7c7dffevv5i8tgQZUoOgs | approved | APPROVE | 2026-12-13 |
| T28 | feat/T28-automation-scopes | b4ba721 | ses_d8f8cc8f8ffemDKAn1q2A8A56H | approved | APPROVE | 2026-12-13 |
| T29 | feat/T29-event-tradeoffs | c09d657 | ses_d8f80e9edffeQWLXjiDXDMOPNg | approved | APPROVE | 2026-12-13 |
| T30 | feat/T30-compact-dashboard | 4a62e9a | ses_d8f6a5412ffeY7AIHx38oCpzmY | approved | APPROVE | 2026-12-13 |
| T31 | feat/T31-screenshots | 8a5716c | ses_d8f5af57affeRmJ2uyTpu0ghsh | approved | APPROVE | 2026-12-13 |
| T32 | feat/T32-state-transfer | 04c0c1a | ses_d84a01ee4ffeoyMcJUI4wxS8w5 | approved | APPROVE | 2026-12-16 |
| T33 | feat/T33-first-screen | d5e1a27 | ses_d825b4947ffeHM7m5D7pO1pJPA | approved | APPROVE | 2026-12-16 |
| T34 | feat/T34-level-gates | c718a4f | ses_d8207db2fffe9rocymHMg70lMs | approved | APPROVE | 2026-12-16 |
| T35 | feat/T35-header-card | 216a1a9 | ses_d81b96ae4ffefkRZzzc1lMfrMp | approved | APPROVE | 2026-12-16 |
| T36 | feat/T36-day-event | 87b334e | ses_d816185cdffeov8Yki1vC1AnYA | approved | APPROVE | 2026-12-16 |
| T37 | feat/T37-live-hero | b6f66c4 | ses_d813a3b5effe4m6TJBxUtWUeU7 | approved | APPROVE | 2026-12-16 |
| T38 | feat/T38-kpi-row | 82936eb | ses_d812a89ccffe9u7B1m02uwabJw | approved | APPROVE | 2026-12-16 |
| T39 | feat/T39-panel-order | d69ec26 | ses_d811b1572ffemI36swzJ0CKcZl | approved | APPROVE | 2026-12-16 |
| T40 | feat/T40-tutorial-drawer | 62bb6e3 | ses_d810df508ffeTV6kKL9NznSBJt | approved | APPROVE | 2026-12-16 |
| T41 | feat/T41-catalog-tag | 7c54d1c | ses_d80bfc22cffetTgmr5dW1nWgd1 | approved | APPROVE | 2026-12-16 |
| T42 | feat/T42-pythonanywhere | f8a906e | ses_d80aaa985ffeH6eyyE6i0emcNe | approved | APPROVE | 2026-12-16 |
| T43 | feat/T43-screenshots-readme | c00f168 | ses_d8086b6e3ffeuApS1AZZG6GcSA | approved | APPROVE | 2026-12-16 |
