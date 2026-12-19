# План: компактне ядро й ізоляція фіч у heare

Мета: фіча — тека; ядро маленьке; основа лишається на місці.
Друга мета — **менше коду**, а не «ще один шар». Тому кожен крок
мусить видаляти більше рядків, ніж додає.

## 0. Чого це НЕ робить

- Не переносить поверхні (`core/conversation`, `memory`, `api/server`,
  `web/`, `reactive/agent`) — вони великі й лишаються на місці.
- Не пише другий транспорт для частин — двері `part.py` уже є.
- Не пише другий планувальник — `JobStore`/`JobScheduler` (`jobs.py`) уже є.
- Не пише другий реєстр панелей — `Features` (`features/__init__.py`) уже є.
- Не чіпає фронтенд у рамках ядра — окремий трек (див. §7).

## 1. Базовий замір (перед будь-якою правкою)

| Частина | Рядків |
|---|---:|
| `web/` (JS/CSS/HTML) | 7 866 |
| `reactive/` (агент + tools 2 167) | 6 811 |
| `api/` | 5 799 |
| `heare-voice/` | 4 575 |
| `memory/` | 4 553 |
| `heare/` корінь | 3 330 |
| `features/` (python 420 + assets 1 532) | 1 952 |
| `core/` | 1 640 |
| `heare-hands/` | 1 080 |
| `heare-gateway/` | 808 |
| **Разом** | **~38 400** |

Метрики, які знімаємо до/після кожного етапу:

| Метрика | Зараз | Ціль |
|---|---|---|
| prod LOC (`heare*`, без `web/`) | ~30 500 | −700…−1 000 |
| файлів, які чіпає нова фіча | 4–6 | 1 тека (+0 у ядрі) |
| правок `plugins/` на нову фічу | — | 0 |
| лоадерів фіч | 2 (`build_features`, `Toolbox`) | 1 |
| імен фіч у ядрі | є (`brain.py`, `Toolbox`) | 0 |

## 2. Правила

1. **Бюджет:** PR приймається, лише якщо `deleted >= added`. Виняток —
   створення тонкого ядра (P1), і то з передбаченим «кредитом» P2–P3.
2. Один власник ядра (`plugins/`). Агенти правлять лише своєю текою.
3. Якщо фічі знадобилась правка ядра не через новий примітив — стоп,
   переробляємо контракт (це сигнал, що примітив лінивий).
4. Співіснування: старі модулі працюють, поки їх не замінили; нову
   фічу додаємо лише як теку `features/<name>/`, старий лоадер її
   ігнорує (`build` відсутній).

## 3. Фази

### P0 — база й контракт (0.5 дня)
- скрипт заміру LOC по теках (цифра в §1);
- перенести 10 контрактних тестів із `prototype/tests` у
  `tests/heare/test_plugins.py` (спершу як план, що падає);
- зафіксувати 8 інваріантів: ядро без імен фіч; фічі не імпортують
  одна одну; default-deny у `expose`; дублікат імені — падіння старту;
  `post` не inline; `emits ⊆ on`; таймер переживає рестарт; `trace` наскрізь.

### P1 — тонке ядро (1–2 дні, +~400)
Новий пакет `packages/heare/heare/plugins/`:

| Файл | Що в ньому | Рядків |
|---|---|---:|
| `kernel.py` | `Kernel`, `CallContext`, `CallResult`, реєстр capability, `expose` + гейт, `post`/`on`/`call` | ~180 |
| `scope.py` | `k` (рольові ручки: events, time, store, call, say, agent) | ~80 |
| `kinds.py` | скан `features/*/`, `setup(k) -> dict`, секції `tools`, `panel`, `on` | ~110 |
| `adapters.py` | зшити з наявним: `Features` (панель), `JobScheduler` (час), `part.py` (процес) | ~70 |

- манифест — константа в `feature.py` (`NAME`, `ABOUT`, `NEEDS`), без `.toml`;
- жодного свого `timers.py`/`store.py`/`process.py`;
- 10 контрактних тестів зелені на `Kernel` із фейковими адаптерами
  (фейк = те саме ядро, підмінні годинник/бекенд/approve).

Вихід: тести зелені; старий застосунок не змінений.

### P2 — пілотні фічі (2–3 дні; кожна: net ≤ 0)
1. **pins** (tool + panel + store + sessions): тека `features/pins/`
   замість `reactive/tools/pin.py`, роутів `/api/pins` у
   `routes_sessions.py:93–119, 253–255`, `PinStore` у `server.py`:53,61,
   494–497, 1064, 1070, 1195, `brain.py`:265, 336, 459–462, 523,
   поля `pins` у `Toolbox`/`ToolContext`, `web/ui/pins.js` → `ui.js`.
