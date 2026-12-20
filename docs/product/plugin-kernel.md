# Плагін-ядро: контракт і поточна архітектура

*Стабільний контракт. Доповнює [architecture.md](../architecture.md), [features.md](features.md) і [protocol.md](protocol.md). Станом на 20 грудня 2026 року.*

Цей документ фіксує те, що вже працює в `heare`: мікроядро примітивів, теки-плагіни з явними внесками, міст до мозку й сторінки, життєвий цикл процесів і спосіб, яким агент розширює систему файлами.

## 1. Що маємо

- **`heare/kernel/`** — маленьке ядро без знання імен плагінів:
  `Kernel`, `Bus`, `Timers`, `Store`, `PluginApi`, `Channels`, `ProcessSupervisor`, валідатори внесків.
- **`heare/plugins/<id>/`** — 18 плагінів у поточному дереві. Кожен плагін має `plugin.toml` і `plugin.py` з `setup(plugin)`; плагін може не мати скілів узагалі.
- **`heare/plugin_host.py`** — міст між ядром і чинними поверхнями мозку:
  `model.skill` → модельний каталог, `page.panel` → `heare.features`, `channel.declared` → реєстр/стан, `process.declared` → супервізор.
- **`heare/features.py`** — реєстр **панелей сторінки**, а не перелік плагінів.
- **`heare/reactive/tools/toolbox.py`** — тонкий каталог модельних інструментів: plugin-скіли плюс скіли підключених частин (`mcp__<part>__<skill>`). Старого `TOOLS`/`ToolSpec` discovery немає.
- **`heare/api/`** — двері HTTP/SSE, зокрема `/api/plugins`, `/api/plugins/skills`, `/api/features`, `/api/processes` і `/api/state`.

## 2. Картина

```text
            сторінка (heare.features)
                  │  /api/features, /api/state
                  │
   ┌──────────────┴──────────────┐
   │          Brain / API        │
   │        Toolbox · AgentLoop  │
   └──────────────┬──────────────┘
                  │  model.skill / page.panel / channel.declared / process.declared
            PluginHost
                  │
   ┌──────────────┴──────────────┐
   │           Kernel            │
   │ Bus · Caps · Timers · Store │
   │ Approver · PluginApi        │
   └───────┬───────┬─────────────┘
           │       │
     plugins/<id>/ │  окремі процеси/двері (part.py)
     plugin.toml   └──────────────► heare-voice / heare-gateway / native-hands
     plugin.py
```

Ядро не містить бізнес-логіки й не знає назв `pins`, `voice`, `web` тощо. Плагін не імпортує інший плагін і не звертається до ядра напряму — лише через отриманий `PluginApi` і оголошені `needs`.

## 3. Терміни

| Термін | Що це | Де живе |
|---|---|---|
| **ядро** | примітиви, шина, дозволи, таймери, сховище, життєвий цикл | `packages/heare/heare/kernel/` |
| **плагін** | одиниця встановлення й завантаження; контейнер внесків | `packages/heare/heare/plugins/<id>/` |
| **скіл** | іменована виконувана дія з JSON-схемою параметрів | оголошується `plugin.skill(...)` |
| **панель** | внесок у сторінку: `read()` і необовʼязковий `act(name, value)` | `plugin.panel(...)` → `Feature` |
| **канал** | оголошення входу/виходу для частини (`voice`, `telegram`) | `plugin.channel(...)` |
| **процес** | команда окремого процесу частини | `plugin.process(...)` → `ProcessSupervisor` |
| **частина (`part`)** | незалежний процес, що стукає в двері за протоколом `forms` | `heare.part`, `heare-hands`, `heare-voice`, `heare-gateway` |

**Плагін ≠ скіл.** Плагін — це тека-контейнер із життєвим циклом. Скіл — явно зареєстрована дія. Плагін може мати 0, 1 або багато скілів; сам id плагіна ніколи не стає скілом автоматично.

