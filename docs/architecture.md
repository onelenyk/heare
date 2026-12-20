# Архітектура heare

Канонічний довідник будови `heare`: принципи, терміни, шари, протоколи й автоматичні охоронці меж. Точні цифри й деталі реалізації тримають код і тести.

---

## Принцип і межі

**Один розум, багато тіл.** Технічно це гексагональна архітектура (ports & adapters) з мікроядром у центрі та зіркою тонких процесів-частин навколо, поєднана з моделлю супервізора в дусі Erlang/OTP через `heare-keeper`.

- **Один вирішувач (`brain`).** Лише мозок ухвалює рішення, тримає памʼять, веде розмову й планує дії. Частини не ухвалюють рішень самостійно — інакше виникають перегони там, де має звучати одна відповідь.
- **Частини — маяки, що стукають назовні.** Кожна частина працює через `part.live` (`heare.part`), сама підʼєднується до дверей мозку зі своїм ключем, повідомляє форми й уміння та переживає перезапуск мозку без втрати працездатності.
- **Нуль прямого спілкування між частинами.** Частини не мають адрес одна одної й не імпортують одна одну; будь-яка взаємодія йде виключно через двері мозку (`heare.api`).
- **Пʼять форм (`packages/heare/heare/core/forms.py`).** Усе, що торкається світу або ядра, має рівно одну з форм: `Input`, `Output`, `Model`, `Memory`, `Executor`. Канал (голос, чат, вебсторінка) — це вхід, вихід або обидва разом.

---

## Фундамент саморозвитку (Камінь і Пластилін)

Щоб система могла безпечно змінювати й покращувати сама себе в робочій петлі («користуєшся → помічаєш тертя → агент править → користуєшся далі»), у її будову закладено пʼять інваріантів:

1. **Поділ на «Камінь» і «Пластилін».**
   - **Камінь** — контур виживання: наглядач (`supervisor` / `make live` + відкат за `/health`), базовий транспорт дверей і збереження стану. Агент не змінює «камінь» без явної згоди власника.
   - **Пластилін** — контур щоденної еволюції: інструменти мозку, скіли рук, проактивні тригери та поверхні UI. Саме тут відбувається основний саморозвиток.
2. **Ізоляція розширення в теку-плагін (`1 bundle = 1 plugin`).** Нова здатність додається як `plugins/<id>/` із `plugin.toml` і `plugin.py`; `setup(plugin)` явно реєструє скіли, панелі, канали й процеси — без розмазування правок по ядру, маршрутизатору чи UI. Деталі контракту — [product/plugin-kernel.md](product/plugin-kernel.md).
3. **Три поверхи змін (від дешевого до дорогого).**
   - *Поверх 0 (дані в БД):* правила поведінки, звички, наміри, налаштування — змінюються миттєво без перезапуску.
   - *Поверх 1 (зовнішні скіли / скрипти):* нові інтеграції та утиліти підхоплюються руками динамічно без зміни коду мозку.
   - *Поверх 2 (код мозку):* правки в ізольованому робочому дереві (`git worktree`) з прогоном тестів, перевіркою запуску й атомарним перемиканням із автовідкатом.
4. **Назад-сумісна схема даних (`append-only`).** Нова версія може додавати таблиці, nullable/default-колонки чи ключі, але не ламає читання для попереднього релізу — щоб будь-який відкат бінарника чи коду поверх спільної бази `heare.db` проходив без аварій.
5. **Контрактні тести поверх протоколу.** Головну поведінку (вхід → виклик скіла → дозвіл → відповідь, скасування при перебиванні) охороняють тести на рівні протоколу «чорної скриньки», а не привʼязка до приватних деталей реалізації — це дає змогу сміливо переписувати нутрощі мозку.

---

## Канонічні терміни (Core Vocabulary)

Детальний розбір і приклади — у [product/naming.md](product/naming.md); конституція та правила ризику — у [laws.md](laws.md).

| Термін | Що вирішує |
|---|---|
| `part` | Одиниця, що стукає у двері: має сталий ключ (`<channel>@<machine>`), канал, набір форм, важелі UI та скіли. |
| `machine` | Компʼютер/хост під власним ключем (`machine@<ім'я>`): визначає перепустку, парування та оновлення клієнта. |
| `role` | Де працює мозок: `all` (мозок і частини тут), `body` (мозок деінде, тут лише тіло), `brain` (лише мозок). |
| `channel` | Вид частини на дроті (`voice`, `web`, `telegram`, `native-hands`, `eyes`, `sources`), а не конкретний пристрій. |
| `brain` | Єдиний центр рішень і розмови. |
| `executor` | Рука — `part` із формою `executor`. Адресується за унікальним `pid` (`<channel>@<machine>`), щоб розрізняти однойменні руки на різних машинах. |
| `soul` | Збірне поняття внутрішнього життя: конституція (`laws.py`, [laws.md](laws.md)) + особа (`prompt/persona.py`) + памʼять (`heare.memory`) + планувальник (`jobs.py`). Ніколи не є модулем, файлом, каналом чи `pid`. |