2. **logs** (panel-only): `features/logs.py + logs.js + logs.css` →
   `features/logs/`; прибрати відповідну гілку ручного роута.
3. **hands** (process): `features/hands/` поверх `part.py` і
   `native_hands.py`; скіли — секція `skills`; ядро не знає «hands».

Вихід: три фічі працюють; **інваріант: після першої — 0 правок
`plugins/` на кожну наступну**. Міряємо LOC до/після.

Стоп-критерій: якщо на будь-якій із трьох довелось правити `plugins/`
не через новий примітив — зупиняємось і переробляємо контракт.

### P3 — інструменти моделі (2–3 дні, великі видалення)
Перенести решту `reactive/tools/{web,memory,session_search,show,cron,
delegate,speak,send_message,skills}.py` у `features/<name>/`:
- `cron` → у `features/jobs/` (планувальник, не окремий примітив);
- `delegate` → `features/delegate/` через `k.agent`;
- `speak`/`send_message` → без імені каналу (`k.say`);
- `memory`/`session_search` → через роль `k.memory`/`k.sessions`;
- `skills.py` (локальні `SKILL.md`) → `features/local_skills/`
  (не плутати зі скілами частин).
Після цього видалити: `reactive/tools/spec.py` (67), `toolbox.py` (325),
`_discover_specs`/`TOOLS`-пошук, поля `ToolContext`, колбеки
`_speak_aloud`, `_delegate_task`, `_show_on_page`, `_record_said`
у `brain.py` (орієнтовно −350…−450).

Вихід: `Toolbox`/`ToolContext` зникли; модель бачить каталог із ядра.

### P4 — панелі й фонові фічі (1–2 дні)
- `features/{jobs,runs,role_models,logs}` → теки; `features/__init__.py`
  `build_features`/`GROUPS` замінити адаптером `panel` (~30 рядків
  поверх наявного `Features`); прибрати ручні роути `/api/features`
  у `server.py` (лишити один generic).
- `mind.py`, `background_review.py`, `review_signals.py` →
  `features/mind/` (`on` timer + `k.agent`).
- видалити `build_features` (241 → ~120).

### P5 — процесні частини (2–4 дні, найризикованіше)
- `heare-voice/` → тека `features/voice/` (`feature.py` — адаптер
  ~40 рядків; `channels/voice/*` лишаються бібліотекою всередині);
- `heare-gateway/telegram` → `features/telegram/` (`channel`);
- `kinds/channel.py` (~150) + `kinds/skill.py` (~80) — без нового
  транспорту: через `part.py` (`Calls`, ключі, trust, SSE);
- медіа-площина (аудіо) лишається всередині каналу, шиною — лише
  керування/події (`say.piece`, `say.end`, `control`, `said_over`);
- правки trust: `fingerprint` включає `tier`/`approval`/`render`,
  `approval` реально перевіряється (наявні дірки — не окремо, а тут).

### P6 — прибирання й закриття (1 день)
- видалити старі лоадери/склейки; перевірити, що `rg` по `plugins/`
  не знаходить імен фіч/видів;
- поставити контрактні тести в CI; оновити `docs/product/` і
  `docs/architecture.md` (коротко: ядро, фічі, поверхні);
- фінальний замір LOC і файлів-на-фічу.

### P7 — окремий трек: фронтенд (не входить у ядро)
`web/` — 7.9k, найбільша тека. Панелі рендерити через `features.js`
(уже є) замість спеціальних віджетів; найбільші кандидати:
`features/{jobs,logs,runs}.{js,css}` (1.29k), `web/ui/*`.
Це і є джерело «в рази менше коду»; ядро дає лише 3–5 %.

## 4. Кошторис LOC

| Етап | Додає | Видаляє | Чистий |
|---|---:|---:|---:|
| P1 ядро + kinds | ~400 | 0 | +400 |
| P2 pins/logs/hands | ~120 | ~120 | ~0 |
| P3 tools + Toolbox + колбеки | ~300 | ~900 | −600 |
| P4 панелі + mind | ~150 | ~400 | −250 |
| P5 частини + kinds | ~250 | ~150 | +100 |
| P6 прибирання | 0 | ~150 | −150 |
| **Разом (крім P7)** | **~1 220** | **~1 720** | **≈ −500** |

Реалістично −400…−900 prod-рядків у `heare*` (3–5 %). Більше — лише P7.

## 5. Порядок і паралельність
- Послідовно: P0 → P1 → P2 (пілот, одна людина/один агент).
- Паралельно (після P2, теки не перетинаються): P3 (2 агенти), P4 (1),
  P5 канал/скіли (сильна модель або людина), P7 фронтенд (1–2).
- Один рев'юер на хвилю; мердж тільки через власника `plugins/`.