Повний id скіла — `<plugin>.<skill>` (наприклад `web.web_search`, `hands.run`). Для моделі він проєктується в tool; поле `model=` задає лише модельне імʼя (наприклад `mcp__native_hands__run` або `web_search`). Подія каталогу — `model.skill`.

## 4. Плагін

### 4.1. Маніфест

```toml
# plugins/example/plugin.toml
id = "example"
about = "Short English description."
needs = ["store", "events", "time"]
```

`id` — унікальний ідентифікатор; `about` — короткий опис; `needs` — ролі та сервіси, до яких `setup(plugin)` може звертатися. Необовʼязкове `version` зберігається в стані плагіна.

### 4.2. Внески

```python
# plugins/example/plugin.py
from __future__ import annotations


async def setup(plugin):
    async def run(call, args):
        return {"ok": True}

    plugin.skill(
        name="do_work",
        model="example_do_work",
        about="Do one example action.",
        params={"type": "object", "properties": {}},
        run=run,
        effect="local",
    )
    plugin.panel(
        title="Example",
        read=lambda: {"state": "ready", "controls": []},
        act=None,
        group="system",
    )
```

`setup(plugin)` **нічого не повертає**. Він явно реєструє внески; повернення словника або інший контракт — помилка старту. Основні методи `PluginApi`:

- `plugin.skill(name=..., about=..., params=..., run=..., effect=..., within=..., tier=..., toolsets=..., model=..., acknowledging=...)`
- `plugin.panel(title=..., read=..., act=..., group=..., order=..., effect=..., ui=..., css=...)`
- `plugin.channel(name=..., forms=..., about=..., controls=...)`
- `plugin.process(command=..., cwd=..., env=..., restart=..., backoff=..., stop_timeout=...)`
- `plugin.hook(event, handler)` — підписка на подію збірки;
- `plugin.on(topic, handler)`, `plugin.emits(*topics)` — шина й оголошені поверхні.

Доступ до ролей закритий: наприклад, `plugin.store()` працює лише з `needs = ["store"]`, `plugin.on(...)`/`post(...)` — з `"events"`, `plugin.now()`/`at(...)` — з `"time"`, `plugin.call(...)` — з `"call"`. Сервіси збірки (`chat`, `memory`, `sessions`, `parts`, `jobs`, `runs`, `settings` тощо) підключаються через `needs`/`plugin.service(name)`.

### 4.3. Валідація й ізоляція

- `kinds.py` перевіряє імена, `params`-схему, `effect` (`local`, `change`, `exec`), `within > 0`, `tier` (`read`, `write`, `exec`, `none`), `forms` каналу, політики процесу та інші поля.
- Дубль імені капабіліті, каналу або процесу — помилка реєстрації.
- Помилка під час роботи плагіна стає його `trouble`/`failed` станом і не валить сусідів.
- Помилка реєстрації відкочує плагін через `dispose()`: знімаються підписки, входи, капабіліті, таймери й оголошення.
- `Kernel.load_plugin` / `Kernel.unload_plugin` і `PluginHost.refresh()` перечитують теку; при видаленні або вимкненні плагіна прибираються всі його skills, panels, channels, processes, capabilities, timers і підписки.

## 5. Примітиви ядра

### `Bus`

- `post(topic, data)` — подія без очікування відповіді; плагін пише лише у власні теми (`<id>.*`), а поверхневі теми (`heard`, `say.*`, `control.*`, `received.*`, `model.*`, `page.*`, `state.*`) доступні як контрольовані поверхні.
- `on(topic, handler)` — підписка на власні теми, `heard` або префікси каналів `received.*`/`say.*`/`control.*`.
- `call(target, args, ctx)` — виклик капабіліті з `CallContext(trace, feature, channel)`; результат завжди `Ok(value)` або `Failed(kind, message)` з закритим набором `denied`, `timeout`, `cancelled`, `unavailable`, `error`.

### `Capability`, `Approver`, таймаут

- Кожен внесок реєструється як капабіліті з власником, `effect`, `timeout` і handler.
- `Kernel` має `Approver` (типово `DenyAll`); виклик із `effect != "local"` проходить через нього. Це дає default-deny для змінних і виконавчих дій.
- Таймаут перетворюється на `Failed(timeout)`, скасування — на `Failed(cancelled)`, виклик до відкриття шини — на `Failed(unavailable)`.