---

## Шари та залежності (4 пакети)

Репозиторій зібрано як моноліт із чотирьох Python-розподілів під єдиним простором імен `heare` у `packages/` (`heare`, `heare-voice`, `heare-gateway`, `heare-hands`).

### Ядро, двері, когнітивне ядро й памʼять

### Сервер мозку (`packages/heare` — єдиний пакет `heare`)

- **`heare.core` (`core/`)** — чиста мова домену й кімнати розмови (`Message`, `Port`, `Input`, `Output`, `Model`, `Memory`, `Tools`, `Executor`, `Core`, `State`).
  - Модуль `heare.core` імпортує **лише себе та стандартну бібліотеку** (жодних HTTP-клієнтів чи SDK моделей).
  - Спільні листки `LEAVES` (`keys`, `laws`, `providers`, `words`, `wire`, `logs`, `tokens`) і середовище життя частин (`part.live`, `config` з явним `ENVS = ("local", "dev", "prod")`, `layout`, `lifeline`, `pairing`) виносять утиліти з ядра без розростання `Core`.

- **`heare.api` (`api/`)** — двері мозку:
  - HTTP-ендпоїнти, потік подій SSE (`/api/events`), реєстр частин і довіри (`registry.py`), автентифікація та видача тимчасових ключів частинам (`auth.py`, `grants.py`), пульт і стрічка (`page.html`, `timeline.py`), маршрутизація скілів (`skills.py`), керування машинами й парами (`machines.py`, `pair.py` — з авто-правами власника для loopback-вікон і локального keeper-а), резервні копії (`backup.py`), та `/health` із поточним `env` (`local` / `dev` / `prod`).
  - Не містить бізнес-логіки розмови чи промптів.

- **Когнітивні контури (`brain.py`, `providers.py`, `mind.py`, `plugins/`, `jobs.py`):**
  - **`reactive/`:** `Chat` (`agent/chat.py`) поверх власного чистого Python-циклу `AgentLoop` (`agent/loop.py`: один хід `model -> tools -> model | finalize`, стрімінг токенів, `ttsr.py`) та OOP-делегатор `Delegator` (`agent/delegate.py` + plugin `delegate` зі скілом `delegate_task` у `plugins/delegate/plugin.py` з 1-рівневими профілями `work` і `research` та `agent/run_store.py`, без `WorkLoop` / `omp`).
  - **Єдиний `Toolbox` (`reactive/tools/toolbox.py`):** тонкий каталог над плагін-ядром: `PluginHost` віддає plugin-скіли з `plugins/*` як model-tools, а `Bodies` — динамічні скіли частин (`mcp__<part>__<skill>`); `memory.py` і `skills.py` лишаються бібліотечними частинами для сервісів.
  - **Самовдосконалення в стилі Hermes:** лічильники каденсу `review_signals.py` (`ReviewSignals`), асинхронний `background_review.py` (`BackgroundReviewCoordinator` — фоновий `AgentLoop` поверх глибокої копії траєкторії сесії з білим списком інструментів `memory`, `skills`, `session_search`, що витісняється новим живим ходом), plugin `skills` (скіл `skills` з дією `patch`, допоміжними файлами в каталозі скіла, захистом «прочитай перед записом» і фоновими гардами для locked/pinned скілів у `plugins/skills/plugin.py`) поверх бібліотеки `reactive/tools/skills.py`, а також slash-команди `/learn` і `/<skill-name>` у `brain.py`.
  - **Системний контекст (`prompt/`):** `persona.py`, `body.py`. Модуль `heare.reactive.agent` ізольований від `proactive`, `tools`, `memory`, `prompt` і `api` — залежності передаються ззовні.
  - **`jobs.py` + `plugins/cron/plugin.py`:** єдиний планувальник задач (`Job`, `JobStore`, `JobScheduler`) із 3 режимами виконання (`no_agent`, `script` pre-check gate, `AgentLoop` з `skills`), що замінив `proactive/` та `sleep.py`; скіл `cron` — plugin `cron` (`plugins/cron/`).

- **`heare.memory` (`memory/`)** — єдине SQLite-сховище `~/.heare/memory/heare.db` (`Book`, `Profile`, `Journal`, `SQLiteFacts`, FTS5-пошук, міграції, `heare-memory` CLI). Схема каталогу `~/.heare/` (`layout.py`) розмежовує дані власника (`memory/`, `settings/` — потрапляють у бекап) і локальну привʼязку хоста (`machine/`).