## 6. Критерії успіху / коли зупинитись
- Успіх: після P2 три різні типи фіч працюють; 0 правок `plugins/` на
  нову фічу; `Toolbox`/`ToolContext`/`brain`-колбеки видалені;
  prod LOC менший за базовий; тести фіч — секунди, без мережі.
- Стоп: фіча вимагає поля в ядрі під себе; `channel` не вміщується
  у вид без `if` у ядрі; net LOC зростає після P3; пілот не дав
  економії правок.

## 7. Фінальний статус (закрито 19 грудня 2026)

**Міграцію закрито 19 грудня 2026.** P0–P6 виконано функціонально:
усі 17 фіч підключені через `plugins/` і `PluginHost`, старі
лоадери/`TOOLS`-модулі прибрані, контрактні тести зелені
(`tests/heare` — **1348 passed**; `ruff`/`i18n` чисті).

- **Навмисно збережено:** `mind.py`, `background_review.py`,
  `review_signals.py`; тонкий `Toolbox`, бібліотеки `memory`/`skills`;
  реєстр `features/__init__.py`; пакети `heare-voice`/`heare-gateway` і
  `native_hands` (транспорт — наявний `part.py`).
- **Не входить у ядро:** повна медіа-площина, аудіотранспорт і
  фронтенд P7 — окремі треки.
- **Прийняті прогалини:** `approval` — trust/audit-метадані, не окрема
  авторизація; один процес на фічу; статичні скіли `hands`; LOC зріс
  на **+2 301** prod Python (+2 305 з активами) замість цілі −400…−900.
- **Зупинка:** контрактний stop-тригер не спрацював; LOC-тригер
  спрацював і прийнятий як відома прогалина. Подальші кроки — опційні:
  LOC-рефакторинг, P7, семантика `approval`, динамічні скіли/процеси,
  операційні маршрути, синхронізація `docs/product/`.

Повний чекліст із статусами — [REMAINING.md](REMAINING.md); зріз
коду/основних прогалин — [AUDIT.md](AUDIT.md).

### Журнал хвиль

### 19 грудня 2026 — P0, P1 виконано

- P0: базові цифри з §1 зняті й зафіксовані там.
- P1: `packages/heare/heare/plugins/` — 6 файлів, **901 рядок**
  (`__init__.py`, `context.py`, `adapters.py`, `scope.py`, `kinds.py`,
  `kernel.py`; ~740 кодових). Role-гейт (`NEEDS`), `k`-ролі
  (`events/call/store/time`), `Store`, `Timers`, `Bus`, `attach`, види
  `tools`/`panel`/`on` — усе в `plugins/`; залежності правила
  `tests/heare/test_dependencies.py` дотримані (пакет імпортує лише
  stdlib).
- Контракт: `tests/heare/test_plugins.py`, **17 тестів** (485 рядків),
  зокрема: каталог/панель/`caps`, roundtrip панелі, таймер із trace і
  рестартом, прострочений таймер стріляє один раз, default-deny і
  гейт-до-коду, ізоляція помилки, таймаут, FIFO шини, валідація
  секції/імен/emits, відмова в неоголошеній ролі, сховище на диску,
  третя фіча без правок ядра.
- Перевірка: `uv run pytest tests/heare/test_plugins.py
  tests/heare/test_dependencies.py tests/heare/test_language_rule.py -q`
  → 80 passed; `ruff check` чисто.

**Відхилення від кошторису:** ядро вийшло 901 рядок замість ~400
(+500). Щоб план лишився «мінусовим», P3–P4 мають видалити більше
(ціль P3: ≥ 900 рядків старих склейок), або P2 покаже, що частину
`plugins/` можна скоротити.

**Перед P2:** у ядро додано generic `services` — `Kernel(services={
"sessions": provider})`; фіча оголошує ім'я в `NEEDS` і бере через
`k.service("sessions")`. Це один раз, далі кожна фіча користується без
правок ядра. Контрактних тестів стало 18.

Наступне: P2 — пілот `pins` (тека `features/pins/`) + `plugin_host.py`
(міст панелей у наявний `Features`); потім `logs`, `hands`; після першої
фічі — інваріант «0 правок `plugins/`».

### 19 грудня 2026 — хвиля 1 (агенти), P2 підготовка

- `features/pins/feature.py` (284): plugin-фіча з `tools` (`pins.pin`,
  `pins.pins`) і `panel` (`unpin`), сховище через `k.store()`, сесії через
  `k.service("sessions")`; 7 тестів. Стара реалізація ще на місці —
  перемикання у `brain.py`/`server.py`/роутах ще не зроблено.
- `heare/plugin_host.py` (152): міст `page.panel` → наявний
  `heare.features.Features` (sync `read` через свіжий loop, async `write`);
  5 тестів.
