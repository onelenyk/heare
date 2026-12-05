# Логи системи: детальний план реалізації

Мета: про будь-яку подію на будь-якій машині можна відповісти «що сталося,
де, коли, чому і що було далі», не заходячи на сервер. Вкладка на пульті лише
показує ці дані; головне тут самі записи.

Номери рядків звірені з кодом на коміті `b1b7c61` (випуск 0.9.1). Перед
роботою їх варто перевірити: вони зсуваються. Модулі з того часу переїхали:
`api/` → `heare-hub/heare/api/`, `model/`, `prompt/`, `language/` →
`heare-brain/heare/reactive/agent/`, `engine/` → `heare-brain/heare/proactive/`,
а `at_hand.py`/`fence.py` → `heare-native-hands/heare/native_hands.py`.

## 1. Що є зараз

| Що | Де | Обмеження |
|---|---|---|
| Рядки логів | `heare-core/heare/logs.py`, `setup()` рядок 50 | лише stderr кожного процесу; мак пише `~/.heare/logs/app-keeper.log`, мозок у контейнері |
| Стискання повторів | `logs.py`, клас `Once` рядок 24 | лише для рядків |
| Живі події | `core/state.py`, `State.emit` рядок 50 | 200 штук у пам'яті (`JOURNAL`), зникають із рестартом |
| Журнал пам'яті | `heare-memory/.../journal.py`, `_record` рядок 502 | лише події про життя розмови |
| Остання помилка на картці | `part.py`, `_Trouble` рядок 233 | один рядок |
| Стан частин | `keeper.py`, `_note` рядок 216 | лише поточний, файл на маку |
| Використання моделі | `reactive/agent/llm.py`, подія `usage` | перевірити на кроці 4, куди вона доходить |

### Знайдені проблеми

1. ~~**Порожня причина.**~~ Виправлено: `part.py` `broke()` завжди дає тип
   винятку, скільки жив потік і скільки мовчав, а `token=` у тексті замінено.
2. **Гіпотеза про обриви, поки не доказ.** Потік читається з `read=SILENT_S`, це
   45 с (`part.py`). Якщо за 45 с не прийшло жодного байта, частина сама
   рве потік. Усі частини падають разом, що схоже і на цю причину, і на мережу.
   Крок 1 має перевірити, чи шле `events` (`server.py:972`) сигнали життя частіше.
3. **Токен в адресі.** `part.py:201` кладе токен у `?token=`. Текст винятку httpx може
   містити URL, тому повний текст винятку без очищення в журнал не можна.
4. **Ядро заповнене до межі.** `core/` має 1718 рядків, межа `CORE_LINES = 1720`
   (`tests/heare/test_dependencies.py:64`). Див. рішення 3.
5. **Закриття heare.app.** Swift-застосунок `apps/mac` у цю схему не входить, поки
   не вирішено питання В2.

## 2. Межі: що чим є

Жодного дублювання: у кожного джерела своє завдання.

| | `State.emit` | Журнал пам'яті | `logs.event` (нове) |
|---|---|---|---|
| Питання | що відбувається зараз | що було в житті людини | як працювала система |
| Читач | сторінка, частини, модель | модель, відновлення, пошук | людина, Claude |
| Де | пам'ять мозку | `memory/journal` | файл процесу → база журналу |
| Строк | до рестарту | назавжди, до «забудь» | 14 / 90 днів |
| Слова людини | так | так | **ні** |
| Машини | лише мозок | лише мозок | усі |

Правила:

- Логи ніколи не впливають на роботу: їх не читає жоден код, що приймає рішення.
- `State.emit` не змінюється. Міст у мозку читає його як звичайний читач і пише
  вибрані події в журнал. Друга паралельна розмітка в `conversation.py` не потрібна.
- `logger.warning` лишається. Міст `logging → logs.event` бере все рівня WARNING і вище.
- Правило двох дотримане: учасників багато (усі частини, мозок, пульт, CLI, Claude),
  тому форма запису живе одним модулем.

### Рішення