### `Timers`

- Персистентний розклад: `timers.at(due, topic, data, owner=..., trace=...)`.
- Після рестарту мозку збережені таймери переармуються; власник прибирає свої записи під час `dispose`.

### `Store`

- Namespace на плагін: `plugin.store(namespace)` відкриває власний простір.
- `StoreBackend` injectionable: `FsBackend` у роботі, `MemoryBackend` у тестах. Записи атомарно зберігаються на диск.

### `Channels`

- `plugin.channel(...)` реєструє канал у ядрі й публікує `channel.declared`.
- `Channel` зберігає форми `input`/`output`, опис, контролі та їхні значення; методи `say(text)`, `control(name, value)`, `received(text, **meta)` і `on(event, handler)` працюють через шину.
- `api/server.py` передає оголошення в `Registry.declare_channel` і віддає їх у `/api/state["channels"]`. Це оголошення каналу для дверей; самі зовнішні частини й далі працюють через `part.py`.

### `ProcessSupervisor`

- `declare`, `start`, `stop`, `restart`, `status`, `stop_all`, `forget`.
- Політики перезапуску: `never`, `on-failure`, `always`; `backoff` і `stop_timeout` валідуються.
- Один процес на плагін: `feature == name == plugin.id`; кілька іменованих процесів одного плагіна не підтримуються.
- `Brain.run()` створює супервізор, передає його `PluginHost` з `autostart_processes=True`; після завершення зупиняє всі процеси.

## 6. Міст до мозку й сторінки

`PluginHost` — єдина точка переходу між ядром і рештою застосунку.

- Підписується на `model.skill`, `page.panel`, `channel.declared`, `process.declared`.
- `model.skill` додає модельний опис у `Toolbox`; модель бачить скіл як інструмент.
- `page.panel` створює `Feature` у `heare.features.Features`: `read` стає локальною капабіліті `<id>.panel.read`, `act` — `<id>.panel.act`; ассети `ui`/`css` лежать у теці плагіна й віддаються через `/features-ui/...`.
- `channel.declared` потрапляє в `Registry` і `/api/state`.
- `process.declared` потрапляє в `ProcessSupervisor`.
- `watch=True` (у `Brain.run()`) кожні 0.5 с перевіряє теки `plugins/` і перечитує `plugin.toml`, `plugin.py` та локальні `.py`; нова тека зʼявляється без рестарту, видалена — зникає разом із внесками. Це і є саморозширення файлами.

`heare.features` не сканує теку плагінів і не знає їхніх імен: він лише тримає реєстр панелей для сторінки.

## 7. API

| Метод і шлях | Що повертає/робить |
|---|---|
| `GET /api/plugins` | активні плагіни та їхні внески |
| `GET /api/plugins/skills` | модельні проєкції скілів: `name`, `model`, `description`, `parameters`, `effect`, `tier`, `toolsets` |
| `GET /api/features` | панелі сторінки з `state`, `note`, `controls` |
| `POST /api/features/{id}/act` | виконати дію панелі (`{"name": "...", "value": ...}`) |
| `GET /api/processes` | оголошені процеси та їхній статус |
| `POST /api/processes/{name}/{start\|stop\|restart}` | керування процесом |
| `GET /api/skills` | старий каталог скілів частин (`heare-hands` тощо) |

Успішна дія панелі шле SSE-подію `{"kind": "feature", "id": ..., "state": ...}`. Події модель-каталогу йдуть як `model.skill`; для частин зберігається протокол `forms` і події з `protocol.md`.

## 8. Вбудовані плагіни станом на цю ревізію