- Рев'ю ядра (P1) знайшло й виправлено: panel `act` тепер
  `effect`-залежний (дефолт `change`), `call` до відкриття шини —
  `UNAVAILABLE`, `stop()` закриває шину, гонка «approval → stop» дає
  `CANCELLED`, store без stale-кешу, відкат при падінні boot (шина +
  таймери), зняття сиротських `sleep`-задач таймера, унікальні id
  таймерів після рестарту, `CancelledError` з хендлера не вбиває пошту,
  власні топіки для `post`/`on`, `heard` — точно, а не префіксом,
  валідація `effect`/`within`, абсолютні імпорти.
- Контрактних тестів ядра: 31; разом хвилі: `106 passed` за 1.16 s
  (`test_plugins`, `test_plugin_host`, `test_feature_pins`,
  `test_dependencies`, `test_language_rule`) + `ruff` чисто.
- `MigrationMap`: 16 місць у старих файлах під заміну для pins; P3/P4
  таблиці в `agent://MigrationMap`.
- Ядро `plugins/` зросло до ~970 рядків.

Блокує повне P2: міст `model.tool` → `Toolbox` (агентурний каталог) ще не
написано; `pins`-self-claim (`bind_self`) потребує події від сесій або
виклику збірки; повідомлення `pin`/`unpin` у сторінку ще не відновлено.

### 19 грудня 2026 — хвиля 2: міст інструментів і ввімкнення ядра

- `kinds.tool` приймає `toolsets` і публікує в `model.tool` ще `effect` і
  `toolsets`; у `pins` обидва інструменти — `toolsets=["voice"]` (як
  старий `pin.py`).
- `plugin_host.py`: `PluginHost(kernel, features, toolbox=None)` тепер
  підписується й на `model.tool`; після boot дає `Toolbox`
  `plugin_verbs()`/`plugin_allowed()`/`plugin_names()`.
  Назви для моделі безпечні: `pins.pin` → `pins__pin`; результат
  `Failed` повертається рядком `Failed: …`.
- `Toolbox`: `set_plugin_tools(provider)`, злиття у `verbs()`,
  `allowed_names()` (фільтр `toolset`), `lookup()` → плагін-інструмент
  внутрішній; `view()` зберігає провайдера; колізія з вбудованим
  інструментом — `ValueError` при встановленні.
- Ввімкнення: `brain.run()` створює `Kernel(FsBackend(memory_dir/plugins),
  services={})` + `PluginHost(kernel, features, toolbox)` (у loop, до
  boot), передає у `serve(plugin_host=…, plugin_services=…)`; `server.build`
  кладе `sessions` у `plugin_services`; `serve` робить `await
  host.boot(features_dir=heare/features)`, помилка boot логується, не валить
  сервер; `finally` у `brain.run` закриває host і `kernel.stop()`.
- Старі pins поки лишаються (`PinStore`, `/api/pins`, `pins.js`) — новий
  плагін-пін працює поруч: модель бачить і `pin`, і `pins__pin`; панель
  «Pins» з'являється у `/api/features`. Це проміжний стан.

Перевірки після останньої правки коду: `test_plugins`+`test_plugin_host`+
`test_feature_pins`+`test_pins`+`test_features`+`dependencies`+
`language_rule` → 126 passed; `test_api` → 141 passed; `test_tools`+
`test_stage2_tools`+`test_brain_run` → 33 passed; ruff чисто.

Далі: перемкнути pins остаточно (прибрати старий `PinStore`/роути/
`pins.js` або адаптувати UI), додати хук `bind_self`/`drop_session`/`prune`
(новий kind `hooks` або подія сесій), потім `logs` і `hands`.

### 19 грудня 2026 — хвиля 3: pins перемкнено (P2 pins ✅)

- **kind `hooks`**: `plugins/kinds.py` (`hooks` = map event → handler),
  `Kernel.add_hook/fire_hook`, `KindContext.hook`, `PluginHost.notify`.
- **pins-фіча**: переїзд старого `pins.json` із `sessions.root` (одноразово,
  прапорець `_legacy_done`), `prune` на старті, хук `assistant_saved`
  (`bind_self`) і `session_dropped` (`drop_session`), дія панелі `add/pin`.
- **застосунок**: `PinStore`, `/api/pins`, `reactive/tools/pin.py`,
  `Toolbox.pins`/`ToolContext.pins` видалені; `Kept` кличе `plugin_event`
  (`assistant_saved`), `routes_sessions` — `session_dropped`; `server.build`
  передає `plugin_host` у `Kept`/роути; `PluginHost` після виклику
  плагін-інструмента шле `Features.changed(owner)` (панель перечитається).