### Плагін-ядро (`kernel/`, `plugins/<id>/`)

Тонке ядро з ізольованими плагінами; воно не знає їхніх імен і не містить бізнес-видів — лише примітиви й контракт внесків. Міст до поверхонь — `plugin_host.py`. Реєстр панелей для сторінки — модуль `heare/features.py`.

- **Примітиви (`kernel/kernel.py`, `scope.py`, `adapters.py`):** `Kernel` тримає реєстр `Capability` (імʼя → власник, `effect`, `timeout`, handler), `Approver` (типово `DenyAll`), `CallContext` із наскрізним `trace`; `Bus` — черги `post`/`publish`/`on` і `call` із закритим результатом `Ok`/`Failed` (`denied`, `timeout`, `cancelled`, `unavailable`, `error`); `Timers` — персистентний розклад (`at`, re-arm після рестарту, одноразовий); `Store` — простір імен плагіна поверх `StoreBackend` (`MemoryBackend`, атомарний `FsBackend`). `PluginApi` видає плагіну лише ролі з `needs` (`call`, `events`, `store`, `time`) і сервіси збірки (`plugin.service(name)`).
- **Плагін:** тека `plugins/<id>/` містить `plugin.toml` (`id`, `about`, `needs`, опційно `version`) і `plugin.py` з `setup(plugin)`. `setup` **нічого не повертає**: він явно реєструє внески — `plugin.skill(...)`, `plugin.panel(...)`, `plugin.channel(...)`, `plugin.process(...)`, `plugin.hook(...)`, `plugin.on(...)`, `plugin.emits(...)`. `id` унікальний; `emits ⊆ on` і власний простір тем перевіряються на старті; помилка під час роботи стає `trouble` й не валить сусідів, а помилка реєстрації відкочує плагін і `dispose` знімає підписки, входи й таймери. Статичні `ui`/`css` лежать поруч у теці плагіна.
- **Плагін ≠ скіл:** плагін — контейнер із життєвим циклом, який може принести 0, 1 або багато скілів. Скіл — іменована виконувана дія зі схемою, `effect`/`tier`/`within`, яку модель бачить як tool через проєкцію `model.skill`; plugin id ніколи не стає скілом автоматично. `model` — лише адаптер імені для моделі (наприклад `mcp__native_hands__run` у плагіна `hands`). Окремої секції `tools` більше немає.
- **Саморозширення:** `Kernel.load_plugin` / `unload_plugin` і `PluginHost.refresh()` перечитують `plugin.toml`, `plugin.py` і локальні `.py`; у `Brain.run()` хост запускає watcher (0.5 с), тож нова або змінена тека плагіна зʼявляється без рестарту, а видалена — прибирає його skills/panels/caps/timers/process. Агент пише теку через наявні `native_hands` (`write_file`/`edit_file`) і перевіряє тестами; окремого «evolve» API чи staging-шару немає.
- **Внески (`kernel/kinds.py`, `scope.py`):** `skill` (публікує `model.skill`, експонує `<plugin>.<skill>`), `panel` (`<plugin>.panel.read`/`act`, подія `page.panel`), `channel` (`channel.declared`), `process` (`process.declared`), `hook` (події збірки, наприклад `assistant_saved`/`session_dropped`), `on` (підписка на власні теми, `heard` або `channel.*`). Невірний внесок, дубль імені чи поганий `effect`/`within` — падіння старту.
- **Канали:** `plugin.channel(...)` оголошує `name`, `forms` (`input`/`output`), `about`, `controls` і публікує `channel.declared`; `PluginHost` збирає оголошення, `api/server.py` передає їх `Registry.declare_channel`, а `/api/state` віддає `channels`. Це лише декларація каналу для дверей: самі `heare-voice`/`heare-gateway` і далі стукають через `part.py`.
- **Життєвий цикл процесів (`kernel/process.py`):** `ProcessSupervisor` виконує `declare`/`start`/`stop`/`restart`/`status`/`stop_all` з політиками перезапуску `never`/`on-failure`/`always`, `backoff` і `stop_timeout` (terminate → kill); `plugin.process(...)` публікує `process.declared`. `PluginHost` підключає супервізор (автостарт на `boot`, `aclose()` зупиняє все), `brain.run()` створює його та прибирає в `finally`; `voice` і `telegram` оголошують свої процеси.
- **Довіра й скасування:** у ядрі `call` до capability з `effect != "local"` завжди питає `Approver` (default-deny), таймаут дає `Failed(TIMEOUT)`, зупинка/закриття під час очікування — `Failed(CANCELLED)`, виклик до відкриття шини — `UNAVAILABLE`. Для скілів частин `api/skills.py` тримає `Trust` (відбиток усіх полів скіла — `name`, `effect`, `params`, `tier`, `approval`, `within`, `render` — і форми частини), а `Calls.wait` на таймаут/скасування шле `call_cancel` у SSE, за яким `heare-hands` скасовує задачу виклику; рішення гейта для скіла — за `effect`/`tier`, `approval` входить у відбиток.
- **Межа:** `kernel/` імпортує лише stdlib і власні модулі; `plugin_host.py` — єдиний міст до `heare.features.Features`/`Toolbox` і поверхонь (`model.skill`, `page.panel`, `channel.declared`, `process.declared`, хуки). Імен плагінів у ядрі й хості немає; `/api/plugins` віддає каталог плагінів із внесками, `/api/plugins/skills` — модельні проєкції скілів (старий `/api/skills` лишається каталогом скілів частин). Контракт та ізоляцію тримають `tests/heare/test_plugins.py`, `test_plugin_host.py`, `test_plugin_architecture.py`, `test_feature_*.py`, `test_process_*.py`, `test_channel_*.py`.