1. **Слів людини в журналі немає.** Це заміна області `speech` з попередньої чернетки.
   Вона вимагала б окремого доступу й окремого виконання «забудь»
   (`server.py:1515`). Запис має `chars`, `lang`, `loud_ms`. Шлях репліки на пульті
   показує слова, беручи їх із журналу пам'яті за часом і каналом. Тоді ключ Claude
   слів не бачить узагалі, а щоб показати йому фразу, власник натискає кнопку
   копіювання. Вартість: розбір «почув не те» потребує пульта.
2. **Модуль у `heare-core/heare/logs.py`, не в `core/`.** Лише стандартна бібліотека,
   тож частини вже мають його без нової залежності, а межа ядра не зачеплена.
3. **Номер репліки потребує змін у ядрі.** `Message` (`core/forms.py:26`) не має поля
   для номера, а черга розриває `contextvars`. Потрібне поле `trace: str = ""` і
   передача в `_take`/`_answer`, близько 10 рядків. Межа `CORE_LINES` уже 1720;
   номер має вкластися в неї окремим очевидним рядком у кроці 5.

## 3. Запис

```python
# heare-core/heare/logs.py
AREAS = ("link", "http", "turn", "stt", "tts", "model", "tool", "hands",
         "keys", "part", "system")
Level = Literal["trace", "info", "warn", "error"]

@dataclass(frozen=True, slots=True)
class Record:
    id: str            # "{source}/{boot}/{seq}", стабільний для дедуплікації
    at: float          # час запису за годинником процесу
    machine: str
    part: str          # voice, eyes, native-hands, keeper, brain...
    release: str
    pid: int
    area: str
    kind: str          # "link.broke": стабільне англійське ім'я
    level: Level
    trace: str = ""
    span: str = ""
    parent: str = ""
    ms: int | None = None
    outcome: str = ""  # ok, failed, refused, timeout, cancelled
    cause: str = ""    # "ReadTimeout: ..." після scrub
    data: dict[str, str | int | float | bool] = field(default_factory=dict)

def configure(part: str, machine: str, release: str, folder: Path) -> None: ...
def event(kind: str, *, level: Level = "info", **fields) -> None: ...
def why(error: BaseException) -> str: ...      # ніколи не порожній
def scrub(text: str) -> str: ...               # прибирає секрети
def span(kind: str, **fields) -> ContextManager[Span]: ...  # міряє ms, ловить винятки
def count(kind: str, **labels) -> None: ...    # лічильник, скидається раз на 60 с
```

`KINDS: dict[str, tuple[Level, frozenset[str]]]` описує всі дозволені імена й поля.
Невідоме ім'я чи поле у тестах падає, а в роботі поле відкидається й пишеться
`log.unknown`. Запис ніколи не кидає винятку в код, що його викликав.

`why(error)`: `f"{type(error).__name__}: {scrub(str(error))}"`, а для порожнього
тексту лише ім'я типу та `__cause__`. Для `httpx.HTTPStatusError` це статус, без URL.

`scrub` прибирає: `token=...`, `Bearer ...`, `X-Heare-Token`, значення за шаблонами
ключів провайдерів, значення з `keys.sources()` цього процесу.

## 4. Перелік подій

У кожній події є спільні поля; нижче лише `data`.