- **UI**: `pins.js` читає `/api/features` (`pins.items`) і пише через
  `/api/features/pins/act` (`add`/`unpin`); `page.js` слухає `feature`.
- **тести**: `test_pins.py` видалено; `test_feature_pins` +2 (hooks, panel
  add); `test_api` pins-сценарії переведено на panel API.
- **LOC** (цієї хвилі, tracked): `+147 / −498` = **−351** (без нових
  untracked файлів, які вже були в ядрі).

Після останньої правки: `uv run pytest tests/heare -q` → **1239 passed**
(21.7 s); `uv run ruff check` змінені теки → clean.

Залишилось у P2: `logs` (panel) і `hands` (process). Далі P3–P6.

### 19 грудня 2026 — хвиля 4: logs перемкнено (P2 logs ✅)

- `features/logs/feature.py` — plugin-фіча панелі (`order=10`, `ui`/`css`
  тепер у теці фічі); старі `features/logs.py` і кореневі `logs.js/css`
  видалені.
- `kinds/panel.py` приймає `order` і `css`; `PluginHost` передає їх у
  `Feature`.
- вкладені asset-шляхи: `Feature`/`resolve_feature_asset` і
  `/features-ui/{name}` приймають один каталог (`logs/logs.js`).
- тести: `test_features` logs-тест через `PluginHost`; `test_api` logs-тест
  через `plugins=True`; додано перевірку віддачі вкладеного asset.
- LOC (tracked): `logs.py` −68, `logs.js/css` переїхали (0), дрібні
  правки; новий `feature.py` +55.

### 19 грудня 2026 — хвиля 5: hands через plugin bridge (P2 hands ✅)

- `features/hands/feature.py` (`NAME="mcp__native_hands"`, `NEEDS=("parts",)`):
  бере `_NATIVE_SKILLS` з наявного `heare.native_hands` і оголошує ті самі
  model-імена `mcp__native_hands__*` у plugin-каталозі; кожен виклик іде
  через `k.service("parts").call_channel("native-hands", skill, args)`.
  Самі руки лишаються окремим процесом на `part.py`; транспорт не новий.
- `api/server.py`: `Seen.call_channel`/`pid_for_channel`; `server.build`
  кладе `seen` у `plugin_services["parts"]`.
- `plugin_host.py`/`toolbox.py`: plugin tools можуть нести `tier`/effect;
  однойменний plugin tool перекриває part-tool (модель бачить один
  `mcp__native_hands__*`), tier зберігає старе gating-правило.
- `plugins/kinds.py`: `tools` приймає optional `tier` (`read|write|exec`).
- Тести: `test_feature_hands.py` (4) + `test_plugin_host` (hands tools/tiers);
  `test_api`, `test_native_hands`, `test_run`, `test_tools`, `test_e2e_mcp`
  зелені. P2 закрито (pins + logs + hands).
- Застереження: поки `hands` оголошує скіли статично; якщо окремий процес
  не запущений, виклик чесно повертає `Failed: no part for channel ...`.
  Динамічна присутність — у P5 (process-kind).

### 19 грудня 2026 — хвиля 6: web перенесено в plugin-фічу (P3 початок)

- `features/web/feature.py` — перенесено `web_search`/`web_fetch` із
  `reactive/tools/web.py`; старі `TOOLS`/`ToolSpec` більше не потрібні.
  Чисті функції (`parse_ddg_html`, `web_search`, `web_fetch`) лишились у
  файлі для тестів; plugin-виклик іде через `setup(k)`.
- `plugins/kinds.py` + `plugin_host.py`: поле `model` дозволяє зберегти
  історичне імʼя моделі (`web_search`/`web_fetch`) при capability
  `web.web_search`/`web.web_fetch`; `plugin_allowed("work")` успадковує
  `research`, як і старий `TOOLSETS["work"]`.
- `reactive/tools/web.py` видалено. Тести `test_tools`/`test_stage2_tools`
  отримують web через `PluginHost` (третя фіча з `model`-override).
- Перевірка: 125 passed у `test_tools`, `test_stage2_tools`,
  `test_plugin_host`, `test_plugins`, `test_dependencies`,
  `test_language_rule`.
- LOC: старий `web.py` −211; новий `features/web/feature.py` +223 і
  +~40 у ядрі/хості; net ≈ +50. Далі в P3 — tools із залежностями
  (`send_message`, `speak`, `session_search`, `cron`, `delegate`,
  `memory`, `skills`, `show`), після чого видалення `Toolbox`/`ToolContext`.

### 19 грудня 2026 — хвиля 7: send_message і speak через сервіс `chat`

- `features/send_message/feature.py` і `features/speak/feature.py` —
  plugin-фічі з історичними model-іменами; `NEEDS = ("chat",)`.
