# Панелі сторінки

*Доповнює [architecture.md](../architecture.md), [plugin-kernel.md](plugin-kernel.md) і [page.md](page.md).*

Сторінка не знає імен плагінів. Вона отримує від мозку реєстр **панелей** (`heare.features.Features`) і малює лише ті панелі, які є в реєстрі. Плагін, скіл, канал і процес — це рівні плагін-ядра; їхній контракт описано в [plugin-kernel.md](plugin-kernel.md).

## Що таке панель

Панель — внесок плагіна в реєстр `heare.features`:

```python
class Feature:
    id: str
    title: str
    about: str
    group: str
    order: int
    read: Callable[[], dict[str, object]]
    write: Callable[[str, object], Awaitable[None]]
    ui: str | None = None
    css: str | None = None
```

Плагін оголошує її через `plugin.panel(...)`:

```python
plugin.panel(
    title="Pins",
    group="dock",
    order=10,
    read=read_pins,
    act=act_pins,
    ui="pins.js",
    css="pins.css",
)
```

`PluginHost` перетворює оголошення на `Feature`:

- `read()` повертає `{"state": "ready | off | running | error", "note": "...", "controls": [...]}`;
- `write(name, value)` виконує названу дію; невідома дія або погане значення — `ValueError`;
- опційні `ui` / `css` лежать поруч у теці плагіна й віддаються через `/features-ui/*`;
- `group` і `order` визначають місце панелі в навігації сторінки.

`read()` виконується як локальна капабіліті `<plugin>.panel.read`; `act` — як `<plugin>.panel.act`. Читання мусить бути швидким і локальним: воно не має чекати на шину або таймери ядра.

## API сторінки

```http
GET  /api/features
POST /api/features/{id}/act
GET  /features-ui/{path}
```

- `GET /api/features` повертає панелі з `state`, `note` і `controls`;
- `POST /api/features/{id}/act` приймає `{"name": "...", "value": ...}`;
- успішна дія шле SSE-подію `{"kind": "feature", "id": ..., "state": ...}`;
- `/features-ui/...` віддає лише оголошені `ui`/`css` активи з тек плагінів.

Окремий `/api/plugins` показує каталог плагінів і їхні внески; він не є джерелом для рендеру сторінки.

## Вбудовані панелі

Панелі постачають плагіни: `jobs`, `logs`, `runs`, `role_models`, `pins`; демонстраційний `evo_demo` також має панель. Повний перелік плагінів і їхніх скілів — у [plugin-kernel.md](plugin-kernel.md).

## Межі

- `heare.features` не сканує `heare/plugins/` і не знає id плагінів; звʼязок робить `PluginHost`.
- `api/server.py` не імпортує `heare.features` і не знає конкретних панелей; мозок передає готовий реєстр у `build(..., features=...)`.
- Сторінка не отримує прямих HTML-відповідей від панелей: вона малює `controls` або підключає оголошені `ui`-модулі.
- Сторінка й далі може мати власні статичні UI-модулі (`api/ui/*.js`, `page.js`), але бізнес-стан панелей живе в плагінах за контрактом `Feature`.