| `kind` | Рівень | `data` / поля | Де писати | Крок |
|---|---|---|---|---|
| `link.opened` | info | `after_s` | `part.py` `follow`, після відповіді потоку | 1 |
| `link.broke` | warn | `lived_s`, `silent_s`, `events`; `cause` | `part.py:217` | 1 |
| `link.restored` | info | `away_s` | `part.py`, наступне відкриття | 1 |
| `link.away` | warn | `path`; `cause` | `part.py:270` `Wire.post` | 4 |
| `link.back` | info | `away_s`, `path` | `part.py`, вихід з циклу `post` | 4 |
| `link.knock_failed` | warn | `code`; `cause` | `part.py:325`, `:358` | 4 |
| `link.report_failed` | warn | `cause` | `part.py:229` | 4 |
| `http.request` | info | `method`, `route`, `status`, `who` | новий middleware перед `guard`, `server.py:413` | 4 |
| `http.counted` | info | `route`, `status`, `n`, `ms_max` | лічильник за хвилину | 4 |
| `http.refused` | warn | `route`, `status`, `who` | `guard` | 4 |
| `turn.heard` | info | `channel`, `chars` | міст `heard` | 4 |
| `turn.overheard` | info | `channel`, `chars`, `why` | міст `overheard` | 4 |
| `turn.said` | info | `channel`, `chars` | міст `said` | 4 |
| `turn.failed` | error | `channel` | міст `failed` | 4 |
| `turn.cannot` | warn | `why`, `verb` | міст `cannot`; текст запиту не брати | 4 |
| `turn.halted` | info | `tasks` | міст `halted` | 4 |
| `stt.done` | info | `chars`, `lang`, `loud_ms`, `logprob` | `channel.py:279` `_text_of` | 4 |
| `stt.dropped` | info | `why`, `loud_ms` | `_text_of`, шумові гілки | 4 |
| `stt.failed` | error | `cause` | `_text_of`, гілка `except` | 4 |
| `tts.done` | info | `chars`, `voice` | `channel.py:369` `_synthesise` | 4 |
| `tts.failed` | error | `cause` | `channel.py:404` | 4 |
| `audio.device` | warn | `state`, `device` | `channel.py:177`, `device.py` | 4 |
| `model.call` | info | `provider`, `model`, `in`, `out`, `cost_usd`, `first_ms`; `ms` | `reactive/agent/llm.py` `stream_chat_events` | 4 |
| `model.failed` | error | `provider`, `model`; `cause` | там само | 4 |
| `tool.verb` | info | `name` | міст `verb`; без аргументів | 4 |
| `hands.route` | info | `hands`, `continued` | `reactive/tools/route.py`, `reactive/tools/hands.py` | 4 |
| `hands.task` | info | `state`, `deep` | міст `task`, лише зміна стану | 4 |
| `hands.step` | info | `tool`, `outcome` | `native_hands.py` `run` | 4 |
| `hands.command` | info | `exit`, `fenced`, `net` | `native_hands.py` `_shell`; без тексту команди | 4 |
| `hands.fence` | warn | `what` | `native_hands.py` `refused`/`_shell`, коли огорожі немає | 4 |
| `hands.permission` | info | `kind`, `allowed` | міст `permission_closed` | 4 |
| `keys.asked` | info | `key`, `fingerprint8` | `server.py:850` | 4 |
| `keys.answered` | info | `key`, `allow` | `server.py:871` | 4 |
| `keys.lent` | info | `key` | `part.py:118` `borrow` | 4 |
| `keys.waiting` | info | `key` | `borrow` | 4 |
| `part.started` | info | `version`, `fingerprint8` | `logs.configure` | 2 |
| `part.fell` | error | `code`, `why`, `restarts` | `keeper.py:223` `_keep` | 4 |
| `part.parked` | warn | `why` | `keeper.py:251` | 4 |
| `part.restarting` | info | `why` | `keeper.py:284` | 4 |
| `part.knocked` | info | `state` | `server.py:753` | 4 |
| `part.answered` | info | `allow` | `server.py:842`, `reject` | 4 |
| `system.brain_started` | info | `version` | `heare/brain.py` | 4 |
| `system.backup` | info | `size_mb`, `outcome` | `every_day`, `server.py:1502` | 4 |
| `system.vitals` | info | `rss_mb`, `disk_free_mb`, `db_mb`, `tasks` | раз на 60 с | 4 |
| `system.settings` | info | `changed` | `Settings.set`, `config.py:188`; лише імена | 4 |
| `error.logged` | warn/error | `logger`, `message` (після scrub) | міст `logging` | 2 |
| `error.crash` | error | `stack` до 8 КБ, після scrub | `sys.excepthook`, `loop.set_exception_handler` | 2 |
| `log.lost` | warn | `n` | коли черга відкинула записи | 3 |
| `log.unknown` | warn | `kind` | перевірка форми | 2 |

Успішний полінг окремим записом не йде: лише `http.counted` за хвилину.
`POST /api/logs` не логується сам про себе, щоб не було петлі.