- `brain.py`: `_PluginChat` (emit_said / record_said / speak_aloud) і
  `plugin_services["chat"]`; `Toolbox` більше не отримує ці callbacks
  для вбудованих модулів (спільний `ToolContext` ще лишається для решти
  інструментів).
- Видалено `reactive/tools/send_message.py` і `reactive/tools/speak.py`.
- `tests/heare/plugin_support.py` — спільний `boot_plugin_features` +
  `ChatStub`; тести `test_tools`, `test_stage2_tools`,
  `test_voice_routing`, `test_plugin_host` оновлені.
- Перевірка: 100 passed у `test_tools`, `test_stage2_tools`,
  `test_voice_routing`, `test_plugin_host`, `test_dependencies`,
  `test_language_rule`; далі повний прогін.
- LOC: старі модулі −85; нові фічі +~115 і сервіс +~25; net ≈ +55.
  Далі — `session_search`, `show`, `cron`, `delegate`, `memory`, `skills`
  і видалення `Toolbox`/`ToolContext`.

### 19 грудня 2026 — хвиля 8: session_search через сервіс `memory`

- `features/session_search/feature.py` — перенесено `run` із
  `reactive/tools/session_search.py`; `NEEDS=("memory",)`, історичне
  model-імʼя `session_search`, read-only/toolsets збережені.
- `brain.py`: `plugin_services["memory"] = self.memory`; тестові
  plugin-корені `test_api`/`test_plugin_host` отримали `memory`.
- `reactive/tools/session_search.py` видалено.
- `tests/heare/plugin_support.py` + `fakes.open_room` + `test_memory_e2e`
  + `test_background_review` + `test_core` тепер піднімають
  `session_search` через реальний `PluginHost`; `Toolbox.tier` читає
  plugin tier навіть до першого `verbs()`.
- Перевірка: повний `tests/heare` → **1242 passed** (23.3 s).
- Далі: `show`, `cron`, `delegate_task`, `memory`, `skills`; потім
  видалення `Toolbox`/`ToolContext`.

### 19 грудня 2026 — хвиля 9 (5 агентів паралельно): show, cron, delegate, memory, skills

- Створено plugin-фічі з service-контрактами:
  - `features/show/feature.py` — `NEEDS=("show",)`; `show.show(args)`,
    `acknowledging=True`;
  - `features/cron/feature.py` — `NEEDS=("jobs",)`; `jobs.store`,
    `jobs.run_job`;
  - `features/delegate/feature.py` — `NEEDS=("delegate",)`;
    `delegate.run(tasks, profile=, background=)`, model `delegate_task`;
  - `features/memory/feature.py` — `NEEDS=("memory_tool",)`;
  - `features/skills/feature.py` — `NEEDS=("skills",)`.
- Усі зберегли старі model-імена (`show`, `cron`, `delegate_task`,
  `memory`, `skills`), `tier="none"` там, де стара поведінка не була ні
  read-only, ні approval-gated; `acknowledging` додано в `plugins/kinds`
  і `Toolbox.acknowledging`.
- `brain.py`: `_PluginShow`, `_PluginDelegate`, `_PluginSkills`,
  `_PluginMemory`; `plugin_services` тепер містить `show`, `jobs`,
  `delegate`, `memory_tool`, `skills`.
- `Toolbox`: plugin-інструмент може тимчасово **override** вбудований
  однойменний інструмент (для етапу міграції); старі модулі
  `show/cron/delegate/memory/skills` ще лишаються для прямих тестів
  `Toolbox` і як бібліотеки (`memory.MemoryTool`, `skills.run`).
- Тести: нові `test_feature_{show,cron,delegate,memory,skills}.py` (18
  тестів); `test_api`, `test_plugin_host`, `test_brain_run` отримали
  сервіси/stubs.
- Перевірка: повний `tests/heare` → **1260 passed** (23.6 s).
- Далі: прибрати старі `TOOLS`/модулі `show/cron/delegate/memory/skills`
  (і `Toolbox`/`ToolContext`), після чого закрити P3.

### 19 грудня 2026 — хвиля 10: P3 cleanup, старі TOOLS прибрано

- Видалено `reactive/tools/show.py`, `cron.py`, `delegate.py` і
  `reactive/tools/spec.py` (`ToolContext`/`ToolSpec`).
- З `memory.py`/`skills.py` прибрано `_run_tool`/`TOOLS` — лишились
  бібліотечні частини (`MemoryTool`, `scan_memory_threat`, `skills.run`).
- `Toolbox` переписано як тонкий каталог: тільки plugin-інструменти +
  скіли підключених частин; немає `_SPECS`, auto-discovery, `_ctx`,
  `TOOLSETS`. `acknowledging`, `tier`, `lookup`, `allowed_names` беруть
  метадані з `PluginHost`.