| Плагін | Внески |
|---|---|
| `web` | скіли `web_search`, `web_fetch` (model: `web_search`, `web_fetch`) |
| `cron` | скіл `cron` (model: `cron`) |
| `delegate` | скіл `delegate_task` (model: `delegate_task`) |
| `memory` | скіл `memory` |
| `send_message` | скіл `send_message` |
| `session_search` | скіл `session_search` |
| `show` | скіл `show` |
| `skills` | скіл `skills` |
| `speak` | скіл `speak` |
| `pins` | скіли `pin`, `pins`; панель; hooks на `assistant_saved`/`session_dropped` |
| `hands` | 12 скілів для частини `native-hands` з модельними іменами `mcp__native_hands__<skill>` |
| `jobs` | панель керування задачами |
| `logs` | панель логів частин |
| `runs` | панель історії запусків |
| `role_models` | панель моделей для `work`/`research` |
| `voice` | канал `voice` (`input`/`output`) + process |
| `telegram` | канал `telegram` (`input`/`output`) + process |
| `evo_demo` | демо-плагін, створений агентом у ході перевірки саморозширення (скіл + панель) |

Плагіни `jobs`, `logs`, `runs`, `role_models`, `voice` і `telegram` можуть мати нуль скілів — це нормально. `hands` не має власного process: він лише оголошує скіли зовнішньої частини `native-hands` і перенаправляє виклики через сервіс `parts`.

## 9. Як агент додає новий функціонал

Окремого «evolve API», staging-шару чи дозволу на ядро немає. Агент користується наявними нативними руками:

1. Отримує мету («додати фічу X»).
2. Створює теку `packages/heare/heare/plugins/<id>/` з `plugin.toml` і `plugin.py` через `hands` (`write_file`/`edit_file`).
3. Явно описує внески через `setup(plugin)`: скіл для моделі, панель для сторінки, канал/процес за потреби.
4. Додає тести в `tests/heare/test_plugin_*.py` або `test_feature_*.py` і запускає `make check`.
5. `PluginHost` з watcher-ом (0.5 с) підхоплює нову плагін-теку без повного рестарту brain; зміна `plugin.py` перезавантажує плагін, видалення теки прибирає його внески.

Підказка агенту в системному промпті містить шлях `plugins/` і короткий контракт. Межа безпеки лишається в ядрі: плагін не може самостійно вимкнути `Approver`, підмінити ядро або отримати чужі ролі; зміни з `effect != "local"` проходять через гейт, а скіли частин — через trust-відбиток `api/skills.py`.

## 10. Межі та відомі обмеження

- **Транспорт частин не замінений.** `heare-voice`, `heare-gateway`, `native-hands` і далі працюють окремими процесами через `part.py`/`forms`; плагіни `voice`/`telegram` оголошують канал і процес, але медіа/аудіо лишається всередині відповідних пакетів.
- **Один процес на плагін.** `ProcessSupervisor` вимагає `feature == name`; кілька процесів одного плагіна не підтримуються.
- **Статичні скіли `hands`.** Вони оголошуються з `_NATIVE_SKILLS`; якщо частина `native-hands` не підключена, виклик чесно повертає помилку про відсутню частину.
- **`approval` не є окремим runtime-гейтом.** Він входить у контракт скіла й trust-відбиток, але рішення про дозвіл у ядрі ухвалюється за `effect` і `Approver`; `tier`/`acknowledging` використовує модельний каталог.
- **`evo_demo` — демонстраційний плагін**, а не стабільна продуктова фіча.
- **LOC не є метою цього контракту.** Плагін-ядро додає шар контракту; подальше зменшення коду — окремий трек, який не має ламати межі ядра й плагінів.

## 11. Перевірки

Контракт охороняють:

- `tests/heare/test_plugins.py`, `test_plugin_host.py`, `test_plugin_architecture.py`, `test_plugins_validation.py`;
- `tests/heare/test_feature_*.py`, `test_process_*.py`, `test_channel_*.py`;
- `tests/heare/test_dependencies.py` — межі пакетів і відсутність імпортів між плагінами;
- `tests/heare/test_docs_integrity.py` — посилання й індексація документації.

Після зміни архітектури або контракту плагіна запускати `make check`; для ширшої перевірки — `make typecheck` і `make coverage`.