Перемикач рівня `trace`: `POST /api/logs/verbose {part, minutes}`, до 30 хв, через
контроль частини. Вимикається сам.

## 5. Сховище

**Файл процесу.** `~/.heare/logs/events-{part}.jsonl`, ротація на 10 МБ, 5 файлів.
Запис іде одним фоновим потоком через `queue.Queue(maxsize=5000)`, щоб аудіо не чекало
диска. Коли черга повна, найновіше відкидається, а лічильник стає `log.lost`.

**База мозку.** `~/.heare/logs/events.db`, окремий SQLite у WAL-режимі.

```sql
CREATE TABLE events (
  id TEXT PRIMARY KEY, at REAL NOT NULL, got REAL NOT NULL,
  machine TEXT, part TEXT, release TEXT, pid INTEGER,
  area TEXT NOT NULL, kind TEXT NOT NULL, level INTEGER NOT NULL,
  trace TEXT, span TEXT, parent TEXT,
  ms INTEGER, outcome TEXT, cause TEXT, data TEXT
) WITHOUT ROWID;
CREATE INDEX events_at ON events(at DESC);
CREATE INDEX events_area ON events(area, at DESC);
CREATE INDEX events_problem ON events(level, at DESC) WHERE level >= 2;
CREATE INDEX events_trace ON events(trace, at) WHERE trace <> '';
CREATE INDEX events_part ON events(part, at DESC);
CREATE TABLE meta (name TEXT PRIMARY KEY, value TEXT);
```

- Міграції: `PRAGMA user_version`, простий список кроків у `heare-hub/heare/api/logbook.py`.
  База несуттєва, тому за несумісної схеми файл просто відкладається убік, а не
  блокує запуск.
- Зберігання: `every_day` видаляє `level < warn` старші за 14 днів, решту старші за
  90. Межа 500 МБ: понад неї видаляються найстаріші інформаційні записи.
- Запис пачками в окремому потоці; aiohttp-цикл не чекає SQLite.
- Час: `at` від машини, `got` від мозку. Сортуємо за `at`, а різницю понад 5 с
  показуємо на пульті.

**Том і резервна копія.** `docker/brain.Dockerfile:27` оголошує `VOLUME
/home/heare/.heare`, тому `logs/` переживає деплой: Coolify тримає постійний том (`keba…-heare-prod-data`).
Пам'ять уже його пережила, але назву тому варто звірити на кроці 3 (питання В4).
`backup.py:33` бере лише `memory` і `settings`, тому журнал у резервну копію не
потрапляє без змін. Щоденна копія `~/heare-backup.sh` на міні-ПК могла б брати весь
том: це теж треба перевірити, щоб не роздути її.

## 6. API

Новий модуль `heare-hub/heare/api/logbook.py` (база, запис, запити); маршрути в
`server.py` поруч із `history`, рядок 1592.

**`POST /api/logs`**

- Хто: частини (рядок у `PART_CALLS`, `server.py:385`), `machine@` для keeper: у
  `guard:439` дозволити цей шлях поруч із `/api/bodies`.
- Тіло: `{"records": [...]}`, до 500 записів і 1 МБ; один запис до 16 КБ.
- Відповідь: `{"taken": n, "seen": m, "refused": k}`. Понад межі: 413.
- Дедуплікація: `INSERT OR IGNORE` за `id`, повтор безпечний.
- Мозок сам ставить `part` і `machine` з токена, а не з тіла: чужу частину не підробити.
  Часткове поле `data` проходить `scrub` ще раз.
- Частина кроку: надсилає кожні 5 с або на 200 записів; при збої чекає 5, 10, 20… до
  60 с; позиція (`файл + зсув`) у `~/.heare/logs/.sent-{part}`. Після рестарту дочитує
  хвіст, тому записи процесу, що впав, доходять.
- Надсилання йде окремим клієнтом із таймаутом 10 с, не через `Wire.post`, бо той
  чекає нескінченно.

**`GET /api/logs`**