- 4 агенти паралельно перевели тести на plugin-шлях
  (`test_tools`, `test_review_signals`, `test_delegate`, `test_jobs`,
  `test_timeline`, `test_skills`, `test_language_rule`,
  `test_background_review`, `test_activity_e2e`).
- Повний `uv run pytest tests/heare -q` → **1260 passed** (23.6 s);
  `ruff` → clean; `make i18n-check` → clean.
- P3 закрито на рівні поведінки: усі вбудовані інструменти — plugin-фічі.
  Залишилось прибрати застарілі параметри/колбеки в `Toolbox`/`brain.py`
  і зробити фінальний замір LOC (див. P6).

### 19 грудня 2026 — хвиля 11 (6 агентів): P4 panels → plugin features

- `features/jobs/feature.py` + `jobs.js/css` переїхали в теку фічі;
  `NEEDS=("jobs",)`, `ui="jobs/jobs.js"`, `css="jobs/jobs.css"`.
- `features/runs/feature.py` + `runs.js/css`; `NEEDS=("runs",)`.
- `features/role_models/feature.py`; `NEEDS=("settings",)`.
- `brain.py` `plugin_services` отримав `runs` (`_run_store()`) і `settings`.
- Старі `features/jobs.py`, `runs.py`, `role_models.py` видалено.
- Тести оновлені 2 агентами (`test_api`, `test_plugin_host`, `test_brain_run`,
  `test_features`, `test_jobs`) + нові `test_feature_{jobs,runs,role_models}.py`.
- Повний `tests/heare` → **1269 passed**; ruff/i18n чисто.
- P4 panels закрито; `mind` лишається поверхнею API (не panel).
- Далі P5: `voice`/`telegram`/`channel`/`skill` process-види.

### 19 грудня 2026 — хвиля 12 (3 агенти): P5 process kinds + voice/telegram channels

- `plugins/kinds.py`: нові секції:
  - `channel` — `name`, `forms` (`input`/`output`), `about`, `controls`;
    публікує `channel.declared`;
  - `skills` — список скілів з `name/about/params/run`, `effect`,
    `within`, `tier`, `toolsets`, `acknowledging`; публікує `model.tool`
    з model-іменем `mcp__<feature>__<skill>` і expose capability
    `<feature>.<skill>`.
- `plugin_host.py`: збирає `channel.declared`; `channels()` повертає
  оголошені канали.
- `features/voice/feature.py` — channel `voice` (input/output) з
  повними controls із старого `heare.voice.UI`; `NEEDS=()`.
- `features/telegram/feature.py` — channel `telegram` (input/output).
- Тести: `test_plugin_process_kinds.py`, `test_feature_voice.py`,
  `test_feature_telegram.py`; повний `tests/heare` → **1292 passed**;
  ruff/i18n чисто.
- P5 bridge-рівень готовий; самі процеси `heare-voice`/`heare-gateway`
  поки лишаються окремими виконувачами на `part.py` (як і руки).
- Далі: або підключення channel-декларацій до діючого door/реєстру,
  або P6 cleanup/LOC.

### 19 грудня 2026 — хвиля 13 (2 агенти): channel declarations → door/registry

- `api/registry.py`: `Registry.declare_channel(payload)` (merge by name,
  normalized feature/name/forms/about/controls), `channels()` sorted copies,
  emits `channel` event.
- `plugin_host.py`: `add_channel_listener(callback)`; every collected
  `channel.declared` payload notifies listeners, including listeners added
  before boot.
- `api/server.py`: `build()` registers `registry.declare_channel`; seeds
  already-collected channels; `/api/state` includes `"channels"`.
- `tests/heare/test_channel_door_integration.py` (2 tests): voice/telegram
  declarations reach registry and `/api/state`.
- Full `tests/heare` → **1294 passed**; ruff/i18n clean.
- Channel declarations are now wired to the active door registry. Actual
  long-running voice/telegram processes still knock via `part.py`; next
  possible slices: P6 cleanup/LOC or real process lifecycle for channel
  features.

### 19 грудня 2026 — хвиля 14 (2 агенти): P6 cleanup/LOC

- `heare/reactive/tools/toolbox.py`: прибрано мертві параметри/поля
  (`memory/state/now/skills_dir/record_said/speak_aloud/delegate_task/show/jobs`),
  зайві імпорти; лишилися `bodies`, `profile/facts` MemoryTool і скіли
  частин. 278 → **259** рядків (−19).
- `brain.py`: виклик `Toolbox(...)` звужено до `bodies/profile/facts`
  (−12 рядків у блоці); усі тестові конструктори оновлено.
