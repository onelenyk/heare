# Аудит plugin-kernel (19 грудня 2026)

Знімок робочого дерева на `2026-12-19T15:01Z` (HEAD `8d44c77` + незакомічені
зміни й untracked-файли міграції). Спільне дерево можуть паралельно правити
інші агенти, тому цифри нижче — замір на цей момент. Стара база — HEAD до
міграції (колонка «PLAN §1» — цифри з `prototype/PLAN.md` §1).

## (a) RG-аудит меж

Команда:

```sh
names=$(find packages/heare/heare/features -mindepth 1 -maxdepth 1 -type d \
  ! -name __pycache__ -exec basename {} \; | sort | paste -sd'|' -)
rg -n "\b($names)\b" packages/heare/heare/plugins packages/heare/heare/plugin_host.py
```

Імена фіч у поточному дереві: `cron`, `delegate`, `hands`, `jobs`, `logs`,
`memory`, `pins`, `role_models`, `runs`, `send_message`, `session_search`,
`show`, `skills`, `speak`, `telegram`, `voice`, `web` (17 тек).

Результат `rg`: збіги лише в прозі/словнику видів, не в коді фіч:

- `plugins/adapters.py:1` — англійське «kernel runs on»; `adapters.py:37` —
  «In-memory storage» (підрядок `memory`);
- `plugins/kinds.py:1,329` — назва секції видів `skills` (словник
  `SECTIONS`, а не фіча; однойменна фіча `skills` лише лексично збігається);
  `plugins/kinds.py` — єдине місце, де взагалі названі секції (`tools`,
  `skills`, `panel`, `on`, `hooks`, `channel`, `process`);