- Параметри: `since`, `until`, `area`, `part`, `machine`, `level`, `kind`, `trace`,
  `q`, `limit` (до 500, типово 100), `cursor`.
- Відповідь: `{"records": [...], "next": cursor, "lost": n}`.
- Хто: власник і `reader@`. У віддалених вікон дозволити у `_remote_window_may`.
- `q` шукає в `kind`, `cause`, `data` через `LIKE`, бо обсяг малий; повнотекстовий
  пошук додаємо лише за потреби.

**`GET /api/logs/now`**: стан частин, обриви за годину, помилки за годину, останній
запис кожної частини. **`GET /api/logs/stream`**: той самий SSE, що й `events`, лише
нові записи.

**`reader@`.** Новий клас токена в `auth.py` і гілка в `guard`: лише `GET /api/logs*`
і `/health`. Видається кнопкою на пульті, показується один раз, відкликається. Через
Cloudflare Access доступ іде service token, який створює власник.

## 7. Кроки

Оцінки: рядки без тестів і перекладів.

### Крок 1. Причина обриву. ✅ Зроблено

- **Мета:** дізнатись причину обривів уже завтра.
- **Файли:** `part.py` (`broke()`: тип винятку, час життя, тишина, події, scrub
  `token=`); `scripts/smoke.py` (групує «the stream broke»).
- **Робота:** у `follow` рахувати час життя, час від останнього байта, кількість подій;
  рядок `the stream broke after 42 s, silent 45 s, 310 events: ReadTimeout`.
  Прочитати `events` (`server.py:972`) і перевірити інтервал сигналів життя проти 45 с.
- **Збої:** зміна лише тексту запису, поведінка та сама.
- **Тести:** `test_part.py`: порожній виняток дає ім'я типу; URL з токеном очищено.
- **Вживу:** `make live`, день журналів, `make smoke` групує причини.
- **Власник:** оновлення мака, нове «Дозволити» для ключів. Випуск 0.9.2.
- **Обсяг:** близько 40 рядків. **Залежність:** немає. **Агент:** один, першим.

### Крок 2. Запис

- **Мета:** кожен процес пише форму з розділу 3 у свій файл.
- **Файли:** `logs.py` (`Record`, `KINDS`, `configure`, `event`, `span`, `count`,
  фоновий запис, `Bridge(logging.Handler)`); виклик `configure` у `logs.setup` (рядок
  50) і в усіх точках входу, що викликають `setup`: мозок, keeper, voice, eyes,
  native-hands, cli-hands, chat, sources, sim.
- **Збої:** `event` не кидає винятків; помилка диска пишеться раз на хвилину в stderr.
- **Тести:** новий `test_logs.py`: форма, `KINDS`, приманка-ключ, ротація, повна черга,
  потік не блокує; `test_dependencies.py` без змін.
- **Вживу:** перезапуск, файли з'явились, `part.started` є від кожної частини.
- **Власник:** нове «Дозволити». Випуск 0.10.0.
- **Обсяг:** 250 рядків. **Залежність:** крок 1. **Агент:** один, цю форму беруть усі.

### Крок 3. Доставка

- **Мета:** записи всіх машин лежать у мозку й читаються запитом.
- **Файли:** новий `heare-hub/heare/api/logbook.py`; `server.py` маршрути, `PART_CALLS`, `guard`,
  `every_day`; новий `Shipper` у `part.py`, запуск із `part.live` (рядок 288); keeper
  запускає свій.
- **Сигнатури:** `Logbook(path).add(records, who) -> dict`,
  `.query(**filters) -> dict`, `.trim(now)`; `Shipper(base, secret, folder).run()`.
- **Збої:** мозок недоступний — лежить у файлах; база зіпсована — відкласти файл убік,
  створити нову, записати `log.lost`; диск повний — відкидати нове, голос живе.
- **Тести:** `test_logbook.py`: дедуплікація, межі, підроблений `part`, зберігання;
  `test_api.py`: хто що може; обрив на 5 хв із сімом.
- **Вживу:** вимкнути Wi-Fi мака на 2 хв, записи доїхали без втрат і дублів. Звірити том.
- **Власник:** нове «Дозволити», деплой сервера раніше за мак, бо старий мозок відповість
  404. `Shipper` на 404 просто чекає. Випуск 0.11.0.