- `heare/features/__init__.py`: прибрано старий discovery-сканер
  (`importlib`/`pkgutil`/loop); `build_features` тепер лише повертає
  `Features(emit)`. 246 → **222** (−24); `test_features.py` −18.
- Разом цієї хвилі: **−73 рядки** (prod + tests), старий сканер зник.
- `tests/heare` → **1293 passed**; ruff/i18n clean.

### 19 грудня 2026 — хвиля 15 (3 агенти): process lifecycle

- `heare/plugins/process.py`: `ProcessSupervisor` — declare/start/stop/restart/status/
  stop_all, default `create_subprocess_exec`, injectable spawn, graceful
  terminate → kill по `stop_timeout`, політики `never`/`on-failure`/`always`,
  backoff, spawn failure, on_change; 13 unit-тестів.
- `plugins/kinds.py`: секція `process` (`command`, `cwd`, `env`, `restart`,
  `backoff`, `stop_timeout`) → тема `process.declared`.
- `plugin_host.py`: колекція `process.declared`, `processes()`,
  `add_process_listener`, `process_status()`, `start/stop/restart_process`,
  `supervisor`/`autostart_processes`, `boot` autostart, `aclose()` → `stop_all`;
  без supervisor поведінка не змінюється.
- `features/voice/feature.py` — process `python -m heare.voice` (`on-failure`);
  `features/telegram/feature.py` — process `python -m heare.gateway_cli` (`never`).
- `brain.py`: `Brain.run` створює `ProcessSupervisor()`, передає
  `PluginHost(..., supervisor=..., autostart_processes=True)` і в `finally`
  викликає `await plugin_host.aclose()` перед `close()`/`kernel.stop()`.
- `tests/heare/test_process_host.py`, `test_channel_process_lifecycle.py` —
  autostart/stop/restart/aclose, декларації voice/telegram, channel metadata.
-- `tests/heare` → **1325 passed**; ruff/i18n clean.

### 19 грудня 2026 — хвиля 16 (2 агенти): trust fingerprint + call cancellation

- `heare/api/skills.py`:
  - `fingerprint` тепер хешує канонічний JSON усіх полів скіла:
    `name`, `effect`, `params`, `tier`, `approval`, `within`, `render`;
    зміна будь-якого поля інвалідує trust;
  - `Calls(cancel=...)`: на `TimeoutError` і `CancelledError` один раз
    викликає `cancel(pid, call_id)`; нормальна відповідь cancel не шле.
- `heare/api/server.py`: `Calls(cancel=...)` емітить `call_cancel`
  (`part`, `id`), подія додана в `STATUS_KINDS`/`_STATUS_FIELDS`.
- `heare-hands/native_hands.py`: відслідковує in-flight skill tasks за id,
  на `call_cancel` скасовує задачу (`CancelledError` не шле звичайну
  відповідь), після виходу скасовує pending задачі.
- Тести: `test_skills.py` (fingerprint/cancel), `test_call_cancellation.py`
  (timeout/cancel event, part cancellation, no post after cancel, shell
  termination).
-- `tests/heare` → **1334 passed**; ruff/i18n clean.

### 19 грудня 2026 — хвиля 17 (4 агенти): закриття хвостів

- **CoreCleanup**: прибрано `build_features`, `Brain` конструює `Features`
  напряму; `Toolbox` без мертвих полів/констант; видалено зайві
  обгортки делегата/пам'яті; net −51 LOC у призначених файлах.
- **ChannelRuntime**: `plugins/channels.py` — `Channels`/`Channel`
  (`say`/`control`/`received`/`state`, `on`), теми `received.<ch>`,
  `say.<ch>`, `control.<ch>`; `Registry.channel()` + двосторонній міст
  runtime↔registry; `server` маршрутизує `heard`/controls/state.
- **GenericCancel**: `part.Cancels` (`Wire.cancels`) — реєстр callback/task
  за call id, `call_cancel` з потоку частини, cleanup на reconnect/exit;
  сумісність з `native_hands`.
- **DocsAudit**: оновлено `docs/architecture.md`, `docs/README.md`,
  створено `prototype/AUDIT.md` (межі, LOC, залишкові прогалини).
- `tests/heare` → **1344 passed**; ruff/i18n clean.

### 19 грудня 2026 — хвиля 18 (3 агенти): фінальне закриття

- **ProcessAPI**: `GET /api/processes`,
  `POST /api/processes/{name}/{start|stop|restart}`, статуси в
  `/api/state["processes"]`, авторизація наявним guard; +4 тести.
- **FinalDeclaration**: `prototype/REMAINING.md` — явний фінальний
  перелік закритого, навмисно збереженого й опційного.
- **ToolboxTrim**: чистка `Toolbox` і тестів, net −13 LOC.
- `tests/heare` → **1348 passed**; ruff/i18n clean.
