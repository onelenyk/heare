# Фічі: один контракт, багато поверхонь

*Доповнює [protocol.md](protocol.md) §5, але не змінює контракт частин.*

Фіча — це не «сторінка» і не «роут». Це невелика здатність мозку, яка має
**живий стан**, **названі дії** і, якщо треба, **налаштування**. Сторінка не
знає жодної фічі на імʼя: вона малює те, що їй віддали.

## Межа

```text
brain assembly → Features registry → door /api/features → page
```

- `Feature` живе в пакеті [`heare/features/`](../../packages/heare/heare/features/__init__.py) — це assembly-пакет,
  тому він може знати памʼять, `Sleep` і `Brain`. Кожен модуль у пакеті
  реєструє фічу через `build(brain, features)`, а `build_features` підхоплює їх автоматично.
- Двері ([`server.py`](../../packages/heare/heare/api/server.py)) **не імпортують**
  `heare.features`. Мозок передає готовий реєстр у `build(..., features=...)`, як уже передає `mind`.
- Ядро про фічі не знає. `heare.core` лишається мовою розмови.
- Фіча не малює HTML на сервері і не знає про DOM. За потреби вона може вказати
  поруч із собою опційні `ui="<name>.js"` і `css="<name>.css"` (віддаються через `/features-ui/*`), які [`ui/features.js`](../../packages/heare/heare/api/ui/features.js) безпечно монтує в картку фічі (`mount` / `update` / `unmount`).

## Контракт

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

`read()` повертає:

```json
{
  "state": "ready | off | running | error",
  "note": "останній: 01.04",
  "controls": []
}
```

- `state` — стан фічі, не стан сторінки.
- `note` — один короткий рядок правди; не дублює `about`.
- `controls` — підмножина контролів частин: `toggle`, `slider`, `choice`,
  `text`, `button`, `label`, `log`. `slider` може мати `unit`.

`write(name, value)` виконує одну названу дію. Невідома дія або погане
значення — `ValueError` (двері віддають 400). Фонова дія не тримає HTTP:
реєстр запускає її через `features.start(...)`, одразу віддає `state: "running"` і
повідомляє про завершення подією `feature`.

## API

```http
GET /api/features
```

```json
{
  "groups": [{"id": "memory", "title": "Памʼять", "order": 10}],
  "features": [{
    "id": "review",
    "title": "Щоденний огляд",
    "about": "Читає вчорашню розмову і пропонує факти.",
    "group": "memory",
    "order": 10,
    "state": "ready",
    "note": "останній: 01.04",
    "controls": [
      {"kind": "toggle", "name": "enabled", "label": "увімкнено", "value": true},
      {"kind": "slider", "name": "hour", "label": "година", "value": 4,
       "min": 0, "max": 23, "step": 1, "unit": "год"},
      {"kind": "button", "name": "run", "label": "Оглянути зараз"},
      {"kind": "label", "name": "last", "label": "останній", "value": "01.04"}
    ]
  }]
}
```

```http
POST /api/features/{id}/act
{"name": "run", "value": true}
→ {"ok": true, "feature": {…}}
```

- Невідома фіча → 404; погане значення → 400; несподіваний збій → 500.
- Успішна дія шле SSE `{kind: "feature", id, state}`.
- Фонові дії: `running` → `done` / `error`, без job-ресурсу й відсотків.
- Фічі доступні власнику/вікну (захищено стандартним guard у `server.py`). Частини не можуть
  викликати `/api/features`.

## Вбудований набір

| Фіча | Що показує | Дії |
|---|---|---|
| `review` | останній огляд, увімкнено/ні, година | `enabled` (toggle), `hour` (slider), `run` |
| `consolidation` | «Запамʼятовування»: останній прохід (що 5 хв модель читає нове сказане) | `run` |

Обидві належать до групи `memory` і живуть у вже наявній шухляді ⚙ «Налаштування».
Окремої третьої шухляди немає.

## Правда перед UI

Перш ніж давати кнопку, перевір, що вона не бреше:

- `review_once()` і `consolidate_once()` у [`sleep.py`](../../packages/heare/heare/sleep.py) — спільні для планувальника й
  сторінки, під `asyncio.Lock`; інакше два кліки або планувальник і клік
  роблять одну роботу двічі.
- Ручний огляд **позначає** день (`mark_reviewed`) лише після успіху.
  `review_now()` сам маркера не ставить.
- Планувальник огляду (`run_review`) не вмирає на `review_enabled = false`: він
  чекає й перечитує налаштування. Зміна години стає помітною протягом хвилини.
- Пропущений день планувальник доганяє **о годині огляду**, а не одразу після
  старту: рестарт удень не запускає платний прохід. Хто хоче зараз —
  «Оглянути зараз».
- `Engine` нині знімає `quiet_*` і денний ліміт (`unsolicited_per_day`) при старті
  ([`brain.py`](../../packages/heare/heare/brain.py)), а `context_tokens` використовується
  лише як ліміт-орієнтир у `/api/context` (компакцією керує LangGraph). Поки `Engine` не
  читає параметри поведінки живо, UI для них не робимо: це була б кнопка-обманка.

## Поточний стан і відкрите

- **Фічі в налаштуваннях:** `review` і `consolidation` працюють у групі `memory` через `/api/features` і `/api/features/{id}/act`.
- **Повʼязані поверхні памʼяті (`/api/mind*`):** вкладки **«Журнал»** і **«Пошук»** у шухляді «Памʼять»
  (`GET /api/mind/journal?limit=` — найновіші першими, без забутого, читання з кінця;
  `GET /api/mind/search?q=&when=` — `said` + `items` з одного `Book.look_up`), а також
  кнопка **«Забути»** біля почутого й сказаного (`POST /api/mind/journal/forget {"ids": [...]}` → `Book.forget`,
  тож запис зникає і з журналу, і з пошуку).
- **Ще не реалізовано:**
  1. **Export у текстовий файл** — `Journal.export` є в [`journal.py`](../../packages/heare/heare/memory/journal.py),
     але маршруту, CLI й кнопки наразі немає (для перенесення діє цілісний zip-бекап `heare-brain backup` / `restore`).
  2. **Поведінка** — налаштування `quiet_*` і денного ліміту в UI можливі лише після переведення `Engine` на живе перечитування.

Не робимо: плагіни, версіювання схеми фіч, окремий protocol package,
job queue, автоматичне перенесення `/api/mind` «для однаковості».