- `plugin_host.py:9,13` — англійське «runs» («the host runs a panel's…»).

`plugins/kernel.py`, `scope.py`, `context.py`, `adapters.py`, `process.py` не
містять жодного імені фічі й жодної назви секції як рядка. `plugin_host.py`
імпортує лише `heare.plugins` і `heare.features` (поверхневий реєстр
`Feature`/`Features`, не теку фічі); тем поверхонь він знає як протокол
(`model.tool`, `page.panel`, `channel.declared`, `process.declared`).

Прямих імпортів між фічами немає:

```sh
rg -n 'heare\.features\.|from heare\.features|from \.\.' \
  packages/heare/heare/features/*/feature.py   # (жодного збігу)
```

Фічі імпортують лише stdlib, спільні бібліотеки/сервіси (`heare.core.i18n`,
`heare.logs`, `heare.providers`, `heare.reactive.agent.run_store`,
`heare.keys`, `httpx`) і всередині `hands.setup` — `heare.native_hands`
(наявна бібліотека скілів рук, не інша фіча).

`plugins/` імпортує лише stdlib і `heare.plugins.*`; зовнішніх залежностей
немає. `heare/features/__init__.py` більше не містить старого discovery-сканера
чи `build_features`; лишився реєстр `Feature`/`Features` для сторінки.

## (b) LOC: стара база vs поточно

Метод: рядки текстових файлів `.py`, `.js`, `.css`, `.html` без `__pycache__`
(без перекладів `.po/.pot/.mo`; для `heare*` — файли в `packages/`).
«HEAD» — старий стан до plugin-міграції, «Поточно» — worktree включно з
untracked.

| Частина | PLAN §1 | HEAD (старий) | Поточно | Δ (поточне − HEAD) |
|---|---:|---:|---:|---:|
| `web/` | 7 866 | 8 237 | 8 241 | +4 |
| `reactive/` | 6 811 | 6 811 | 5 704 | −1 107 |
| `api/` | 5 799 | 5 799 | 5 631 | −168 |
| `memory/` | 4 553 | 4 553 | 4 553 | 0 |
| `features/` | 1 952 | 1 952 | 3 423 | +1 471 |
| `core/` | 1 640 | 1 640 | 1 640 | 0 |
| `heare-hands/` | 1 080 | 1 080 | 1 112 | +32 |
| `heare-voice/` | 4 575 | 4 575 | 4 575 | 0 |
| `heare-gateway/` | 808 | 808 | 808 | 0 |
| корінь `heare/` (`*.py`) | 3 330 | 3 330 | 3 835 | +505 |
| `plugins/` (нове) | — | 0 | 1 568 | +1 568 |
| **Разом** | **~38 400** | **38 785** | **41 090** | **+2 305** |

Деталі:

- `plugin_host.py` (348) входить у корінь `heare/`; нове ядро =
  `plugins/` 1 568 + `plugin_host.py` 348 = **1 916** рядків.
- `features/`: старі 1 952 = 661 Python + 1 291 активів; поточні 3 423 =
  **2 132 Python + 1 291 активів** (активи переїхали в теки фіч без змін;
  приріст — 1 471 рядок Python).
- Уся prod-база Python (`packages/heare*/heare/**/*.py`): **29 257 → 31 558**
  (**+2 301**). Ціль плану була net −400…−900; натомість додано +2,3k.
- `prototype/` — ще **1 710** рядків untracked Python (не в таблиці).
- Plugin/фіча-тести в `tests/heare`: 21 файл, **4 872** рядки
  (`test_plugins.py`, `test_plugin_host.py`, `test_feature_*.py`,
  `test_process_*.py`, `test_channel_*.py`, `test_call_cancellation.py`,
  `test_features.py`).

## (c) Залишкові прогалини

1. **LOC не зменшився, як обіцяв план.** Замість net −400…−900 маємо +2 301
   prod Python-рядків (+2 305 з активами). Основне джерело — 1 916 рядків
   ядра/моста і +1 471 у `features/*/feature.py`; економія `reactive/`
   (−1 107) та `api/` (−168) її не покриває.
2. **Залишкові старі поверхні:**
   - `reactive/tools/toolbox.py` (251) досі каталог інструментів для
     `AgentLoop`/`Chat` з гейтами `tier`/`acknowledging`/`lookup`
     (`ToolContext` і `spec.py` вже видалені); `reactive/tools/memory.py`
     (261), `skills.py` (523) і `ports.py` (18) лишились бібліотеками/сервісами
     для фіч. P3 цілив у повне зникнення `Toolbox` — не зроблено.
   - `heare/features/__init__.py` (213) — реєстр `Feature`/`Features` і
     резолвер активів лишились поверхнею сторінки; `plugin_host.py` адаптує
     панелі в нього (у т.ч. обхід sync `Feature.read` через окремий event loop
     у потоці).
   - `mind.py` (211), `background_review.py` (385), `review_signals.py` (83)
     не перенесені в `features/mind/`; `mind` і досі API-поверхня.
3. **Канали й процеси неповні:**
   - `channel`/`process` — це декларації та супервізор, не новий транспорт:
     `heare-voice` і `heare-gateway` і далі стукають через `part.py`, а
     `kinds/channel.py`/`kinds/skill.py` з DESIGN не виділені в окремі види
     процесів (скіли — секція `skills`, канали — декларація `channel.declared`).
   - `ProcessSupervisor` підключений у `brain.run()` з автостартом і
     `aclose()`, але методи `process_status`/`start_process`/`stop_process`/
     `restart_process` є лише на `PluginHost` — немає HTTP-маршруту, `/api/state`
     чи UI для статусу/керування процесами.
   - Секції `channel` і `process` — `single`, а супервізор вимагає
     `name == feature`; один процес на фічу, кілька іменованих процесів не
     підтримуються.
   - `features/hands` оголошує `_NATIVE_SKILLS` статично; якщо частина
     `native-hands` не підключена, виклик повертає `Failed: no part for
     channel 'native-hands'`. Динамічна присутність частин не зроблена.
4. **Довіра/скасування — залишок:**
   - У ядрі зроблено: `Approver` (типово `DenyAll`) для `effect != "local"`,
     `Failed(DENIED/TIMEOUT/CANCELLED/UNAVAILABLE/ERROR)`, перевірка
     `open`/capability навколо `await`, таймаут через `asyncio.timeout`.
   - `api/skills.py`: `Trust` хешує `name/effect/params/tier/approval/within/
     render` + shape (`channel/forms/hears/approves`); `Calls.wait` на
     таймаут/`CancelledError` шле `call_cancel`, `native_hands` скасовує
     задачу. Це закрито.
   - Але поле скіла `approval` (`brain`/`part`/`none`) лише парситься,
     зберігається і входить у відбиток; жоден гейт його не читає:
     `api/routes_parts.py:skill_call → Seen.call → Calls.wait` не перевіряє
     `approval`, а `Toolbox.requires_approval` дивиться лише `acknowledging`
     і `tier`. Тобто семантика `approval` з DESIGN досі не реалізована.
5. **`prototype/` зламаний і відстав від продакшн-API.** `prototype/kernel/
   core.py:20` робить `from .process import ProcessSession`, але
  `prototype/kernel/process.py` відсутній → `prototype/tests` не запускаються
  (`ModuleNotFoundError` уже на імпорті `kernel.core`). До того ж прототип досі на `feature.toml`, `Kernel(clock=,
   backend=, approver=)`, `boot(kinds_dir=, features_dir=)` і
   `kernel.caps.names()`, тоді як продакшн — на константах модуля
   (`NAME/ABOUT/NEEDS`), `Kernel(backend=, services=)`, `boot(features_dir=)`,
   `capability_names()`. Контрактні тести вже живуть у
   `tests/heare/test_plugins.py`; `prototype/` варто або прибрати, або
   оновити, але він не в CI.
6. **Документація поза оновленим `docs/architecture.md`:**
   `docs/product/features.md:17` досі описує `build(brain, features)` і
   автоматичний `build_features`; `docs/product/multi-agent.md:385` —
   `features/runs.py` + `runs.js`; `docs/product/next.md:28` —
   `features/role_models.py`; `docs/product/next.md:17` — `reactive/tools/show.py`;
   `docs/product/memory.md:49,93` — старі `reactive/tools/*` як місця фіч.
   Ці файли не входили в мою зону правок.
7. **CI:** окремих plugin-тестів/таргетів у CI немає, але вони вже входять у
   `tests/heare` (job `test`: `pytest tests/heare tests/firmware`, покриття
   `--cov=heare`), а `ruff` перевіряє `packages/ tests/ firmware/` — тому
   `.github/workflows/ci.yml` не змінювався. Прогалини: `prototype/` не
   лінтується й не тестується; `mypy` у `pyproject.toml` перевіряє лише
   `memory/`, `reactive/tools/`, `reactive/agent/loop.py`, `hands.py` — нові
   `plugins/`, `features/` і `plugin_host.py` поза typecheck-скопом.