- **Обсяг:** 350 рядків. **Залежність:** крок 2. **Агент:** один.

### Крок 4. Покриття

Ділиться на паралельні частини, кожна зі своїм переліком із розділу 4:

| Частина | Файли | Рядки |
|---|---|---|
| 4а зв'язок, частини | `part.py`, `keeper.py`, `server.py` реєстрація | 120 |
| 4б запити, система | middleware, `brain.py`, `config.py`, `system.vitals` | 130 |
| 4в міст подій, модель | новий `heare-hub/heare/api/logbridge.py`, `reactive/agent/llm.py`, `reactive/tools/route.py`, `reactive/tools/hands.py` | 150 |
| 4г голос | `channel.py`, `device.py`, `tts.py` | 80 |
| 4д руки, ключі | `native_hands.py`, `heare-core/heare/hand.py`, `server.py` ключі | 100 |

- **Збої:** запис завжди поза гілкою логіки, тож помилка запису не змінить поведінку.
- **Тести:** тест проходить `KINDS` і вимагає для кожного імені виклику в коді; бенч
  `make bench` не сповільнився; приманка-ключ через увесь шлях.
- **Вживу:** одна голосова фраза, одне завдання рукам, один обрив: усі події видно.
- **Власник:** нове «Дозволити». Випуск 0.12.0.
- **Залежність:** крок 3. **Агенти:** до п'яти, але `KINDS` ділять: кожен дописує лише
  свій рядковий блок; злиття робить координатор. За [[agent-worktrees-start-from-main]]
  робочі копії починаються з `git reset --hard` на потрібну базу.

### Крок 5. Шлях репліки

- **Мета:** клік по фразі показує всі кроки з часом.
- **Файли:** `core/forms.py` `Message.trace`; `conversation.py` `_take`, `_answer`,
  `_exchange`; `server.py` `input_event` (рядок 908), `claim`, `result`;
  `heare-voice`: створює `trace` у `_turns` і надсилає в `/api/input`; `hand.py` передає
  номер у кроки; `CORE_LINES` (зараз 1720).
- **Правило:** `trace` створює той, хто почув (`t-` + 8 hex). Завдання рук отримує
  власний `span` під тим самим `trace`.
- **Збої:** без `trace` усе працює як раніше.
- **Тести:** `test_core`: номер проходить через чергу; `make test` за стендом; `voice_eval`.
- **Вживу:** «запусти ракету» дає один `trace` від `stt.done` до `turn.said`.
- **Власник:** нове «Дозволити». Випуск 0.13.0.
- **Обсяг:** 90 рядків. **Залежність:** крок 4в і 4г. **Агент:** один, не паралельно: це ядро.

### Крок 6. Вкладка «Журнал»

- **Файли:** `page.html`: кнопка в `nav.tabs` (рядок 650), `#page-log` поруч із
  `#page-context`; `make i18n`; `heare.po`.
- Макет у розділі 8.
- **Тести:** `test_language_rule.py`; новий тест: кожен `kind` має рядок у `words`.
  Перевірка в браузері: телефонна ширина, 10 000 записів, обрив потоку сторінки.
- **Власник:** оновлення лише мозку, «Дозволити» не потрібне. Випуск 0.14.0.
- **Обсяг:** 400 рядків. **Залежність:** крок 3, для шляху репліки крок 5. **Агент:**
  окремий, може йти паралельно з кроком 4 на зразках записів.

### Крок 7. Ключ лише для читання

- **Файли:** `auth.py`, `guard`, кнопка на пульті, `scripts/logs.py`, `Makefile` ціль
  `logs`, налаштування `~/.heare/settings/reader`.
- **Команди:** `make logs`, `make logs ARGS="--problems --since 2h"`, `--trace t-...`.
- **Тести:** `reader@` не може нічого, крім читання журналу; кожен інший маршрут дає 403.
- **Власник:** створює service token у Cloudflare Access і натискає видачу ключа.
- **Обсяг:** 150 рядків. **Залежність:** крок 3. **Агент:** окремий, паралельно з 6.