### Незалежні частини й краї

Кожна зовнішня частина імпортує лише базовий пакет `heare` і саму себе, підключається до `heare.api` по мережі й ніколи не імпортує іншу частину:

| Пакет | Призначення |
|---|---|
| `heare` | Ядро, двері (`heare.api`), плагін-ядро (`kernel/`, `plugins/<id>/`, `plugin_host.py`), когнітивні контури (`reactive/`, `jobs.py`), памʼять (`heare.memory`) та клієнтські модулі (`heare-brain`, `heare-memory`). |
| `heare-voice` | Голосовий вхід і вихід (розпізнавання мовлення, визначення кінця ходу, озвучення зі стріму). |
| `heare-gateway` | Адаптери зовнішніх месенджерів (Telegram Bot API поверх `BrainBridge`). |
| `heare-hands` | Клієнтський пакет рук машини (`heare-hands`, `heare-native-hands`): прямі нативні скіли (`read_file`, `write_file`, `edit_file`, `run`, `verify`, `review`). |

---

## Два протоколи

1. **`forms` (зовнішній протокол частин, версія `v2`)**
   - HTTP POST у двері (`heare-hub`) + зворотний потік подій SSE `GET /api/events` (з можливістю звуження `kinds=` без розкриття тексту розмови).
   - Pull-модель для виконавця: мозок не стукає в руки, натомість руки самі тягнуть роботу через `/api/executor/*` (`claim`, `step`, `permit`, `result`, `show`), ідентифіковані за ключем і `pid`.
   - Реєстрація `/api/parts`, керування важелями `/api/controls`, скіли `/api/skills`, звіт машини `/api/machine/mine/report`, тимчасова видача ключів `/api/keys/ask`.
   - Повні схеми повідомлень і життєвий цикл — у [product/protocol.md](product/protocol.md).

2. **Нативні руки та скіли частин (`MCP`-інструменти)**
   - Периферійні та нативні частини оголошують свої вміння через `skills` при стукові; двері маршрутизують виклики `/api/skills/call` у подію `call` потрібної частини, а нативні руки виставляють ці вміння як `mcp__<part>__<skill>` (читання одразу, зміни — через суддю).

---

## Що охороняє межі автоматично

Архітектурні правила тримаються тестами в CI, а не обіцянками в документації:

- [`tests/heare/test_dependencies.py`](../tests/heare/test_dependencies.py) — перевіряє відсутність імпортів старого `src/`, чистоту `heare.core` (лише stdlib), ізоляцію частин одна від одної, кордон `heare.reactive.agent`, склад `LEAVES` і верхню межу розміру ядра.
- [`tests/heare/test_jobs.py`](../tests/heare/test_jobs.py) — перевіряє розклад `JobScheduler`, 3 режими виконання (`no_agent`, `script` pre-check gate, `AgentLoop`) та тул `cron`.
- [`tests/heare/test_language_rule.py`](../tests/heare/test_language_rule.py) — стежить, щоб усе для моделі було англійською, усе для людини йшло через каталог перекладів `_()`/`N_()`/`tr()` та не містило неперекладених рядків.
- [`tests/heare/test_docs_integrity.py`](../tests/heare/test_docs_integrity.py) — перевіряє чинність усіх локальних посилань і якорів у активних `.md`, індексацію `docs/product/` та наявність усіх пакетів `heare-*` у цьому довіднику.
- [`tests/heare/test_plugins.py`](../tests/heare/test_plugins.py), [`tests/heare/test_plugin_host.py`](../tests/heare/test_plugin_host.py), `test_feature_*.py`, `test_process_*.py`, `test_channel_*.py` — контракт плагін-ядра, моста, фіч, каналів і життєвого циклу процесів (усі входять у `tests/heare` і CI).