### Порядок

```text
1 → 2 → 3 → 4а 4б 4в 4г 4д → 5
             ├→ 6 (шлях репліки після 5)
             └→ 7
```

Разом близько 1700 рядків коду плюс тести й переклади. Кроки 1–3 не можна паралелити.
Кожен випуск перевіряється окремо, наступний починається після нього.

## 8. Вкладка «Журнал»

```text
┌ Зараз ───────────────────────────────────────────────┐
│ мозок ✓  голос ✓  очі ✓  руки ✓   обриви за годину: 2│
├ [Усе] [Проблеми] [Зв'язок] [Голос] [Модель] [Руки]    │
│ частина ▾  машина ▾  за годину ▾  пошук…   ● наживо  │
├──────────────────────────────────────────────────────┤
│ 21:36:57 ⚠ Зв'язок обірвався · голос, очі, руки  ×3  │
│          ReadTimeout · мовчав 45 с · відновився за 65 с│
│ 21:35:02 ◉ Репліка · 3,2 с · передано рукам · відмова│
└──────────────────────────────────────────────────────┘
```

- **Стани:** завантаження; потік живий; потік розірвано (плашка й дані лишаються);
  порожньо: «Поки нічого. Записи з'являться, щойно частини під'єднаються»; нічого за
  фільтром із кнопкою «Скинути»; немає зв'язку з мозком.
- **Групування:** однакові події в межах 5 с одним рядком з кількістю. Обрив не показує
  три записи.
- **Шлях репліки:** розгортається під рядком як часова смуга кроків, зі словами з журналу
  пам'яті. Найповільніший крок виділено.
- **Сирий запис:** розгортається; там JSON.
- **«Скопіювати для Claude»:** вибрані записи в JSON, без слів, з фільтрами в заголовку.
- **Телефон:** один стовпець, фільтри в ряд із прокруткою лише в них, 16 px поля,
  без горизонтальної прокрутки сторінки.

### Шлях міток

`kind` стабільний і англійський. Сторінка має карту `kind → шаблон`, кожен шаблон
позначений `tr()`, наприклад `tr("Connection broke")`. `make i18n` переносить у каталог,
переклад у `heare.po`. `test_language_rule.py` ловить пропуски. `cause` і `data` не
перекладаються. Claude читає сирі дані.

## 9. Ризики

| Ризик | Що робимо |
|---|---|
| Запис гальмує голос | фонова черга; перевірка `make bench` |
| Витік секрету | `scrub`, дозволені поля, приманка в тестах, повторна перевірка мозком |
| Токен у `?token=` в журналах проксі | не логуємо query; перенесення в заголовок лише окремою зміною |
| Журнал б'є по диску міні-ПК | межа 500 МБ, `system.vitals` |
| Обрив ламає саму доставку | спершу файл, повтор, ідемпотентність |
| Журнал стає залежністю | правило: код його не читає |
| Шум знову ховає головне | фільтр «Проблеми» типово, лічильники, групування |
| Нове «Дозволити» після кожного випуску | об'єднати кроки 4а–4д одним випуском |
| Старі частини проти нового мозку | мозок ігнорує незнайомі поля, частина на 404 чекає |

## 10. Відкриті питання

- **В1.** Рішення 1: журнал без слів людини. Рекомендую так, остаточно затверджує власник.
- **В2.** Чи писати `apps/mac` (Swift) у журнал? Без цього причина закриття застосунку
  лишиться невідомою. Рекомендую малий окремий крок після 4: Swift пише той самий JSONL,
  а `Shipper` keeper його дочитує.
- **В3.** Підняти `CORE_LINES` понад 1720? Рекомендую так, бо це єдиний спосіб передати номер.
- **В4.** Назва постійного тому Coolify й обсяг щоденної копії: звірити на міні-ПК на кроці 3.
- **В5.** Строки 14 і 90 днів та межа 500 МБ: типові значення, власник може змінити.
- **В6.** Service token Cloudflare створює власник перед кроком 7.
